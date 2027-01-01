"""Cross-platform active OS window detection and surface classification."""

from __future__ import annotations

import platform
import re
import subprocess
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
    "terminal", "tmux", "powershell", "windowsterminal", "bash", "zsh",
)


def classify_surface(title: str, app_class: str) -> tuple[SurfaceType, bool, bool]:
    """Classify an OS window into (surface, is_terminal, is_self)."""
    t = (title or "").lower()
    c = (app_class or "").lower()
    blob = f"{t} {c}"

    if "prompt4me-overlay" in blob or "prompt4me pill" in blob or "prompt4me floating" in blob:
        return "generic", False, True

    # Check terminal app_class FIRST so usernames like "antigravity@devbox" in xterm classify as terminal!
    if any(tok in c for tok in _TERMINAL_TOKENS) and not any(b in c for b in ("chrome", "chromium", "firefox", "electron", "code", "cursor")):
        return "terminal", True, False

    if "antigravity" in blob and "prompt4me —" not in t:
        return "antigravity", False, False
    if "chatgpt" in blob or "openai" in t:
        return "chatgpt", False, False
    if "claude" in blob or "anthropic" in t:
        return "claude", False, False

    if re.search(r"\b(xterm|alacritty|kitty|iterm2?|tmux|bash|zsh|terminal)\b", t):
        if not any(b in c for b in ("chrome", "chromium", "firefox", "electron", "code", "cursor")):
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
    # Example: WM_CLASS(STRING) = "xterm", "XTerm"
    matches = re.findall(r'"([^"]+)"', raw or "")
    if matches:
        return matches[-1]
    return ""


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
        ps = (
            "Add-Type @'\n"
            "using System; using System.Runtime.InteropServices; using System.Text;\n"
            "public class WinInfo {\n"
            "  [DllImport(\"user32.dll\")] public static extern IntPtr GetForegroundWindow();\n"
            "  [DllImport(\"user32.dll\", CharSet=CharSet.Auto)] public static extern int GetWindowText(IntPtr hWnd, StringBuilder s, int n);\n"
            "}\n'@; "
            "$h=[WinInfo]::GetForegroundWindow(); "
            "$sb=New-Object System.Text.StringBuilder 512; "
            "[void][WinInfo]::GetWindowText($h,$sb,512); "
            'Write-Output "$h|||$($sb.ToString())"'
        )
        out = _run_cmd(["powershell", "-NoProfile", "-Command", ps], timeout=2.0)
        if not out or "|||" not in out:
            return None
        wid, title = out.split("|||", 1)
        surface, is_term, is_self = classify_surface(title.strip(), "")
        return ActiveWindow(
            window_id=wid.strip(),
            title=title.strip(),
            app_class="",
            surface=surface,
            is_terminal=is_term,
            is_self=is_self,
        )

    return None
