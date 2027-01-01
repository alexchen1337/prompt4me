"""Prompt construction and 7-gate sanitization tuned for >80% KV-cache reuse on sub-1B local LLMs.

Key architectural choices:
1. 100%-invariant `static_prefix` per `(profile_id, model_id)` — NEVER includes `surface`,
   turn number, or dynamic retrieved examples — so `llama-server` slot 0 achieves massive
   KV cache reuse (typically 70-88%) across turns AND across surface switches!
2. Zero-JSON raw single-line primary generation (`max_tokens ~18-28`, stop on `\\n`).
   Eliminates GBNF vocab-masking overhead and ~60 wasted JSON/filler tokens; alternates
   are generated in <0.5ms by `instant_predictor.generate_diverse_alternates()`.
3. 7-gate post-processing guardrails: `<think>` stripping, assistant-persona rejection,
   anti-pattern stripping, echo/prior-prompt rejection, anti-hallucination foreign-entity
   check, draft_prefix boundary dedupe, and deterministic voice stylometry enforcement.
"""

from __future__ import annotations

import json
import re

from ..models.registry import ModelSpec
from ..schemas import (
    ChatMessage,
    IntentType,
    RetrievedExample,
    StyleProfile,
    SurfaceType,
    TurnStage,
)
from .context_compressor import (
    CompressedThreadContext,
    ContextSignals,
    compress_conversation,
    extract_entities,
    format_structured_turn,
)
from .instant_predictor import (
    apply_voice_style,
    classify_intent,
    generate_diverse_alternates,
    is_banned_cliche,
    merge_prefix_suffix,
)

# Kept only for legacy comparison benchmark (`scripts/benchmark_speed.py --legacy`).
PREDICTION_JSON_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "primary": {"type": "string"},
        "alternates": {"type": "array", "items": {"type": "string"}},
        "intent": {
            "type": "string",
            "enum": ["refine", "ship", "probe", "verify", "pivot", "simplify"],
        },
    },
    "required": ["primary", "alternates", "intent"],
    "additionalProperties": False,
}

_SURFACE_HINTS: dict[str, str] = {
    "antigravity": "coding agent thread",
    "chatgpt": "chat thread",
    "claude": "chat thread",
    "terminal": "terminal/CLI session",
    "mobile": "short mobile chat",
    "generic": "AI chat thread",
}

_META_PREFIX_RE = re.compile(
    r"^(?:user|human|you|follow[- ]?up|suggested(?: prompt| reply)?|next(?: 1-line)?(?: human)?(?: message| reply| prompt)?|reply|prompt|answer)\s*:\s*",
    re.IGNORECASE,
)
_THINK_RE = re.compile(r"<think>.*?</think>", flags=re.DOTALL | re.IGNORECASE)
_META_ADVICE_RE = re.compile(r"^(?:you could (?:ask|say|reply)|try asking|consider asking|maybe (?:say|ask))\b", re.IGNORECASE)
_ASSISTANT_LEAK_RE = re.compile(
    r"^(?:i(?:'ve|'ll|'m| have| can| will| added| updated| fixed| created| checked)\b|sure[,!.]|certainly[,!.]|of course[,!.]|here(?:'s| is| are)\b|would you like\b|let me\b|happy to\b)",
    re.IGNORECASE,
)
_STRUCTURED_ECHO_RE = re.compile(
    r"^(?:\[turn \d+.*?\]|goal:|earlier:|prior user prompt:|last user:|latest ai:|ai reply:|key terms:|surface:|stage:|rhythm ref.*?:)\s*",
    re.IGNORECASE,
)
_POLITE_PREAMBLE_RE = re.compile(r"^(?:could you please|would it be possible to|please|thank you so much[,]?\s*|thanks[,]?\s*)\s*", re.IGNORECASE)


def _truncate_words(text: str, max_words: int) -> str:
    words = (text or "").split()
    if len(words) <= max_words:
        return " ".join(words)
    return " ".join(words[:max_words]) + "…"


def _token_overlap(a: str, b: str) -> float:
    ta = set(re.findall(r"[a-z0-9]+", (a or "").lower()))
    tb = set(re.findall(r"[a-z0-9]+", (b or "").lower()))
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / max(1, min(len(ta), len(tb)))


def _is_too_similar_to_prior(candidate: str, prior_user_prompt: str) -> bool:
    if not candidate or not prior_user_prompt:
        return False
    c_norm = re.sub(r"\W+", " ", candidate.lower()).strip()
    p_norm = re.sub(r"\W+", " ", prior_user_prompt.lower()).strip()
    if not c_norm or not p_norm:
        return False
    if c_norm == p_norm:
        return True
    if len(c_norm) >= 12 and c_norm in p_norm:
        return True
    return len(c_norm.split()) >= 3 and _token_overlap(c_norm, p_norm) >= 0.72


def build_static_system_prompt(profile: StyleProfile, examples: list[RetrievedExample] | None = None) -> str:
    """Build a 100% INVARIANT system prompt per profile (zero surface/turn/dynamic refs).

    Keeping this byte-identical across turns and surfaces lets `llama-server` reuse
    the KV cache prefix at 70-88% hit rate on slot 0.
    """
    voice = profile.voice
    casing_rule = (
        "all lowercase"
        if voice.casing == "lowercase"
        else "Sentence case"
        if voice.casing == "sentence"
        else "natural mixed case"
    )
    punct_rule = (
        "no trailing period or bang"
        if voice.trailing_punctuation == "none"
        else "minimal punctuation"
        if voice.trailing_punctuation == "minimal"
        else "standard punctuation"
    )
    target_words = int(round(voice.median_words or voice.avg_words or 9.0))
    tp = profile.turn_progression or {}
    t2_rule = tp.get("turn_2") or "cuts bloat and picks the simplest direct path"
    t3_rule = tp.get("turn_3") or "runs tests, checks edge cases, and measures latency"
    t4_rule = tp.get("turn_4_plus") or "reviews git diff and wraps up cleanly to ship"
    habits = "; ".join(profile.followup_habits[:3]) if profile.followup_habits else "direct pragmatic follow-ups"
    phrases = ", ".join(profile.signature_phrases[:4]) if profile.signature_phrases else ""
    anti = ", ".join(profile.anti_patterns[:3]) if profile.anti_patterns else ""

    lines = [
        "Ghostwrite the HUMAN's exact next 1-line reply to the AI.",
        "Output ONLY the reply text itself — no quotes, no JSON, no labels, no preamble, no explanation.",
        "NEVER answer as the assistant. NEVER echo the AI reply or prior user prompt. Advance the thread using only current entities.",
        f"Voice: {voice.tone} | ~{target_words} words | {casing_rule} | {punct_rule} | connectors={voice.connector_style}.",
        f"Habits: {habits}.",
        f"Turn flow: Steer={t2_rule} | Verify={t3_rule} | Ship={t4_rule}.",
    ]
    if phrases:
        lines.append(f"Style markers: {phrases}.")
    if anti:
        lines.append(f"Never write: {anti}.")
    return "\n".join(lines)


def build_kv_cached_completion_prompt(
    *,
    profile: StyleProfile,
    compressed: CompressedThreadContext,
    retrieved: list[RetrievedExample],
    surface: SurfaceType,
    draft_prefix: str = "",
    model_spec: ModelSpec | None = None,
    static_anchors: list[str] | None = None,
) -> tuple[str, str, str]:
    """Return `(static_prefix, dynamic_suffix, full_prompt)` for raw `/completion`.

    `static_prefix` is byte-identical across ALL turns and surfaces for a profile/model,
    maximizing KV-cache hits and letting `warm_prefix()` pre-populate slot 0 at startup.
    """
    sys_body = build_static_system_prompt(profile)
    if static_anchors:
        anchor_lines = "\n".join(f"- {a}" for a in static_anchors[:2] if a.strip())
        if anchor_lines:
            sys_body = f"{sys_body}\nRhythm anchors (match tone/length only, NEVER copy nouns):\n{anchor_lines}"

    static_prefix = f"<|im_start|>system\n{sys_body}<|im_end|>\n"

    stage_label = compressed.effective_stage or compressed.turn_stage
    surf_hint = (
        "raw bash/shell command ONLY"
        if compressed.signals.is_raw_shell
        else _SURFACE_HINTS.get(surface, "AI chat thread")
    )
    dyn_lines = [
        "<|im_start|>user",
        f"[{surf_hint} | {stage_label} | T{compressed.next_turn_number}]",
    ]
    # Only inject 1 dynamic style ref if relevance is genuinely strong (prevents hallucinated leaks).
    if retrieved and retrieved[0].score >= 0.45 and not compressed.signals.is_raw_shell:
        dyn_lines.append(f"Rhythm ref (do NOT copy its nouns): {_truncate_words(retrieved[0].example.user_followup, 14)}")
    if compressed.goal_prompt:
        dyn_lines.append(f"Goal: {compressed.goal_prompt}")
    if compressed.middle_digest:
        dyn_lines.append(f"Earlier: {compressed.middle_digest}")
    if compressed.previous_user_prompt:
        dyn_lines.append(f"Last user (advance, do not repeat): {compressed.previous_user_prompt}")
    dyn_lines.append(f"Latest AI: {_truncate_words(compressed.latest_assistant, 56)}")
    if compressed.signals.entities:
        dyn_lines.append(f"Key terms: {', '.join(compressed.signals.entities[:5])}")
    dyn_lines.append("Next 1-line human reply:<|im_end|>\n<|im_start|>assistant\n")

    if model_spec is not None and model_spec.disable_thinking:
        dyn_lines[-1] += "<think>\n\n</think>\n"

    pref = (draft_prefix or "")
    if pref:
        dyn_lines[-1] += pref

    dynamic_suffix = "\n".join(dyn_lines)
    return static_prefix, dynamic_suffix, static_prefix + dynamic_suffix


def build_prediction_messages(
    *,
    profile: StyleProfile,
    retrieved: list[RetrievedExample],
    messages: list[ChatMessage],
    surface: SurfaceType,
    draft_prefix: str = "",
    compressed: CompressedThreadContext | None = None,
) -> list[dict[str, str]]:
    """Construct KV-cache-friendly chat messages (invariant system prompt across surfaces & turns)."""
    ctx = compressed or compress_conversation(messages, draft_prefix=draft_prefix, surface=surface)
    sys_prompt = build_static_system_prompt(profile)
    out: list[dict[str, str]] = [{"role": "system", "content": sys_prompt}]

    surf_hint = _SURFACE_HINTS.get(surface, "AI chat thread")
    ref_line = ""
    if retrieved and retrieved[0].score >= 0.45:
        ref_line = f"Rhythm ref (never copy nouns): {_truncate_words(retrieved[0].example.user_followup, 14)}\n"
    user_block = f"Surface: {surf_hint}\n{ref_line}{ctx.rendered_prompt}\nNext 1-line human reply:"
    out.append({"role": "user", "content": user_block})
    return out


_FOREIGN_DOMAIN_NOUNS = (
    "ram", "table", "mobile", "extension", "browser", "redis", "yaml",
    "electron", "docker", "websocket", "cookie", "permission", "protocol", "isolation",
)


def _has_foreign_retrieved_leak(
    candidate: str,
    retrieved: list[RetrievedExample],
    ctx_entities: list[str],
    latest_assistant: str,
) -> bool:
    if not candidate or not retrieved:
        return False
    cand_low = candidate.lower()
    allowed_text = f"{latest_assistant} {' '.join(ctx_entities)}".lower()
    for item in retrieved[:5]:
        ex = item.example
        ref_low = ex.user_followup.lower()
        ex_blob = f"{ex.assistant_context} {ex.user_followup}".lower()
        # Reject near-verbatim copy of an unrelated historical example.
        ov = _token_overlap(cand_low, ref_low)
        if ov >= 0.65:
            ctx_ov = _token_overlap(ex.assistant_context.lower(), latest_assistant.lower())
            if ctx_ov < 0.30:
                return True
        if ov >= 0.78:
            ex_ents = extract_entities(ex_blob, max_items=6)
            foreign = [e for e in ex_ents if e.lower() not in allowed_text and e.rsplit("/", 1)[-1].lower() in cand_low]
            if foreign:
                return True
        # Reject foreign domain nouns dragged in from retrieved examples.
        for noun in _FOREIGN_DOMAIN_NOUNS:
            if (
                re.search(rf"\b{noun}\b", cand_low)
                and re.search(rf"\b{noun}\b", ex_blob)
                and not re.search(rf"\b{noun}\b", allowed_text)
            ):
                return True
        # Check direct foreign entity leak from retrieved example into candidate.
        for ent in extract_entities(ex.user_followup, max_items=4):
            short_e = ent.rsplit("/", 1)[-1].lower()
            if len(short_e) >= 4 and short_e in cand_low and short_e not in allowed_text:
                if short_e not in ("pytest", "diff", "git", "status", "tests", "latency", "cpu", "ram", "readme"):
                    return True
    return False


def sanitize_single_line_prediction(
    raw_content: str,
    profile: StyleProfile,
    surface: SurfaceType,
    *,
    assistant_echo: str = "",
    previous_user_prompt: str = "",
    retrieved: list[RetrievedExample] | None = None,
    signals: ContextSignals | None = None,
    dismissed: list[str] | None = None,
    draft_prefix: str = "",
    fallback_primary: str = "",
    fallback_intent: IntentType = "refine",
    static_anchors: list[str] | None = None,
) -> tuple[str, IntentType, bool, bool]:
    """7-gate single-line sanitizer. Returns `(text, intent, was_cleaned, rejected_to_fallback)`."""
    orig = raw_content or ""
    t = _THINK_RE.sub("", orig).strip()
    # Handle unclosed <think> if model hit token limit while thinking.
    if "<think>" in t.lower():
        t = re.split(r"</think>", t, flags=re.IGNORECASE)[-1]
        t = re.sub(r"<think>.*", "", t, flags=re.DOTALL | re.IGNORECASE).strip()

    # If the model somehow returned JSON, extract primary cleanly.
    if t.startswith("{") and "primary" in t:
        try:
            obj = json.loads(t)
            if isinstance(obj, dict) and obj.get("primary"):
                t = str(obj["primary"])
        except json.JSONDecodeError:
            pass

    # Gate 1: first non-empty line, strip quotes/role labels/structural echoes.
    t = next((ln.strip() for ln in t.splitlines() if ln.strip()), "")
    t = t.strip("`\"'“”").strip()
    t = re.sub(r"\s+", " ", t)
    t = _STRUCTURED_ECHO_RE.sub("", t).strip()
    t = _META_PREFIX_RE.sub("", t).strip()
    t = t.strip("`\"'“”").strip()

    was_cleaned = t != orig.strip()
    rejected = False

    # Gate 2: reject assistant-persona / meta-advice / embedded prompt-header echoes.
    raw_first = next((ln.strip().lower() for ln in _THINK_RE.sub("", orig).splitlines() if ln.strip()), "")
    t_low = t.lower()
    if (
        not t
        or _ASSISTANT_LEAK_RE.match(t)
        or _META_ADVICE_RE.match(t)
        or raw_first.startswith(("goal:", "earlier:", "prior user prompt:", "last user:", "latest ai:", "ai reply:", "key terms:", "rhythm ref", "stage:"))
        or any(
            frag in t_low
            for frag in (
                "| stage:",
                "goal:",
                "latest ai:",
                "key terms:",
                "rhythm ref",
                "next 1-line",
                "coding agent thread",
                "early_steer",
                "mid_verify",
                "late_ship",
            )
        )
    ):
        rejected = True

    # Gate 3: strip anti-pattern polite preambles if user hates them.
    if not rejected and profile.voice.casing == "lowercase":
        new_t = _POLITE_PREAMBLE_RE.sub("", t).strip()
        if new_t and new_t != t:
            t = new_t
            was_cleaned = True

    # Gate 4: reject echo of AI reply, closing question, prior user prompt, or dismissed text.
    if not rejected and t:
        if assistant_echo:
            echo_norm = re.sub(r"\W+", " ", assistant_echo.lower()).strip()
            cand_norm = re.sub(r"\W+", " ", t.lower()).strip()
            if cand_norm and (
                cand_norm == echo_norm
                or (len(cand_norm) >= 14 and cand_norm in echo_norm)
                or (len(cand_norm.split()) >= 4 and _token_overlap(cand_norm, echo_norm) >= 0.65)
            ):
                rejected = True
            else:
                sents = [
                    re.sub(r"\W+", " ", s.lower()).strip()
                    for s in re.split(r"[.!?\n]+", assistant_echo)
                    if s.strip()
                ]
                if len(cand_norm.split()) >= 3 and any(s and _token_overlap(cand_norm, s) >= 0.62 for s in sents):
                    rejected = True
        if not rejected and previous_user_prompt and _is_too_similar_to_prior(t, previous_user_prompt):
            rejected = True
        if not rejected and dismissed:
            for d in dismissed[-24:]:
                if d and _token_overlap(t, d) >= 0.72 and len(t.split()) >= 3:
                    rejected = True
                    break

    # Gate 5: anti-leak / anti-hallucination foreign-entity check + cliché ban.
    if not rejected and t:
        if is_banned_cliche(t):
            rejected = True
        elif static_anchors and len(t.split()) >= 3 and any(a and _token_overlap(t, a) >= 0.65 for a in static_anchors):
            rejected = True
        elif retrieved and _has_foreign_retrieved_leak(
            t,
            retrieved,
            signals.entities if signals else [],
            assistant_echo,
        ):
            rejected = True

    # Reject raw English prose when user is sitting at a raw bash/pwsh prompt.
    is_shell = bool(signals and signals.is_raw_shell)
    if not rejected and is_shell and t:
        if not re.match(r"^(?:git|pytest|python|python3|npm|npx|pnpm|yarn|cargo|go|ruff|ls|cd|cat|rg|grep|docker|curl|make|pwsh|echo)\b", t.lower()):
            rejected = True

    # Gate 6: reconcile draft_prefix cleanly without duplicating words.
    if not rejected and draft_prefix.strip():
        t = merge_prefix_suffix(draft_prefix, t)
        was_cleaned = True

    # Reject fragments or runaway rambles.
    if not rejected:
        words = t.split()
        if len(words) < 2:
            rejected = True
        elif len(words) > 26:
            # Trim at nearest clause boundary if possible.
            clipped = " ".join(words[:24]).rstrip(",;:")
            for sep in (", ", " — ", " and ", " + "):
                pos = clipped.rfind(sep)
                if pos > len(clipped) * 0.55:
                    clipped = clipped[:pos]
                    break
            t = clipped.strip()
            was_cleaned = True

    if rejected:
        return fallback_primary, fallback_intent, True, True

    # Gate 7: deterministic VoiceStyle enforcement.
    styled = apply_voice_style(t, profile, is_shell_cmd=is_shell)
    if styled != t:
        was_cleaned = True
    return styled, classify_intent(styled, fallback_intent), was_cleaned, False


def sanitize_prediction(
    raw_content: str,
    profile: StyleProfile,
    surface: SurfaceType,
    assistant_echo: str = "",
    previous_user_prompt: str = "",
    turn_stage: TurnStage = "early_steer",
) -> tuple[str, list[str], IntentType, bool]:
    """Backward-compatible sanitizer wrapper for legacy JSON or plain-text responses."""
    cleaned_raw = _THINK_RE.sub("", raw_content or "").strip()
    raw_cleaned = cleaned_raw != (raw_content or "").strip()

    primary_raw = cleaned_raw
    alts_raw: list = []
    intent_raw = "refine"

    if "{" in cleaned_raw and "}" in cleaned_raw:
        try:
            obj = json.loads(cleaned_raw)
            if isinstance(obj, dict):
                primary_raw = str(obj.get("primary") or "")
                alts_raw = obj.get("alternates") if isinstance(obj.get("alternates"), list) else []
                intent_raw = str(obj.get("intent") or "refine").lower()
        except json.JSONDecodeError:
            s = cleaned_raw.find("{")
            e = cleaned_raw.rfind("}")
            try:
                obj = json.loads(cleaned_raw[s : e + 1])
                if isinstance(obj, dict):
                    primary_raw = str(obj.get("primary") or "")
                    alts_raw = obj.get("alternates") if isinstance(obj.get("alternates"), list) else []
                    intent_raw = str(obj.get("intent") or "refine").lower()
                    raw_cleaned = True
            except json.JSONDecodeError:
                pass

    signals = ContextSignals(
        entities=extract_entities(assistant_echo),
        effective_stage=turn_stage,
        is_raw_shell=surface == "terminal" and "passed" in assistant_echo.lower() and "i " not in assistant_echo.lower()[:40],
    )
    fallback_p = (
        "git diff --stat"
        if signals.is_raw_shell
        else apply_voice_style(
            f"run pytest on {signals.entities[0] if signals.entities else 'this change'} and report timing"
            if turn_stage == "mid_verify"
            else f"show git diff for {signals.entities[0] if signals.entities else 'these changes'} then ship it"
            if turn_stage == "late_ship"
            else f"keep {signals.entities[0] if signals.entities else 'this'} flat and wire up the core path",
            profile,
        )
    )
    primary, intent, ch, _ = sanitize_single_line_prediction(
        primary_raw,
        profile,
        surface,
        assistant_echo=assistant_echo,
        previous_user_prompt=previous_user_prompt,
        signals=signals,
        fallback_primary=fallback_p,
        fallback_intent=classify_intent(fallback_p),
    )
    raw_cleaned = raw_cleaned or ch

    alternates: list[str] = []
    seen = {primary.lower()}
    for a in alts_raw:
        cand, _, ch_a, rej = sanitize_single_line_prediction(
            str(a),
            profile,
            surface,
            assistant_echo=assistant_echo,
            previous_user_prompt=previous_user_prompt,
            signals=signals,
            fallback_primary="",
        )
        raw_cleaned = raw_cleaned or ch_a
        if not rej and cand and cand.lower() not in seen and not is_banned_cliche(cand):
            seen.add(cand.lower())
            alternates.append(cand)
        if len(alternates) == 2:
            break

    if len(alternates) < 2:
        for alt in generate_diverse_alternates(primary, intent, [], profile, signals, previous_user_prompt):
            if alt.lower() not in seen:
                seen.add(alt.lower())
                alternates.append(alt)
            if len(alternates) == 2:
                break

    valid_intents = {"refine", "ship", "probe", "verify", "pivot", "simplify"}
    final_intent: IntentType = intent_raw if intent_raw in valid_intents else intent  # type: ignore[assignment]
    return primary, alternates, final_intent, raw_cleaned
