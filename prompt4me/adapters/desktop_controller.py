"""DesktopController: preemptible multi-tier orchestration, watchers, snooze, undo & safe injection."""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from typing import Awaitable, Callable

from ..schemas import ChatMessage, PredictRequest, PredictResponse, SurfaceType
from .agent_watcher import AgentSessionWatcher
from .antigravity_watcher import AntigravityTranscriptWatcher
from .os_caret import AnchorRect, get_prompt_anchor
from .os_clipboard import ClipboardWatcher
from .os_injector import InjectionResult, inject_text_into_window, undo_injection
from .os_window import ActiveWindow, get_active_window, is_sensitive_window, is_shell_chrome
from .tmux_watcher import TmuxPaneWatcher, capture_tmux_pane


class DesktopController:
    def __init__(
        self,
        *,
        run_prediction: Callable[[PredictRequest], Awaitable[PredictResponse]],
        run_instant_prediction: Callable[..., PredictResponse] | None = None,
        record_feedback: Callable[..., dict],
        broadcast: Callable[[str, dict], Awaitable[None]],
        on_web_sync: Callable[[str], dict] | None = None,
        cancel_llm: Callable[[], None] | None = None,
    ) -> None:
        self._run_prediction = run_prediction
        self._run_instant_prediction = run_instant_prediction
        self._record_feedback = record_feedback
        self._broadcast = broadcast
        self._on_web_sync = on_web_sync
        self._cancel_llm = cancel_llm

        self.clipboard_watcher = ClipboardWatcher(poll_interval=0.12)
        self.tmux_watcher = TmuxPaneWatcher(poll_interval=0.25, settle_polls=2)
        self.antigravity_watcher = AntigravityTranscriptWatcher(poll_interval=0.25)
        self.agent_watcher = AgentSessionWatcher(poll_interval=0.5)

        self._window_task: asyncio.Task | None = None
        self._inflight_task: asyncio.Task | None = None
        self._request_seq: int = 0
        self._running = False
        self.snoozed_until: float = 0.0

        self.active_window: ActiveWindow | None = None
        self.last_target_window: ActiveWindow | None = None
        self._last_anchor: AnchorRect | None = None
        self._last_antigravity_window: ActiveWindow | None = None
        self.window_threads: OrderedDict[str, list[ChatMessage]] = OrderedDict()
        self._max_threads = 32

        self.last_prediction: PredictResponse | None = None
        self.last_prediction_at: float = 0.0
        self._pred_by_id: OrderedDict[str, PredictResponse] = OrderedDict()
        self.last_injection: InjectionResult | None = None
        self._last_injected_text: str = ""
        self._last_injected_window: ActiveWindow | None = None
        self._last_injected_at: float = 0.0
        self._last_injected_pred: PredictResponse | None = None

    def _remember_prediction(self, pred: PredictResponse) -> None:
        if pred.prediction_id:
            self._pred_by_id[pred.prediction_id] = pred
            self._pred_by_id.move_to_end(pred.prediction_id)
            while len(self._pred_by_id) > 8:
                self._pred_by_id.popitem(last=False)

    @property
    def is_snoozed(self) -> bool:
        return self.snoozed_until > time.time()

    @property
    def request_seq(self) -> int:
        return self._request_seq

    def _cancel_inflight(self) -> None:
        self._request_seq += 1
        task = self._inflight_task
        self._inflight_task = None
        if task is not None and not task.done():
            task.cancel()
        if self._cancel_llm is not None:
            self._cancel_llm()

    def mark_clipboard_self_write(self, text: str) -> None:
        self.clipboard_watcher.mark_self_write(text)

    async def start(
        self,
        *,
        clipboard: bool = True,
        tmux: bool = True,
        antigravity_transcript: str | None = None,
        antigravity_enabled: bool = True,
        agent_logs: bool = True,
    ) -> None:
        self._running = True
        if not self._window_task or self._window_task.done():
            self._window_task = asyncio.create_task(self._poll_active_window())
        await self.configure(
            clipboard=clipboard,
            tmux=tmux,
            antigravity_transcript=antigravity_transcript,
            antigravity_enabled=antigravity_enabled,
            agent_logs=agent_logs,
        )

    async def stop(self) -> None:
        self._running = False
        self._cancel_inflight()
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
        await self.agent_watcher.stop()

    async def configure(
        self,
        *,
        clipboard: bool | None = None,
        tmux: bool | None = None,
        antigravity_transcript: str | None = None,
        antigravity_enabled: bool | None = None,
        agent_logs: bool | None = None,
    ) -> dict:
        if clipboard is True:
            await self.clipboard_watcher.start(self._on_clipboard_change)
        elif clipboard is False:
            await self.clipboard_watcher.stop()

        if tmux is True:
            await self.tmux_watcher.start(
                self._on_tmux_output,
                should_emit=lambda: bool(
                    not self.is_snoozed
                    and self.last_target_window
                    and self.last_target_window.is_terminal
                ),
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

        if agent_logs is False:
            await self.agent_watcher.stop()
        elif agent_logs is True:
            await self.agent_watcher.start(
                on_assistant_turn=self._on_agent_assistant_turn,
                on_user_followup=self._on_agent_user_followup,
            )
        return self.status()

    async def set_snooze(self, minutes: int) -> dict:
        mins = max(0, int(minutes))
        if mins == 0:
            self.snoozed_until = 0.0
        else:
            self.snoozed_until = time.time() + mins * 60.0
            self._cancel_inflight()
        payload = {"snoozed_until": self.snoozed_until, "snoozed": self.is_snoozed, "minutes": mins}
        await self._broadcast("snooze_changed", payload)
        return payload

    async def _poll_active_window(self) -> None:
        while self._running:
            try:
                win = await asyncio.to_thread(get_active_window)
                if win and not win.is_self and not is_shell_chrome(win):
                    changed = (
                        self.last_target_window is None
                        or win.window_id != self.last_target_window.window_id
                        or win.title != self.last_target_window.title
                    )
                    window_switched = (
                        self.last_target_window is not None
                        and win.window_id != self.last_target_window.window_id
                    )
                    self.active_window = win
                    self.last_target_window = win
                    if win.surface == "antigravity":
                        self._last_antigravity_window = win
                    if window_switched:
                        # Preempt stale generation and hide bar on ANY window switch so it never lingers.
                        self._cancel_inflight()
                        if is_sensitive_window(win) or self.last_prediction is not None:
                            await self._broadcast("desktop_hide", {"reason": "window_switch", "window_id": win.window_id})
                    if changed:
                        anchor = await asyncio.to_thread(get_prompt_anchor, win)
                        self._last_anchor = anchor
                        payload = win.to_dict()
                        payload["anchor"] = anchor.to_dict() if anchor else None
                        await self._broadcast("active_window", payload)
            except asyncio.CancelledError:
                break
            except Exception:
                pass
            await asyncio.sleep(0.25)

    def _get_thread(self, key: str) -> list[ChatMessage]:
        thread = self.window_threads.get(key)
        if thread is None:
            thread = []
            self.window_threads[key] = thread
        self.window_threads.move_to_end(key)
        while len(self.window_threads) > self._max_threads:
            self.window_threads.popitem(last=False)
        return thread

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
        if self.is_snoozed or is_sensitive_window(win):
            return None

        def _window_stale() -> bool:
            return (
                require_same_window
                and win is not None
                and self.last_target_window is not None
                and self.last_target_window.window_id != win.window_id
            )

        if _window_stale():
            return None

        # Latest-wins preemption: cancel any older in-flight prediction immediately.
        self._cancel_inflight()
        seq = self._request_seq
        surface: SurfaceType = surface_override or (win.surface if win else "generic")
        win_id = win.window_id if win else None

        # Resolve active prompt/caret anchor rectangle so bar pops up RIGHT above the prompt.
        anchor: AnchorRect | None = await asyncio.to_thread(get_prompt_anchor, win) if win else None
        if anchor is not None:
            self._last_anchor = anchor
        anchor_dict = anchor.to_dict() if anchor else (self._last_anchor.to_dict() if self._last_anchor else None)

        # 1) Tier-0 Instant (<10ms) — arm the pill immediately before LLM even starts!
        tier0: PredictResponse | None = None
        if self._run_instant_prediction is not None:
            try:
                tier0 = self._run_instant_prediction(
                    PredictRequest(
                        surface=surface,
                        messages=messages,
                        mode="instant",
                        scope="desktop",
                        request_seq=seq,
                    ),
                    target_window_id=win_id,
                )
            except Exception:
                tier0 = None

        if tier0 is not None and seq == self._request_seq and not _window_stale():
            self.last_prediction = tier0
            self.last_prediction_at = time.time()
            self._remember_prediction(tier0)
            await self._broadcast(
                "desktop_draft",
                {
                    "source_event": source_event,
                    "scope": "desktop",
                    "request_seq": seq,
                    "tier": 0,
                    "final": False,
                    "target_window_id": win_id,
                    "target_window": win.to_dict() if win else None,
                    "anchor": anchor_dict,
                    "prediction": tier0.model_dump(),
                },
            )
        else:
            await self._broadcast(
                "desktop_predicting",
                {
                    "source_event": source_event,
                    "scope": "desktop",
                    "request_seq": seq,
                    "surface": surface,
                    "target_window": win.to_dict() if win else None,
                    "anchor": anchor_dict,
                },
            )

        # 2) Tier-1 KV-cached local LLM refinement (cancellable by newer context/window switch).
        async def _run_tier1() -> PredictResponse | None:
            pred = await self._run_prediction(
                PredictRequest(
                    surface=surface,
                    messages=messages,
                    mode="llm",
                    scope="desktop",
                    request_seq=seq,
                )
            )
            if seq != self._request_seq or _window_stale():
                return None
            pred = pred.model_copy(
                update={
                    "request_seq": seq,
                    "scope": "desktop",
                    "target_window_id": win_id,
                }
            )
            self.last_prediction = pred
            self.last_prediction_at = time.time()
            self._remember_prediction(pred)
            await self._broadcast(
                "desktop_prediction",
                {
                    "source_event": source_event,
                    "scope": "desktop",
                    "request_seq": seq,
                    "tier": 1 if pred.tier == "llm" else 0,
                    "final": True,
                    "target_window_id": win_id,
                    "target_window": win.to_dict() if win else None,
                    "anchor": anchor_dict,
                    "prediction": pred.model_dump(),
                },
            )
            return pred

        task = asyncio.create_task(_run_tier1())
        self._inflight_task = task
        try:
            res = await task
            return res or tier0
        except asyncio.CancelledError:
            return tier0
        except Exception:
            return tier0
        finally:
            if self._inflight_task is task:
                self._inflight_task = None

    async def _on_clipboard_change(self, text: str) -> None:
        if self.is_snoozed:
            return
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
        if is_sensitive_window(win):
            return
        key = win.thread_key() if win else "clipboard:global"
        thread = self._append_thread_msg(key, "assistant", text)
        await self._predict_for_window(
            win=win,
            messages=list(thread),
            source_event="clipboard",
            require_same_window=True,
        )

    async def _on_tmux_output(self, output: str) -> None:
        if self.is_snoozed or not (self.last_target_window and self.last_target_window.is_terminal):
            return
        win = self.last_target_window
        key = win.thread_key() if win else "terminal:tmux"
        thread = self._append_thread_msg(key, "assistant", output)
        await self._predict_for_window(
            win=win,
            messages=list(thread),
            surface_override="terminal",
            source_event="tmux",
            require_same_window=True,
        )

    async def _on_antigravity_messages(self, messages: list[ChatMessage]) -> None:
        if self.is_snoozed:
            return
        # Route Antigravity updates only to the tracked Antigravity window, never Slack/etc.
        target = self._last_antigravity_window or (
            self.last_target_window if self.last_target_window and self.last_target_window.surface == "antigravity" else None
        )
        await self._predict_for_window(
            win=target,
            messages=messages,
            surface_override="antigravity",
            source_event="antigravity_transcript",
            require_same_window=False,
        )

    async def _on_agent_assistant_turn(self, source: str, messages: list[ChatMessage]) -> None:
        if self.is_snoozed:
            return
        win = self.last_target_window
        if is_sensitive_window(win):
            return
        surface: SurfaceType = "terminal" if (win and win.is_terminal) else ("claude" if source == "claude_code" else "terminal")
        await self._predict_for_window(
            win=win,
            messages=messages,
            surface_override=surface,
            source_event=f"agent_log:{source}",
            require_same_window=False,
        )

    async def _on_agent_user_followup(
        self,
        source: str,
        assistant_context: str,
        user_followup: str,
        turn_number: int,
        prior_user_prompt: str,
    ) -> None:
        if not assistant_context or not user_followup:
            return
        surface: SurfaceType = "claude" if source == "claude_code" else "terminal"
        try:
            await asyncio.to_thread(
                self._record_feedback,
                profile_id=None,
                surface=surface,
                action="manual",
                assistant_context=assistant_context,
                predicted_text="",
                final_text=user_followup,
                turn_number=turn_number,
                prior_user_prompt=prior_user_prompt,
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
        if pred is None:
            raise ValueError("Prediction paused or superseded.")
        return pred

    async def capture_now(self) -> PredictResponse:
        if self.is_snoozed:
            raise ValueError("prompt4me is snoozed. Unmute to predict.")
        win = self.last_target_window
        if win and win.surface == "antigravity":
            msgs = await asyncio.to_thread(self.antigravity_watcher.read_current_messages)
            if msgs:
                pred = await self._predict_for_window(
                    win=win,
                    messages=msgs,
                    surface_override="antigravity",
                    source_event="capture_antigravity",
                )
                if pred is not None:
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
            if pred is not None:
                return pred

        agent_latest = await asyncio.to_thread(self.agent_watcher.read_latest_messages)
        if agent_latest is not None:
            src, msgs = agent_latest
            surface: SurfaceType = "claude" if src == "claude_code" else "terminal"
            pred = await self._predict_for_window(
                win=win,
                messages=msgs,
                surface_override=surface,
                source_event=f"capture_{src}",
            )
            if pred is not None:
                return pred

        ag_msgs = await asyncio.to_thread(self.antigravity_watcher.read_current_messages)
        if ag_msgs:
            pred = await self._predict_for_window(
                win=win,
                messages=ag_msgs,
                surface_override="antigravity",
                source_event="capture_antigravity",
            )
            if pred is not None:
                return pred

        raise ValueError("Copy any AI reply, run a terminal command, or open Antigravity first.")

    async def dismiss(self) -> dict:
        self._cancel_inflight()
        pred = self.last_prediction
        self.last_prediction = None
        if pred is not None:
            asst = (pred.context.latest_assistant if pred.context else "") or ""
            prior = (pred.context.previous_user_prompt if pred.context else "") or ""
            turn_num = pred.context.next_turn_number if pred.context else 2
            await asyncio.to_thread(
                self._record_feedback,
                profile_id=pred.profile_id,
                surface=pred.surface,
                action="dismissed",
                assistant_context=asst,
                predicted_text=pred.primary,
                final_text="",
                turn_number=turn_num,
                prior_user_prompt=prior,
            )
        await self._broadcast("desktop_dismissed", {"request_seq": self._request_seq})
        return {"ok": True}

    async def accept(self, choice: str = "primary", custom_text: str = "", prediction_id: str = "") -> dict:
        pred = (self._pred_by_id.get(prediction_id) if prediction_id else None) or self.last_prediction
        if not pred and not custom_text.strip():
            return {"ok": False, "error": "No active prediction to inject."}
        # Cancel any in-flight Tier-1 refinement so it can never resurrect a consumed pill.
        self._cancel_inflight()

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

        if result.ok:
            self._last_injected_text = text
            self._last_injected_window = target
            self._last_injected_at = time.time()
            self._last_injected_pred = pred
            self.last_prediction = None

        if result.ok and pred:
            key = target.thread_key() if target else "clipboard:global"
            thread = self._get_thread(key)
            prior_users = [m.content for m in thread if m.role == "user"]
            turn_num = max(2, len(prior_users) + 1)
            prior_prompt = prior_users[-1] if prior_users else ""
            asst_ctx = (
                (pred.context.latest_assistant if pred.context and pred.context.latest_assistant else "")
                or (thread[-1].content if thread and thread[-1].role == "assistant" else "")
            )
            self._append_thread_msg(key, "user", text)

            await asyncio.to_thread(
                self._record_feedback,
                profile_id=pred.profile_id,
                surface=target.surface if target else pred.surface,
                action="accepted" if text == pred.primary else "accepted_edited",
                assistant_context=asst_ctx,
                predicted_text=pred.primary,
                final_text=text,
                turn_number=turn_num,
                prior_user_prompt=prior_prompt,
            )

        payload = {
            **result.to_dict(),
            "text": text,
            "choice": choice,
            "prediction_id": prediction_id or (pred.prediction_id if pred else ""),
            "can_undo": result.ok,
            "timestamp": time.time(),
        }
        await self._broadcast("injected", payload)
        return payload

    async def undo_last(self) -> dict:
        if not self._last_injected_text or (time.time() - self._last_injected_at) > 6.5:
            return {"ok": False, "error": "Undo window expired."}
        res = await asyncio.to_thread(undo_injection, self._last_injected_window, self._last_injected_text)
        restored_pred = self._last_injected_pred
        self._last_injected_text = ""
        self._last_injected_at = 0.0
        if res.ok and restored_pred is not None:
            self.last_prediction = restored_pred
            await self._broadcast(
                "desktop_prediction",
                {
                    "source_event": "undo",
                    "scope": "desktop",
                    "request_seq": self._request_seq,
                    "tier": 1 if restored_pred.tier == "llm" else 0,
                    "target_window_id": restored_pred.target_window_id,
                    "target_window": self._last_injected_window.to_dict() if self._last_injected_window else None,
                    "anchor": self._last_anchor.to_dict() if self._last_anchor else None,
                    "prediction": restored_pred.model_dump(),
                },
            )
        return res.to_dict()

    def status(self) -> dict:
        return {
            "running": self._running,
            "snoozed": self.is_snoozed,
            "snoozed_until": self.snoozed_until,
            "request_seq": self._request_seq,
            "active_window": self.last_target_window.to_dict() if self.last_target_window else None,
            "anchor": self._last_anchor.to_dict() if self._last_anchor else None,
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
                "agent_logs": {
                    "enabled": self.agent_watcher.enabled,
                    "paths": self.agent_watcher.tracked_paths,
                    "last_event_at": self.agent_watcher.last_event_at,
                },
            },
            "last_prediction": self.last_prediction.model_dump() if self.last_prediction else None,
            "last_prediction_at": self.last_prediction_at,
            "last_injection": self.last_injection.to_dict() if self.last_injection else None,
        }
