"""Mocked Win32 SendInput / clipboard / terminal Unicode injector regression tests."""

from __future__ import annotations

import ctypes

from prompt4me.adapters import os_injector
from prompt4me.adapters.os_window import ActiveWindow

_VK_RETURN = 0x0D
_VK_MENU = 0x12
_VK_LMENU = 0xA4
_VK_RMENU = 0xA5
_VK_LWIN = 0x5B
_VK_RWIN = 0x5C
_KEYEVENTF_UNICODE = 0x0004


class _FakeUser32:
    def __init__(self, *, held_vks: set[int] | None = None, open_failures: int = 0, set_data_ok: bool = True):
        self.held_vks = set(held_vks or ())
        self.open_failures = open_failures
        self.open_attempts = 0
        self.set_data_ok = set_data_ok
        self.sent_inputs: list[os_injector.WIN_INPUT] = []
        self.clipboard_closed = False

    def GetForegroundWindow(self):
        return 1234

    def IsIconic(self, _hwnd):
        return 0

    def ShowWindow(self, _hwnd, _cmd):
        return 1

    def GetWindowThreadProcessId(self, _hwnd, _pid):
        return 1

    def AttachThreadInput(self, _a, _b, _attach):
        return 1

    def BringWindowToTop(self, _hwnd):
        return 1

    def SetForegroundWindow(self, _hwnd):
        return 1

    def GetAsyncKeyState(self, vk):
        return -32768 if vk in self.held_vks else 0

    def MapVirtualKeyW(self, vk, _mode):
        return vk & 0xFF

    def SendInput(self, count, arr_ptr, _cb_size):
        arr = ctypes.cast(arr_ptr, ctypes.POINTER(os_injector.WIN_INPUT * count)).contents
        self.sent_inputs.extend(os_injector.WIN_INPUT.from_buffer_copy(item) for item in arr)
        return count

    def OpenClipboard(self, _hwnd):
        self.open_attempts += 1
        if self.open_attempts <= self.open_failures:
            return 0
        return 1

    def EmptyClipboard(self):
        return 1

    def SetClipboardData(self, _fmt, _hmem):
        return 999 if self.set_data_ok else 0

    def CloseClipboard(self):
        self.clipboard_closed = True
        return 1


class _FakeKernel32:
    def __init__(self):
        self.freed: list[int] = []
        self._buf = ctypes.create_string_buffer(4096)

    def GetCurrentThreadId(self):
        return 1

    def GlobalAlloc(self, _flags, _size):
        return 42

    def GlobalLock(self, _hmem):
        return ctypes.addressof(self._buf)

    def GlobalUnlock(self, _hmem):
        return 1

    def GlobalFree(self, hmem):
        self.freed.append(hmem)
        return 0


def test_win_input_struct_size():
    expected = 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28
    assert ctypes.sizeof(os_injector.WIN_INPUT) == expected


def test_smart_modifier_release_never_sends_blind_alt_or_win():
    # Case 1: Nothing held -> zero SendInput calls (never triggers Windows Alt-menu!)
    u_none = _FakeUser32(held_vks=set())
    os_injector._win_release_held_modifiers(u_none)
    assert u_none.sent_inputs == []

    # Case 2: Only Shift held -> releases ONLY Shift, never VK_MENU / VK_LWIN
    u_shift = _FakeUser32(held_vks={os_injector._VK_LSHIFT})
    os_injector._win_release_held_modifiers(u_shift)
    vks = [inp.u.ki.wVk for inp in u_shift.sent_inputs]
    assert vks == [os_injector._VK_LSHIFT]
    for forbidden in (_VK_MENU, _VK_LMENU, _VK_RMENU, _VK_LWIN, _VK_RWIN):
        assert forbidden not in vks


def test_open_clipboard_retry_and_global_free_on_failure():
    # Succeeds after 2 transient OpenClipboard failures
    u_retry = _FakeUser32(open_failures=2, set_data_ok=True)
    k_retry = _FakeKernel32()
    assert os_injector._win_write_clipboard("hello", user32=u_retry, kernel32=k_retry) is True
    assert u_retry.open_attempts == 3
    assert u_retry.clipboard_closed is True
    assert k_retry.freed == []  # OS owns memory on success

    # Frees allocated block when OpenClipboard exhausts retries
    u_fail = _FakeUser32(open_failures=99, set_data_ok=True)
    k_fail = _FakeKernel32()
    assert os_injector._win_write_clipboard("hello", user32=u_fail, kernel32=k_fail) is False
    assert k_fail.freed == [42]

    # Frees allocated block when SetClipboardData returns NULL
    u_set_fail = _FakeUser32(open_failures=0, set_data_ok=False)
    k_set_fail = _FakeKernel32()
    assert os_injector._win_write_clipboard("hello", user32=u_set_fail, kernel32=k_set_fail) is False
    assert k_set_fail.freed == [42]
    assert u_set_fail.clipboard_closed is True


def test_windows_terminal_unicode_path_skips_clipboard_and_never_sends_enter(monkeypatch):
    u = _FakeUser32()
    k = _FakeKernel32()
    monkeypatch.setattr(os_injector.platform, "system", lambda: "Windows")
    monkeypatch.setattr(os_injector, "_ensure_win_inj_apis", lambda: (u, k))

    target = ActiveWindow(
        window_id="1234",
        title="PowerShell",
        app_class="WindowsTerminal",
        surface="terminal",
        is_terminal=True,
    )
    res = os_injector.inject_text_into_window("pytest -vv\nrm -rf /", target)
    assert res.ok is True
    assert res.method == "win_unicode"
    # Clipboard untouched!
    assert u.open_attempts == 0
    # Every event uses KEYEVENTF_UNICODE and NEVER sends VK_RETURN
    assert all(inp.u.ki.dwFlags & _KEYEVENTF_UNICODE for inp in u.sent_inputs)
    assert all(inp.u.ki.wVk != _VK_RETURN for inp in u.sent_inputs)
    # Reconstructed UTF-16LE chars contain zero CR/LF
    down_units = [inp.u.ki.wScan for inp in u.sent_inputs if not (inp.u.ki.dwFlags & os_injector._KEYEVENTF_KEYUP)]
    typed = b"".join(u16.to_bytes(2, "little") for u16 in down_units).decode("utf-16-le")
    assert "\n" not in typed and "\r" not in typed
    assert typed == "pytest -vv rm -rf /"


def test_windows_gui_ctrl_v_never_sends_enter(monkeypatch):
    u = _FakeUser32()
    k = _FakeKernel32()
    monkeypatch.setattr(os_injector.platform, "system", lambda: "Windows")
    monkeypatch.setattr(os_injector, "_ensure_win_inj_apis", lambda: (u, k))
    monkeypatch.setattr(os_injector, "_win_read_clipboard", lambda: "")

    target = ActiveWindow(
        window_id="1234",
        title="ChatGPT - Google Chrome",
        app_class="chrome",
        surface="chatgpt",
        is_terminal=False,
    )
    res = os_injector.inject_text_into_window("keep it flat", target, restore_clipboard=False)
    assert res.ok is True
    assert res.method == "win_ctrl_v"
    vks = [inp.u.ki.wVk for inp in u.sent_inputs]
    assert _VK_RETURN not in vks
    assert os_injector._VK_CONTROL in vks
    assert os_injector._VK_V in vks
