"""Cross-platform active OS window detection, surface classification & privacy filtering."""

from __future__ import annotations

import platform
import re
import subprocess
import threading
from dataclasses import dataclass

from ..schemas import SurfaceType


@dataclass(frozen=True)
class ActiveWindow:
    window_id: str
    title: str
    app_class: str
    surface: SurfaceType
    is_terminal: bool = False
    is_self: bool = False

    def display_label(self) -> str:
        if self.surface == "antigravity":
            return "Antigravity"
        if self.surface == "chatgpt":
            return "ChatGPT"
        if self.surface == "claude":
            return "Claude"
        if self.surface == "terminal":
            cls = (self.app_class or "Terminal").split(",")[0].strip()
            return f"Terminal · {cls}" if cls and cls.lower() != "terminal" else "Terminal"
        title_short = (self.title or self.app_class or "Desktop App").strip()
        if "slack" in title_short.lower() or "slack" in (self.app_class or "").lower():
            return "Slack"
        if "cursor" in title_short.lower() or "cursor" in (self.app_class or "").lower():
            return "Cursor"
        if "visual studio code" in title_short.lower() or "code" == (self.app_class or "").lower():
            return "VS Code"
        if "notion" in title_short.lower():
            return "Notion"
        if "discord" in title_short.lower():
            return "Discord"
        return title_short[:26] + ("…" if len(title_short) > 26 else "")

    def thread_key(self) -> str:
        base = f"{self.surface}:{self.app_class}:{self.window_id}".lower()
        return re.sub(r"[^a-z0-9:_-]+", "", base)[:80]

    def to_dict(self) -> dict:
        return {
            "window_id": self.window_id,
            "title": self.title,
            "app_class": self.app_class,
            "surface": self.surface,
            "display_label": self.display_label(),
            "is_terminal": self.is_terminal,
            "is_self": self.is_self,
        }


_TERMINAL_TOKENS = (
    "xterm", "kitty", "alacritty", "gnome-terminal", "konsole",
    "wezterm", "iterm", "warp", "foot", "tilix", "urxvt", "st-256color",
    "terminal", "tmux", "powershell", "pwsh", "windowsterminal", "conhost",
    "mintty", "bash", "zsh",
)

_BROWSER_TOKENS = (
    "chrome", "chromium", "firefox", "msedge", "edge", "brave",
    "vivaldi", "opera", "arc", "safari", "electron", "code", "cursor",
)

_SENSITIVE_TOKENS = (
    "1password", "bitwarden", "keepass", "lastpass", "dashlane",
    "proton pass", "apple passwords", "keychain access", "credential manager",
    "incognito", "inprivate", "private browsing",
)


def is_sensitive_window(win: ActiveWindow | None) -> bool:
    if win is None:
        return False
    blob = f"{win.title} {win.app_class}".lower()
    return any(tok in blob for tok in _SENSITIVE_TOKENS)


_SHELL_CHROME_CLASSES = (
    "shellexperiencehost",
    "startmenuexperiencehost",
    "searchhost",
    "searchapp",
    "lockapp",
    "shellhost",
)


def is_shell_chrome(win: ActiveWindow | None) -> bool:
    """Return True for Windows taskbar, Start menu, search overlay, and lock screen chrome."""
    if win is None:
        return False
    cls = (win.app_class or "").strip().lower()
    if cls in _SHELL_CHROME_CLASSES:
        return True
    if cls == "explorer":
        title = (win.title or "").strip().lower()
        return title in ("", "program manager", "taskbar")
    return False


def classify_surface(title: str, app_class: str) -> tuple[SurfaceType, bool, bool]:
    """Classify an OS window into (surface, is_terminal, is_self)."""
    t = (title or "").lower()
    c = (app_class or "").lower()
    blob = f"{t} {c}"

    if (
        "prompt4me-overlay" in blob
        or "prompt4me pill" in blob
        or "prompt4me floating" in blob
        or "prompt4me —" in t
    ):
        return "generic", False, True

    # Check terminal app_class FIRST so usernames like "antigravity@devbox" in xterm classify as terminal!
    if (
        c in ("cmd", "cmd.exe", "wt", "wt.exe")
        or any(tok in c for tok in _TERMINAL_TOKENS)
    ) and not any(b in c for b in _BROWSER_TOKENS):
        return "terminal", True, False

    if "antigravity" in blob and "prompt4me —" not in t:
        return "antigravity", False, False
    if "chatgpt" in blob or "openai" in t:
        return "chatgpt", False, False
    if "claude" in blob or "anthropic" in t:
        return "claude", False, False

    if re.search(r"\b(xterm|alacritty|kitty|iterm2?|tmux|bash|zsh|terminal|powershell|pwsh)\b", t):
        if not any(b in c for b in _BROWSER_TOKENS):
            return "terminal", True, False

    return "generic", False, False


def _run_cmd(cmd: list[str], timeout: float = 1.0) -> str:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return (proc.stdout or "").strip() if proc.returncode == 0 else ""
    except Exception:
        return ""


def _parse_wm_class(raw: str) -> str:
    matches = re.findall(r'"([^"]+)"', raw or "")
    if matches:
        return matches[-1]
    return ""


# Private thread-safe Win32 DLL bindings initialized once (never mutating global ctypes.windll).
_WIN_LOCK = threading.Lock()
_WIN_INIT = False
_WIN_USER32 = None
_WIN_KERNEL32 = None
_HWND_CLASS_CACHE: dict[int, str] = {}


def _ensure_win_apis():
    global _WIN_INIT, _WIN_USER32, _WIN_KERNEL32
    if _WIN_INIT:
        return _WIN_USER32, _WIN_KERNEL32
    with _WIN_LOCK:
        if _WIN_INIT:
            return _WIN_USER32, _WIN_KERNEL32
        import ctypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32.GetForegroundWindow.restype = ctypes.c_void_p
        user32.GetWindowTextLengthW.argtypes = [ctypes.c_void_p]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
        user32.GetWindowThreadProcessId.restype = ctypes.c_uint32

        kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.QueryFullProcessImageNameW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_wchar_p,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        kernel32.QueryFullProcessImageNameW.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int

        _WIN_USER32 = user32
        _WIN_KERNEL32 = kernel32
        _WIN_INIT = True
        return user32, kernel32


def _get_windows_active_window() -> ActiveWindow | None:
    import ctypes
    from pathlib import Path

    user32, kernel32 = _ensure_win_apis()
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    hwnd_int = int(hwnd)

    length = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(max(1, length + 1))
    user32.GetWindowTextW(hwnd, buf, len(buf))
    title = buf.value.strip()

    app_class = _HWND_CLASS_CACHE.get(hwnd_int, "")
    if not app_class:
        pid = ctypes.c_uint32(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value:
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            hproc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
            if hproc:
                try:
                    size = ctypes.c_uint32(1024)
                    path_buf = ctypes.create_unicode_buffer(size.value)
                    if kernel32.QueryFullProcessImageNameW(hproc, 0, path_buf, ctypes.byref(size)):
                        app_class = Path(path_buf.value).stem
                finally:
                    kernel32.CloseHandle(hproc)
        if app_class:
            if len(_HWND_CLASS_CACHE) > 128:
                _HWND_CLASS_CACHE.clear()
            _HWND_CLASS_CACHE[hwnd_int] = app_class

    surface, is_term, is_self = classify_surface(title, app_class)
    return ActiveWindow(
        window_id=str(hwnd_int),
        title=title,
        app_class=app_class,
        surface=surface,
        is_terminal=is_term,
        is_self=is_self,
    )


def get_active_window() -> ActiveWindow | None:
    """Return the currently focused OS window on Linux X11, macOS, or Windows."""
    sys_name = platform.system().lower()
    if sys_name == "linux":
        wid = _run_cmd(["xdotool", "getactivewindow"])
        if not wid or not wid.isdigit():
            wid = _run_cmd(["xdotool", "getwindowfocus"])
        if not wid or not wid.isdigit():
            return None
        title = _run_cmd(["xdotool", "getwindowname", wid])
        wm_raw = _run_cmd(["xprop", "-id", wid, "WM_CLASS"])
        app_class = _parse_wm_class(wm_raw)
        surface, is_term, is_self = classify_surface(title, app_class)
        return ActiveWindow(
            window_id=wid,
            title=title,
            app_class=app_class,
            surface=surface,
            is_terminal=is_term,
            is_self=is_self,
        )

    if sys_name == "darwin":
        script = (
            'tell application "System Events"\n'
            '  set frontApp to first application process whose frontmost is true\n'
            '  set appName to name of frontApp\n'
            '  set winTitle to ""\n'
            '  try\n'
            '    set winTitle to name of front window of frontApp\n'
            '  end try\n'
            '  return appName & "|||" & winTitle\n'
            'end tell'
        )
        out = _run_cmd(["osascript", "-e", script], timeout=1.5)
        if not out:
            return None
        parts = out.split("|||", 1)
        app_name = parts[0].strip()
        title = parts[1].strip() if len(parts) > 1 else ""
        surface, is_term, is_self = classify_surface(title, app_name)
        return ActiveWindow(
            window_id=app_name,
            title=title,
            app_class=app_name,
            surface=surface,
            is_terminal=is_term,
            is_self=is_self,
        )

    if sys_name == "windows":
        try:
            return _get_windows_active_window()
        except Exception:
            return None

    return None
