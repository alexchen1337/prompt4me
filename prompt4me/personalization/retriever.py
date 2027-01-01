"""Pre-indexed pure-Python turn-depth-aware BM25 + cosine similarity retriever.

`RetrieverIndex` precomputes tokenized docs, Porter-lite stems, bigrams, norms,
IDF weights, and inverted postings once per profile version so retrieval over
600+ examples executes in <0.3ms instead of re-tokenizing on every prediction.
"""

from __future__ import annotations

import heapq
import math
import re
import time
from collections import Counter, defaultdict

from ..schemas import FollowUpExample, RetrievedExample, classify_turn_stage

STOPWORDS = {
    "the", "a", "an", "to", "of", "in", "on", "for", "and", "or", "is", "are",
    "was", "be", "it", "this", "that", "with", "as", "by", "at", "from", "we",
    "i", "you", "can", "will", "just", "now", "have", "has", "do", "does",
}

_WORD_RE = re.compile(r"[a-z0-9_]+")

_STAGE_ORDER = {
    "early_steer": 0,
    "mid_verify": 1,
    "late_ship": 2,
}


def _stem(word: str) -> str:
    """Tiny Porter-lite suffix stemmer so tests/testing/tested match test."""
    if len(word) <= 4 or word.isdigit() or "_" in word:
        return word
    if word.endswith("ies") and len(word) > 5:
        return word[:-3] + "y"
    if word.endswith("ing") and len(word) > 6:
        base = word[:-3]
        if len(base) > 3 and base[-1] == base[-2]:
            base = base[:-1]
        return base
    if word.endswith("ed") and len(word) > 5:
        base = word[:-2]
        if len(base) > 3 and base[-1] == base[-2]:
            base = base[:-1]
        return base
    if word.endswith("ers") and len(word) > 5:
        return word[:-3]
    if word.endswith("es") and len(word) > 5 and word[-3] in "sxzho":
        return word[:-2]
    if word.endswith("s") and not word.endswith("ss") and len(word) > 4:
        return word[:-1]
    return word


def tokenize_for_retrieval(text: str) -> list[str]:
    words = _WORD_RE.findall((text or "").lower())
    filtered = [_stem(w) for w in words if w not in STOPWORDS and len(w) > 1]
    if len(filtered) >= 2:
        bigrams = [f"{filtered[i]}_{filtered[i + 1]}" for i in range(len(filtered) - 1)]
        return filtered + bigrams
    return filtered


# Backward-compatible alias.
_tokenize = tokenize_for_retrieval


def _cosine_tf_with_norm(a: Counter[str], norm_a: float, b: Counter[str], norm_b: float) -> float:
    if not a or not b or norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    if len(a) > len(b):
        a, b = b, a
    dot = 0.0
    for k, v in a.items():
        bv = b.get(k)
        if bv:
            dot += v * bv
    return dot / (norm_a * norm_b)


def _turn_stage_multiplier(target_turn_number: int | None, example_turn_stage: str) -> float:
    if target_turn_number is None:
        return 1.0
    target_stage = classify_turn_stage(target_turn_number)
    dist = abs(_STAGE_ORDER.get(target_stage, 0) - _STAGE_ORDER.get(example_turn_stage, 0))
    if dist == 0:
        return 1.30
    if dist == 1:
        return 1.04
    return 0.82


def _norm_simple(text: str) -> str:
    return " ".join(_WORD_RE.findall((text or "").lower()))


def _token_jaccard_fast(a_set: set[str], b_set: set[str]) -> float:
    if not a_set or not b_set:
        return 0.0
    inter = len(a_set & b_set)
    if inter == 0:
        return 0.0
    return inter / len(a_set | b_set)


class RetrieverIndex:
    """Cached inverted-index BM25 + cosine scorer for a single profile's examples."""

    def __init__(self, examples: list[FollowUpExample], dismissed: list[str] | None = None) -> None:
        self.examples = list(examples)
        self.n_docs = len(self.examples)
        self.doc_tfs: list[Counter[str]] = []
        self.doc_norms: list[float] = []
        self.doc_lens: list[int] = []
        self.traj_tfs: list[Counter[str]] = []
        self.traj_norms: list[float] = []
        self.followup_token_sets: list[set[str]] = []
        self.postings: dict[str, list[tuple[int, int]]] = defaultdict(list)
        self.idf: dict[str, float] = {}
        self.dismissed_sets: list[set[str]] = [
            set(tokenize_for_retrieval(d)) for d in (dismissed or []) if d and d.strip()
        ]
        self.dismissed_norms: set[str] = {_norm_simple(d) for d in (dismissed or []) if d and d.strip()}

        df: Counter[str] = Counter()
        total_len = 0
        for idx, ex in enumerate(self.examples):
            d_toks = tokenize_for_retrieval(f"{ex.assistant_context} {' '.join(ex.tags)}")
            d_tf = Counter(d_toks)
            d_len = len(d_toks)
            total_len += d_len
            d_norm = math.sqrt(sum(v * v for v in d_tf.values())) if d_tf else 0.0
            self.doc_tfs.append(d_tf)
            self.doc_norms.append(d_norm)
            self.doc_lens.append(d_len)

            for tok, cnt in d_tf.items():
                self.postings[tok].append((idx, cnt))
                df[tok] += 1

            t_toks = tokenize_for_retrieval(f"{ex.prior_user_prompt} {ex.assistant_context}")
            t_tf = Counter(t_toks)
            self.traj_tfs.append(t_tf)
            self.traj_norms.append(math.sqrt(sum(v * v for v in t_tf.values())) if t_tf else 0.0)
            self.followup_token_sets.append(set(_WORD_RE.findall((ex.user_followup or "").lower())))

        self.avgdl = total_len / max(1, self.n_docs)
        avgdl = max(1.0, self.avgdl)
        k1, b = 1.4, 0.75
        for tok, freq in df.items():
            idf = math.log((self.n_docs - freq + 0.5) / (freq + 0.5) + 1.0)
            self.idf[tok] = idf
            raw_list = self.postings[tok]
            scored_list: list[tuple[int, float]] = []
            for doc_idx, tf in raw_list:
                denom = tf + k1 * (1.0 - b + b * (self.doc_lens[doc_idx] / avgdl))
                contrib = idf * (tf * (k1 + 1.0)) / max(1e-6, denom)
                scored_list.append((doc_idx, contrib))
            if len(scored_list) > 512:
                scored_list.sort(
                    key=lambda item: (item[1], float(self.examples[item[0]].created_at or 0.0)),
                    reverse=True,
                )
            self.postings[tok] = scored_list  # type: ignore[assignment]

        # Precompute lowercased follow-up lookup for ultra-fast prefix matching.
        self.followups_lower: list[tuple[str, FollowUpExample]] = [
            ((ex.user_followup or "").strip().lower(), ex) for ex in self.examples if (ex.user_followup or "").strip()
        ]

    def _is_dismissed(self, idx: int) -> bool:
        if not self.dismissed_norms:
            return False
        ex = self.examples[idx]
        if _norm_simple(ex.user_followup) in self.dismissed_norms:
            return True
        f_set = self.followup_token_sets[idx]
        for ds in self.dismissed_sets[-24:]:
            if _token_jaccard_fast(f_set, ds) >= 0.72:
                return True
        return False

    def query(
        self,
        query_assistant_msg: str,
        *,
        k: int = 3,
        surface: str | None = None,
        target_turn_number: int | None = None,
        thread_goal: str = "",
        prior_user_prompt: str = "",
        min_score: float = 0.0,
        now_ts: float | None = None,
    ) -> list[RetrievedExample]:
        if not self.n_docs or k <= 0:
            return []

        q_toks = tokenize_for_retrieval(query_assistant_msg)
        q_tf = Counter(q_toks)
        q_norm = math.sqrt(sum(v * v for v in q_tf.values())) if q_tf else 0.0

        trajectory_query = f"{thread_goal} {prior_user_prompt}".strip()
        traj_tf = Counter(tokenize_for_retrieval(trajectory_query)) if trajectory_query else Counter()
        traj_norm = math.sqrt(sum(v * v for v in traj_tf.values())) if traj_tf else 0.0

        bm25_scores: dict[int, float] = {}
        q_terms = sorted(
            (t for t in q_tf.keys() if t in self.postings),
            key=lambda t: self.idf.get(t, 0.0),
            reverse=True,
        )

        for tok in q_terms:
            plist = self.postings[tok]
            if len(plist) > 512 and self.idf.get(tok, 0.0) < 0.5 and len(bm25_scores) >= 64:
                continue
            for doc_idx, contrib in plist[:512]:
                bm25_scores[doc_idx] = bm25_scores.get(doc_idx, 0.0) + contrib

        candidate_indices: set[int] = set(bm25_scores.keys())

        # If query has few/no lexical hits on a small profile, evaluate all docs for turn-stage priors.
        if len(candidate_indices) < min(self.n_docs, max(k * 4, 24)):
            if self.n_docs <= 120:
                candidate_indices.update(range(self.n_docs))
            else:
                # Include top trajectory hits when assistant text didn't match directly.
                for tok in list(traj_tf.keys())[:16]:
                    for doc_idx, _ in self.postings.get(tok, ())[:30]:
                        candidate_indices.add(doc_idx)
                if len(candidate_indices) < k:
                    candidate_indices.update(range(min(self.n_docs, max(k * 4, 16))))

        # Cap candidate scoring to top 128 BM25 hits via heapq.nlargest so 10,000+ pairs stay sub-3ms.
        if len(candidate_indices) > 128:
            ranked_candidates = heapq.nlargest(
                128,
                candidate_indices,
                key=lambda i: (bm25_scores.get(i, 0.0), float(self.examples[i].created_at or 0.0)),
            )
        else:
            ranked_candidates = list(candidate_indices)

        ref_now = now_ts if now_ts is not None else time.time()
        scored: list[RetrievedExample] = []

        for idx in ranked_candidates:
            ex = self.examples[idx]
            d_tf = self.doc_tfs[idx]
            bm25 = bm25_scores.get(idx, 0.0)
            cos_asst = _cosine_tf_with_norm(q_tf, q_norm, d_tf, self.doc_norms[idx])
            cos_traj = (
                _cosine_tf_with_norm(traj_tf, traj_norm, self.traj_tfs[idx], self.traj_norms[idx])
                if traj_tf
                else 0.0
            )
            combined_cos = cos_asst * 0.75 + cos_traj * 0.25 if traj_tf else cos_asst

            surface_boost = 1.18 if surface and ex.surface == surface else 1.0
            turn_boost = _turn_stage_multiplier(target_turn_number, ex.turn_stage)

            # Mild recency factor: recent examples edge ties without erasing older high-relevance matches.
            age_days = max(0.0, (ref_now - float(ex.created_at or ref_now)) / 86400.0)
            recency_boost = 0.88 + 0.12 * math.exp(-age_days / 30.0)

            dismiss_penalty = 0.30 if self._is_dismissed(idx) else 1.0

            base_score = 0.12 + min(bm25, 6.0) * 0.18 + combined_cos * 0.65
            final_score = round(
                base_score * max(0.3, ex.weight) * surface_boost * turn_boost * recency_boost * dismiss_penalty,
                3,
            )
            if final_score < min_score:
                continue
            scored.append(RetrievedExample(example=ex, score=final_score))

        scored.sort(key=lambda r: (r.score, r.example.created_at), reverse=True)
        return scored[:k]


def retrieve_examples(
    query_assistant_msg: str,
    examples: list[FollowUpExample],
    k: int = 3,
    surface: str | None = None,
    target_turn_number: int | None = None,
    thread_goal: str = "",
    prior_user_prompt: str = "",
    *,
    index: RetrieverIndex | None = None,
    min_score: float = 0.0,
) -> list[RetrievedExample]:
    if index is not None:
        return index.query(
            query_assistant_msg,
            k=k,
            surface=surface,
            target_turn_number=target_turn_number,
            thread_goal=thread_goal,
            prior_user_prompt=prior_user_prompt,
            min_score=min_score,
        )
    if not examples:
        return []
    return RetrieverIndex(examples).query(
        query_assistant_msg,
        k=k,
        surface=surface,
        target_turn_number=target_turn_number,
        thread_goal=thread_goal,
        prior_user_prompt=prior_user_prompt,
        min_score=min_score,
    )
