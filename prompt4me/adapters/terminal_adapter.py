"""Terminal / CLI adapter for Codex CLI, Claude Code, agy, and shell workflows."""

from __future__ import annotations

from ..schemas import ChatMessage
from .base import ContextAdapter

TERMINAL_ADAPTER_INFO = ContextAdapter(
    id="terminal-cli",
    name="Terminal / CLI Adapter",
    surface="terminal",
    mode="ready",
    description="Pipe stdout from agy, Claude Code, Codex CLI, or shell commands into `prompt4me predict --stdin --surface terminal`.",
    capabilities=["stdin_pipe", "ansi_strip", "cli_prompt_suggest"],
    endpoint="cli: prompt4me predict --surface terminal",
)


def strip_ansi(text: str) -> str:
    import re
    return re.sub(r"\x1b\[[0-9;]*[a-zA-Z]", "", text or "")


def terminal_output_to_messages(output: str) -> list[ChatMessage]:
    cleaned = strip_ansi(output).strip()
    if not cleaned:
        return []
    # Keep the tail where test results, errors, or assistant summaries live.
    if len(cleaned) > 1400:
        cleaned = "…\n" + cleaned[-1400:]
    return [ChatMessage(role="assistant", content=cleaned)]
