"""Pure-Python turn-depth-aware BM25 + token/bigram cosine similarity retriever."""

from __future__ import annotations

import math
import re
from collections import Counter

from ..schemas import FollowUpExample, RetrievedExample, classify_turn_stage

STOPWORDS = {
    "the", "a", "an", "to", "of", "in", "on", "for", "and", "or", "is", "are",
    "was", "be", "it", "this", "that", "with", "as", "by", "at", "from", "we",
    "i", "you", "can", "will", "just", "now", "have", "has", "do", "does",
}

_STAGE_ORDER = {
    "early_steer": 0,
    "mid_verify": 1,
    "late_ship": 2,
}


def _tokenize(text: str) -> list[str]:
    words = re.findall(r"[a-z0-9_]+", (text or "").lower())
    filtered = [w for w in words if w not in STOPWORDS and len(w) > 1]
    bigrams = [f"{filtered[i]}_{filtered[i + 1]}" for i in range(len(filtered) - 1)]
    return filtered + bigrams


def _cosine(a: Counter[str], b: Counter[str]) -> float:
    if not a or not b:
        return 0.0
    common = set(a.keys()) & set(b.keys())
    if not common:
        return 0.0
    dot = sum(a[k] * b[k] for k in common)
    norm_a = math.sqrt(sum(v * v for v in a.values()))
    norm_b = math.sqrt(sum(v * v for v in b.values()))
    if norm_a == 0 or norm_b == 0:
        return 0.0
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


def retrieve_examples(
    query_assistant_msg: str,
    examples: list[FollowUpExample],
    k: int = 3,
    surface: str | None = None,
    target_turn_number: int | None = None,
    thread_goal: str = "",
    prior_user_prompt: str = "",
) -> list[RetrievedExample]:
    if not examples:
        return []

    query_tokens = _tokenize(query_assistant_msg)
    query_tf = Counter(query_tokens)

    trajectory_query = f"{thread_goal} {prior_user_prompt}".strip()
    traj_tf = Counter(_tokenize(trajectory_query)) if trajectory_query else Counter()

    docs_tokens = [_tokenize(f"{ex.assistant_context} {' '.join(ex.tags)}") for ex in examples]
    traj_docs_tokens = [_tokenize(f"{ex.prior_user_prompt} {ex.assistant_context}") for ex in examples]
    doc_lens = [len(d) for d in docs_tokens]
    avgdl = sum(doc_lens) / max(1, len(doc_lens))
    n_docs = len(examples)

    df: Counter[str] = Counter()
    for d in docs_tokens:
        for tok in set(d):
            df[tok] += 1

    k1, b = 1.4, 0.75
    scored: list[RetrievedExample] = []

    for ex, d_toks, t_toks, d_len in zip(examples, docs_tokens, traj_docs_tokens, doc_lens):
        d_tf = Counter(d_toks)
        bm25 = 0.0
        for tok in set(query_tokens):
            if tok not in d_tf:
                continue
            tf = d_tf[tok]
            idf = math.log((n_docs - df[tok] + 0.5) / (df[tok] + 0.5) + 1.0)
            denom = tf + k1 * (1.0 - b + b * (d_len / max(1.0, avgdl)))
            bm25 += idf * (tf * (k1 + 1.0)) / max(1e-6, denom)

        cos_asst = _cosine(query_tf, d_tf)
        cos_traj = _cosine(traj_tf, Counter(t_toks)) if traj_tf else 0.0
        combined_cos = cos_asst * 0.75 + cos_traj * 0.25 if traj_tf else cos_asst

        surface_boost = 1.10 if surface and ex.surface == surface else 1.0
        turn_boost = _turn_stage_multiplier(target_turn_number, ex.turn_stage)

        base_score = 0.12 + min(bm25, 6.0) * 0.18 + combined_cos * 0.65
        final_score = round(base_score * max(0.3, ex.weight) * surface_boost * turn_boost, 3)
        scored.append(RetrievedExample(example=ex, score=final_score))

    scored.sort(key=lambda r: (r.score, r.example.created_at), reverse=True)
    return scored[:k]
