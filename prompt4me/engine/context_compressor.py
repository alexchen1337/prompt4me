"""Zero-LLM extractive conversation compressor and signal extractor for tiny local LLMs.

Compresses arbitrarily long multi-turn threads (2 to 30+ turns) into a compact
~120-220 token Rolling Thread Context in <1ms with zero extra model calls:
- Strips noisy CLI/pytest boilerplate & ANSI codes before head-tail slicing
- Extracts concrete entities, trailing binary offers, test status, and raw shell mode
- Computes semantic `effective_stage` (early_steer | mid_verify | debug_fix | late_ship)
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..schemas import (
    ChatMessage,
    ThreadContextTelemetry,
    TurnStage,
    classify_turn_stage,
    turn_stage_label,
)

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_WS_RE = re.compile(r"\s+")
_PYTEST_BANNER_RE = re.compile(
    r"(?:^=+\s*test session starts\s*=+.*?(?:collected\s+\d+\s+items?[^\n]*\n?))|"
    r"(?:^(?:platform\s+\S+|rootdir:|configfile:|cachedir:|plugins:|asyncio:).*$)",
    re.IGNORECASE | re.MULTILINE | re.DOTALL,
)
_SHELL_PROMPT_LINE_RE = re.compile(
    r"(?:^|\n)\s*(?:PS\s+[A-Z]:\\[^>]*>\s*|[a-zA-Z0-9._-]+@[a-zA-Z0-9._-]+:[^$#]*[$#]\s*|bash-\d+\.\d+[$#]\s*|zsh%\s*|>\s*$)",
)
_PATH_RE = re.compile(r"\b(?:[a-zA-Z0-9_.-]+/)+[a-zA-Z0-9_.-]+\b|\b[a-zA-Z0-9_-]+\.(?:py|js|ts|tsx|jsx|css|html|json|yaml|yml|toml|md|rs|go|sh|ps1|db|sql)\b")
_BACKTICK_RE = re.compile(r"`([^`\n]{2,36})`")
_CAMEL_OR_SNAKE_RE = re.compile(r"\b(?:[a-z]+_[a-z0-9_]+|[A-Z][a-z]+[A-Z][A-Za-z0-9]+|[a-z]+-[a-z0-9-]+)\b")
_OFFER_BINARY_RE = re.compile(
    r"(?:want me to|should i|would you like me to|do you want to|prefer(?: to)?)\s+([^?.!\n]{4,48}?)\s+or\s+([^?.!\n]{4,48}?)\?",
    re.IGNORECASE,
)
_OFFER_SINGLE_RE = re.compile(
    r"(?:want me to|should i|shall i|would you like me to)\s+([^?.!\n]{4,60}?)\?",
    re.IGNORECASE,
)
_FAIL_RE = re.compile(
    r"\b(?:failed|failure|failures|error|errors|traceback|exception|assertionerror|syntaxerror|modulenotfounderror|typeerror|keyerror|importerror|red|broken|exit code [1-9])\b",
    re.IGNORECASE,
)
_PASS_RE = re.compile(
    r"\b(?:\d+\s+passed|all\s+(?:tests?|checks?)\s+(?:are\s+)?(?:pass(?:ed|ing)?|green)|0\s+failed|tests?\s+pass(?:ed)?|passed\s+in\s+\d)\b",
    re.IGNORECASE,
)
_UNRUN_TEST_RE = re.compile(
    r"\b(?:have not run|haven't run|not run(?:\s+them)?\s+yet|untested|ready to run|added .*?tests?)\b",
    re.IGNORECASE,
)
_TECH_NOUN_STOP = {
    "the", "this", "that", "with", "from", "into", "over", "then", "also",
    "have", "been", "were", "will", "would", "could", "should", "here", "there",
    "ready", "step", "next", "mode", "file", "files", "code", "line", "lines",
    "test", "tests", "item", "items", "pass", "passed", "fail", "failed",
    "prompt4me", "antigravity", "assistant", "user", "reply", "option", "options",
    "change", "changes", "clean", "green", "working", "tree", "true", "false",
    "none", "null", "self", "init", "main", "return", "class", "function",
    "in-memory", "all-in-one", "non-blocking", "read-only", "built-in", "up-to-date",
}


def _norm_ws(text: str) -> str:
    return _WS_RE.sub(" ", (text or "")).strip()


def strip_cli_boilerplate(text: str) -> str:
    """Strip ANSI codes and verbose pytest/shell headers while keeping outcomes and paths."""
    cleaned = _ANSI_RE.sub("", text or "")
    if "test session starts" in cleaned.lower() or "cachedir:" in cleaned.lower():
        cleaned = _PYTEST_BANNER_RE.sub("", cleaned)
    lines = []
    for ln in cleaned.splitlines():
        s = ln.strip()
        if not s:
            continue
        if re.match(r"^(?:collected \d+ items?|platform \S+|rootdir:|configfile:|cachedir:|plugins:)", s, re.IGNORECASE):
            continue
        if re.match(r"^[=\-_]{8,}$", s):
            continue
        lines.append(ln)
    return "\n".join(lines).strip() if lines else cleaned.strip()


def _cap_words(text: str, max_words: int) -> str:
    words = _norm_ws(text).split()
    if len(words) <= max_words:
        return " ".join(words)
    return " ".join(words[:max_words]) + "…"


def _head_tail_slice(text: str, max_words: int = 110, head_words: int = 62, tail_words: int = 46) -> str:
    """Keep opening summary AND trailing question/results/options of long AI replies."""
    words = _norm_ws(text).split()
    if len(words) <= max_words:
        return " ".join(words)
    head = " ".join(words[:head_words])
    tail = " ".join(words[-tail_words:])
    return f"{head} … {tail}"


_UNIT_SLASH_STOP = {"tok/s", "mb/s", "kb/s", "gb/s", "ms/tok", "req/s", "i/o", "n/a", "w/o", "r/w", "c/c++"}


def extract_entities(text: str, max_items: int = 8) -> list[str]:
    """Extract salient concrete file paths, identifiers, and backticked symbols (<0.4ms)."""
    if not text:
        return []
    seen: set[str] = set()
    out: list[str] = []

    def _add(raw: str) -> None:
        item = raw.strip("`'\".,;:()[]{}<>").strip()
        low = item.lower()
        if not item or len(item) < 3 or len(item) > 42:
            return
        if low in _TECH_NOUN_STOP or low in _UNIT_SLASH_STOP or low in seen or low.isdigit():
            return
        if "/" in item and not re.search(r"\.[a-z0-9]{1,5}$", low) and len(item.rsplit("/", 1)[-1]) < 3:
            return
        if re.match(r"^\d+[\d.:%msx]*$", low):
            return
        seen.add(low)
        out.append(item)

    for m in _BACKTICK_RE.findall(text):
        _add(m)
    for m in _PATH_RE.findall(text):
        if "http" in m.lower() or "://" in m:
            continue
        _add(m)
    for m in _CAMEL_OR_SNAKE_RE.findall(text):
        _add(m)
    # Grab capitalized proper tech terms (Redis, SQLite, YAML, Electron, PowerShell, etc.)
    for m in re.findall(r"\b(?:Redis|SQLite|YAML|JSON|FastAPI|Electron|Playwright|Celery|Postgres|PostgreSQL|Docker|JWT|OAuth|GraphQL|WebSocket|CUDA|Win32|PowerShell|Bash|Zsh|Claude|Codex|ChatGPT|Gemini|Qwen|SmolLM2|Cursor|Vitest|Jest|Pytest|Tailwind|React|Next\.js|Vite|Circuit|Breaker|Limiter|Daemon|Overlay)\b", text, re.IGNORECASE):
        _add(m)
    return out[:max_items]


def detect_test_status(text: str) -> str:
    low = (text or "").lower()
    if _FAIL_RE.search(low) and ("failed" in low or "traceback" in low or "error" in low or "exception" in low or "assertionerror" in low):
        if not re.search(r"\b0\s+failed\b", low) or "traceback" in low or "error:" in low:
            return "failed"
    if _PASS_RE.search(low):
        return "passed"
    if _UNRUN_TEST_RE.search(low):
        return "unrun"
    return "none"


def detect_raw_shell(text: str, surface: str = "") -> bool:
    if surface == "terminal_shell":
        return True
    if surface not in ("terminal", ""):
        return False
    tail = (text or "")[-220:]
    if _SHELL_PROMPT_LINE_RE.search(tail):
        return True
    # Pure pytest / git / npm command output without conversational assistant prose.
    low = (text or "").lower()
    if ("pytest" in low or "passed in " in low or "failed in " in low or "git status" in low) and not re.search(
        r"\b(?:i\s+(?:added|updated|fixed|created|implemented)|ready for|want me to|let me know)\b", low
    ):
        return True
    return False


def extract_trailing_offer(text: str) -> tuple[str, ...]:
    tail = (text or "")[-360:]
    m = _OFFER_BINARY_RE.search(tail)
    if m:
        return (m.group(1).strip(), m.group(2).strip())
    m2 = _OFFER_SINGLE_RE.search(tail)
    if m2:
        return (m2.group(1).strip(),)
    return ()


@dataclass
class ContextSignals:
    entities: list[str] = field(default_factory=list)
    test_status: str = "none"
    is_raw_shell: bool = False
    trailing_offer: tuple[str, ...] = ()
    effective_stage: str = "early_steer"
    has_options: bool = False
    closing_question: str = ""


def extract_context_signals(
    latest_assistant_raw: str,
    turn_stage: TurnStage,
    surface: str = "",
) -> ContextSignals:
    cleaned = strip_cli_boilerplate(latest_assistant_raw)
    test_status = detect_test_status(cleaned)
    is_raw_shell = detect_raw_shell(latest_assistant_raw, surface=surface)
    entities = extract_entities(cleaned)
    offer = extract_trailing_offer(cleaned)
    low = cleaned.lower()
    has_options = bool(
        re.search(r"\b(?:three|two|2|3|several)\s+(?:options|approaches|choices|ways)\b|\boption\s+[ab12]\b", low)
    )
    closing_q = ""
    if "?" in cleaned[-260:]:
        parts = re.split(r"[.\n]+", cleaned[-260:])
        for p in reversed(parts):
            if "?" in p:
                closing_q = p.strip()
                break

    if test_status == "failed":
        effective_stage = "debug_fix"
    elif test_status == "passed":
        effective_stage = "late_ship"
    elif test_status == "unrun":
        effective_stage = "mid_verify"
    else:
        effective_stage = turn_stage

    return ContextSignals(
        entities=entities,
        test_status=test_status,
        is_raw_shell=is_raw_shell,
        trailing_offer=offer,
        effective_stage=effective_stage,
        has_options=has_options,
        closing_question=closing_q,
    )


@dataclass
class CompressedThreadContext:
    next_turn_number: int
    turn_stage: TurnStage
    turn_stage_label: str
    total_messages: int
    raw_words: int
    compressed_words: int
    estimated_tokens: int
    compression_ratio: float
    goal_prompt: str
    previous_user_prompt: str
    middle_digest: str
    latest_assistant: str
    rendered_prompt: str
    effective_stage: str = "early_steer"
    signals: ContextSignals = field(default_factory=ContextSignals)

    def to_telemetry(self) -> ThreadContextTelemetry:
        return ThreadContextTelemetry(
            next_turn_number=self.next_turn_number,
            turn_stage=self.turn_stage,
            effective_stage=self.effective_stage,
            turn_stage_label=self.turn_stage_label,
            total_messages=self.total_messages,
            raw_words=self.raw_words,
            compressed_words=self.compressed_words,
            estimated_tokens=self.estimated_tokens,
            compression_ratio=self.compression_ratio,
            goal_prompt=self.goal_prompt,
            previous_user_prompt=self.previous_user_prompt,
            latest_assistant=self.latest_assistant,
        )


def format_structured_turn(
    *,
    turn_number: int,
    stage_label: str,
    goal_prompt: str,
    middle_digest: str,
    previous_user_prompt: str,
    latest_assistant: str,
    draft_prefix: str = "",
) -> str:
    lines = [f"[Turn {turn_number} · {stage_label}]"]
    if goal_prompt:
        lines.append(f"Goal: {goal_prompt}")
    if middle_digest:
        lines.append(f"Earlier: {middle_digest}")
    if previous_user_prompt:
        lines.append(f"Prior user prompt: {previous_user_prompt}")
    lines.append(f"AI reply: {latest_assistant}")
    if draft_prefix.strip():
        lines.append(f"(User started typing: {draft_prefix.strip()[:60]})")
    return "\n".join(lines)


def compress_conversation(
    messages: list[ChatMessage],
    draft_prefix: str = "",
    surface: str = "",
) -> CompressedThreadContext:
    """Compress a multi-turn conversation into a tight Rolling Thread Context."""
    dialogue = [m for m in messages if m.role in ("user", "assistant") and (m.content or "").strip()]
    raw_words = sum(len(_norm_ws(m.content).split()) for m in dialogue)

    user_indices = [i for i, m in enumerate(dialogue) if m.role == "user"]
    next_turn = max(2, len(user_indices) + 1)
    stage = classify_turn_stage(next_turn)
    stage_lbl = turn_stage_label(next_turn)
    stage_word = "Steer" if stage == "early_steer" else "Verify" if stage == "mid_verify" else "Ship"

    # Latest AI reply (fall back to last message if no assistant message exists).
    last_asst_idx = next((i for i in range(len(dialogue) - 1, -1, -1) if dialogue[i].role == "assistant"), -1)
    latest_asst_raw = dialogue[last_asst_idx].content if last_asst_idx >= 0 else (dialogue[-1].content if dialogue else "")
    latest_asst_clean = strip_cli_boilerplate(latest_asst_raw)
    latest_assistant = _head_tail_slice(latest_asst_clean, max_words=100, head_words=56, tail_words=42)
    signals = extract_context_signals(latest_asst_raw, stage, surface=surface)

    # Anchor Prompt #1 (Thread Goal).
    goal_prompt = _cap_words(dialogue[user_indices[0]].content, 24) if user_indices else ""

    # Preserve Prior User Prompt (#N-1) verbatim for Turn 3+.
    previous_user_prompt = ""
    if len(user_indices) >= 2:
        previous_user_prompt = _cap_words(dialogue[user_indices[-1]].content, 28)

    # Compress middle turns (between Prompt #1 and Prior User Prompt) for Turn 4+.
    middle_parts: list[str] = []
    if len(user_indices) >= 3:
        mid_turn_numbers = list(range(1, len(user_indices) - 1))
        for k in mid_turn_numbers[-3:]:
            u_idx = user_indices[k]
            t_num = k + 1
            u_short = _cap_words(dialogue[u_idx].content, 9)
            a_short = ""
            if u_idx + 1 < len(dialogue) and dialogue[u_idx + 1].role == "assistant" and (u_idx + 1) != last_asst_idx:
                a_short = _cap_words(strip_cli_boilerplate(dialogue[u_idx + 1].content), 10)
            if a_short:
                middle_parts.append(f'T{t_num}: "{u_short}" -> "{a_short}"')
            else:
                middle_parts.append(f'T{t_num}: "{u_short}"')
    middle_digest = _cap_words(" | ".join(middle_parts), 54) if middle_parts else ""

    rendered = format_structured_turn(
        turn_number=next_turn,
        stage_label=stage_word,
        goal_prompt=goal_prompt,
        middle_digest=middle_digest,
        previous_user_prompt=previous_user_prompt,
        latest_assistant=latest_assistant,
        draft_prefix=draft_prefix,
    )

    compressed_words = len(rendered.split())
    estimated_tokens = max(1, round(compressed_words * 1.32))
    compression_ratio = (
        round(max(0.0, 1.0 - (compressed_words / max(1, raw_words))), 2)
        if raw_words > compressed_words
        else 0.0
    )

    return CompressedThreadContext(
        next_turn_number=next_turn,
        turn_stage=stage,
        turn_stage_label=stage_lbl,
        total_messages=len(dialogue),
        raw_words=raw_words,
        compressed_words=compressed_words,
        estimated_tokens=estimated_tokens,
        compression_ratio=compression_ratio,
        goal_prompt=goal_prompt,
        previous_user_prompt=previous_user_prompt,
        middle_digest=middle_digest,
        latest_assistant=latest_assistant,
        rendered_prompt=rendered,
        effective_stage=signals.effective_stage,
        signals=signals,
    )
