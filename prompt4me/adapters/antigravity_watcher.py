"""Live Antigravity transcript watcher scanning both ~/.gemini/antigravity & jetski with incremental tailing."""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from typing import Awaitable, Callable

from ..schemas import ChatMessage
from .antigravity_adapter import parse_antigravity_transcript_messages


def _gemini_brain_roots() -> list[Path]:
    home = Path.home()
    return [
        home / ".gemini" / "antigravity" / "brain",
        home / ".gemini" / "jetski" / "brain",
    ]


def discover_latest_transcript() -> Path | None:
    env_path = os.environ.get("PROMPT4ME_ANTIGRAVITY_TRANSCRIPT", "").strip()
    if env_path:
        return Path(env_path).expanduser()

    newest: tuple[float, Path] | None = None
    for brain_dir in _gemini_brain_roots():
        if not brain_dir.exists():
            continue
        try:
            for root_entry in os.scandir(brain_dir):
                if not root_entry.is_dir():
                    continue
                for rel in (
                    Path(".system_generated") / "logs" / "transcript.jsonl",
                    Path("transcript.jsonl"),
                ):
                    cand = Path(root_entry.path) / rel
                    if cand.is_file():
                        mt = cand.stat().st_mtime
                        if newest is None or mt > newest[0]:
                            newest = (mt, cand)
            # One quick fallback scan for nested conversation dirs (max depth <= 4).
            if newest is None:
                for p in brain_dir.rglob("transcript*.jsonl"):
                    if p.is_file():
                        mt = p.stat().st_mtime
                        if newest is None or mt > newest[0]:
                            newest = (mt, p)
        except OSError:
            continue
    return newest[1] if newest else None


class AntigravityTranscriptWatcher:
    def __init__(self, poll_interval: float = 0.25) -> None:
        self.poll_interval = poll_interval
        self.enabled = False
        self.transcript_path: Path | None = None
        self._explicit_path = False
        self._last_mtime: float = 0.0
        self._last_size: int = -1
        self._byte_offset: int = 0
        self._partial_buf: str = ""
        self._messages: list[ChatMessage] = []
        self._last_assistant: str = ""
        self._last_discover_at: float = 0.0
        self._task: asyncio.Task | None = None
        self._pending_tasks: set[asyncio.Task] = set()
        self.last_event_at: float = 0.0

    def set_path(self, path: str | Path | None) -> None:
        self._explicit_path = path is not None
        self.transcript_path = Path(path).expanduser() if path else discover_latest_transcript()
        self._last_mtime = 0.0
        self._last_size = -1
        self._byte_offset = 0
        self._partial_buf = ""
        self._messages = []
        self._last_assistant = ""

    def _read_incremental_sync(self, p: Path) -> list[ChatMessage]:
        stat = p.stat()
        # Reset on truncation or brand new file.
        if stat.st_size < self._byte_offset or self._byte_offset == 0:
            raw = p.read_text(encoding="utf-8", errors="ignore")
            self._byte_offset = stat.st_size
            self._last_size = stat.st_size
            self._last_mtime = stat.st_mtime
            self._partial_buf = ""
            self._messages = parse_antigravity_transcript_messages(raw)
            return list(self._messages)

        with p.open("rb") as fh:
            fh.seek(self._byte_offset)
            chunk = fh.read()
        self._byte_offset += len(chunk)
        self._last_size = stat.st_size
        self._last_mtime = stat.st_mtime
        if not chunk:
            return list(self._messages)

        combined = self._partial_buf + chunk.decode("utf-8", errors="ignore")
        lines = combined.splitlines(keepends=True)
        complete_lines: list[str] = []
        self._partial_buf = ""
        for ln in lines:
            if ln.endswith(("\n", "\r")):
                complete_lines.append(ln)
            else:
                self._partial_buf = ln
        if complete_lines:
            new_msgs = parse_antigravity_transcript_messages("".join(complete_lines))
            if new_msgs:
                self._messages.extend(new_msgs)
                if len(self._messages) > 60:
                    del self._messages[1 : len(self._messages) - 59]
        return list(self._messages)

    def _spawn_cb(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._pending_tasks.add(task)
        task.add_done_callback(self._pending_tasks.discard)

    async def start(
        self,
        on_messages: Callable[[list[ChatMessage]], Awaitable[None]],
        transcript_path: str | Path | None = None,
    ) -> None:
        self.enabled = True
        self.set_path(transcript_path)
        if self._task and not self._task.done():
            return
        if self.transcript_path and self.transcript_path.exists():
            msgs = await asyncio.to_thread(self._read_incremental_sync, self.transcript_path)
            if msgs and msgs[-1].role == "assistant":
                self._last_assistant = msgs[-1].content
        self._last_discover_at = time.monotonic()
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
        for t in list(self._pending_tasks):
            t.cancel()
        self._pending_tasks.clear()

    def read_current_messages(self) -> list[ChatMessage]:
        if not self.transcript_path or not self.transcript_path.exists():
            return []
        try:
            return self._read_incremental_sync(self.transcript_path)
        except OSError:
            return list(self._messages)

    async def _loop(self, on_messages: Callable[[list[ChatMessage]], Awaitable[None]]) -> None:
        while self.enabled:
            try:
                now = time.monotonic()
                if not self._explicit_path and (now - self._last_discover_at) >= 3.0:
                    self._last_discover_at = now
                    latest = await asyncio.to_thread(discover_latest_transcript)
                    if latest and latest != self.transcript_path:
                        self.set_path(latest)
                        self._explicit_path = False

                p = self.transcript_path
                if p:
                    def _check_and_read() -> list[ChatMessage] | None:
                        if not p.exists():
                            return None
                        st = p.stat()
                        if st.st_size == self._last_size and st.st_mtime == self._last_mtime:
                            return None
                        return self._read_incremental_sync(p)

                    msgs = await asyncio.to_thread(_check_and_read)
                    if msgs and msgs[-1].role == "assistant" and msgs[-1].content != self._last_assistant:
                        self._last_assistant = msgs[-1].content
                        self.last_event_at = time.time()
                        self._spawn_cb(on_messages(msgs))
            except asyncio.CancelledError:
                break
            except Exception:
                pass
            await asyncio.sleep(self.poll_interval)
