"""DesktopController: orchestrates OS window tracking, watchers, rolling per-window memory, and text injection."""

from __future__ import annotations

import asyncio
import time
from typing import Awaitable, Callable

from ..schemas import ChatMessage, PredictRequest, PredictResponse, SurfaceType
from .antigravity_watcher import AntigravityTranscriptWatcher
from .os_clipboard import ClipboardWatcher
from .os_injector import InjectionResult, inject_text_into_window
from .os_window import ActiveWindow, get_active_window
from .tmux_watcher import TmuxPaneWatcher, capture_tmux_pane


class DesktopController:
    def __init__(
        self,
        *,
        run_prediction: Callable[[PredictRequest], Awaitable[PredictResponse]],
        record_feedback: Callable[..., dict],
        broadcast: Callable[[str, dict], Awaitable[None]],
        on_web_sync: Callable[[str], dict] | None = None,
    ) -> None:
        self._run_prediction = run_prediction
        self._record_feedback = record_feedback
        self._broadcast = broadcast
        self._on_web_sync = on_web_sync

        self.clipboard_watcher = ClipboardWatcher(poll_interval=0.30)
        self.tmux_watcher = TmuxPaneWatcher(poll_interval=0.60)
        self.antigravity_watcher = AntigravityTranscriptWatcher(poll_interval=0.50)

        self._window_task: asyncio.Task | None = None
        self._running = False
        self.active_window: ActiveWindow | None = None
        self.last_target_window: ActiveWindow | None = None
        self.window_threads: dict[str, list[ChatMessage]] = {}
        self.last_prediction: PredictResponse | None = None
        self.last_prediction_at: float = 0.0
        self.last_injection: InjectionResult | None = None
        self._predict_lock = asyncio.Lock()

    async def start(
        self,
        *,
        clipboard: bool = True,
        tmux: bool = True,
        antigravity_transcript: str | None = None,
    ) -> None:
        self._running = True
        if not self._window_task or self._window_task.done():
            self._window_task = asyncio.create_task(self._poll_active_window())
        await self.configure(
            clipboard=clipboard,
            tmux=tmux,
            antigravity_transcript=antigravity_transcript,
        )

    async def stop(self) -> None:
        self._running = False
        if self._window_task:
            self._window_task.cancel()
            try:
                await self._window_task
            except (asyncio.CancelledError, Exception):
                pass
            self._window_task = None
        await self.clipboard_watcher.stop()
        await self.tmux_watcher.stop()
        await self.antigravity_watcher.stop()

    async def configure(
        self,
        *,
        clipboard: bool | None = None,
        tmux: bool | None = None,
        antigravity_transcript: str | None = None,
        antigravity_enabled: bool | None = None,
    ) -> dict:
        if clipboard is True:
            await self.clipboard_watcher.start(self._on_clipboard_change)
        elif clipboard is False:
            await self.clipboard_watcher.stop()

        if tmux is True:
            await self.tmux_watcher.start(
                self._on_tmux_output,
                should_emit=lambda: bool(self.last_target_window and self.last_target_window.is_terminal),
            )
        elif tmux is False:
            await self.tmux_watcher.stop()

        if antigravity_enabled is False:
            await self.antigravity_watcher.stop()
        elif antigravity_transcript is not None or antigravity_enabled is True:
            await self.antigravity_watcher.stop()
            await self.antigravity_watcher.start(
                self._on_antigravity_messages,
                transcript_path=antigravity_transcript,
            )
        return self.status()

    async def _poll_active_window(self) -> None:
        while self._running:
            try:
                win = await asyncio.to_thread(get_active_window)
                if win and not win.is_self:
                    changed = (
                        self.last_target_window is None
                        or win.window_id != self.last_target_window.window_id
                        or win.title != self.last_target_window.title
                    )
                    self.active_window = win
                    self.last_target_window = win
                    if changed:
                        await self._broadcast("active_window", win.to_dict())
            except asyncio.CancelledError:
                break
            except Exception:
                pass
            await asyncio.sleep(0.25)

    def _get_thread(self, key: str) -> list[ChatMessage]:
        return self.window_threads.setdefault(key, [])

    def _append_thread_msg(self, key: str, role: str, content: str) -> list[ChatMessage]:
        thread = self._get_thread(key)
        clean = (content or "").strip()
        if clean:
            if not (thread and thread[-1].role == role and thread[-1].content == clean):
                thread.append(ChatMessage(role=role, content=clean[:1800]))  # type: ignore[arg-type]
                if len(thread) > 40:
                    del thread[1 : len(thread) - 39]
        return thread

    async def _predict_for_window(
        self,
        *,
        win: ActiveWindow | None,
        messages: list[ChatMessage],
        surface_override: SurfaceType | None = None,
        source_event: str = "manual",
        require_same_window: bool = False,
    ) -> PredictResponse | None:
        def _window_stale() -> bool:
            return (
                require_same_window
                and win is not None
                and self.last_target_window is not None
                and self.last_target_window.window_id != win.window_id
            )

        surface: SurfaceType = surface_override or (win.surface if win else "generic")
        async with self._predict_lock:
            if _window_stale():
                return None
            await self._broadcast(
                "desktop_predicting",
                {
                    "source_event": source_event,
                    "surface": surface,
                    "target_window": win.to_dict() if win else None,
                },
            )
            pred = await self._run_prediction(PredictRequest(surface=surface, messages=messages))
            if _window_stale():
                return None
            self.last_prediction = pred
            self.last_prediction_at = time.time()
            await self._broadcast(
                "desktop_prediction",
                {
                    "source_event": source_event,
                    "target_window": win.to_dict() if win else None,
                    "prediction": pred.model_dump(),
                },
            )
            return pred

    async def _on_clipboard_change(self, text: str) -> None:
        clean = (text or "").strip()
        if clean.startswith("PROMPT4ME_WEB_SYNC_V1:") and self._on_web_sync:
            try:
                res = await asyncio.to_thread(self._on_web_sync, clean)
                if "updated_voice" in res and hasattr(res["updated_voice"], "model_dump"):
                    res = {**res, "updated_voice": res["updated_voice"].model_dump()}
                await self._broadcast("web_sync_imported", res)
            except Exception as exc:
                await self._broadcast("web_sync_error", {"error": str(exc)})
            return

        win = self.last_target_window
        key = win.thread_key() if win else "clipboard:global"
        thread = self._append_thread_msg(key, "assistant", text)
        try:
            await self._predict_for_window(
                win=win,
                messages=list(thread),
                source_event="clipboard",
                require_same_window=True,
            )
        except Exception:
            pass

    async def _on_tmux_output(self, output: str) -> None:
        if not (self.last_target_window and self.last_target_window.is_terminal):
            return
        win = self.last_target_window
        key = win.thread_key() if win else "terminal:tmux"
        thread = self._append_thread_msg(key, "assistant", output)
        try:
            await self._predict_for_window(
                win=win,
                messages=list(thread),
                surface_override="terminal",
                source_event="tmux",
                require_same_window=True,
            )
        except Exception:
            pass

    async def _on_antigravity_messages(self, messages: list[ChatMessage]) -> None:
        win = self.last_target_window
        target = win if (win and win.surface == "antigravity") else win
        try:
            await self._predict_for_window(
                win=target,
                messages=messages,
                surface_override="antigravity",
                source_event="antigravity_transcript",
            )
        except Exception:
            pass

    async def ingest_terminal(self, command: str = "", output: str = "", cwd: str = "") -> PredictResponse:
        win = self.last_target_window
        key = win.thread_key() if win else "terminal:shell"
        if command.strip():
            self._append_thread_msg(key, "user", command.strip())
        content = output.strip()
        if not content:
            content = await asyncio.to_thread(capture_tmux_pane)
        if not content and cwd:
            content = f"Shell prompt at {cwd}"
        thread = self._append_thread_msg(key, "assistant", content or "Ready at shell prompt.")
        pred = await self._predict_for_window(
            win=win,
            messages=list(thread),
            surface_override="terminal",
            source_event="terminal_hook",
        )
        assert pred is not None
        return pred

    async def capture_now(self) -> PredictResponse:
        win = self.last_target_window
        if win and win.surface == "antigravity":
            msgs = self.antigravity_watcher.read_current_messages()
            if msgs:
                pred = await self._predict_for_window(
                    win=win,
                    messages=msgs,
                    surface_override="antigravity",
                    source_event="capture_antigravity",
                )
                assert pred is not None
                return pred
        if win and win.is_terminal:
            pane = await asyncio.to_thread(capture_tmux_pane)
            if pane:
                return await self.ingest_terminal(output=pane)

        from .os_clipboard import read_clipboard

        clip = (await asyncio.to_thread(read_clipboard)).strip()
        if clip:
            key = win.thread_key() if win else "clipboard:global"
            thread = self._append_thread_msg(key, "assistant", clip)
            pred = await self._predict_for_window(win=win, messages=list(thread), source_event="capture_clipboard")
            assert pred is not None
            return pred

        raise ValueError("No context available to capture. Copy an AI reply, run a terminal command, or open an Antigravity thread.")

    async def accept(self, choice: str = "primary", custom_text: str = "") -> dict:
        if not self.last_prediction and not custom_text.strip():
            return {"ok": False, "error": "No active prediction to inject."}

        pred = self.last_prediction
        if custom_text.strip():
            text = custom_text.strip()
        elif pred and choice == "alt_0" and len(pred.alternates) >= 1:
            text = pred.alternates[0]
        elif pred and choice == "alt_1" and len(pred.alternates) >= 2:
            text = pred.alternates[1]
        elif pred:
            text = pred.primary
        else:
            text = ""

        target = self.last_target_window
        if target and target.is_terminal:
            self.tmux_watcher.mark_self_injection(text)
        result = await asyncio.to_thread(
            inject_text_into_window,
            text,
            target,
            mark_self_write=self.clipboard_watcher.mark_self_write,
            restore_clipboard=True,
        )
        self.last_injection = result

        if result.ok and pred:
            key = target.thread_key() if target else "clipboard:global"
            thread = self._get_thread(key)
            prior_users = [m.content for m in thread if m.role == "user"]
            turn_num = max(2, len(prior_users) + 1)
            prior_prompt = prior_users[-1] if prior_users else ""
            self._append_thread_msg(key, "user", text)

            self._record_feedback(
                profile_id=pred.profile_id,
                surface=target.surface if target else pred.surface,
                action="accepted" if text == pred.primary else "accepted_edited",
                assistant_context=pred.context.latest_assistant if hasattr(pred.context, "latest_assistant") else (thread[-2].content if len(thread) >= 2 and thread[-2].role == "assistant" else ""),
                predicted_text=pred.primary,
                final_text=text,
                turn_number=turn_num,
                prior_user_prompt=prior_prompt,
            )

        payload = {
            **result.to_dict(),
            "text": text,
            "choice": choice,
            "timestamp": time.time(),
        }
        await self._broadcast("injected", payload)
        return payload

    def status(self) -> dict:
        return {
            "running": self._running,
            "active_window": self.last_target_window.to_dict() if self.last_target_window else None,
            "watchers": {
                "clipboard": {
                    "enabled": self.clipboard_watcher.enabled,
                    "last_event_at": self.clipboard_watcher.last_event_at,
                },
                "tmux": {
                    "enabled": self.tmux_watcher.enabled,
                    "last_event_at": self.tmux_watcher.last_event_at,
                },
                "antigravity": {
                    "enabled": self.antigravity_watcher.enabled,
                    "path": str(self.antigravity_watcher.transcript_path) if self.antigravity_watcher.transcript_path else None,
                    "last_event_at": self.antigravity_watcher.last_event_at,
                },
            },
            "last_prediction": self.last_prediction.model_dump() if self.last_prediction else None,
            "last_prediction_at": self.last_prediction_at,
            "last_injection": self.last_injection.to_dict() if self.last_injection else None,
        }
