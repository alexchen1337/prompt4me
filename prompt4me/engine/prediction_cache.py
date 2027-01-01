"""Ultra-fast exact & near-duplicate LRU prediction cache (<0.3ms hit path)."""

from __future__ import annotations

import hashlib
import re
import threading
import time
from collections import OrderedDict, deque

from ..schemas import PredictResponse

_WORD_RE = re.compile(r"[a-z0-9_]+")
_STOP = {"the", "a", "an", "to", "of", "in", "on", "for", "and", "or", "is", "are", "it", "this", "that", "with"}


def _norm_key_text(text: str, tail_chars: int = 240) -> str:
    cleaned = " ".join((text or "").lower().split())
    return cleaned[-tail_chars:] if len(cleaned) > tail_chars else cleaned


def _sig_tokens(text: str) -> frozenset[str]:
    toks = [w for w in _WORD_RE.findall((text or "").lower()) if w not in _STOP and len(w) > 2]
    # Use tail-weighted last 16 unique tokens as a compact semantic fingerprint.
    return frozenset(toks[-16:])


def match_prefix_from_pool(prefix: str, candidates: list[str]) -> str | None:
    """Return the first candidate starting with `prefix` (case-insensitive) preserving suffix."""
    p = (prefix or "").strip()
    if not p:
        return None
    p_low = p.lower()
    for cand in candidates:
        c = (cand or "").strip()
        if c and c.lower().startswith(p_low) and len(c) > len(p):
            return c
    return None


class PredictionCache:
    """Thread-safe exact LRU + near-duplicate ring buffer for Tier-0A <1ms hits."""

    def __init__(self, max_entries: int = 512, max_near_per_profile: int = 64) -> None:
        self._lock = threading.RLock()
        self._max_entries = max(16, int(max_entries))
        self._max_near = max(8, int(max_near_per_profile))
        self._exact: OrderedDict[tuple, tuple[float, PredictResponse]] = OrderedDict()
        self._near: dict[tuple[str, int, str, str, str], deque[tuple[frozenset[str], float, PredictResponse]]] = {}

    @staticmethod
    def build_key(
        *,
        profile_id: str,
        store_version: int,
        surface: str,
        turn_stage: str,
        latest_assistant: str,
        prior_user_prompt: str,
        draft_prefix: str = "",
        model_id: str = "",
    ) -> tuple:
        a_hash = hashlib.sha1(_norm_key_text(latest_assistant, 240).encode("utf-8")).hexdigest()[:16]
        p_hash = hashlib.sha1(_norm_key_text(prior_user_prompt, 160).encode("utf-8")).hexdigest()[:12]
        return (
            profile_id,
            int(store_version),
            model_id,
            surface,
            turn_stage,
            a_hash,
            p_hash,
            (draft_prefix or "").strip().lower(),
        )

    def get(
        self,
        *,
        profile_id: str,
        store_version: int,
        surface: str,
        turn_stage: str,
        latest_assistant: str,
        prior_user_prompt: str,
        draft_prefix: str = "",
        model_id: str = "",
        max_age_s: float = 1800.0,
    ) -> PredictResponse | None:
        key = self.build_key(
            profile_id=profile_id,
            store_version=store_version,
            surface=surface,
            turn_stage=turn_stage,
            latest_assistant=latest_assistant,
            prior_user_prompt=prior_user_prompt,
            draft_prefix=draft_prefix,
            model_id=model_id,
        )
        now = time.monotonic()
        with self._lock:
            hit = self._exact.get(key)
            if hit is not None:
                ts, resp = hit
                if now - ts <= max_age_s:
                    self._exact.move_to_end(key)
                    return resp
                self._exact.pop(key, None)

            # Near-duplicate fallback (same profile, store_version, surface, stage, prefix).
            if not (draft_prefix or "").strip():
                bucket_key = (profile_id, int(store_version), model_id, surface, turn_stage)
                ring = self._near.get(bucket_key)
                if ring:
                    sig = _sig_tokens(latest_assistant)
                    if len(sig) >= 3:
                        for entry_sig, ts, resp in reversed(ring):
                            if now - ts > max_age_s:
                                continue
                            union = len(sig | entry_sig)
                            if union and (len(sig & entry_sig) / union) >= 0.85:
                                return resp
        return None

    def put(
        self,
        *,
        profile_id: str,
        store_version: int,
        surface: str,
        turn_stage: str,
        latest_assistant: str,
        prior_user_prompt: str,
        draft_prefix: str,
        model_id: str,
        response: PredictResponse,
    ) -> None:
        key = self.build_key(
            profile_id=profile_id,
            store_version=store_version,
            surface=surface,
            turn_stage=turn_stage,
            latest_assistant=latest_assistant,
            prior_user_prompt=prior_user_prompt,
            draft_prefix=draft_prefix,
            model_id=model_id,
        )
        now = time.monotonic()
        with self._lock:
            self._exact[key] = (now, response)
            self._exact.move_to_end(key)
            while len(self._exact) > self._max_entries:
                self._exact.popitem(last=False)

            if not (draft_prefix or "").strip():
                bucket_key = (profile_id, int(store_version), model_id, surface, turn_stage)
                ring = self._near.get(bucket_key)
                if ring is None:
                    ring = deque(maxlen=self._max_near)
                    self._near[bucket_key] = ring
                ring.append((_sig_tokens(latest_assistant), now, response))

    def invalidate_profile(self, profile_id: str | None = None) -> None:
        with self._lock:
            if profile_id is None:
                self._exact.clear()
                self._near.clear()
                return
            for k in [k for k in self._exact.keys() if k[0] == profile_id]:
                self._exact.pop(k, None)
            for k in [k for k in self._near.keys() if k[0] == profile_id]:
                self._near.pop(k, None)
