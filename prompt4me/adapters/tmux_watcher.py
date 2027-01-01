"""tmux pane watcher that captures real live terminal output with zero Windows spin."""

from __future__ import annotations

import asyncio
import re
import shutil
import subprocess
import time
from typing import Awaitable, Callable

from .terminal_adapter import strip_ansi

_PROMPT_LINE_RE = re.compile(r"^\s*(?:[\w.-]+@[\w.-]+.*)?[$#%❯>]\s*$")


def capture_tmux_pane(lines: int = 35) -> str:
    """Capture the active tmux pane output with ANSI codes and empty prompt lines stripped."""
    if not shutil.which("tmux"):
        return ""
    try:
        proc = subprocess.run(
            ["tmux", "capture-pane", "-p", "-S", f"-{int(lines)}"],
            capture_output=True,
            text=True,
            timeout=1.0,
            check=False,
        )
        if proc.returncode != 0:
            return ""
    except Exception:
        return ""

    raw = strip_ansi(proc.stdout or "")
    cleaned_lines = [line.rstrip() for line in raw.splitlines()]
    while cleaned_lines and (not cleaned_lines[-1].strip() or _PROMPT_LINE_RE.match(cleaned_lines[-1])):
        cleaned_lines.pop()
    tail = "\n".join(cleaned_lines[-24:]).strip()
    return tail[-1400:] if len(tail) > 1400 else tail


class TmuxPaneWatcher:
    def __init__(self, poll_interval: float = 0.25, settle_polls: int = 2) -> None:
        self.poll_interval = poll_interval
        self.settle_polls = max(1, int(settle_polls))
        self.enabled = False
        self._has_tmux = shutil.which("tmux") is not None
        self._last_snapshot = ""
        self._pending_snapshot = ""
        self._pending_hits = 0
        self._suppress_until = 0.0
        self._self_injected_text = ""
        self._task: asyncio.Task | None = None
        self._pending_tasks: set[asyncio.Task] = set()
        self.last_event_at: float = 0.0

    def mark_self_injection(self, text: str = "", duration: float = 3.0) -> None:
        self._suppress_until = time.monotonic() + duration
        self._self_injected_text = text.strip()

    def _spawn_cb(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._pending_tasks.add(task)
        task.add_done_callback(self._pending_tasks.discard)

    async def start(
        self,
        on_output: Callable[[str], Awaitable[None]],
        should_emit: Callable[[], bool] | None = None,
    ) -> None:
        self._has_tmux = shutil.which("tmux") is not None
        if not self._has_tmux:
            self.enabled = False
            return
        self.enabled = True
        if self._task and not self._task.done():
            return
        self._last_snapshot = await asyncio.to_thread(capture_tmux_pane)
        self._pending_snapshot = ""
        self._pending_hits = 0
        self._task = asyncio.create_task(self._loop(on_output, should_emit))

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

    async def _loop(
        self,
        on_output: Callable[[str], Awaitable[None]],
        should_emit: Callable[[], bool] | None = None,
    ) -> None:
        while self.enabled:
            try:
                if should_emit is not None and not should_emit():
                    await asyncio.sleep(self.poll_interval)
                    continue
                snap = await asyncio.to_thread(capture_tmux_pane)
                if not snap or len(snap) < 16 or snap == self._last_snapshot:
                    self._pending_snapshot = ""
                    self._pending_hits = 0
                elif snap != self._pending_snapshot:
                    self._pending_snapshot = snap
                    self._pending_hits = 1
                else:
                    self._pending_hits += 1

                if self._pending_hits >= self.settle_polls:
                    self._last_snapshot = snap
                    self._pending_snapshot = ""
                    self._pending_hits = 0
                    last_line = snap.splitlines()[-1] if snap.splitlines() else ""
                    now_mono = time.monotonic()
                    if now_mono < self._suppress_until:
                        if self._self_injected_text and self._self_injected_text in last_line:
                            self._self_injected_text = ""
                        continue
                    self._self_injected_text = ""
                    self.last_event_at = time.time()
                    self._spawn_cb(on_output(snap))
            except asyncio.CancelledError:
                break
            except Exception:
                pass
            await asyncio.sleep(self.poll_interval)
