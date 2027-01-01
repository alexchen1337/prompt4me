"""Cross-platform active prompt / caret bounding-rect detector.

Positions the floating prompt4me bar directly above the user's active composer
or text caret across Windows 11 (GetGUIThreadInfo + UIAutomationClient + smart
window fallback), macOS (AXFocusedUIElement + window bounds), and Linux X11
(xdotool window geometry + cursor-inside-composer heuristic).
"""

from __future__ import annotations

import atexit
import ctypes
import os
import platform
import re
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Literal

from .os_window import ActiveWindow

AnchorKind = Literal["caret", "focused_input", "window_composer"]


@dataclass(frozen=True)
class AnchorRect:
    x: int
    y: int
    width: int
    height: int
    kind: AnchorKind
    window_x: int
    window_y: int
    window_w: int
    window_h: int
    physical_pixels: bool = False
    dpi_scale: float = 1.0

    def to_dict(self) -> dict:
        return {
            "x": int(self.x),
            "y": int(self.y),
            "width": int(self.width),
            "height": int(self.height),
            "kind": self.kind,
            "window_x": int(self.window_x),
            "window_y": int(self.window_y),
            "window_w": int(self.window_w),
            "window_h": int(self.window_h),
            "physical_pixels": bool(self.physical_pixels),
            "dpi_scale": round(float(self.dpi_scale), 3),
        }


def compute_window_composer_anchor(
    *,
    win_x: int,
    win_y: int,
    win_w: int,
    win_h: int,
    is_terminal: bool = False,
    physical_pixels: bool = False,
    dpi_scale: float = 1.0,
) -> AnchorRect:
    """Compute a smart prompt-box anchor centered in the lower composer region of a window."""
    safe_w = max(240, int(win_w))
    safe_h = max(180, int(win_h))
    scale = max(1.0, float(dpi_scale)) if physical_pixels else 1.0
    comp_w = min(int(round(680 * scale)), max(int(round(320 * scale)), int(safe_w * 0.72)))
    comp_x = int(win_x) + (safe_w - comp_w) // 2
    bottom_offset = int(round((84 if is_terminal else 134) * scale))
    comp_y = int(win_y) + max(int(round(48 * scale)), safe_h - bottom_offset)
    return AnchorRect(
        x=comp_x,
        y=comp_y,
        width=comp_w,
        height=int(round(56 * scale)),
        kind="window_composer",
        window_x=int(win_x),
        window_y=int(win_y),
        window_w=safe_w,
        window_h=safe_h,
        physical_pixels=physical_pixels,
        dpi_scale=dpi_scale,
    )


def _rect_inside_window(rx: int, ry: int, rw: int, rh: int, wx: int, wy: int, ww: int, wh: int) -> bool:
    if ww <= 0 or wh <= 0:
        return False
    return (
        rx >= wx - 24
        and ry >= wy - 24
        and rx + rw <= wx + ww + 24
        and ry + rh <= wy + wh + 24
    )


# ---------------------------------------------------------------------------
# Linux X11 (xdotool)
# ---------------------------------------------------------------------------

def parse_xdotool_shell_kv(raw: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for line in (raw or "").splitlines():
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip().upper()
        v = v.strip()
        if re.fullmatch(r"-?\d+", v):
            out[k] = int(v)
    return out


def _run_cmd(cmd: list[str], timeout: float = 0.6) -> str:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        return (proc.stdout or "").strip() if proc.returncode == 0 else ""
    except Exception:
        return ""


def _linux_anchor(win: ActiveWindow) -> AnchorRect | None:
    wid = str(win.window_id or "").strip()
    if not wid.isdigit():
        return None
    geom = parse_xdotool_shell_kv(_run_cmd(["xdotool", "getwindowgeometry", "--shell", wid], timeout=0.45))
    wx = geom.get("X")
    wy = geom.get("Y")
    ww = geom.get("WIDTH")
    wh = geom.get("HEIGHT")
    if wx is None or wy is None or not ww or not wh:
        return None

    # If mouse pointer sits inside the lower 55% composer band, hug just above it.
    mloc = parse_xdotool_shell_kv(_run_cmd(["xdotool", "getmouselocation", "--shell"], timeout=0.3))
    mx = mloc.get("X")
    my = mloc.get("Y")
    default_anchor = compute_window_composer_anchor(
        win_x=wx,
        win_y=wy,
        win_w=ww,
        win_h=wh,
        is_terminal=win.is_terminal,
        physical_pixels=False,
        dpi_scale=1.0,
    )
    if mx is not None and my is not None:
        if (
            wx <= mx <= wx + ww
            and wy + int(wh * 0.45) <= my <= wy + wh - 18
        ):
            y_limit = wy + wh - (84 if win.is_terminal else 134)
            comp_y = min(max(wy + 48, my - 26), max(wy + 48, y_limit))
            return AnchorRect(
                x=default_anchor.x,
                y=comp_y,
                width=default_anchor.width,
                height=52,
                kind="focused_input",
                window_x=wx,
                window_y=wy,
                window_w=ww,
                window_h=wh,
                physical_pixels=False,
                dpi_scale=1.0,
            )
    return default_anchor


# ---------------------------------------------------------------------------
# macOS (Accessibility via osascript)
# ---------------------------------------------------------------------------

def _darwin_anchor(win: ActiveWindow) -> AnchorRect | None:
    app_name = (win.app_class or win.window_id or "").replace("\\", "\\\\").replace('"', '\\"')
    if not app_name:
        return None
    script = (
        'tell application "System Events"\n'
        f'  tell process "{app_name}"\n'
        '    set wp to position of front window\n'
        '    set ws to size of front window\n'
        '    set fx to -1\n'
        '    set fy to -1\n'
        '    set fw to -1\n'
        '    set fh to -1\n'
        '    try\n'
        '      set fe to value of attribute "AXFocusedUIElement"\n'
        '      set fp to value of attribute "AXPosition" of fe\n'
        '      set fs to value of attribute "AXSize" of fe\n'
        '      set fx to item 1 of fp\n'
        '      set fy to item 2 of fp\n'
        '      set fw to item 1 of fs\n'
        '      set fh to item 2 of fs\n'
        '    end try\n'
        '    return (item 1 of wp) & "," & (item 2 of wp) & "," & (item 1 of ws) & "," & (item 2 of ws) & "," & fx & "," & fy & "," & fw & "," & fh\n'
        '  end tell\n'
        'end tell'
    )
    raw = _run_cmd(["osascript", "-e", script], timeout=0.9)
    if not raw:
        return None
    nums = [int(float(p.strip())) for p in raw.split(",") if re.fullmatch(r"-?\d+(?:\.\d+)?", p.strip())]
    if len(nums) < 4:
        return None
    wx, wy, ww, wh = nums[:4]
    if len(nums) >= 8:
        fx, fy, fw, fh = nums[4:8]
        if fw >= 80 and 18 <= fh <= 280 and _rect_inside_window(fx, fy, fw, fh, wx, wy, ww, wh):
            return AnchorRect(
                x=fx, y=fy, width=fw, height=fh, kind="focused_input",
                window_x=wx, window_y=wy, window_w=ww, window_h=wh,
                physical_pixels=False, dpi_scale=1.0,
            )
    return compute_window_composer_anchor(
        win_x=wx, win_y=wy, win_w=ww, win_h=wh, is_terminal=win.is_terminal,
    )


# ---------------------------------------------------------------------------
# Windows 11 (GetGUIThreadInfo caret + persistent UIAutomationClient + fallback)
# ---------------------------------------------------------------------------

class _WIN_RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_int32),
        ("top", ctypes.c_int32),
        ("right", ctypes.c_int32),
        ("bottom", ctypes.c_int32),
    ]


class _WIN_POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_int32), ("y", ctypes.c_int32)]


class _WIN_GUITHREADINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint32),
        ("flags", ctypes.c_uint32),
        ("hwndActive", ctypes.c_void_p),
        ("hwndFocus", ctypes.c_void_p),
        ("hwndCapture", ctypes.c_void_p),
        ("hwndMenuOwner", ctypes.c_void_p),
        ("hwndMoveSize", ctypes.c_void_p),
        ("hwndCaret", ctypes.c_void_p),
        ("rcCaret", _WIN_RECT),
    ]


_UIA_LOCK = threading.Lock()
_UIA_PROC: subprocess.Popen | None = None

_WIN_DPI_LOCK = threading.Lock()
_WIN_DPI_CHECKED = False
_WIN_DPI_AWARE = False


def _ensure_win_dpi_awareness(user32) -> bool:
    """Enable Per-Monitor DPI awareness v2 on Windows and return actual awareness state."""
    global _WIN_DPI_CHECKED, _WIN_DPI_AWARE
    if _WIN_DPI_CHECKED:
        return _WIN_DPI_AWARE
    with _WIN_DPI_LOCK:
        if _WIN_DPI_CHECKED:
            return _WIN_DPI_AWARE
        try:
            fn_ctx = getattr(user32, "SetProcessDpiAwarenessContext", None)
            if fn_ctx is not None:
                fn_ctx.argtypes = [ctypes.c_void_p]
                fn_ctx.restype = ctypes.c_int
                # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 == -4
                fn_ctx(ctypes.c_void_p(-4))
        except Exception:
            pass
        try:
            shcore = ctypes.WinDLL("shcore", use_last_error=True)
            fn_sh = getattr(shcore, "SetProcessDpiAwareness", None)
            if fn_sh is not None:
                fn_sh.argtypes = [ctypes.c_int]
                fn_sh.restype = ctypes.c_long
                # PROCESS_PER_MONITOR_DPI_AWARE == 2
                fn_sh(2)
        except Exception:
            try:
                fn_old = getattr(user32, "SetProcessDPIAware", None)
                if fn_old is not None:
                    fn_old.argtypes = []
                    fn_old.restype = ctypes.c_int
                    fn_old()
            except Exception:
                pass

        aware = False
        try:
            get_ctx = getattr(user32, "GetThreadDpiAwarenessContext", None)
            from_ctx = getattr(user32, "GetAwarenessFromDpiAwarenessContext", None)
            if get_ctx is not None and from_ctx is not None:
                get_ctx.argtypes = []
                get_ctx.restype = ctypes.c_void_p
                from_ctx.argtypes = [ctypes.c_void_p]
                from_ctx.restype = ctypes.c_int
                aware = int(from_ctx(get_ctx()) or 0) != 0
            else:
                is_aware = getattr(user32, "IsProcessDPIAware", None)
                if is_aware is not None:
                    is_aware.argtypes = []
                    is_aware.restype = ctypes.c_int
                    aware = bool(is_aware())
        except Exception:
            try:
                is_aware = getattr(user32, "IsProcessDPIAware", None)
                if is_aware is not None:
                    is_aware.argtypes = []
                    is_aware.restype = ctypes.c_int
                    aware = bool(is_aware())
            except Exception:
                aware = False

        _WIN_DPI_AWARE = aware
        _WIN_DPI_CHECKED = True
        return aware


_UIA_PS_SCRIPT = r"""
$ErrorActionPreference = 'SilentlyContinue'
try {
  Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class P4mDpi {
  [DllImport("user32.dll")] public static extern bool SetProcessDpiAwarenessContext(IntPtr ctx);
  [DllImport("shcore.dll")] public static extern int SetProcessDpiAwareness(int awareness);
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
}
'@ | Out-Null
  if (-not [P4mDpi]::SetProcessDpiAwarenessContext([IntPtr](-4))) {
    try { [P4mDpi]::SetProcessDpiAwareness(2) | Out-Null } catch { [P4mDpi]::SetProcessDPIAware() | Out-Null }
  }
} catch {
  try { [P4mDpi]::SetProcessDpiAwareness(2) | Out-Null } catch { try { [P4mDpi]::SetProcessDPIAware() | Out-Null } catch {} }
}
Add-Type -AssemblyName UIAutomationClient | Out-Null
Add-Type -AssemblyName UIAutomationTypes | Out-Null
while (($line = [Console]::In.ReadLine()) -ne $null) {
  if ($line -eq 'QUIT') { break }
  try {
    $el = [System.Windows.Automation.AutomationElement]::FocusedElement
    if ($null -eq $el) { [Console]::Out.WriteLine('NONE'); [Console]::Out.Flush(); continue }
    $r = $el.Current.BoundingRectangle
    if ([double]::IsInfinity($r.Left) -or [double]::IsNaN($r.Left) -or $r.Width -le 0 -or $r.Height -le 0) {
      [Console]::Out.WriteLine('NONE')
    } else {
      $ct = $el.Current.ControlType.ProgrammaticName
      [Console]::Out.WriteLine(("{0},{1},{2},{3},{4}" -f [int]$r.Left,[int]$r.Top,[int]$r.Width,[int]$r.Height,$ct))
    }
  } catch {
    [Console]::Out.WriteLine('NONE')
  }
  [Console]::Out.Flush()
}
"""


def _kill_uia_helper() -> None:
    global _UIA_PROC
    proc = _UIA_PROC
    _UIA_PROC = None
    if proc is not None and proc.poll() is None:
        try:
            if proc.stdin:
                proc.stdin.write("QUIT\n")
                proc.stdin.flush()
        except Exception:
            pass
        try:
            proc.terminate()
        except Exception:
            pass


atexit.register(_kill_uia_helper)


def _query_windows_uia(timeout_s: float = 0.09) -> tuple[int, int, int, int, str] | None:
    global _UIA_PROC
    if os.name != "nt":
        return None
    with _UIA_LOCK:
        proc = _UIA_PROC
        if proc is None or proc.poll() is not None:
            try:
                proc = subprocess.Popen(
                    ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _UIA_PS_SCRIPT],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                _UIA_PROC = proc
            except Exception:
                return None

        result: list[str] = []

        def _roundtrip() -> None:
            try:
                if proc is None or not proc.stdin or not proc.stdout:
                    return
                proc.stdin.write("FOCUS\n")
                proc.stdin.flush()
                line = proc.stdout.readline()
                if line:
                    result.append(line.strip())
            except Exception:
                pass

        t = threading.Thread(target=_roundtrip, daemon=True)
        t.start()
        t.join(timeout=timeout_s)
        if not result:
            return None
        raw = result[0]
        if not raw or raw == "NONE":
            return None
        parts = raw.split(",", 4)
        if len(parts) < 4:
            return None
        try:
            return int(parts[0]), int(parts[1]), int(parts[2]), int(parts[3]), (parts[4] if len(parts) > 4 else "")
        except ValueError:
            return None


def _windows_anchor_from_apis(
    hwnd_int: int,
    *,
    is_terminal: bool,
    user32,
    uia_query=None,
    physical_pixels: bool = True,
) -> AnchorRect | None:
    """Testable Win32 anchor resolver (GetGUIThreadInfo caret -> UIA focused input -> window fallback)."""
    hwnd = ctypes.c_void_p(hwnd_int)
    try:
        is_iconic = getattr(user32, "IsIconic", None)
        if is_iconic is not None and is_iconic(hwnd):
            return None
    except Exception:
        pass
    wrect = _WIN_RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(wrect)):
        return None
    wx, wy = int(wrect.left), int(wrect.top)
    ww, wh = int(wrect.right - wrect.left), int(wrect.bottom - wrect.top)
    if wx <= -30000 or wy <= -30000 or ww < 120 or wh < 80:
        return None

    dpi = 96
    try:
        dpi_fn = getattr(user32, "GetDpiForWindow", None)
        if dpi_fn is not None:
            val = int(dpi_fn(hwnd) or 96)
            if val > 0:
                dpi = val
    except Exception:
        dpi = 96
    dpi_scale = dpi / 96.0

    # Tier 1: <0.5ms Win32 GetGUIThreadInfo caret rectangle
    try:
        pid = ctypes.c_uint32(0)
        tid = int(user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)) or 0)
        if tid:
            gui = _WIN_GUITHREADINFO()
            gui.cbSize = ctypes.sizeof(_WIN_GUITHREADINFO)
            if user32.GetGUIThreadInfo(tid, ctypes.byref(gui)) and gui.hwndCaret:
                ch = int(gui.rcCaret.bottom - gui.rcCaret.top)
                cw = int(gui.rcCaret.right - gui.rcCaret.left)
                if ch >= 8:
                    pt = _WIN_POINT(int(gui.rcCaret.left), int(gui.rcCaret.top))
                    if user32.ClientToScreen(ctypes.c_void_p(gui.hwndCaret), ctypes.byref(pt)):
                        cx, cy = int(pt.x), int(pt.y)
                        if _rect_inside_window(cx, cy, max(cw, 2), ch, wx, wy, ww, wh):
                            return AnchorRect(
                                x=cx,
                                y=cy,
                                width=max(cw, 2),
                                height=ch,
                                kind="caret",
                                window_x=wx,
                                window_y=wy,
                                window_w=ww,
                                window_h=wh,
                                physical_pixels=physical_pixels,
                                dpi_scale=dpi_scale,
                            )
    except Exception:
        pass

    # Tier 2: UIAutomationClient focused input bounding rect (Chrome/Electron/VS Code/Slack/WT)
    try:
        uia = (uia_query or _query_windows_uia)()
        if uia is not None:
            ux, uy, uw, uh, _ct = uia
            max_h = max(280, int(wh * 0.45))
            if uw >= 80 and 18 <= uh <= max_h and _rect_inside_window(ux, uy, uw, uh, wx, wy, ww, wh):
                return AnchorRect(
                    x=ux,
                    y=uy,
                    width=uw,
                    height=uh,
                    kind="focused_input",
                    window_x=wx,
                    window_y=wy,
                    window_w=ww,
                    window_h=wh,
                    physical_pixels=physical_pixels,
                    dpi_scale=dpi_scale,
                )
    except Exception:
        pass

    # Tier 3: Smart window composer fallback
    return compute_window_composer_anchor(
        win_x=wx,
        win_y=wy,
        win_w=ww,
        win_h=wh,
        is_terminal=is_terminal,
        physical_pixels=physical_pixels,
        dpi_scale=dpi_scale,
    )


def _windows_anchor(win: ActiveWindow) -> AnchorRect | None:
    if not str(win.window_id or "").isdigit():
        return None
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(_WIN_RECT)]
    user32.GetWindowRect.restype = ctypes.c_int
    user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    user32.GetWindowThreadProcessId.restype = ctypes.c_uint32
    user32.GetGUIThreadInfo.argtypes = [ctypes.c_uint32, ctypes.POINTER(_WIN_GUITHREADINFO)]
    user32.GetGUIThreadInfo.restype = ctypes.c_int
    user32.ClientToScreen.argtypes = [ctypes.c_void_p, ctypes.POINTER(_WIN_POINT)]
    user32.ClientToScreen.restype = ctypes.c_int
    try:
        user32.IsIconic.argtypes = [ctypes.c_void_p]
        user32.IsIconic.restype = ctypes.c_int
    except AttributeError:
        pass
    try:
        user32.GetDpiForWindow.argtypes = [ctypes.c_void_p]
        user32.GetDpiForWindow.restype = ctypes.c_uint32
    except AttributeError:
        pass
    is_dpi_aware = _ensure_win_dpi_awareness(user32)
    return _windows_anchor_from_apis(
        int(win.window_id),
        is_terminal=win.is_terminal,
        user32=user32,
        physical_pixels=is_dpi_aware,
    )


def get_prompt_anchor(win: ActiveWindow | None) -> AnchorRect | None:
    """Resolve the active prompt box or caret rectangle for `win` on Linux, macOS, or Windows."""
    if win is None or win.is_self or not win.window_id:
        return None
    sys_name = platform.system().lower()
    try:
        if sys_name == "windows":
            return _windows_anchor(win)
        if sys_name == "darwin":
            return _darwin_anchor(win)
        if sys_name == "linux":
            return _linux_anchor(win)
    except Exception:
        return None
    return None
