"""Zero-LLM extractive conversation compressor for tiny mobile-capable LLMs.

Compresses arbitrarily long multi-turn threads (2 to 30+ turns) into a compact
~120-240 token Rolling Thread Context in <1ms with zero extra model calls:
- Turn number & stage (`early_steer` / `mid_verify` / `late_ship`)
- Anchored Prompt #1 (Thread Goal)
- Compact arrow digest of the most recent middle turns (when Turn >= 4)
- Verbatim Prior User Prompt (#N-1, when Turn >= 3) to prevent repetition
- Head + tail salient slice of the latest AI reply (keeps trailing questions!)
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..schemas import (
    ChatMessage,
    ThreadContextTelemetry,
    TurnStage,
    classify_turn_stage,
    turn_stage_label,
)


def _norm_ws(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "")).strip()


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

    def to_telemetry(self) -> ThreadContextTelemetry:
        return ThreadContextTelemetry(
            next_turn_number=self.next_turn_number,
            turn_stage=self.turn_stage,
            turn_stage_label=self.turn_stage_label,
            total_messages=self.total_messages,
            raw_words=self.raw_words,
            compressed_words=self.compressed_words,
            estimated_tokens=self.estimated_tokens,
            compression_ratio=self.compression_ratio,
            goal_prompt=self.goal_prompt,
            previous_user_prompt=self.previous_user_prompt,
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
    latest_assistant = _head_tail_slice(latest_asst_raw, max_words=110, head_words=62, tail_words=46)

    # Anchor Prompt #1 (Thread Goal).
    goal_prompt = _cap_words(dialogue[user_indices[0]].content, 26) if user_indices else ""

    # Preserve Prior User Prompt (#N-1) verbatim for Turn 3+.
    previous_user_prompt = ""
    if len(user_indices) >= 2:
        previous_user_prompt = _cap_words(dialogue[user_indices[-1]].content, 32)

    # Compress middle turns (between Prompt #1 and Prior User Prompt) for Turn 4+.
    middle_parts: list[str] = []
    if len(user_indices) >= 3:
        # Pair each middle user prompt (index 1 .. len-2) with the AI turn right after it.
        mid_turn_numbers = list(range(1, len(user_indices) - 1))
        for k in mid_turn_numbers[-3:]:
            u_idx = user_indices[k]
            t_num = k + 1
            u_short = _cap_words(dialogue[u_idx].content, 9)
            a_short = ""
            if u_idx + 1 < len(dialogue) and dialogue[u_idx + 1].role == "assistant" and (u_idx + 1) != last_asst_idx:
                a_short = _cap_words(dialogue[u_idx + 1].content, 10)
            if a_short:
                middle_parts.append(f'T{t_num}: "{u_short}" -> "{a_short}"')
            else:
                middle_parts.append(f'T{t_num}: "{u_short}"')
    middle_digest = _cap_words(" | ".join(middle_parts), 60) if middle_parts else ""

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
    compression_ratio = round(max(0.0, 1.0 - (compressed_words / max(1, raw_words))), 2) if raw_words > compressed_words else 0.0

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
    )
