"""Cross-platform non-destructive OS text injector (NEVER presses Enter)."""

from __future__ import annotations

import platform
import subprocess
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

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "method": self.method,
            "target_window_id": self.target_window_id,
            "target_label": self.target_label,
            "error": self.error,
        }


def _xclip_read() -> str:
    try:
        proc = subprocess.run(
            ["xclip", "-o", "-selection", "clipboard"],
            capture_output=True,
            text=True,
            timeout=1.5,
            check=False,
        )
        return proc.stdout if proc.returncode == 0 else ""
    except Exception:
        return ""


def _xclip_write(text: str) -> bool:
    try:
        proc = subprocess.run(
            ["xclip", "-i", "-selection", "clipboard"],
            input=text,
            text=True,
            timeout=1.5,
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


def _win_write_clipboard(text: str) -> bool:
    import ctypes

    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.restype = ctypes.c_int
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = ctypes.c_int
    user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    user32.SetClipboardData.restype = ctypes.c_void_p
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = ctypes.c_int

    kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.restype = ctypes.c_int
    kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
    kernel32.GlobalFree.restype = ctypes.c_void_p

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

    if not user32.OpenClipboard(None):
        kernel32.GlobalFree(hmem)
        return False
    try:
        user32.EmptyClipboard()
        if not user32.SetClipboardData(CF_UNICODETEXT, hmem):
            kernel32.GlobalFree(hmem)
            return False
        # Ownership of hmem transfers to the OS once SetClipboardData succeeds.
        return True
    finally:
        user32.CloseClipboard()


def _win_send_ctrl_v(hwnd: int) -> None:
    import ctypes

    INPUT_KEYBOARD = 1
    KEYEVENTF_KEYUP = 0x0002
    VK_SHIFT = 0x10
    VK_CONTROL = 0x11
    VK_MENU = 0x12
    VK_LWIN = 0x5B
    VK_RWIN = 0x5C
    VK_LSHIFT = 0xA0
    VK_RSHIFT = 0xA1
    VK_V = 0x56

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", ctypes.c_long),
            ("dy", ctypes.c_long),
            ("mouseData", ctypes.c_ulong),
            ("dwFlags", ctypes.c_ulong),
            ("time", ctypes.c_ulong),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", ctypes.c_ushort),
            ("wScan", ctypes.c_ushort),
            ("dwFlags", ctypes.c_ulong),
            ("time", ctypes.c_ulong),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [
            ("uMsg", ctypes.c_ulong),
            ("wParamL", ctypes.c_ushort),
            ("wParamH", ctypes.c_ushort),
        ]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", ctypes.c_ulong), ("u", _INPUT_UNION)]

    user32 = ctypes.windll.user32
    user32.GetForegroundWindow.restype = ctypes.c_void_p
    user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
    user32.SetForegroundWindow.restype = ctypes.c_int
    user32.SendInput.argtypes = [ctypes.c_uint, ctypes.POINTER(INPUT), ctypes.c_int]
    user32.SendInput.restype = ctypes.c_uint

    if hwnd and int(user32.GetForegroundWindow() or 0) != hwnd:
        user32.SetForegroundWindow(hwnd)
        time.sleep(0.06)

    def _key_input(vk: int, flags: int = 0) -> INPUT:
        inp = INPUT()
        inp.type = INPUT_KEYBOARD
        inp.u.ki.wVk = vk
        inp.u.ki.wScan = 0
        inp.u.ki.dwFlags = flags
        inp.u.ki.time = 0
        inp.u.ki.dwExtraInfo = 0
        return inp

    # Release modifiers that may still be held from Ctrl+Shift+Space / Ctrl+Shift+1 / Ctrl+Shift+2.
    release_keys = [VK_SHIFT, VK_LSHIFT, VK_RSHIFT, VK_MENU, VK_LWIN, VK_RWIN]
    rel_arr = (INPUT * len(release_keys))(*[_key_input(vk, KEYEVENTF_KEYUP) for vk in release_keys])
    user32.SendInput(len(rel_arr), rel_arr, ctypes.sizeof(INPUT))
    time.sleep(0.04)

    # Paste with Ctrl+V only — NEVER sends Enter.
    paste_seq = [
        _key_input(VK_CONTROL, 0),
        _key_input(VK_V, 0),
        _key_input(VK_V, KEYEVENTF_KEYUP),
        _key_input(VK_CONTROL, KEYEVENTF_KEYUP),
    ]
    paste_arr = (INPUT * len(paste_seq))(*paste_seq)
    user32.SendInput(len(paste_arr), paste_arr, ctypes.sizeof(INPUT))


def inject_text_into_window(
    text: str,
    target: ActiveWindow | None,
    *,
    mark_self_write: Callable[[str], None] | None = None,
    restore_clipboard: bool = True,
) -> InjectionResult:
    """Inject editable draft text into the target OS window. NEVER sends Enter."""
    clean_text = (text or "").replace("\r", " ").replace("\n", " ").strip()
    if not clean_text:
        return InjectionResult(False, "none", "", "", "Empty prediction text.")
    if target is None or not target.window_id:
        return InjectionResult(False, "none", "", "", "No target OS window captured yet.")

    sys_name = platform.system().lower()
    if sys_name == "linux":
        try:
            subprocess.run(
                ["xdotool", "windowactivate", "--sync", str(target.window_id)],
                timeout=2.0,
                check=False,
                capture_output=True,
            )
            time.sleep(0.08)

            if target.is_terminal:
                proc = subprocess.run(
                    ["xdotool", "type", "--clearmodifiers", "--delay", "3", "--", clean_text],
                    timeout=8.0,
                    check=False,
                    capture_output=True,
                    text=True,
                )
                if proc.returncode != 0:
                    return InjectionResult(
                        False, "xdotool_type", target.window_id, target.display_label(), proc.stderr.strip()
                    )
                return InjectionResult(True, "xdotool_type", target.window_id, target.display_label())

            prev_clip = _xclip_read() if restore_clipboard else ""
            if mark_self_write:
                mark_self_write(clean_text)
            if not _xclip_write(clean_text):
                return InjectionResult(
                    False, "xclip_ctrl_v", target.window_id, target.display_label(), "xclip write failed"
                )
            time.sleep(0.06)
            proc = subprocess.run(
                ["xdotool", "key", "--clearmodifiers", "ctrl+v"],
                timeout=2.0,
                check=False,
                capture_output=True,
                text=True,
            )
            time.sleep(0.18)
            if restore_clipboard:
                if mark_self_write and prev_clip:
                    mark_self_write(prev_clip)
                _xclip_write(prev_clip)
            if proc.returncode != 0:
                return InjectionResult(
                    False, "xclip_ctrl_v", target.window_id, target.display_label(), proc.stderr.strip()
                )
            return InjectionResult(True, "xclip_ctrl_v", target.window_id, target.display_label())
        except Exception as exc:
            return InjectionResult(False, "linux_x11", target.window_id, target.display_label(), str(exc))

    if sys_name == "darwin":
        try:
            if mark_self_write:
                mark_self_write(clean_text)
            subprocess.run(["pbcopy"], input=clean_text, text=True, timeout=2.0, check=True)
            app_name = (target.app_class or target.window_id).replace('"', '\\"')
            script = (
                f'tell application "{app_name}" to activate\n'
                'delay 0.12\n'
                'tell application "System Events" to keystroke "v" using command down'
            )
            subprocess.run(["osascript", "-e", script], timeout=3.0, check=True)
            return InjectionResult(True, "pbcopy_cmd_v", target.window_id, target.display_label())
        except Exception as exc:
            return InjectionResult(False, "macos", target.window_id, target.display_label(), str(exc))

    if sys_name == "windows":
        try:
            prev_clip = _win_read_clipboard() if restore_clipboard else ""
            if mark_self_write:
                mark_self_write(clean_text)
            if not _win_write_clipboard(clean_text):
                return InjectionResult(
                    False, "win_ctrl_v", target.window_id, target.display_label(), "Win32 clipboard write failed"
                )
            hwnd = int(target.window_id) if str(target.window_id).isdigit() else 0
            _win_send_ctrl_v(hwnd)
            time.sleep(0.18)
            if restore_clipboard:
                if mark_self_write and prev_clip:
                    mark_self_write(prev_clip)
                _win_write_clipboard(prev_clip)
            return InjectionResult(True, "win_ctrl_v", target.window_id, target.display_label())
        except Exception as exc:
            return InjectionResult(False, "windows", target.window_id, target.display_label(), str(exc))

    return InjectionResult(False, "unsupported", target.window_id, target.display_label(), f"Unsupported OS: {sys_name}")
