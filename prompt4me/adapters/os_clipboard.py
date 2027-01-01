"""Cross-platform OS clipboard watcher with echo suppression and noise filtering."""

from __future__ import annotations

import asyncio
import platform
import re
import subprocess
import time
from typing import Awaitable, Callable

_URL_ONLY_RE = re.compile(r"^https?://\S+$", re.IGNORECASE)


def _read_windows_clipboard() -> str:
    import ctypes

    CF_UNICODETEXT = 13
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.restype = ctypes.c_int
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = ctypes.c_int
    user32.IsClipboardFormatAvailable.argtypes = [ctypes.c_uint]
    user32.IsClipboardFormatAvailable.restype = ctypes.c_int
    user32.GetClipboardData.argtypes = [ctypes.c_uint]
    user32.GetClipboardData.restype = ctypes.c_void_p

    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.restype = ctypes.c_int

    if not user32.OpenClipboard(None):
        return ""
    try:
        if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
            return ""
        hdata = user32.GetClipboardData(CF_UNICODETEXT)
        if not hdata:
            return ""
        ptr = kernel32.GlobalLock(hdata)
        if not ptr:
            return ""
        try:
            return ctypes.wstring_at(ptr)
        finally:
            kernel32.GlobalUnlock(hdata)
    finally:
        user32.CloseClipboard()


def read_clipboard() -> str:
    sys_name = platform.system().lower()
    try:
        if sys_name == "linux":
            proc = subprocess.run(
                ["xclip", "-o", "-selection", "clipboard"],
                capture_output=True,
                text=True,
                timeout=1.2,
                check=False,
            )
            return proc.stdout if proc.returncode == 0 else ""
        if sys_name == "darwin":
            proc = subprocess.run(["pbpaste"], capture_output=True, text=True, timeout=1.2, check=False)
            return proc.stdout if proc.returncode == 0 else ""
        if sys_name == "windows":
            return _read_windows_clipboard()
    except Exception:
        return ""
    return ""


def _is_noise(text: str) -> bool:
    clean = (text or "").strip()
    if clean.startswith("PROMPT4ME_WEB_SYNC_V1:"):
        return False
    if len(clean) < 12:
        return True
    if len(clean.split()) < 2:
        return True
    if _URL_ONLY_RE.match(clean):
        return True
    return False


class ClipboardWatcher:
    def __init__(self, poll_interval: float = 0.30) -> None:
        self.poll_interval = poll_interval
        self.enabled = False
        self._last_seen = ""
        self._self_writes: dict[str, float] = {}
        self._task: asyncio.Task | None = None
        self.last_event_at: float = 0.0

    def mark_self_write(self, text: str, ttl_sec: float = 3.5) -> None:
        norm = (text or "").strip()
        if not norm:
            return
        now = time.monotonic()
        self._self_writes[norm] = now + ttl_sec
        self._last_seen = norm
        # Prune expired markers
        expired = [k for k, exp in self._self_writes.items() if exp < now]
        for k in expired:
            self._self_writes.pop(k, None)

    def _is_self_write(self, text: str) -> bool:
        now = time.monotonic()
        exp = self._self_writes.get(text)
        if exp is None:
            return False
        if now <= exp:
            return True
        self._self_writes.pop(text, None)
        return False

    async def start(self, on_change: Callable[[str], Awaitable[None]]) -> None:
        self.enabled = True
        if self._task and not self._task.done():
            return
        # Seed with existing clipboard so we don't fire spuriously at launch.
        initial = (await asyncio.to_thread(read_clipboard)).strip()
        self._last_seen = initial
        self._task = asyncio.create_task(self._loop(on_change))

    async def stop(self) -> None:
        self.enabled = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None

    async def _loop(self, on_change: Callable[[str], Awaitable[None]]) -> None:
        while self.enabled:
            try:
                raw = await asyncio.to_thread(read_clipboard)
                clean = raw.strip()
                if clean and clean != self._last_seen:
                    self._last_seen = clean
                    if not self._is_self_write(clean) and not _is_noise(clean):
                        self.last_event_at = time.time()
                        await on_change(clean)
            except asyncio.CancelledError:
                break
            except Exception:
                pass
            await asyncio.sleep(self.poll_interval)
