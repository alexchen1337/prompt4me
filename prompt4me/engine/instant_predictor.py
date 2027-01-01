"""Tier-0B Instant Personalized Local Predictor (<10ms, zero-LLM, zero generic filler).

Delivers an immediately Tab-acceptable, voice-faithful, entity-grounded follow-up
prediction and 2 intent-diversified alternates before `llama-server` even finishes
its KV prefill. Also provides `<0.5ms` intent-diversified alternate generation for
Tier-1 LLM predictions so zero LLM tokens are ever wasted generating filler alternates.
"""

from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass

from ..personalization.retriever import RetrieverIndex
from ..schemas import (
    ChatMessage,
    IntentType,
    PredictionTelemetry,
    PredictResponse,
    RetrievedExample,
    StyleProfile,
    SurfaceType,
)
from .context_compressor import (
    CompressedThreadContext,
    ContextSignals,
    compress_conversation,
    extract_entities,
)

# Clichéd filler phrases banned from ever appearing as primary or alternates.
BANNED_CLICHES: frozenset[str] = frozenset({
    "tighten the details",
    "adjust the copy slightly",
    "show the output",
    "wrap it up",
    "check the diff",
    "keep it minimal",
    "keep it flat",
    "drop the wrapper",
    "fix anything red",
    "check boundary conditions too",
    "add a failure-mode test",
})

_WORD_RE = re.compile(r"[a-z0-9_./-]+")
_TECH_ACRONYMS = {"API", "JSON", "CLI", "SQL", "SQLite", "HTTP", "HTTPS", "URL", "UI", "UX", "CSS", "HTML", "YAML", "RAM", "CPU", "GPU", "KV", "LLM", "PR", "ID", "OS", "WSL", "DPI", "CSP", "CORS", "SSE", "WS", "SSH", "TCP", "IP"}

_INTENT_KEYWORDS: list[tuple[IntentType, tuple[str, ...]]] = [
    ("ship", ("ship", "merge", "diff", "commit", "push", "status", "readme", "release", "rollback", "pr")),
    ("verify", ("pytest", "test", "verify", "benchmark", "latency", "timing", "coverage", "edge case", "rerun", "re-run", "debug", "traceback", "assert")),
    ("simplify", ("drop", "strip", "heavy", "flat", "simpler", "simplify", "trim", "cut", "skip", "remove", "inline", "table")),
    ("probe", ("what happens", "how does", "why", "compare", "tradeoff", "permission", "bound", "memory", "invariant", "?")),
    ("pivot", ("instead", "switch", "local", "daemon", "sqlite", "alternative")),
]

_COMPLEMENTARY_INTENTS: dict[tuple[str, IntentType], tuple[IntentType, IntentType]] = {
    ("early_steer", "simplify"): ("verify", "probe"),
    ("early_steer", "probe"): ("simplify", "verify"),
    ("early_steer", "pivot"): ("simplify", "verify"),
    ("early_steer", "verify"): ("simplify", "probe"),
    ("early_steer", "refine"): ("simplify", "verify"),
    ("early_steer", "ship"): ("simplify", "verify"),
    ("debug_fix", "verify"): ("probe", "simplify"),
    ("debug_fix", "probe"): ("verify", "simplify"),
    ("debug_fix", "simplify"): ("verify", "probe"),
    ("debug_fix", "refine"): ("verify", "probe"),
    ("debug_fix", "ship"): ("verify", "probe"),
    ("mid_verify", "verify"): ("probe", "ship"),
    ("mid_verify", "probe"): ("verify", "ship"),
    ("mid_verify", "simplify"): ("verify", "ship"),
    ("mid_verify", "refine"): ("verify", "ship"),
    ("mid_verify", "ship"): ("verify", "probe"),
    ("late_ship", "ship"): ("verify", "refine"),
    ("late_ship", "verify"): ("ship", "refine"),
    ("late_ship", "probe"): ("ship", "verify"),
    ("late_ship", "simplify"): ("ship", "verify"),
    ("late_ship", "refine"): ("ship", "verify"),
}


def classify_intent(text: str, default: IntentType = "refine") -> IntentType:
    low = (text or "").lower()
    if low.strip().startswith(("git ", "pytest", "npm ", "cargo ", "go test", "ruff ", "ls ", "cat ")):
        if "diff" in low or "status" in low or "log" in low:
            return "ship"
        return "verify"
    for intent, words in _INTENT_KEYWORDS:
        if any(w in low for w in words):
            return intent
    return default


def _token_set(text: str) -> set[str]:
    return {w for w in _WORD_RE.findall((text or "").lower()) if len(w) > 1}


def _jaccard(a: str, b: str) -> float:
    sa, sb = _token_set(a), _token_set(b)
    if not sa or not sb:
        return 0.0
    inter = len(sa & sb)
    if inter == 0:
        return 0.0
    return inter / len(sa | sb)


def _overlap(a: str, b: str) -> float:
    sa, sb = _token_set(a), _token_set(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / max(1, min(len(sa), len(sb)))


def is_banned_cliche(text: str) -> bool:
    norm = re.sub(r"[.!?,;:\s]+$", "", (text or "").strip().lower())
    return norm in BANNED_CLICHES


def apply_voice_style(text: str, profile: StyleProfile, *, is_shell_cmd: bool = False) -> str:
    t = re.sub(r"\s+", " ", (text or "")).strip()
    if not t:
        return ""
    if is_shell_cmd:
        return t.rstrip(".,;:!")

    voice = profile.voice
    if voice.casing == "lowercase":
        # Lowercase prose while keeping tech acronyms, filenames, and CLI flags intact.
        out_words: list[str] = []
        for w in t.split():
            core = w.strip(".,;:!?()[]\"'")
            if (
                core in _TECH_ACRONYMS
                or "/" in core
                or "." in core
                and not core.endswith(".")
                or core.startswith("-")
                or "_" in core
            ):
                out_words.append(w)
            else:
                out_words.append(w.lower())
        t = " ".join(out_words)
    elif voice.casing == "sentence" and t[0].islower() and not t.startswith(("pytest", "git ", "npm ")):
        t = t[0].upper() + t[1:]

    if voice.trailing_punctuation == "none":
        t = t.rstrip(".!")
    elif voice.trailing_punctuation == "standard" and t[-1] not in ".!?":
        t = t + ("?" if re.match(r"^(?:what|why|how|which|where|when|can|could|should|would|does|do|is|are)\b", t.lower()) else ".")
    elif voice.trailing_punctuation == "minimal":
        t = t.rstrip("!")
        if t.endswith(".") and len(t.split()) <= 6:
            t = t[:-1]

    if voice.connector_style == "+" and " and " in t and len(t.split()) <= 10:
        # Subtle signature match for terse builders who use "+"
        if profile.voice.casing == "lowercase":
            t = t.replace(" and ", " + ", 1)
    return t


def merge_prefix_suffix(draft_prefix: str, candidate: str) -> str:
    """Stitch user's typed `draft_prefix` with model continuation without duplicating words."""
    pref = (draft_prefix or "").strip()
    cand = (candidate or "").strip()
    if not pref:
        return cand
    if not cand:
        return pref
    if cand.lower().startswith(pref.lower()):
        return pref + cand[len(pref):]
    # Check suffix-prefix word overlap (e.g., pref="drop the", cand="the yaml loader").
    p_words = pref.split()
    c_words = cand.split()
    max_ov = min(len(p_words), len(c_words), 5)
    for n in range(max_ov, 0, -1):
        if [w.lower() for w in p_words[-n:]] == [w.lower() for w in c_words[:n]]:
            tail = " ".join(c_words[n:])
            return f"{pref} {tail}".strip()
    sep = "" if draft_prefix.endswith(" ") else " "
    return f"{pref}{sep}{cand}".strip()


def _short_entity(entity: str) -> str:
    e = (entity or "").strip("`'\".,;:()")
    if "/" in e:
        return e.rsplit("/", 1)[-1]
    return e


def _entity_substitute(followup: str, ex_ctx: str, ctx_entities: list[str]) -> tuple[str, bool]:
    """Adapt a user's historical follow-up by replacing foreign entities with active thread entities."""
    if not ctx_entities:
        return followup, False
    ex_ents = extract_entities(ex_ctx, max_items=6)
    ctx_low = {e.lower() for e in ctx_entities}
    ctx_short_low = {_short_entity(e).lower() for e in ctx_entities}
    test_ctx = [e for e in ctx_entities if "test" in e.lower() and e.endswith(".py")]
    non_test_ctx = [e for e in ctx_entities if e not in test_ctx]
    adapted = followup
    did_sub = False
    target_idx = 0
    for ent in sorted(ex_ents, key=len, reverse=True):
        ent_short = _short_entity(ent)
        if ent.lower() in ctx_low or ent_short.lower() in ctx_short_low:
            continue
        # Try FULL path match first so `tests/test_module_0.py` never turns into `tests/llama_server.py`!
        full_pat = re.compile(r"(?<![A-Za-z0-9_./-])" + re.escape(ent) + r"(?![A-Za-z0-9_./-])", re.IGNORECASE)
        short_pat = re.compile(r"\b" + re.escape(ent_short) + r"\b", re.IGNORECASE)
        is_test_ent = "test" in ent.lower() or ent.endswith("_test.py") or "/tests/" in ent.lower()
        is_full_path = "/" in ent

        matched_pat = full_pat if full_pat.search(adapted) else (short_pat if short_pat.search(adapted) else None)
        if matched_pat is None:
            continue

        if is_test_ent and test_ctx:
            repl = test_ctx[0] if (matched_pat is full_pat and is_full_path) else _short_entity(test_ctx[0])
        elif is_test_ent and not test_ctx:
            return "", False  # Don't substitute a non-test file into a test path!
        elif non_test_ctx and target_idx < len(non_test_ctx):
            pick = non_test_ctx[target_idx]
            target_idx += 1
            repl = pick if (matched_pat is full_pat and is_full_path) else _short_entity(pick)
        elif target_idx < len(ctx_entities):
            pick = ctx_entities[target_idx]
            target_idx += 1
            repl = pick if (matched_pat is full_pat and is_full_path) else _short_entity(pick)
        else:
            return "", False  # Unresolved foreign entity -> reject copy!

        if len(_short_entity(repl)) < 3:
            return "", False
        adapted = matched_pat.sub(repl, adapted, count=1)
        did_sub = True
    return adapted, did_sub


@dataclass
class Candidate:
    text: str
    intent: IntentType
    score: float
    is_shell: bool = False
    source: str = "grounded"


def _build_grounded_candidates(
    *,
    profile: StyleProfile,
    ctx: CompressedThreadContext,
    retrieved: list[RetrievedExample],
    surface: SurfaceType,
    signals: ContextSignals,
) -> list[Candidate]:
    """Generate entity-grounded, voice-faithful, non-generic candidates (<1.5ms)."""
    cands: list[Candidate] = []
    ents = signals.entities
    primary_ent = _short_entity(ents[0]) if ents else ""
    secondary_ent = _short_entity(ents[1]) if len(ents) > 1 else ""
    test_file = next((e for e in ents if "test" in e.lower() and e.endswith(".py")), "")
    stage = signals.effective_stage
    lower_voice = profile.voice.casing == "lowercase"
    rigorous = profile.voice.question_ratio >= 0.45 and not lower_voice
    terse = profile.voice.avg_words <= 10.5 or lower_voice
    lead = (
        (profile.signature_phrases[0].rstrip(",.") + ", ")
        if profile.signature_phrases and terse and len(profile.signature_phrases[0]) <= 10
        else ""
    )
    if lead.lower().startswith(("wire up", "ship it", "run it", "keep it")):
        lead = ""

    def _add(raw: str, intent: IntentType, score: float, *, is_shell: bool = False, src: str = "grounded") -> None:
        styled = apply_voice_style(raw, profile, is_shell_cmd=is_shell)
        if not styled or len(styled.split()) < 2:
            return
        if is_banned_cliche(styled):
            return
        if ctx.previous_user_prompt and _overlap(styled, ctx.previous_user_prompt) >= 0.72:
            return
        if ctx.latest_assistant and _overlap(styled, ctx.latest_assistant[-160:]) >= 0.72:
            return
        cands.append(Candidate(text=styled, intent=intent, score=score, is_shell=is_shell, source=src))

    # 1. Raw executable shell mode (NEVER inject English prose into bash/pwsh!).
    if signals.is_raw_shell:
        if signals.test_status == "failed":
            cmd = f"pytest -vv --maxfail=1 {test_file}".strip() if test_file else "pytest -vv --maxfail=1 --tb=short"
            _add(cmd, "verify", 0.96, is_shell=True, src="shell")
            _add("git diff --stat", "ship", 0.84, is_shell=True, src="shell")
            _add(f"pytest -lf {test_file}".strip(), "probe", 0.79, is_shell=True, src="shell")
        elif signals.test_status == "passed":
            _add("git diff --stat", "ship", 0.95, is_shell=True, src="shell")
            _add("git status -s", "ship", 0.88, is_shell=True, src="shell")
            _add(f"pytest -q {test_file}".strip() if test_file else "git diff --cached --stat", "verify", 0.80, is_shell=True, src="shell")
            _add("git log -n 3 --oneline", "probe", 0.74, is_shell=True, src="shell")
        else:
            _add("git diff --stat", "ship", 0.90, is_shell=True, src="shell")
            _add(f"pytest -v {test_file}".strip() if test_file else "pytest -q", "verify", 0.85, is_shell=True, src="shell")
            _add("git status -s", "probe", 0.78, is_shell=True, src="shell")
        return cands

    # 2. Binary offer resolver ("Want me to X or Y?").
    if len(signals.trailing_offer) == 2:
        opt_a, opt_b = signals.trailing_offer
        pick_a = opt_a if stage in ("early_steer", "debug_fix") else opt_b
        pick_b = opt_b if pick_a == opt_a else opt_a
        _add(f"go with {pick_a}" if terse else f"Let's go with {pick_a} first.", classify_intent(pick_a, "simplify"), 0.87, src="offer")
        _add(f"skip {pick_a}, do {pick_b}" if terse else f"Let's do {pick_b} instead and keep it focused.", classify_intent(pick_b, "pivot"), 0.80, src="offer")
    elif len(signals.trailing_offer) == 1:
        opt = signals.trailing_offer[0]
        _add(f"yes, {opt}" if terse else f"Go ahead and {opt}, then report back.", classify_intent(opt, "verify"), 0.84, src="offer")

    # 3. Entity-adapted historical user follow-ups (preserves true personal voice!).
    foreign_domain_nouns = (
        "ram", "table", "mobile", "extension", "browser", "redis", "yaml",
        "electron", "docker", "websocket", "cookie", "permission", "options",
        "compare", "isolation", "protocol",
    )
    thread_ctx_low = f"{ctx.latest_assistant} {ctx.goal_prompt} {ctx.previous_user_prompt}".lower()
    for idx, item in enumerate(retrieved[:8]):
        ex = item.example
        if item.score < 0.30:
            continue
        adapted, did_sub = _entity_substitute(ex.user_followup, ex.assistant_context, ents)
        if not adapted:
            continue
        # Guard against copying foreign topic examples or leaking unrelated domain nouns.
        ctx_overlap = _overlap(ex.assistant_context, ctx.latest_assistant)
        if (not did_sub) and ctx_overlap < 0.35:
            continue
        adapted_low = adapted.lower()
        if any(
            re.search(rf"\b{w}\b", adapted_low) and not re.search(rf"\b{w}\b", thread_ctx_low)
            for w in foreign_domain_nouns
        ):
            continue
        stage_bonus = 0.14 if ex.turn_stage == ctx.turn_stage else -0.04
        sub_bonus = 0.06 if did_sub else 0.0
        base = min(0.92, 0.42 + min(item.score, 2.0) * 0.22 + stage_bonus + sub_bonus - idx * 0.02)
        if ctx_overlap < 0.50:
            base = min(base, 0.85)
        _add(adapted, classify_intent(adapted), base, src="history")

    # 4. Context-anchored stage × voice micro-templates (zero generic filler!).
    low_asst = ctx.latest_assistant.lower()
    is_comparison = signals.has_options or bool(
        re.search(r"\b(?:compare|comparison|options|tradeoff|tradeoffs|vs\.?|ram|benchmark)\b", low_asst)
    )
    is_ui = bool(
        re.search(r"\b(?:pill|css|ui|ux|layout|modal|sidebar|mobile|viewport|overlay|composer|drawer|button)\b", low_asst)
    )
    has_wrapper_bloat = bool(
        re.search(r"\b(?:wrapper|class|yaml|config|layer|abstraction|redis|broker|factory)\b", low_asst)
    )

    if rigorous:
        # Staff reviewer / analytical question voice (e.g. @maya)
        if stage == "debug_fix":
            _add(f"What caused the failure in {primary_ent or 'that path'}, and how do we guard it with a regression test?", "verify", 0.88)
            _add(f"Bound the failure mode in {primary_ent or 'this change'} before patching over the symptom.", "probe", 0.83)
            _add(f"Strip any unnecessary fallback around {primary_ent or 'this fix'} and re-run the failing case.", "simplify", 0.76)
        elif stage == "late_ship":
            _add(f"Before we merge, verify cleanup around {primary_ent or 'these changes'} and summarize the exact diff.", "ship", 0.89)
            _add(f"Confirm {primary_ent or 'the new path'} has zero regressions under edge inputs before sign-off.", "verify", 0.82)
            _add(f"Document the rollback path and key assumptions for {primary_ent or 'this update'}.", "refine", 0.76)
        elif stage == "mid_verify":
            _add(f"What happens if {primary_ent or 'this path'} fails or restarts mid-request? Prove recovery with a test.", "probe", 0.88)
            _add(f"Run targeted tests covering {primary_ent or 'the edge cases'} and report measured latency.", "verify", 0.84)
            _add(f"Confirm resource limits and cleanup guarantees around {primary_ent or 'the change'} before shipping.", "ship", 0.77)
        elif is_comparison:
            _add(f"Compare peak memory, permission surface, and failure isolation for {primary_ent or 'each option'}.", "probe", 0.88)
            _add("Trim this to the simplest viable option with explicit constraints and tradeoffs.", "simplify", 0.82)
            _add(f"How would we benchmark {primary_ent or 'these options'} objectively on target hardware?", "verify", 0.77)
        elif is_ui:
            _add(f"Verify keyboard navigation, focus states, and narrow-screen layout for {primary_ent or 'this UI change'}.", "verify", 0.87)
            _add(f"What happens to {primary_ent or 'the component'} during loading, empty, and error states?", "probe", 0.83)
            _add(f"Reduce visual chrome around {primary_ent or 'this view'} so hierarchy reads immediately.", "simplify", 0.78)
        else:
            if primary_ent and secondary_ent:
                _add(f"Where is the invariant between {primary_ent} and {secondary_ent}? Prove the simplest design first.", "probe", 0.86)
            else:
                _add(f"What failure mode breaks {primary_ent or 'this design'} first? Bound it before adding layers.", "probe", 0.85)
            _add(f"Do we actually need {primary_ent or 'the extra abstraction'} here, or can we simplify the surface?", "simplify", 0.81)
            _add(f"Add a focused regression test for {primary_ent or 'this behavior'} and report exact timings.", "verify", 0.76)
    elif terse:
        # Rapid-fire lowercase terse builder voice (e.g. @alex)
        if stage == "debug_fix":
            _add(f"fix {primary_ent or 'the failing path'} and re-run pytest on it", "verify", 0.88)
            _add(f"show the root cause in {primary_ent or 'the traceback'} before patching", "probe", 0.82)
            _add(f"keep the fix for {primary_ent or 'that error'} minimal, no extra wrapper", "simplify", 0.77)
        elif stage == "late_ship":
            _add(f"show git diff for {primary_ent or 'the changed files'} then ship it", "ship", 0.89)
            _add(f"run a quick latency pass on {primary_ent or 'this'} before merging", "verify", 0.82)
            _add(f"clean up leftovers around {primary_ent or 'this slice'} and update docs", "refine", 0.76)
        elif stage == "mid_verify":
            target = test_file or primary_ent or "this"
            _add(f"{lead}run pytest on {target} and time latency in ms", "verify", 0.88)
            _add(f"check what breaks if {primary_ent or 'it'} restarts mid-request", "probe", 0.82)
            _add(f"if {target} is green, show git diff for sign-off", "ship", 0.76)
        elif is_comparison:
            _add(f"just give me size + ram + latency tradeoffs for {primary_ent or 'the top 3'}", "simplify", 0.88)
            _add(f"skip the heavy option, pick the flat local path for {primary_ent or 'this'}", "pivot", 0.82)
            _add(f"benchmark {primary_ent or 'the top pick'} locally on cpu", "verify", 0.77)
        elif is_ui:
            _add(f"trim chrome on {primary_ent or 'the layout'} and tighten spacing", "simplify", 0.86)
            _add(f"test {primary_ent or 'this view'} on mobile width + keyboard esc", "verify", 0.82)
            _add(f"check loading and empty states for {primary_ent or 'the component'}", "probe", 0.76)
        elif has_wrapper_bloat and primary_ent:
            _add(f"too heavy, drop {primary_ent} and keep it flat", "simplify", 0.88)
            _add(f"wire up a quick test for {primary_ent} and print ms", "verify", 0.82)
            _add(f"why do we need {primary_ent} here vs plain local state", "probe", 0.76)
        else:
            _add(f"keep {primary_ent or 'this'} flat and wire up the core path first", "simplify", 0.84)
            _add(f"add a fast test for {primary_ent or 'this'} and run it now", "verify", 0.80)
            _add(f"what breaks first in {primary_ent or 'this setup'} under load", "probe", 0.75)
    else:
        # Warm, visual/product designer or balanced voice (e.g. @sam)
        if stage == "debug_fix":
            _add(f"Let's fix {primary_ent or 'the failure'} cleanly and make the error state calm and actionable.", "verify", 0.87)
            _add(f"What triggered the break in {primary_ent or 'this flow'} so we can prevent it?", "probe", 0.81)
            _add(f"Keep the fix around {primary_ent or 'this issue'} focused without touching unrelated layout.", "simplify", 0.76)
        elif stage == "late_ship":
            _add(f"Nice work — let's do one visual pass on {primary_ent or 'the final diff'} and call it ready.", "ship", 0.88)
            _add(f"Double-check the empty and mobile states of {primary_ent or 'this flow'} before shipping.", "verify", 0.82)
            _add(f"Tighten the micro-copy around {primary_ent or 'this update'} so it reads effortlessly.", "refine", 0.77)
        elif stage == "mid_verify":
            _add(f"Let's verify loading, empty, and error states for {primary_ent or 'this flow'} with zero jump.", "verify", 0.87)
            _add(f"How does {primary_ent or 'this'} feel on a phone viewport right above the keyboard?", "probe", 0.82)
            _add(f"Once {primary_ent or 'checks'} look clean, summarize the visual changes for sign-off.", "ship", 0.76)
        elif is_comparison:
            _add(f"Turn {primary_ent or 'those options'} into one calm side-by-side summary with the clearest default.", "simplify", 0.87)
            _add(f"Which choice gives the quietest UX and fastest cold start?", "probe", 0.81)
            _add(f"Prototype the lightest option first so we can feel the latency.", "verify", 0.76)
        elif is_ui:
            _add(f"Nice direction — soften the border depth on {primary_ent or 'this surface'} and trim noisy badges.", "simplify", 0.88)
            _add(f"Check hover, focus, and mobile spacing on {primary_ent or 'this component'}.", "verify", 0.83)
            _add(f"What can we hide behind hover in {primary_ent or 'this bar'} so the text breathes?", "probe", 0.78)
        else:
            _add(f"Let's tighten the scope around {primary_ent or 'this feature'} so the core flow feels effortless.", "simplify", 0.85)
            _add(f"Walk through the first-time flow for {primary_ent or 'this'} and check loading states.", "verify", 0.80)
            _add(f"Where does {primary_ent or 'this design'} still feel noisy or over-explained?", "probe", 0.75)

    return cands


def generate_diverse_alternates(
    primary: str,
    primary_intent: IntentType,
    candidates: list[Candidate],
    profile: StyleProfile,
    signals: ContextSignals,
    previous_user_prompt: str = "",
) -> list[str]:
    """Select 2 complementary, MMR-diverse, non-generic alternates in <0.5ms."""
    stage_key = signals.effective_stage if signals.effective_stage in ("early_steer", "debug_fix", "mid_verify", "late_ship") else "early_steer"
    target_intents = _COMPLEMENTARY_INTENTS.get((stage_key, primary_intent), ("verify", "simplify"))
    chosen: list[str] = []

    def _ok(cand: Candidate) -> bool:
        if not cand.text or cand.text.lower() == primary.lower():
            return False
        if is_banned_cliche(cand.text):
            return False
        if previous_user_prompt and _overlap(cand.text, previous_user_prompt) >= 0.72:
            return False
        if _jaccard(cand.text, primary) >= 0.50:
            return False
        for existing in chosen:
            if existing.lower() == cand.text.lower() or _jaccard(cand.text, existing) >= 0.50:
                return False
        return True

    # Pass 1: hit exact complementary intents first.
    ranked = sorted(candidates, key=lambda c: c.score, reverse=True)
    for t_intent in target_intents:
        for cand in ranked:
            if cand.intent == t_intent and _ok(cand):
                chosen.append(cand.text)
                break
        if len(chosen) == 2:
            return chosen

    # Pass 2: fill any remaining slot with highest-scoring distinct candidate.
    for cand in ranked:
        if _ok(cand):
            chosen.append(cand.text)
        if len(chosen) == 2:
            break

    # Pass 3: guaranteed non-cliché grounded fallback if pool was tiny.
    if len(chosen) < 2:
        ent = _short_entity(signals.entities[0]) if signals.entities else "this slice"
        extras = [
            f"test {ent} end to end",
            f"show git diff for {ent}",
            f"simplify {ent} before merging",
        ]
        for raw in extras:
            styled = apply_voice_style(raw, profile, is_shell_cmd=signals.is_raw_shell)
            if _ok(Candidate(text=styled, intent="refine", score=0.5)):
                chosen.append(styled)
            if len(chosen) == 2:
                break
    return chosen


def predict_instant(
    *,
    profile: StyleProfile,
    index: RetrieverIndex,
    messages: list[ChatMessage],
    surface: SurfaceType,
    draft_prefix: str = "",
    model_id: str = "tier0",
    model_name: str = "Instant Local",
    model_size_mb: int = 0,
    mobile_ram_mb: int = 0,
    engine_state: str = "ready",
    compressed: CompressedThreadContext | None = None,
    request_seq: int = 0,
    scope: str = "api",
    target_window_id: str | None = None,
) -> tuple[PredictResponse, list[RetrievedExample], list[Candidate]]:
    """Run complete Tier-0B personalized prediction in <10ms (typically 1-4ms)."""
    t0 = time.perf_counter()
    ctx = compressed or compress_conversation(messages, draft_prefix=draft_prefix, surface=surface)
    signals = ctx.signals

    t_ret = time.perf_counter()
    retrieved = index.query(
        ctx.latest_assistant,
        k=8,
        surface=surface,
        target_turn_number=ctx.next_turn_number,
        thread_goal=ctx.goal_prompt,
        prior_user_prompt=ctx.previous_user_prompt,
    )
    retrieval_ms = (time.perf_counter() - t_ret) * 1000.0

    candidates = _build_grounded_candidates(
        profile=profile,
        ctx=ctx,
        retrieved=retrieved,
        surface=surface,
        signals=signals,
    )

    pref = (draft_prefix or "").strip()
    if pref:
        p_low = pref.lower()
        pref_matches: list[Candidate] = []
        # Check historical follow-ups first for exact voice completion.
        for low_u, ex in index.followups_lower:
            if low_u.startswith(p_low) and len(low_u) > len(p_low):
                styled = apply_voice_style(ex.user_followup, profile)
                pref_matches.append(Candidate(text=styled, intent=classify_intent(styled), score=0.95, source="prefix_history"))
                if len(pref_matches) >= 3:
                    break
        for cand in candidates:
            if cand.text.lower().startswith(p_low):
                pref_matches.append(Candidate(text=cand.text, intent=cand.intent, score=cand.score + 0.15, is_shell=cand.is_shell, source="prefix_grounded"))
        if pref_matches:
            candidates = pref_matches + candidates
        elif candidates:
            # Stitch draft_prefix cleanly onto top grounded candidate.
            top_c = max(candidates, key=lambda c: c.score)
            stitched = merge_prefix_suffix(pref, top_c.text)
            candidates.insert(0, Candidate(text=stitched, intent=top_c.intent, score=top_c.score + 0.2, is_shell=top_c.is_shell, source="prefix_stitched"))

    candidates.sort(key=lambda c: c.score, reverse=True)
    if candidates:
        primary_cand = candidates[0]
        primary = primary_cand.text
        primary_intent = primary_cand.intent
    else:
        ent = _short_entity(signals.entities[0]) if signals.entities else "this"
        raw_fb = f"git diff --stat" if signals.is_raw_shell else f"run pytest on {ent} and report timing"
        primary = apply_voice_style(raw_fb, profile, is_shell_cmd=signals.is_raw_shell)
        primary_intent = "verify" if not signals.is_raw_shell else "ship"

    alternates = generate_diverse_alternates(
        primary,
        primary_intent,
        candidates,
        profile,
        signals,
        previous_user_prompt=ctx.previous_user_prompt,
    )

    cues: list[str] = [ctx.turn_stage_label]
    if signals.effective_stage == "debug_fix":
        cues.append("failure detected")
    elif signals.entities:
        cues.append(f'"{_short_entity(signals.entities[0])}"')
    for phrase in profile.signature_phrases:
        clean_p = phrase.strip().rstrip(",.").lower()
        if clean_p and clean_p in primary.lower():
            cues.append(f'"{clean_p}"')
            break
    if retrieved and retrieved[0].score > 0.35:
        cues.append(f"matched {min(3, len(retrieved))} past")

    total_ms = (time.perf_counter() - t0) * 1000.0
    telemetry = PredictionTelemetry(
        model_id=model_id,
        model_name=model_name,
        model_size_mb=model_size_mb,
        mobile_ram_mb=mobile_ram_mb,
        latency_ms=round(total_ms, 2),
        ttfa_ms=round(total_ms, 2),
        ttft_ms=round(total_ms, 2),
        retrieval_ms=round(retrieval_ms, 2),
        prompt_ms=0.0,
        predicted_ms=round(total_ms, 2),
        tokens_per_sec=0.0,
        prompt_tokens=0,
        cached_tokens=0,
        cache_hit_ratio=0.0,
        predicted_tokens=len(primary.split()),
        tier="instant",
        engine="tier0-instant",
        engine_state=engine_state,
        local_only=True,
    )
    resp = PredictResponse(
        primary=primary,
        alternates=alternates,
        intent=primary_intent,
        surface=surface,
        profile_id=profile.id,
        profile_name=profile.name,
        matched_cues=cues[:4],
        retrieved_examples=retrieved[:3],
        telemetry=telemetry,
        context=ctx.to_telemetry(),
        raw_cleaned=False,
        prediction_id=f"p-{uuid.uuid4().hex[:10]}",
        request_seq=request_seq,
        tier="instant",
        scope=scope,
        target_window_id=target_window_id,
    )
    return resp, retrieved[:3], candidates
