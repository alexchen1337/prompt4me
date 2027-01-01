"""Live zero-copy watcher for active Claude Code and OpenAI Codex CLI/App session logs.

Tails `~/.claude/projects/**/*.jsonl` (plus `CLAUDE_CONFIG_DIR/projects`) and
`~/.codex/sessions/**/*.jsonl` using lightweight `os.stat()` checks:
- When a new assistant turn lands, triggers `on_assistant_turn(source, messages)`.
- When a new secondary user follow-up lands after an assistant turn, triggers
  `on_user_followup(source, assistant_context, user_followup, turn_number, prior_user_prompt)`
  so prompt4me passively learns your writing voice over time without duplicates.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Awaitable, Callable

from ..personalization.importers import (
    _clean_text,
    _extract_block_text,
    _is_noise_user_turn,
    _strip_agent_noise,
)
from ..schemas import ChatMessage


def _dedupe_consecutive_msgs(msgs: list[ChatMessage]) -> list[ChatMessage]:
    out: list[ChatMessage] = []
    for m in msgs:
        if not m.content:
            continue
        if out and out[-1].role == m.role and out[-1].content == m.content:
            continue
        out.append(m)
    return out


def extract_claude_code_messages(raw_text: str) -> list[ChatMessage]:
    """Parse Claude Code session JSONL lines into ordered user/assistant ChatMessages."""
    msgs: list[ChatMessage] = []
    for line in (raw_text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        if obj.get("isSidechain") or obj.get("isMeta"):
            continue
        rec_type = str(obj.get("type") or "").lower()
        msg_obj = obj.get("message")
        if isinstance(msg_obj, dict):
            role = str(msg_obj.get("role") or rec_type).lower()
            content_raw = msg_obj.get("content")
        elif rec_type in ("user", "assistant"):
            role = rec_type
            content_raw = obj.get("content")
        else:
            continue
        if role not in ("user", "assistant"):
            continue
        extracted = _extract_block_text(content_raw if content_raw is not None else "", allow_types=("text",))
        if role == "user":
            if _is_noise_user_turn(extracted):
                continue
            extracted = _strip_agent_noise(extracted)
            if _is_noise_user_turn(extracted):
                continue
        text = _clean_text(extracted, limit=480)
        if text:
            msgs.append(ChatMessage(role=role, content=text))  # type: ignore[arg-type]
    return _dedupe_consecutive_msgs(msgs)


def extract_codex_messages(raw_text: str) -> list[ChatMessage]:
    """Parse Codex CLI/App rollout JSONL lines into ordered user/assistant ChatMessages."""
    msgs: list[ChatMessage] = []
    for line in (raw_text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        rec_type = str(obj.get("type") or "").lower()
        payload = obj.get("payload")
        if rec_type == "response_item" and isinstance(payload, dict):
            if str(payload.get("type") or "").lower() != "message":
                continue
            role = str(payload.get("role") or "").lower()
            if role not in ("user", "assistant"):
                continue
            extracted = _extract_block_text(payload.get("content") or "", allow_types=("text", "input_text", "output_text"))
        elif rec_type == "event_msg" and isinstance(payload, dict):
            ptype = str(payload.get("type") or "").lower()
            if ptype == "user_message":
                role = "user"
                extracted = str(payload.get("message") or "")
            elif ptype == "agent_message":
                role = "assistant"
                extracted = str(payload.get("message") or "")
            else:
                continue
        else:
            role = str(obj.get("role") or "").lower()
            if role not in ("user", "assistant"):
                continue
            extracted = _extract_block_text(obj.get("content") or obj.get("text") or "", allow_types=("text",))

        if role == "user":
            if _is_noise_user_turn(extracted):
                continue
            extracted = _strip_agent_noise(extracted)
            if _is_noise_user_turn(extracted):
                continue
        text = _clean_text(extracted, limit=480)
        if text:
            msgs.append(ChatMessage(role=role, content=text))  # type: ignore[arg-type]
    return _dedupe_consecutive_msgs(msgs)


def _newest_jsonl(roots: list[Path]) -> Path | None:
    newest: tuple[float, Path] | None = None
    for root in roots:
        if not root or not root.is_dir():
            continue
        try:
            for p in root.rglob("*.jsonl"):
                if not p.is_file():
                    continue
                if p.name.lower() == "history.jsonl":
                    continue
                try:
                    mt = p.stat().st_mtime
                except OSError:
                    continue
                if newest is None or mt > newest[0]:
                    newest = (mt, p)
        except OSError:
            continue
    return newest[1] if newest else None


class _TrackedStream:
    def __init__(self, source: str, roots: list[Path], parser: Callable[[str], list[ChatMessage]]) -> None:
        self.source = source
        self.roots = roots
        self.parser = parser
        self.path: Path | None = None
        self.byte_offset: int = 0
        self.last_mtime: float = 0.0
        self.last_size: int = -1
        self.partial_buf: str = ""
        self.messages: list[ChatMessage] = []
        self.last_assistant: str = ""
        self.seen_followups: set[str] = set()

    def attach(self, path: Path) -> None:
        self.path = path
        self.byte_offset = 0
        self.last_mtime = 0.0
        self.last_size = -1
        self.partial_buf = ""
        self.messages = []
        self.last_assistant = ""

    def read_baseline(self) -> None:
        if not self.path or not self.path.is_file():
            return
        try:
            st = self.path.stat()
            raw = self.path.read_text(encoding="utf-8", errors="ignore")
            self.byte_offset = st.st_size
            self.last_size = st.st_size
            self.last_mtime = st.st_mtime
            self.messages = self.parser(raw)
            for m in reversed(self.messages):
                if m.role == "assistant":
                    self.last_assistant = m.content
                    break
        except OSError:
            pass

    def poll_new_messages(self) -> list[ChatMessage]:
        p = self.path
        if not p or not p.is_file():
            return []
        try:
            st = p.stat()
        except OSError:
            return []
        if st.st_size == self.last_size and st.st_mtime == self.last_mtime:
            return []
        if st.st_size < self.byte_offset:
            self.byte_offset = 0
            self.partial_buf = ""
            self.messages = []
        try:
            with p.open("rb") as fh:
                fh.seek(self.byte_offset)
                chunk = fh.read()
        except OSError:
            return []
        self.byte_offset += len(chunk)
        self.last_size = st.st_size
        self.last_mtime = st.st_mtime
        if not chunk:
            return []
        combined = self.partial_buf + chunk.decode("utf-8", errors="ignore")
        lines = combined.splitlines(keepends=True)
        complete: list[str] = []
        self.partial_buf = ""
        for ln in lines:
            if ln.endswith(("\n", "\r")):
                complete.append(ln)
            else:
                self.partial_buf = ln
        if not complete:
            return []
        added = self.parser("".join(complete))
        if not added:
            return []
        new_emitted: list[ChatMessage] = []
        for m in added:
            if self.messages and self.messages[-1].role == m.role and self.messages[-1].content == m.content:
                continue
            self.messages.append(m)
            new_emitted.append(m)
        if len(self.messages) > 60:
            del self.messages[1 : len(self.messages) - 59]
        return new_emitted


class AgentSessionWatcher:
    """Poll active Claude Code and Codex JSONL sessions for live predictions & passive learning."""

    def __init__(
        self,
        *,
        poll_interval: float = 0.5,
        claude_projects_dir: Path | None = None,
        codex_sessions_dir: Path | None = None,
    ) -> None:
        self.poll_interval = poll_interval
        self.enabled = False
        self.last_event_at: float = 0.0
        self._explicit_dirs = claude_projects_dir is not None or codex_sessions_dir is not None
        self._claude_override = claude_projects_dir
        self._codex_override = codex_sessions_dir
        self._streams: list[_TrackedStream] = []
        self._task: asyncio.Task | None = None
        self._pending_tasks: set[asyncio.Task] = set()
        self._last_discover_at: float = 0.0

    def _build_streams(self) -> list[_TrackedStream]:
        home = Path.home()
        if self._explicit_dirs:
            claude_roots = [self._claude_override] if self._claude_override else []
            codex_roots = [self._codex_override] if self._codex_override else []
        else:
            claude_roots = [home / ".claude" / "projects"]
            cfg_env = os.environ.get("CLAUDE_CONFIG_DIR", "").strip()
            if cfg_env:
                claude_roots.append(Path(cfg_env).expanduser() / "projects")
            codex_roots = [home / ".codex" / "sessions"]

        streams: list[_TrackedStream] = []
        if claude_roots:
            streams.append(_TrackedStream("claude_code", claude_roots, extract_claude_code_messages))
        if codex_roots:
            streams.append(_TrackedStream("codex", codex_roots, extract_codex_messages))
        return streams

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._pending_tasks.add(task)
        task.add_done_callback(self._pending_tasks.discard)

    @property
    def tracked_paths(self) -> dict[str, str | None]:
        return {s.source: (str(s.path) if s.path else None) for s in self._streams}

    def read_latest_messages(self) -> tuple[str, list[ChatMessage]] | None:
        best: tuple[float, str, list[ChatMessage]] | None = None
        for st in self._streams:
            if not any(m.role == "assistant" for m in st.messages):
                continue
            mt = float(st.last_mtime or 0.0)
            if best is None or mt > best[0]:
                best = (mt, st.source, list(st.messages))
        if best is None:
            return None
        return best[1], best[2]

    async def start(
        self,
        *,
        on_assistant_turn: Callable[[str, list[ChatMessage]], Awaitable[None]],
        on_user_followup: Callable[[str, str, str, int, str], Awaitable[None]] | None = None,
    ) -> None:
        self.enabled = True
        if self._task and not self._task.done():
            return
        self._streams = self._build_streams()
        for st in self._streams:
            found = await asyncio.to_thread(_newest_jsonl, st.roots)
            if found:
                st.attach(found)
                await asyncio.to_thread(st.read_baseline)
        self._last_discover_at = time.monotonic()
        self._task = asyncio.create_task(self._loop(on_assistant_turn, on_user_followup))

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

    async def _loop(
        self,
        on_assistant_turn: Callable[[str, list[ChatMessage]], Awaitable[None]],
        on_user_followup: Callable[[str, str, str, int, str], Awaitable[None]] | None,
    ) -> None:
        while self.enabled:
            try:
                now = time.monotonic()
                rediscover = (now - self._last_discover_at) >= 2.5
                if rediscover:
                    self._last_discover_at = now
                for st in self._streams:
                    if rediscover or st.path is None:
                        cand = await asyncio.to_thread(_newest_jsonl, st.roots)
                        if cand and cand != st.path:
                            st.attach(cand)
                    new_msgs = await asyncio.to_thread(st.poll_new_messages)
                    if not new_msgs:
                        continue
                    for idx_m, m in enumerate(new_msgs):
                        if m.role == "user" and on_user_followup is not None:
                            # Learn secondary follow-up if preceded by an assistant turn.
                            abs_idx = len(st.messages) - len(new_msgs) + idx_m
                            if abs_idx >= 2 and st.messages[abs_idx - 1].role == "assistant":
                                asst_ctx = st.messages[abs_idx - 1].content
                                prior_users = [x.content for x in st.messages[: abs_idx - 1] if x.role == "user"]
                                prior_p = prior_users[-1] if prior_users else ""
                                turn_num = max(2, len(prior_users) + 1)
                                dedupe_key = f"{st.source}|{asst_ctx[:80].lower()}|{m.content.lower()}"
                                if dedupe_key not in st.seen_followups:
                                    st.seen_followups.add(dedupe_key)
                                    if len(st.seen_followups) > 512:
                                        st.seen_followups.clear()
                                    self.last_event_at = time.time()
                                    self._spawn(on_user_followup(st.source, asst_ctx, m.content, turn_num, prior_p))
                    latest = st.messages[-1] if st.messages else None
                    if latest and latest.role == "assistant" and latest.content != st.last_assistant:
                        st.last_assistant = latest.content
                        self.last_event_at = time.time()
                        self._spawn(on_assistant_turn(st.source, list(st.messages)))
            except asyncio.CancelledError:
                break
            except Exception:
                pass
            await asyncio.sleep(self.poll_interval)
