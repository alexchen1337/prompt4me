"""Antigravity App transcript.jsonl reader and watcher adapter."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Awaitable, Callable

from ..schemas import ChatMessage
from .base import ContextAdapter

ANTIGRAVITY_ADAPTER_INFO = ContextAdapter(
    id="antigravity-transcript",
    name="Antigravity Transcript Watcher",
    surface="antigravity",
    mode="ready",
    description="Tails local Antigravity transcript.jsonl files to push live follow-up pills without browser extensions.",
    capabilities=["jsonl_tail", "assistant_turn_detect", "ws_push"],
    endpoint="/api/v1/adapters/antigravity/ingest",
)


def parse_antigravity_transcript_messages(raw_text: str) -> list[ChatMessage]:
    messages: list[ChatMessage] = []
    for line in raw_text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        role_raw = str(obj.get("role") or obj.get("type") or obj.get("sender") or "").lower()
        if role_raw in ("user", "human", "user_request", "user_input"):
            role = "user"
        elif role_raw in ("assistant", "model", "ai", "agent"):
            role = "assistant"
        else:
            continue
        content = obj.get("content") or obj.get("text") or obj.get("message") or ""
        if isinstance(content, dict):
            content = content.get("text") or content.get("content") or ""
        elif isinstance(content, list):
            content = " ".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in content)
        text = str(content).strip()
        if text:
            messages.append(ChatMessage(role=role, content=text[:1800]))  # type: ignore[arg-type]
    if len(messages) > 40:
        return [messages[0], *messages[-39:]]
    return messages


async def watch_transcript_file(
    path: Path,
    on_assistant_turn: Callable[[list[ChatMessage]], Awaitable[None]],
    poll_interval: float = 0.75,
) -> None:
    """Poll a local Antigravity transcript.jsonl and fire whenever a new assistant turn lands."""
    last_size = -1
    last_assistant = ""
    while True:
        try:
            if path.exists():
                size = path.stat().st_size
                if size != last_size:
                    last_size = size
                    msgs = parse_antigravity_transcript_messages(path.read_text(encoding="utf-8", errors="ignore"))
                    if msgs and msgs[-1].role == "assistant" and msgs[-1].content != last_assistant:
                        last_assistant = msgs[-1].content
                        await on_assistant_turn(msgs)
        except Exception:
            pass
        await asyncio.sleep(poll_interval)
