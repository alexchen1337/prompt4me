"""Cross-platform OS clipboard watcher with lock-free Win32 seq check & echo suppression."""

from __future__ import annotations

import asyncio
import platform
import re
import shutil
import subprocess
import threading
import time
from typing import Awaitable, Callable

_URL_ONLY_RE = re.compile(r"^https?://\S+$", re.IGNORECASE)

_WIN_LOCK = threading.Lock()
_WIN_INIT = False
_WIN_USER32 = None
_WIN_KERNEL32 = None


def _ensure_win_clip_apis():
    global _WIN_INIT, _WIN_USER32, _WIN_KERNEL32
    if _WIN_INIT:
        return _WIN_USER32, _WIN_KERNEL32
    with _WIN_LOCK:
        if _WIN_INIT:
            return _WIN_USER32, _WIN_KERNEL32
        import ctypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32.GetClipboardSequenceNumber.argtypes = []
        user32.GetClipboardSequenceNumber.restype = ctypes.c_uint32
        user32.OpenClipboard.argtypes = [ctypes.c_void_p]
        user32.OpenClipboard.restype = ctypes.c_int
        user32.CloseClipboard.argtypes = []
        user32.CloseClipboard.restype = ctypes.c_int
        user32.IsClipboardFormatAvailable.argtypes = [ctypes.c_uint32]
        user32.IsClipboardFormatAvailable.restype = ctypes.c_int
        user32.GetClipboardData.argtypes = [ctypes.c_uint32]
        user32.GetClipboardData.restype = ctypes.c_void_p

        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalUnlock.restype = ctypes.c_int

        _WIN_USER32 = user32
        _WIN_KERNEL32 = kernel32
        _WIN_INIT = True
        return user32, kernel32


def _win_open_clipboard_retry(user32) -> bool:
    for delay in (0.0, 0.005, 0.01, 0.02, 0.04, 0.08):
        if delay:
            time.sleep(delay)
        if user32.OpenClipboard(None):
            return True
    return False


def _win_clipboard_seq() -> int:
    try:
        user32, _ = _ensure_win_clip_apis()
        return int(user32.GetClipboardSequenceNumber() or 0)
    except Exception:
        return -1


def _read_windows_clipboard() -> str:
    import ctypes

    CF_UNICODETEXT = 13
    user32, kernel32 = _ensure_win_clip_apis()
    if not _win_open_clipboard_retry(user32):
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
            for cmd in (
                ["xclip", "-o", "-selection", "clipboard"],
                ["xsel", "-ob"],
                ["wl-paste", "--no-newline"],
            ):
                if shutil.which(cmd[0]):
                    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1.0, check=False)
                    if proc.returncode == 0:
                        return proc.stdout
                    if cmd[0] == "xclip":
                        break
            return ""
        if sys_name == "darwin":
            proc = subprocess.run(["pbpaste"], capture_output=True, text=True, timeout=1.0, check=False)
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
    def __init__(self, poll_interval: float = 0.12) -> None:
        self.poll_interval = poll_interval
        self.enabled = False
        self._last_seen = ""
        self._last_win_seq: int = -1
        self._self_writes: dict[str, float] = {}
        self._task: asyncio.Task | None = None
        self._pending_tasks: set[asyncio.Task] = set()
        self.last_event_at: float = 0.0

    def mark_self_write(self, text: str, ttl_sec: float = 3.5) -> None:
        norm = (text or "").strip()
        if not norm:
            return
        now = time.monotonic()
        self._self_writes[norm] = now + ttl_sec
        self._last_seen = norm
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

    def _spawn_cb(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._pending_tasks.add(task)
        task.add_done_callback(self._pending_tasks.discard)

    async def start(self, on_change: Callable[[str], Awaitable[None]]) -> None:
        self.enabled = True
        if self._task and not self._task.done():
            return
        if platform.system().lower() == "windows":
            self._last_win_seq = _win_clipboard_seq()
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
        for t in list(self._pending_tasks):
            t.cancel()
        self._pending_tasks.clear()

    async def _loop(self, on_change: Callable[[str], Awaitable[None]]) -> None:
        is_win = platform.system().lower() == "windows"
        interval = min(self.poll_interval, 0.06) if is_win else self.poll_interval
        while self.enabled:
            try:
                if is_win:
                    # Lock-free 5µs check — never steals OpenClipboard lock when unchanged!
                    seq = _win_clipboard_seq()
                    if seq == self._last_win_seq and seq != -1:
                        await asyncio.sleep(interval)
                        continue
                    self._last_win_seq = seq

                raw = await asyncio.to_thread(read_clipboard)
                clean = raw.strip()
                if clean and clean != self._last_seen:
                    self._last_seen = clean
                    if not self._is_self_write(clean) and not _is_noise(clean):
                        self.last_event_at = time.time()
                        # Dispatch non-blocking so watcher never stalls behind LLM calls.
                        self._spawn_cb(on_change(clean))
            except asyncio.CancelledError:
                break
            except Exception:
                pass
            await asyncio.sleep(interval)
