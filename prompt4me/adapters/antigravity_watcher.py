"""Live Antigravity transcript.jsonl watcher with auto-discovery."""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from typing import Awaitable, Callable

from ..schemas import ChatMessage
from .antigravity_adapter import parse_antigravity_transcript_messages


def discover_latest_transcript() -> Path | None:
    env_path = os.environ.get("PROMPT4ME_ANTIGRAVITY_TRANSCRIPT", "").strip()
    if env_path:
        p = Path(env_path).expanduser()
        return p if p.exists() else p

    brain_dir = Path.home() / ".gemini" / "jetski" / "brain"
    if not brain_dir.exists():
        return None
    candidates = list(brain_dir.rglob("transcript.jsonl"))
    if not candidates:
        return None
    candidates.sort(key=lambda f: f.stat().st_mtime, reverse=True)
    return candidates[0]


class AntigravityTranscriptWatcher:
    def __init__(self, poll_interval: float = 0.5) -> None:
        self.poll_interval = poll_interval
        self.enabled = False
        self.transcript_path: Path | None = None
        self._last_mtime: float = 0.0
        self._last_size: int = -1
        self._last_assistant: str = ""
        self._task: asyncio.Task | None = None
        self.last_event_at: float = 0.0

    def set_path(self, path: str | Path | None) -> None:
        self.transcript_path = Path(path).expanduser() if path else discover_latest_transcript()
        self._last_mtime = 0.0
        self._last_size = -1
        self._last_assistant = ""

    async def start(
        self,
        on_messages: Callable[[list[ChatMessage]], Awaitable[None]],
        transcript_path: str | Path | None = None,
    ) -> None:
        self.enabled = True
        self.set_path(transcript_path)
        if self._task and not self._task.done():
            return
        # Seed current state so we only fire on newly appended assistant turns.
        if self.transcript_path and self.transcript_path.exists():
            stat = self.transcript_path.stat()
            self._last_mtime = stat.st_mtime
            self._last_size = stat.st_size
            msgs = parse_antigravity_transcript_messages(
                self.transcript_path.read_text(encoding="utf-8", errors="ignore")
            )
            if msgs and msgs[-1].role == "assistant":
                self._last_assistant = msgs[-1].content
        self._task = asyncio.create_task(self._loop(on_messages))

    async def stop(self) -> None:
        self.enabled = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None

    def read_current_messages(self) -> list[ChatMessage]:
        if not self.transcript_path or not self.transcript_path.exists():
            return []
        return parse_antigravity_transcript_messages(
            self.transcript_path.read_text(encoding="utf-8", errors="ignore")
        )

    async def _loop(self, on_messages: Callable[[list[ChatMessage]], Awaitable[None]]) -> None:
        while self.enabled:
            try:
                p = self.transcript_path
                if p and p.exists():
                    stat = p.stat()
                    if stat.st_size != self._last_size or stat.st_mtime != self._last_mtime:
                        self._last_size = stat.st_size
                        self._last_mtime = stat.st_mtime
                        raw = await asyncio.to_thread(p.read_text, encoding="utf-8", errors="ignore")
                        msgs = parse_antigravity_transcript_messages(raw)
                        if msgs and msgs[-1].role == "assistant" and msgs[-1].content != self._last_assistant:
                            self._last_assistant = msgs[-1].content
                            self.last_event_at = time.time()
                            await on_messages(msgs)
            except asyncio.CancelledError:
                break
            except Exception:
                pass
            await asyncio.sleep(self.poll_interval)
