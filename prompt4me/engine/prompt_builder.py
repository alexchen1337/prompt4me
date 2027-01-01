"""Prompt construction and sanitization tuned for sub-1B multi-turn local LLMs.

Key architectural choices:
1. Keep the `system` prompt invariant across turn depths (embeds Turn 2 / Turn 3 /
   Turn 4+ progression playbooks once) so `llama-server` KV-cache reuse stays high.
2. Format BOTH retrieved few-shot demonstrations AND the target turn in the same
   structured multi-turn cue block (`[Turn N · Stage]`, `Goal:`, `Earlier:`,
   `Prior user prompt:`, `AI reply:`).
3. Enforce an anti-repetition guard in `sanitize_prediction` so Turn 3 never
   echoes Prompt #2 back to the user.
"""

from __future__ import annotations

import json
import re

from ..schemas import (
    ChatMessage,
    IntentType,
    RetrievedExample,
    StyleProfile,
    SurfaceType,
    TurnStage,
)
from .context_compressor import CompressedThreadContext, compress_conversation, format_structured_turn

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
    "terminal": "CLI/terminal agent session",
    "mobile": "short mobile chat reply",
    "generic": "AI chat thread",
}

_META_PREFIX_RE = re.compile(
    r"^(?:user|human|you|follow[- ]?up|suggested(?: prompt| reply)?|next message|reply|prompt)\s*:\s*",
    re.IGNORECASE,
)
_THINK_RE = re.compile(r"<think>.*?</think>", flags=re.DOTALL | re.IGNORECASE)
_META_ADVICE_RE = re.compile(r"^(?:you could (?:ask|say|reply)|try asking|consider asking)\b", re.IGNORECASE)
_STRUCTURED_ECHO_RE = re.compile(r"^(?:\[turn \d+.*?\]|goal:|earlier:|prior user prompt:|ai reply:)\s*", re.IGNORECASE)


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
    return len(c_norm.split()) >= 3 and _token_overlap(c_norm, p_norm) >= 0.78


def _fallback_alternates(
    primary: str,
    profile: StyleProfile,
    surface: SurfaceType,
    turn_stage: TurnStage = "early_steer",
    previous_user_prompt: str = "",
) -> list[str]:
    lower = profile.voice.casing == "lowercase"
    no_punct = profile.voice.trailing_punctuation == "none"

    if surface == "terminal":
        if turn_stage == "late_ship":
            pool = ["show git diff and summarize what changed", "ship it if tests are green", "check git status and wrap up"]
        elif turn_stage == "mid_verify":
            pool = ["run pytest -v and print failures", "re-run with edge cases covered", "show timing and coverage gaps"]
        else:
            pool = ["keep the fix minimal and rerun tests", "drop the extra wrapper first", "show which files changed"]
    elif profile.voice.question_ratio >= 0.45:
        if turn_stage == "late_ship":
            pool = [
                "Before we merge, verify cleanup and summarize the diff.",
                "Confirm zero leftover artifacts and document the rollback note.",
                "Run one final sanity check and share the summary.",
            ]
        elif turn_stage == "mid_verify":
            pool = [
                "What edge cases or failure modes could still break here?",
                "Add a focused regression test and report the runtime.",
                "Double-check resource cleanup and boundary conditions.",
            ]
        else:
            pool = [
                "What assumptions are we making before committing to this design?",
                "Bound the resource usage and clarify the failure path first.",
                "Compare the simplest alternative before adding more layers.",
            ]
    elif profile.voice.avg_words <= 10:
        if turn_stage == "late_ship":
            pool = ["show git diff then ship it", "looks good, wrap it up", "update readme and leave git clean"]
        elif turn_stage == "mid_verify":
            pool = ["run pytest and show what broke", "check edge cases + latency", "wire up a test for that"]
        else:
            pool = ["too heavy, keep it simpler + flat", "nice, wire up the next slice", "drop the extra layer and focus on core"]
    else:
        if turn_stage == "late_ship":
            pool = [
                "Looks great — let's check the final diff and wrap up.",
                "Can we do one quick mobile pass before calling it done?",
                "Summarize what changed so we can ship cleanly.",
            ]
        elif turn_stage == "mid_verify":
            pool = [
                "Let's verify edge cases and test the loading and error states.",
                "Walk me through the simplest test to verify this end to end.",
                "Double-check how this behaves on mobile viewports too.",
            ]
        else:
            pool = [
                "Good start — let's tighten the scope before expanding.",
                "Can we simplify the structure and keep the surface area calm?",
                "Looks solid, let's check the main tradeoff before moving on.",
            ]

    out: list[str] = []
    for candidate in pool:
        if lower:
            candidate = candidate.lower()
        if no_punct:
            candidate = candidate.rstrip(".!")
        if candidate.lower() != primary.lower() and not _is_too_similar_to_prior(candidate, previous_user_prompt):
            out.append(candidate)
        if len(out) == 2:
            break
    if not out:
        fb = "check the diff and wrap up" if lower else "Check the diff and wrap up."
        out.append(fb)
    return out


def _synth_few_shot_alts(example_followup: str, profile: StyleProfile, turn_stage: TurnStage) -> tuple[list[str], IntentType]:
    low = example_followup.lower()
    if turn_stage == "late_ship" or any(w in low for w in ("diff", "ship", "merge", "readme", "wrap it up", "lock it in")):
        intent: IntentType = "ship"
        alts = ["check the diff", "wrap it up"]
    elif any(w in low for w in ("test", "pytest", "run", "verify", "check", "suite")):
        intent = "verify"
        alts = ["show the output", "fix anything red"]
    elif any(w in low for w in ("drop", "strip", "heavy", "simpler", "flat", "cut", "trim")):
        intent = "simplify"
        alts = ["keep it minimal", "drop the wrapper"]
    elif "?" in example_followup or any(w in low for w in ("what happens", "edge case", "how does", "why")):
        intent = "probe"
        alts = ["Check boundary conditions too.", "Add a failure-mode test."]
    else:
        intent = "refine"
        alts = ["tighten the details", "adjust the copy slightly"]

    if profile.voice.casing == "lowercase":
        alts = [a.lower().rstrip(".") for a in alts]
    elif profile.voice.casing == "sentence":
        alts = [a[0].upper() + a[1:] + ("" if a[-1] in ".!?" else ".") for a in alts]
    return alts, intent


def build_prediction_messages(
    *,
    profile: StyleProfile,
    retrieved: list[RetrievedExample],
    messages: list[ChatMessage],
    surface: SurfaceType,
    draft_prefix: str = "",
    compressed: CompressedThreadContext | None = None,
) -> list[dict[str, str]]:
    """Construct KV-cache-friendly multi-turn chat messages for sub-1B JSON prediction."""
    ctx = compressed or compress_conversation(messages, draft_prefix=draft_prefix)
    voice = profile.voice
    casing_rule = (
        "all lowercase"
        if voice.casing == "lowercase"
        else "Sentence case"
        if voice.casing == "sentence"
        else "natural mixed case"
    )
    punct_rule = (
        "no trailing period"
        if voice.trailing_punctuation == "none"
        else "minimal punctuation"
        if voice.trailing_punctuation == "minimal"
        else "proper punctuation"
    )
    habits_str = "; ".join(profile.followup_habits[:3]) if profile.followup_habits else "direct follow-ups"
    phrases_str = ", ".join(profile.signature_phrases[:4]) if profile.signature_phrases else ""
    anti_str = ", ".join(profile.anti_patterns[:3]) if profile.anti_patterns else ""

    tp = profile.turn_progression or {}
    t2_rule = tp.get("turn_2") or "steers direction and trims bloat"
    t3_rule = tp.get("turn_3") or "verifies tests, latency, or edge cases"
    t4_rule = tp.get("turn_4_plus") or "reviews diff and wraps up to ship"

    sys_parts = [
        f"You ghostwrite the HUMAN's next reply in a {_SURFACE_HINTS.get(surface, 'AI chat')}.",
        "NEVER answer as the assistant. NEVER echo the AI reply or prior user prompt. Advance the conversation.",
        "Return compact JSON with keys: primary, alternates (2 distinct short alternatives), intent.",
        f"Voice: {voice.tone}; ~{int(round(voice.avg_words))} words; {casing_rule}; {punct_rule}.",
        f"Turn flow: T2={t2_rule}; T3={t3_rule}; T4+={t4_rule}.",
        f"Habits: {habits_str}.",
    ]
    if phrases_str:
        sys_parts.append(f"Phrases this user uses: {phrases_str}.")
    if anti_str:
        sys_parts.append(f"Never write: {anti_str}.")

    out: list[dict[str, str]] = [{"role": "system", "content": " ".join(sys_parts)}]

    # Keep top 3 retrieved pairs as concrete multi-turn structured demonstrations.
    for item in retrieved[:3]:
        ex = item.example
        ex_stage_word = "Steer" if ex.turn_stage == "early_steer" else "Verify" if ex.turn_stage == "mid_verify" else "Ship"
        ex_user_turn = format_structured_turn(
            turn_number=max(2, ex.turn_number),
            stage_label=ex_stage_word,
            goal_prompt="",
            middle_digest="",
            previous_user_prompt=_truncate_words(ex.prior_user_prompt, 22) if ex.turn_number >= 3 else "",
            latest_assistant=_truncate_words(ex.assistant_context, 42),
        )
        alts, intent = _synth_few_shot_alts(ex.user_followup, profile, ex.turn_stage)
        out.append({"role": "user", "content": ex_user_turn})
        out.append(
            {
                "role": "assistant",
                "content": json.dumps(
                    {"primary": ex.user_followup, "alternates": alts, "intent": intent},
                    ensure_ascii=False,
                ),
            }
        )

    out.append({"role": "user", "content": ctx.rendered_prompt})
    return out


def _clean_single_line(
    text: str,
    profile: StyleProfile,
    assistant_echo: str,
    previous_user_prompt: str = "",
) -> tuple[str, bool]:
    changed = False
    t = _THINK_RE.sub("", text or "").strip()
    if t != (text or "").strip():
        changed = True
    t = t.strip("`\"'“”").strip()
    t = re.sub(r"\s+", " ", t)

    new_t = _STRUCTURED_ECHO_RE.sub("", t).strip()
    if new_t != t:
        t = new_t
        changed = True
    new_t = _META_PREFIX_RE.sub("", t).strip()
    if new_t != t:
        t = new_t
        changed = True
    if _META_ADVICE_RE.match(t):
        t = ""
        changed = True

    if assistant_echo and t:
        echo_norm = re.sub(r"\W+", " ", assistant_echo.lower()).strip()
        cand_norm = re.sub(r"\W+", " ", t.lower()).strip()
        if cand_norm and (cand_norm == echo_norm or (len(cand_norm) >= 14 and cand_norm in echo_norm)):
            t = ""
            changed = True
        else:
            # Also reject echoes of the AI's closing question/prompt (e.g. "ready for next step")
            sentences = [s.strip() for s in re.split(r"[.!?\n]+", assistant_echo) if s.strip()]
            if sentences and len(cand_norm.split()) >= 3:
                last_sent = sentences[-1]
                if _token_overlap(cand_norm, last_sent) >= 0.72:
                    t = ""
                    changed = True

    if previous_user_prompt and _is_too_similar_to_prior(t, previous_user_prompt):
        t = ""
        changed = True

    words = t.split()
    if len(words) > 28:
        t = " ".join(words[:28]).rstrip(",;:")
        changed = True
    if t and profile.voice.casing == "lowercase" and t[0].isupper() and not t.startswith(("API", "JSON", "CLI", "SQL", "HTTP")):
        t = t[0].lower() + t[1:]
        changed = True
    if t and profile.voice.trailing_punctuation == "none" and t.endswith("."):
        t = t[:-1]
        changed = True
    return t, changed


def sanitize_prediction(
    raw_content: str,
    profile: StyleProfile,
    surface: SurfaceType,
    assistant_echo: str = "",
    previous_user_prompt: str = "",
    turn_stage: TurnStage = "early_steer",
) -> tuple[str, list[str], IntentType, bool]:
    """Parse and sanitize JSON output from llama-server with echo & anti-repetition guards."""
    cleaned_raw = _THINK_RE.sub("", raw_content or "").strip()
    raw_cleaned = cleaned_raw != (raw_content or "").strip()

    parsed: dict = {}
    try:
        obj = json.loads(cleaned_raw)
        if isinstance(obj, dict):
            parsed = obj
    except json.JSONDecodeError:
        s = cleaned_raw.find("{")
        e = cleaned_raw.rfind("}")
        if s != -1 and e > s:
            try:
                parsed = json.loads(cleaned_raw[s : e + 1])
                raw_cleaned = True
            except json.JSONDecodeError:
                parsed = {}

    if parsed:
        primary_raw = str(parsed.get("primary") or "")
        alts_raw = parsed.get("alternates") if isinstance(parsed.get("alternates"), list) else []
        intent_raw = str(parsed.get("intent") or "refine").lower()
    else:
        primary_raw = cleaned_raw
        alts_raw = []
        intent_raw = "refine"
        raw_cleaned = True

    primary, ch = _clean_single_line(primary_raw, profile, assistant_echo, previous_user_prompt)
    raw_cleaned = raw_cleaned or ch

    if not primary or len(primary.split()) < 2:
        fallbacks = _fallback_alternates("", profile, surface, turn_stage, previous_user_prompt)
        primary = fallbacks[0] if fallbacks else "run tests and check what changed"
        raw_cleaned = True

    seen = {primary.lower()}
    alternates: list[str] = []
    for a in alts_raw:
        cand, ch_a = _clean_single_line(str(a), profile, assistant_echo, previous_user_prompt)
        raw_cleaned = raw_cleaned or ch_a
        if cand and len(cand.split()) >= 2 and cand.lower() not in seen:
            seen.add(cand.lower())
            alternates.append(cand)
        if len(alternates) == 2:
            break

    if len(alternates) < 2:
        for fb in _fallback_alternates(primary, profile, surface, turn_stage, previous_user_prompt):
            if fb.lower() not in seen:
                seen.add(fb.lower())
                alternates.append(fb)
            if len(alternates) == 2:
                break

    valid_intents = {"refine", "ship", "probe", "verify", "pivot", "simplify"}
    intent: IntentType = intent_raw if intent_raw in valid_intents else "refine"  # type: ignore[assignment]
    return primary, alternates, intent, raw_cleaned
