"""Cross-platform ultra-fast non-destructive OS text injector (NEVER presses Enter)."""

from __future__ import annotations

import ctypes
import platform
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Callable

from .os_window import ActiveWindow


@dataclass(frozen=True)
class InjectionResult:
    ok: bool
    method: str
    target_window_id: str
    target_label: str
    error: str = ""
    inject_ms: float = 0.0

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "method": self.method,
            "target_window_id": self.target_window_id,
            "target_label": self.target_label,
            "error": self.error,
            "inject_ms": round(self.inject_ms, 1),
        }


# Fixed-width Win32 SendInput structs (sizeof(INPUT) == 40 on x64, 28 on x86).
class _WIN_MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_int32),
        ("dy", ctypes.c_int32),
        ("mouseData", ctypes.c_uint32),
        ("dwFlags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _WIN_KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.c_uint16),
        ("wScan", ctypes.c_uint16),
        ("dwFlags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _WIN_HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", ctypes.c_uint32),
        ("wParamL", ctypes.c_uint16),
        ("wParamH", ctypes.c_uint16),
    ]


class _WIN_INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", _WIN_MOUSEINPUT), ("ki", _WIN_KEYBDINPUT), ("hi", _WIN_HARDWAREINPUT)]


class WIN_INPUT(ctypes.Structure):
    _fields_ = [("type", ctypes.c_uint32), ("u", _WIN_INPUT_UNION)]


# Win32 constants
_INPUT_KEYBOARD = 1
_KEYEVENTF_KEYUP = 0x0002
_KEYEVENTF_UNICODE = 0x0004
_VK_BACK = 0x08
_VK_SHIFT = 0x10
_VK_CONTROL = 0x11
_VK_MENU = 0x12
_VK_SPACE = 0x20
_VK_V = 0x56
_VK_Z = 0x5A
_VK_LWIN = 0x5B
_VK_RWIN = 0x5C
_VK_LSHIFT = 0xA0
_VK_RSHIFT = 0xA1
_VK_LCONTROL = 0xA2
_VK_RCONTROL = 0xA3
_VK_LMENU = 0xA4
_VK_RMENU = 0xA5
_SW_RESTORE = 9

# Cancellable async clipboard restore timer so inject returns immediately after paste.
_RESTORE_LOCK = threading.Lock()
_RESTORE_TIMER: threading.Timer | None = None


def _schedule_clipboard_restore(fn: Callable[[], None], delay_sec: float = 0.28) -> None:
    global _RESTORE_TIMER
    with _RESTORE_LOCK:
        if _RESTORE_TIMER is not None:
            _RESTORE_TIMER.cancel()
        timer = threading.Timer(delay_sec, fn)
        timer.daemon = True
        _RESTORE_TIMER = timer
        timer.start()


def _xclip_read() -> str:
    try:
        proc = subprocess.run(
            ["xclip", "-o", "-selection", "clipboard"],
            capture_output=True,
            text=True,
            timeout=1.2,
            check=False,
        )
        return proc.stdout if proc.returncode == 0 else ""
    except Exception:
        return ""


def _xclip_write(text: str) -> bool:
    try:
        # Redirect stdout/stderr to DEVNULL so xclip daemon fork never holds pipes open!
        proc = subprocess.run(
            ["xclip", "-i", "-selection", "clipboard"],
            input=text,
            text=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=1.2,
            check=False,
        )
        return proc.returncode == 0
    except Exception:
        return False


def _win_read_clipboard() -> str:
    from .os_clipboard import _read_windows_clipboard

    try:
        return _read_windows_clipboard()
    except Exception:
        return ""


_WIN_INJ_LOCK = threading.Lock()
_WIN_INJ_INIT = False
_WIN_USER32 = None
_WIN_KERNEL32 = None


def _ensure_win_inj_apis():
    global _WIN_INJ_INIT, _WIN_USER32, _WIN_KERNEL32
    if _WIN_INJ_INIT:
        return _WIN_USER32, _WIN_KERNEL32
    with _WIN_INJ_LOCK:
        if _WIN_INJ_INIT:
            return _WIN_USER32, _WIN_KERNEL32
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        user32.OpenClipboard.argtypes = [ctypes.c_void_p]
        user32.OpenClipboard.restype = ctypes.c_int
        user32.EmptyClipboard.argtypes = []
        user32.EmptyClipboard.restype = ctypes.c_int
        user32.SetClipboardData.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
        user32.SetClipboardData.restype = ctypes.c_void_p
        user32.CloseClipboard.argtypes = []
        user32.CloseClipboard.restype = ctypes.c_int
        user32.GetForegroundWindow.restype = ctypes.c_void_p
        user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
        user32.SetForegroundWindow.restype = ctypes.c_int
        user32.BringWindowToTop.argtypes = [ctypes.c_void_p]
        user32.BringWindowToTop.restype = ctypes.c_int
        user32.IsIconic.argtypes = [ctypes.c_void_p]
        user32.IsIconic.restype = ctypes.c_int
        user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
        user32.ShowWindow.restype = ctypes.c_int
        user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
        user32.GetWindowThreadProcessId.restype = ctypes.c_uint32
        user32.AttachThreadInput.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_int]
        user32.AttachThreadInput.restype = ctypes.c_int
        user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
        user32.GetAsyncKeyState.restype = ctypes.c_int16
        user32.MapVirtualKeyW.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
        user32.MapVirtualKeyW.restype = ctypes.c_uint32
        user32.SendInput.argtypes = [ctypes.c_uint32, ctypes.c_void_p, ctypes.c_int]
        user32.SendInput.restype = ctypes.c_uint32

        kernel32.GetCurrentThreadId.argtypes = []
        kernel32.GetCurrentThreadId.restype = ctypes.c_uint32
        kernel32.GlobalAlloc.argtypes = [ctypes.c_uint32, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = ctypes.c_void_p
        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalUnlock.restype = ctypes.c_int
        kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
        kernel32.GlobalFree.restype = ctypes.c_void_p

        _WIN_USER32 = user32
        _WIN_KERNEL32 = kernel32
        _WIN_INJ_INIT = True
        return user32, kernel32


def _win_open_clipboard_retry(user32) -> bool:
    for delay in (0.0, 0.005, 0.01, 0.02, 0.04, 0.08):
        if delay:
            time.sleep(delay)
        if user32.OpenClipboard(None):
            return True
    return False


def _win_write_clipboard(text: str, *, user32=None, kernel32=None) -> bool:
    if user32 is None or kernel32 is None:
        user32, kernel32 = _ensure_win_inj_apis()
    GMEM_MOVEABLE = 0x0002
    CF_UNICODETEXT = 13

    raw = (text + "\x00").encode("utf-16-le")
    hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(raw))
    if not hmem:
        return False
    ptr = kernel32.GlobalLock(hmem)
    if not ptr:
        kernel32.GlobalFree(hmem)
        return False
    try:
        ctypes.memmove(ptr, raw, len(raw))
    finally:
        kernel32.GlobalUnlock(hmem)

    if not _win_open_clipboard_retry(user32):
        kernel32.GlobalFree(hmem)
        return False
    try:
        user32.EmptyClipboard()
        if not user32.SetClipboardData(CF_UNICODETEXT, hmem):
            kernel32.GlobalFree(hmem)
            return False
        # OS owns hmem once SetClipboardData succeeds.
        return True
    finally:
        user32.CloseClipboard()


def _win_key_input(vk: int, flags: int = 0, scan: int = 0) -> WIN_INPUT:
    inp = WIN_INPUT()
    inp.type = _INPUT_KEYBOARD
    inp.u.ki.wVk = vk
    inp.u.ki.wScan = scan
    inp.u.ki.dwFlags = flags
    inp.u.ki.time = 0
    inp.u.ki.dwExtraInfo = 0
    return inp


def _win_focus_hwnd(user32, kernel32, hwnd: int) -> bool:
    if not hwnd:
        return True
    fg = int(user32.GetForegroundWindow() or 0)
    if fg == hwnd:
        return True
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, _SW_RESTORE)
    cur_tid = int(kernel32.GetCurrentThreadId() or 0)
    fg_tid = int(user32.GetWindowThreadProcessId(fg, None) or 0) if fg else 0
    tgt_tid = int(user32.GetWindowThreadProcessId(hwnd, None) or 0)
    attached_fg = False
    attached_tgt = False
    try:
        if fg_tid and fg_tid != cur_tid:
            attached_fg = bool(user32.AttachThreadInput(cur_tid, fg_tid, 1))
        if tgt_tid and tgt_tid != cur_tid and tgt_tid != fg_tid:
            attached_tgt = bool(user32.AttachThreadInput(cur_tid, tgt_tid, 1))
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    finally:
        if attached_tgt:
            user32.AttachThreadInput(cur_tid, tgt_tid, 0)
        if attached_fg:
            user32.AttachThreadInput(cur_tid, fg_tid, 0)
    time.sleep(0.015)
    return int(user32.GetForegroundWindow() or 0) == hwnd


def _win_release_held_modifiers(user32) -> None:
    """Wait briefly for hotkey release and emit KEYUP ONLY for keys currently down.

    Never blindly emits VK_MENU/VK_LWIN keyup when unpressed (prevents Windows Alt-menu activation!).
    """
    watched = [
        _VK_SHIFT, _VK_LSHIFT, _VK_RSHIFT,
        _VK_CONTROL, _VK_LCONTROL, _VK_RCONTROL,
        _VK_MENU, _VK_LMENU, _VK_RMENU,
        _VK_LWIN, _VK_RWIN, _VK_SPACE,
    ]
    deadline = time.monotonic() + 0.16
    while time.monotonic() < deadline:
        held = [vk for vk in watched if (user32.GetAsyncKeyState(vk) & 0x8000)]
        if not held:
            return
        time.sleep(0.01)

    still_held = [vk for vk in watched if (user32.GetAsyncKeyState(vk) & 0x8000)]
    if still_held:
        arr = (WIN_INPUT * len(still_held))(
            *[_win_key_input(vk, _KEYEVENTF_KEYUP, user32.MapVirtualKeyW(vk, 0)) for vk in still_held]
        )
        user32.SendInput(len(arr), arr, ctypes.sizeof(WIN_INPUT))
        time.sleep(0.008)


def _win_send_unicode_text(text: str, user32) -> int:
    """Directly type UTF-16LE characters into Windows terminals with ZERO clipboard clobber & NEVER Enter."""
    safe = (text or "").replace("\r", " ").replace("\n", " ")
    raw = safe.encode("utf-16-le")
    code_units = [int.from_bytes(raw[i : i + 2], "little") for i in range(0, len(raw), 2)]
    seq: list[WIN_INPUT] = []
    for unit in code_units:
        seq.append(_win_key_input(0, _KEYEVENTF_UNICODE, unit))
        seq.append(_win_key_input(0, _KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP, unit))
    if not seq:
        return 0
    arr = (WIN_INPUT * len(seq))(*seq)
    return int(user32.SendInput(len(arr), arr, ctypes.sizeof(WIN_INPUT)))


def _win_send_chord(user32, key_vk: int) -> int:
    ctrl_scan = user32.MapVirtualKeyW(_VK_CONTROL, 0)
    key_scan = user32.MapVirtualKeyW(key_vk, 0)
    seq = [
        _win_key_input(_VK_CONTROL, 0, ctrl_scan),
        _win_key_input(key_vk, 0, key_scan),
        _win_key_input(key_vk, _KEYEVENTF_KEYUP, key_scan),
        _win_key_input(_VK_CONTROL, _KEYEVENTF_KEYUP, ctrl_scan),
    ]
    arr = (WIN_INPUT * len(seq))(*seq)
    return int(user32.SendInput(len(arr), arr, ctypes.sizeof(WIN_INPUT)))


def _win_send_ctrl_v(hwnd: int, *, user32=None, kernel32=None) -> tuple[bool, str]:
    if user32 is None or kernel32 is None:
        user32, kernel32 = _ensure_win_inj_apis()
    if hwnd and not _win_focus_hwnd(user32, kernel32, hwnd):
        return False, "Target window could not be focused (elevated/UIPI?). Draft kept on clipboard."
    _win_release_held_modifiers(user32)
    sent = _win_send_chord(user32, _VK_V)
    if sent <= 0:
        return False, "SendInput blocked (elevated/UIPI window). Draft kept on clipboard."
    return True, ""


def _mac_escape(s: str) -> str:
    return (s or "").replace("\\", "\\\\").replace('"', '\\"')


def inject_text_into_window(
    text: str,
    target: ActiveWindow | None,
    *,
    mark_self_write: Callable[[str], None] | None = None,
    restore_clipboard: bool = True,
) -> InjectionResult:
    """Inject editable draft text into the target OS window. NEVER sends Enter."""
    t0 = time.perf_counter()
    clean_text = (text or "").replace("\r", " ").replace("\n", " ").strip()
    if not clean_text:
        return InjectionResult(False, "none", "", "", "Empty prediction text.")
    if target is None or not target.window_id:
        return InjectionResult(False, "none", "", "", "No target OS window captured yet.")

    sys_name = platform.system().lower()
    if sys_name == "linux":
        try:
            active_now = subprocess.run(
                ["xdotool", "getactivewindow"],
                capture_output=True, text=True, timeout=0.6, check=False,
            ).stdout.strip()
            if active_now != str(target.window_id):
                subprocess.run(
                    ["xdotool", "windowactivate", "--sync", str(target.window_id)],
                    timeout=1.5, check=False, capture_output=True,
                )
                time.sleep(0.025)

            if target.is_terminal:
                proc = subprocess.run(
                    ["xdotool", "type", "--clearmodifiers", "--delay", "1", "--", clean_text],
                    timeout=6.0, check=False, capture_output=True, text=True,
                )
                ms = (time.perf_counter() - t0) * 1000.0
                if proc.returncode != 0:
                    return InjectionResult(False, "xdotool_type", target.window_id, target.display_label(), proc.stderr.strip(), ms)
                return InjectionResult(True, "xdotool_type", target.window_id, target.display_label(), "", ms)

            prev_clip = _xclip_read() if restore_clipboard else ""
            if mark_self_write:
                mark_self_write(clean_text)
            if not _xclip_write(clean_text):
                return InjectionResult(False, "xclip_ctrl_v", target.window_id, target.display_label(), "xclip write failed")
            time.sleep(0.018)
            proc = subprocess.run(
                ["xdotool", "key", "--clearmodifiers", "ctrl+v"],
                timeout=1.5, check=False, capture_output=True, text=True,
            )
            ms = (time.perf_counter() - t0) * 1000.0
            # Restore clipboard asynchronously ONLY when non-empty (never wipes images/files!).
            if restore_clipboard and prev_clip:
                def _restore() -> None:
                    if mark_self_write:
                        mark_self_write(prev_clip)
                    _xclip_write(prev_clip)
                _schedule_clipboard_restore(_restore, delay_sec=0.22)
            if proc.returncode != 0:
                return InjectionResult(False, "xclip_ctrl_v", target.window_id, target.display_label(), proc.stderr.strip(), ms)
            return InjectionResult(True, "xclip_ctrl_v", target.window_id, target.display_label(), "", ms)
        except Exception as exc:
            return InjectionResult(False, "linux_x11", target.window_id, target.display_label(), str(exc))

    if sys_name == "darwin":
        try:
            prev_clip = ""
            if restore_clipboard:
                p = subprocess.run(["pbpaste"], capture_output=True, text=True, timeout=0.8, check=False)
                prev_clip = p.stdout if p.returncode == 0 else ""
            if mark_self_write:
                mark_self_write(clean_text)
            subprocess.run(["pbcopy"], input=clean_text, text=True, timeout=1.5, check=True)
            app_name = _mac_escape(target.app_class or target.window_id)
            script = (
                f'tell application "System Events" to set frontmost of process "{app_name}" to true\n'
                'delay 0.04\n'
                'tell application "System Events" to keystroke "v" using command down'
            )
            subprocess.run(["osascript", "-e", script], timeout=2.5, check=True)
            ms = (time.perf_counter() - t0) * 1000.0
            if restore_clipboard and prev_clip:
                def _restore_mac() -> None:
                    if mark_self_write:
                        mark_self_write(prev_clip)
                    subprocess.run(["pbcopy"], input=prev_clip, text=True, timeout=1.0, check=False)
                _schedule_clipboard_restore(_restore_mac, delay_sec=0.25)
            return InjectionResult(True, "pbcopy_cmd_v", target.window_id, target.display_label(), "", ms)
        except Exception as exc:
            return InjectionResult(False, "macos", target.window_id, target.display_label(), str(exc))

    if sys_name == "windows":
        try:
            user32, kernel32 = _ensure_win_inj_apis()
            hwnd = int(target.window_id) if str(target.window_id).isdigit() else 0

            # Fast path for Windows Terminal / PowerShell / Git Bash / cmd: direct UTF-16LE Unicode!
            if target.is_terminal and len(clean_text) <= 512:
                if hwnd and not _win_focus_hwnd(user32, kernel32, hwnd):
                    return InjectionResult(
                        False, "win_unicode", target.window_id, target.display_label(),
                        "Could not focus terminal window.",
                    )
                _win_release_held_modifiers(user32)
                sent = _win_send_unicode_text(clean_text, user32)
                ms = (time.perf_counter() - t0) * 1000.0
                if sent > 0:
                    return InjectionResult(True, "win_unicode", target.window_id, target.display_label(), "", ms)

            prev_clip = _win_read_clipboard() if restore_clipboard else ""
            if mark_self_write:
                mark_self_write(clean_text)
            if not _win_write_clipboard(clean_text, user32=user32, kernel32=kernel32):
                return InjectionResult(
                    False, "win_ctrl_v", target.window_id, target.display_label(), "Win32 clipboard write failed"
                )
            ok, err = _win_send_ctrl_v(hwnd, user32=user32, kernel32=kernel32)
            ms = (time.perf_counter() - t0) * 1000.0
            if not ok:
                return InjectionResult(False, "win_ctrl_v", target.window_id, target.display_label(), err, ms)
            if restore_clipboard and prev_clip:
                def _restore_win() -> None:
                    if mark_self_write:
                        mark_self_write(prev_clip)
                    _win_write_clipboard(prev_clip, user32=user32, kernel32=kernel32)
                _schedule_clipboard_restore(_restore_win, delay_sec=0.28)
            return InjectionResult(True, "win_ctrl_v", target.window_id, target.display_label(), "", ms)
        except Exception as exc:
            return InjectionResult(False, "windows", target.window_id, target.display_label(), str(exc))

    return InjectionResult(False, "unsupported", target.window_id, target.display_label(), f"Unsupported OS: {sys_name}")


def undo_injection(target: ActiveWindow | None, injected_text: str) -> InjectionResult:
    """Undo the last pre-fill: Ctrl/Cmd+Z in GUI apps or Backspaces in terminals."""
    t0 = time.perf_counter()
    if target is None or not target.window_id:
        return InjectionResult(False, "none", "", "", "No target window.")
    n_chars = len((injected_text or "").replace("\r", " ").replace("\n", " ").strip())
    sys_name = platform.system().lower()
    try:
        if sys_name == "linux":
            subprocess.run(["xdotool", "windowactivate", "--sync", str(target.window_id)], timeout=1.2, check=False, capture_output=True)
            if target.is_terminal and n_chars:
                keys = ["BackSpace"] * min(n_chars, 260)
                subprocess.run(["xdotool", "key", "--delay", "0", *keys], timeout=3.0, check=False, capture_output=True)
            else:
                subprocess.run(["xdotool", "key", "--clearmodifiers", "ctrl+z"], timeout=1.2, check=False, capture_output=True)
            return InjectionResult(True, "linux_undo", target.window_id, target.display_label(), "", (time.perf_counter() - t0) * 1000.0)
        if sys_name == "darwin":
            app_name = _mac_escape(target.app_class or target.window_id)
            if target.is_terminal and n_chars:
                script = (
                    f'tell application "System Events" to set frontmost of process "{app_name}" to true\n'
                    f'repeat {min(n_chars, 260)} times\n'
                    '  tell application "System Events" to key code 51\n'
                    'end repeat'
                )
            else:
                script = (
                    f'tell application "System Events" to set frontmost of process "{app_name}" to true\n'
                    'tell application "System Events" to keystroke "z" using command down'
                )
            subprocess.run(["osascript", "-e", script], timeout=3.0, check=True)
            return InjectionResult(True, "mac_undo", target.window_id, target.display_label(), "", (time.perf_counter() - t0) * 1000.0)
        if sys_name == "windows":
            user32, kernel32 = _ensure_win_inj_apis()
            hwnd = int(target.window_id) if str(target.window_id).isdigit() else 0
            if hwnd and not _win_focus_hwnd(user32, kernel32, hwnd):
                return InjectionResult(False, "win_undo", target.window_id, target.display_label(), "Could not refocus window.")
            _win_release_held_modifiers(user32)
            if target.is_terminal and n_chars:
                bs_scan = user32.MapVirtualKeyW(_VK_BACK, 0)
                seq: list[WIN_INPUT] = []
                for _ in range(min(n_chars, 260)):
                    seq.append(_win_key_input(_VK_BACK, 0, bs_scan))
                    seq.append(_win_key_input(_VK_BACK, _KEYEVENTF_KEYUP, bs_scan))
                arr = (WIN_INPUT * len(seq))(*seq)
                user32.SendInput(len(arr), arr, ctypes.sizeof(WIN_INPUT))
            else:
                _win_send_chord(user32, _VK_Z)
            return InjectionResult(True, "win_undo", target.window_id, target.display_label(), "", (time.perf_counter() - t0) * 1000.0)
    except Exception as exc:
        return InjectionResult(False, "undo", target.window_id, target.display_label(), str(exc))
    return InjectionResult(False, "unsupported", target.window_id, target.display_label(), f"Unsupported OS: {sys_name}")
