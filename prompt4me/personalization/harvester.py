"""Cross-platform local disk auto-harvester for AI coding agents & downloaded web exports.

Scans standard read-only locations for:
- Claude Code (`~/.claude/projects/**/*.jsonl`)
- OpenAI Codex CLI / App (`~/.codex/sessions/**/*.jsonl`, `~/.codex/archived_sessions/**/*.jsonl`)
- Antigravity (`~/.gemini/antigravity/brain/**/transcript*.jsonl`, `~/.gemini/jetski/brain/**/transcript*.jsonl`)
- Gemini CLI (`~/.gemini/tmp/*/chats/session-*.json`, `~/.gemini/history/**/*.json`)
- Cursor IDE (`state.vscdb` SQLite copied to temp before reading — never locks a running IDE)
- Cline / Roo Code (`api_conversation_history.json`)
- OpenCode (`~/.local/share/opencode/storage`)
- Downloads (`~/Downloads` matching web-sync JSON, ChatGPT/Claude/Takeout `.zip`, `conversations.json`, `MyActivity.*`)
"""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from .importers import (
    ExtractedPair,
    ParsedHistory,
    _clean_text,
    _dedupe_consecutive_turns,
    _is_noise_user_turn,
    _parse_antigravity_jsonl,
    _strip_agent_noise,
    _turns_to_secondary_pairs,
    import_history_path,
    parse_claude_code_history_jsonl,
    parse_claude_code_jsonl,
    parse_cline_json,
    parse_codex_jsonl,
    parse_gemini_cli_json,
)

_MAX_DOWNLOAD_BYTES = 512 * 1024 * 1024
_MAX_SSH_EXTRACT_BYTES = 256 * 1024 * 1024
_SSH_HOST_RE = re.compile(r"^[a-zA-Z0-9._:@-]+$")

ALL_HARVEST_SOURCES: list[dict[str, str]] = [
    {"id": "claude_code", "label": "Claude Code", "hint": "~/.claude/projects, all-time history.jsonl, Desktop & WSL"},
    {"id": "codex", "label": "Codex CLI / App", "hint": "~/.codex/sessions/**/*.jsonl"},
    {"id": "antigravity", "label": "Antigravity", "hint": "~/.gemini/{antigravity,jetski}/brain/**/transcript*.jsonl"},
    {"id": "gemini_cli", "label": "Gemini CLI", "hint": "~/.gemini/tmp/*/chats/session-*.json"},
    {"id": "cursor", "label": "Cursor IDE", "hint": "Cursor User/**/state.vscdb"},
    {"id": "cline", "label": "Cline / Roo Code", "hint": "globalStorage/*/tasks/*/api_conversation_history.json"},
    {"id": "opencode", "label": "OpenCode", "hint": "~/.local/share/opencode/storage"},
    {"id": "downloads", "label": "Downloads & Exports", "hint": "~/Downloads (ChatGPT/Claude/Takeout .zip, .p4m.json & web-sync)"},
]


@dataclass
class HarvestBundle:
    pairs: list[ExtractedPair] = field(default_factory=list)
    sources_report: list[dict] = field(default_factory=list)
    total_files_scanned: int = 0
    total_conversations: int = 0
    total_opening_skipped: int = 0
    errors: list[str] = field(default_factory=list)


def _safe_mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _dedupe_paths(paths: list[Path]) -> list[Path]:
    seen: set[str] = set()
    out: list[Path] = []
    for p in paths:
        try:
            key = str(p.resolve())
        except OSError:
            key = str(p)
        if key not in seen and p.exists():
            seen.add(key)
            out.append(p)
    out.sort(key=_safe_mtime, reverse=True)
    return out


def _collect_claude_root(claude_dir: Path, out: list[Path]) -> None:
    if not claude_dir.exists():
        return
    proj_root = claude_dir / "projects"
    if proj_root.exists():
        out.extend(p for p in proj_root.rglob("*.jsonl") if p.is_file())
    hist_file = claude_dir / "history.jsonl"
    if hist_file.is_file():
        out.append(hist_file)


def _claude_code_paths(home: Path, *, include_env_and_wsl: bool = False) -> list[Path]:
    found: list[Path] = []
    _collect_claude_root(home / ".claude", found)

    if include_env_and_wsl:
        cfg_env = os.environ.get("CLAUDE_CONFIG_DIR", "").strip()
        if cfg_env:
            _collect_claude_root(Path(cfg_env).expanduser(), found)

    # Claude Desktop session logs (retained without the 30-day CLI sweep).
    for desktop_dir in (
        home / "AppData" / "Roaming" / "Claude",
        home / "Library" / "Application Support" / "Claude",
        home / ".config" / "Claude",
    ):
        if desktop_dir.is_dir():
            for p in desktop_dir.rglob("*.jsonl"):
                if p.is_file():
                    found.append(p)

    # Best-effort Windows <-> WSL cross-discovery.
    if include_env_and_wsl:
        sys_name = platform.system().lower()
        if sys_name == "windows":
            try:
                proc = subprocess.run(
                    ["wsl.exe", "-l", "-q"],
                    capture_output=True,
                    text=False,
                    timeout=1.5,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                if proc.returncode == 0 and proc.stdout:
                    raw = proc.stdout.decode("utf-16-le", errors="ignore").replace("\x00", "")
                    for line in raw.splitlines():
                        distro = line.strip()
                        if not distro or "/" in distro or "\\" in distro:
                            continue
                        wsl_home_root = Path(f"\\\\wsl.localhost\\{distro}\\home")
                        if wsl_home_root.is_dir():
                            for user_dir in wsl_home_root.iterdir():
                                if user_dir.is_dir():
                                    _collect_claude_root(user_dir / ".claude", found)
            except Exception:
                pass
        else:
            mnt_users = Path("/mnt/c/Users")
            if mnt_users.is_dir():
                try:
                    for user_dir in mnt_users.iterdir():
                        if user_dir.is_dir() and user_dir.name not in ("Public", "Default", "Default User", "All Users"):
                            _collect_claude_root(user_dir / ".claude", found)
                except OSError:
                    pass

    deduped = _dedupe_paths(found)
    # Keep rich session JSONL files (real assistant replies) ahead of history.jsonl backfill.
    rich = [p for p in deduped if p.name.lower() != "history.jsonl"]
    hist = [p for p in deduped if p.name.lower() == "history.jsonl"]
    return rich + hist


def _codex_paths(home: Path) -> list[Path]:
    found: list[Path] = []
    for sub in ("sessions", "archived_sessions"):
        root = home / ".codex" / sub
        if root.exists():
            found.extend(p for p in root.rglob("*.jsonl") if p.is_file())
    return _dedupe_paths(found)


def _antigravity_paths(home: Path) -> list[Path]:
    found: list[Path] = []
    for base in (home / ".gemini" / "antigravity" / "brain", home / ".gemini" / "jetski" / "brain"):
        if not base.exists():
            continue
        found.extend(p for p in base.rglob("transcript*.jsonl") if p.is_file())
    return _dedupe_paths(found)


def _gemini_cli_paths(home: Path) -> list[Path]:
    found: list[Path] = []
    tmp_root = home / ".gemini" / "tmp"
    if tmp_root.exists():
        found.extend(p for p in tmp_root.glob("*/chats/session-*.json") if p.is_file())
    hist_root = home / ".gemini" / "history"
    if hist_root.exists():
        found.extend(p for p in hist_root.rglob("*.json") if p.is_file())
    return _dedupe_paths(found)


def _editor_user_roots(home: Path, app_name: str) -> list[Path]:
    return [
        home / "Library" / "Application Support" / app_name / "User",
        home / ".config" / app_name / "User",
        home / "AppData" / "Roaming" / app_name / "User",
    ]


def _cursor_db_paths(home: Path) -> list[Path]:
    found: list[Path] = []
    for user_dir in _editor_user_roots(home, "Cursor"):
        if not user_dir.exists():
            continue
        global_db = user_dir / "globalStorage" / "state.vscdb"
        if global_db.is_file():
            found.append(global_db)
        ws_root = user_dir / "workspaceStorage"
        if ws_root.exists():
            found.extend(p for p in ws_root.glob("*/state.vscdb") if p.is_file())
    return _dedupe_paths(found)


def _cline_task_paths(home: Path) -> list[Path]:
    found: list[Path] = []
    ext_ids = ("saoudrizwan.claude-dev", "rooveterinaryinc.roo-cline")
    for app_name in ("Code", "Cursor", "Windsurf"):
        for user_dir in _editor_user_roots(home, app_name):
            gs = user_dir / "globalStorage"
            if not gs.exists():
                continue
            for ext in ext_ids:
                ext_root = gs / ext / "tasks"
                if ext_root.exists():
                    found.extend(p for p in ext_root.glob("*/api_conversation_history.json") if p.is_file())
    return _dedupe_paths(found)


def _opencode_dirs(home: Path) -> list[Path]:
    found: list[Path] = []
    for candidate in (
        home / ".local" / "share" / "opencode" / "storage",
        home / ".opencode" / "storage",
    ):
        if (candidate / "message").is_dir():
            found.append(candidate)
    return _dedupe_paths(found)


def _downloads_export_paths(home: Path) -> list[Path]:
    dl = home / "Downloads"
    if not dl.is_dir():
        return []
    found: list[Path] = []
    for p in dl.iterdir():
        if not p.is_file():
            continue
        try:
            if p.stat().st_size > _MAX_DOWNLOAD_BYTES:
                continue
        except OSError:
            continue
        low = p.name.lower()
        match = (
            (low.startswith("prompt4me-web-sync") and low.endswith(".json"))
            or low.endswith(".p4m.json")
            or (low.endswith(".zip") and any(k in low for k in ("chatgpt", "claude", "takeout", "gemini")))
            or low in ("conversations.json", "myactivity.json", "myactivity.html")
        )
        if match:
            found.append(p)
    return _dedupe_paths(found)


def _paths_for_source(source_id: str, home: Path, *, include_env_and_wsl: bool = False) -> list[Path]:
    if source_id == "claude_code":
        return _claude_code_paths(home, include_env_and_wsl=include_env_and_wsl)
    if source_id == "codex":
        return _codex_paths(home)
    if source_id == "antigravity":
        return _antigravity_paths(home)
    if source_id == "gemini_cli":
        return _gemini_cli_paths(home)
    if source_id == "cursor":
        return _cursor_db_paths(home)
    if source_id == "cline":
        return _cline_task_paths(home)
    if source_id == "opencode":
        return _opencode_dirs(home)
    if source_id == "downloads":
        return _downloads_export_paths(home)
    return []


def _extract_lexical_text(node: object) -> str:
    if isinstance(node, dict):
        if isinstance(node.get("text"), str):
            return node["text"]
        children = node.get("children")
        if isinstance(children, list):
            return " ".join(part for c in children if (part := _extract_lexical_text(c)).strip())
        if isinstance(node.get("root"), dict):
            return _extract_lexical_text(node["root"])
    return ""


def _extract_cursor_bubble_text(bubble: dict) -> str:
    for key in ("text", "rawText", "richText"):
        val = bubble.get(key)
        if not isinstance(val, str) or not val.strip():
            continue
        stripped = val.strip()
        if key == "richText" and stripped.startswith("{"):
            try:
                parsed = json.loads(stripped)
                extracted = _extract_lexical_text(parsed).strip()
                if extracted:
                    return extracted
            except (json.JSONDecodeError, ValueError):
                pass
        return stripped
    return ""


def _parse_cursor_conn(conn: sqlite3.Connection) -> list[list[tuple[str, str]]]:
    conversations: list[list[tuple[str, str]]] = []
    tables = {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }

    if "cursorDiskKV" in tables:
        # Indexed range scan (unlike LIKE) — reads only latest 80 composers, never full table!
        comp_rows = conn.execute(
            "SELECT key, value FROM cursorDiskKV WHERE key >= 'composerData:' AND key < 'composerData;' LIMIT 200"
        ).fetchall()
        composers: list[tuple[str, dict]] = []
        for key, val in comp_rows:
            if not val:
                continue
            try:
                comp = json.loads(val if isinstance(val, str) else val.decode("utf-8", errors="ignore"))
            except (json.JSONDecodeError, ValueError):
                continue
            if isinstance(comp, dict):
                cid = str(comp.get("composerId") or str(key).split(":")[-1])
                composers.append((cid, comp))
        composers.sort(key=lambda item: float(item[1].get("lastUpdatedAt") or item[1].get("createdAt") or 0), reverse=True)
        composers = composers[:80]

        # Collect ONLY referenced bubbleId keys for batched PK lookups (100x less RAM than full scan!).
        needed_keys: set[str] = set()
        for cid, comp in composers:
            headers = comp.get("fullConversationHeadersOnly")
            if isinstance(headers, list):
                for hdr in headers:
                    if isinstance(hdr, dict) and hdr.get("bubbleId"):
                        needed_keys.add(f"bubbleId:{cid}:{hdr['bubbleId']}")

        bubbles: dict[str, dict] = {}
        key_list = list(needed_keys)
        for i in range(0, len(key_list), 200):
            batch = key_list[i : i + 200]
            placeholders = ",".join("?" for _ in batch)
            for k, v in conn.execute(
                f"SELECT key, value FROM cursorDiskKV WHERE key IN ({placeholders})", batch
            ).fetchall():
                if not v:
                    continue
                try:
                    obj = json.loads(v if isinstance(v, str) else v.decode("utf-8", errors="ignore"))
                except (json.JSONDecodeError, ValueError):
                    continue
                if isinstance(obj, dict):
                    bubbles[str(k)] = obj

        for cid, comp in composers:
            turns: list[tuple[str, str]] = []
            headers = comp.get("fullConversationHeadersOnly")
            if isinstance(headers, list) and headers:
                for hdr in headers:
                    if not isinstance(hdr, dict):
                        continue
                    b_id = str(hdr.get("bubbleId") or "")
                    b_type = hdr.get("type")
                    role = "user" if b_type == 1 else "assistant" if b_type == 2 else ""
                    if not role:
                        continue
                    bubble = bubbles.get(f"bubbleId:{cid}:{b_id}")
                    if not bubble:
                        continue
                    raw = _extract_cursor_bubble_text(bubble)
                    if role == "user":
                        raw = _strip_agent_noise(raw)
                        if _is_noise_user_turn(raw):
                            continue
                    text = _clean_text(raw, limit=480)
                    if text:
                        turns.append((role, text))
            elif isinstance(comp.get("conversation"), list):
                for msg in comp["conversation"]:
                    if not isinstance(msg, dict):
                        continue
                    mtype = msg.get("type")
                    role = "user" if mtype in (1, "user", "human") else "assistant" if mtype in (2, "ai", "assistant") else ""
                    if not role:
                        continue
                    raw = _extract_cursor_bubble_text(msg)
                    if role == "user":
                        raw = _strip_agent_noise(raw)
                        if _is_noise_user_turn(raw):
                            continue
                    text = _clean_text(raw, limit=480)
                    if text:
                        turns.append((role, text))
            turns = _dedupe_consecutive_turns(turns)
            if turns:
                conversations.append(turns)

    if "ItemTable" in tables:
        for item_key in ("workbench.panel.aichat.view.aichat.chatdata", "composer.composerData"):
            row = conn.execute("SELECT value FROM ItemTable WHERE key = ?", (item_key,)).fetchone()
            if not row or not row[0]:
                continue
            try:
                data = json.loads(row[0] if isinstance(row[0], str) else row[0].decode("utf-8", errors="ignore"))
            except (json.JSONDecodeError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            for tab in (data.get("tabs") or data.get("allComposers") or []):
                if not isinstance(tab, dict):
                    continue
                turns = []
                for bubble in (tab.get("bubbles") or tab.get("conversation") or []):
                    if not isinstance(bubble, dict):
                        continue
                    btype = str(bubble.get("type") or "").lower()
                    role = "user" if btype in ("user", "human", "1") else "assistant" if btype in ("ai", "assistant", "2") else ""
                    if not role:
                        continue
                    raw = _extract_cursor_bubble_text(bubble)
                    if role == "user":
                        raw = _strip_agent_noise(raw)
                        if _is_noise_user_turn(raw):
                            continue
                    text = _clean_text(raw, limit=480)
                    if text:
                        turns.append((role, text))
                turns = _dedupe_consecutive_turns(turns)
                if turns:
                    conversations.append(turns)
    return conversations


def _parse_cursor_vscdb(db_path: Path) -> ParsedHistory:
    """Open Cursor `state.vscdb` read-only directly; copy to temp ONLY if locked."""
    conversations: list[list[tuple[str, str]]] = []
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=1.5)
        try:
            conn.execute("PRAGMA query_only=ON")
            conn.execute("PRAGMA busy_timeout=1500")
            conversations = _parse_cursor_conn(conn)
        finally:
            conn.close()
    except sqlite3.OperationalError:
        with tempfile.TemporaryDirectory(prefix="p4m_cursor_") as tmp:
            tmp_db = Path(tmp) / "state.vscdb"
            shutil.copy2(db_path, tmp_db)
            for suffix in ("-wal", "-shm"):
                sidecar = Path(str(db_path) + suffix)
                if sidecar.exists():
                    shutil.copy2(sidecar, Path(str(tmp_db) + suffix))
            conn = sqlite3.connect(f"file:{tmp_db}?mode=ro", uri=True)
            try:
                conversations = _parse_cursor_conn(conn)
            finally:
                conn.close()

    all_pairs: list[ExtractedPair] = []
    skipped = 0
    for conv in conversations:
        p, sk = _turns_to_secondary_pairs(conv, surface="antigravity")
        all_pairs.extend(p)
        skipped += sk
    return ParsedHistory(
        format_detected="cursor_vscdb",
        conversations_scanned=len(conversations),
        opening_prompts_skipped=skipped,
        pairs=all_pairs,
    )


def _extract_opencode_parts(storage_dir: Path, msg_id: str) -> str:
    part_dir = storage_dir / "part" / msg_id
    if not part_dir.is_dir():
        return ""
    chunks: list[str] = []
    for pf in sorted(part_dir.glob("*.json")):
        try:
            obj = json.loads(pf.read_text(encoding="utf-8", errors="ignore"))
        except (json.JSONDecodeError, OSError):
            continue
        if not isinstance(obj, dict):
            continue
        if str(obj.get("type") or "text").lower() not in ("text", ""):
            continue
        val = obj.get("text")
        if isinstance(val, str) and val.strip():
            chunks.append(val.strip())
    return " ".join(chunks)


def _parse_opencode_storage(storage_dir: Path, max_sessions: int = 150) -> ParsedHistory:
    msg_root = storage_dir / "message"
    if not msg_root.is_dir():
        return ParsedHistory("opencode_json", 0, 0, [])

    # Sort session subdirectories by mtime and cap at latest 150 to avoid N+1 glob stalls.
    session_dirs = [p for p in msg_root.iterdir() if p.is_dir()]
    if session_dirs:
        session_dirs.sort(key=_safe_mtime, reverse=True)
        msg_files: list[Path] = []
        for sdir in session_dirs[:max_sessions]:
            msg_files.extend(p for p in sdir.glob("*.json") if p.is_file())
    else:
        msg_files = list(msg_root.glob("*.json"))[: max_sessions * 10]

    sessions: dict[str, list[tuple[float, str, str, str]]] = {}
    for mf in msg_files:
        try:
            obj = json.loads(mf.read_text(encoding="utf-8", errors="ignore"))
        except (json.JSONDecodeError, OSError):
            continue
        if not isinstance(obj, dict):
            continue
        role_raw = str(obj.get("role") or "").lower()
        if role_raw not in ("user", "assistant"):
            continue
        sid = str(obj.get("sessionID") or obj.get("sessionId") or mf.parent.name)
        msg_id = str(obj.get("id") or mf.stem)
        time_info = obj.get("time")
        created = float(time_info.get("created") or 0) if isinstance(time_info, dict) else 0.0
        text = ""
        if isinstance(obj.get("text"), str):
            text = obj["text"]
        elif isinstance(obj.get("content"), str):
            text = obj["content"]
        if not text.strip():
            text = _extract_opencode_parts(storage_dir, msg_id)
        if role_raw == "user":
            text = _strip_agent_noise(text)
            if _is_noise_user_turn(text):
                continue
        cleaned = _clean_text(text, limit=480)
        if cleaned:
            sessions.setdefault(sid, []).append((created, mf.name, role_raw, cleaned))

    all_pairs: list[ExtractedPair] = []
    skipped = 0
    convs = 0
    for items in sessions.values():
        items.sort(key=lambda x: (x[0], x[1]))
        turns = _dedupe_consecutive_turns([(r, t) for _, _, r, t in items])
        if not turns:
            continue
        convs += 1
        p, sk = _turns_to_secondary_pairs(turns, surface="terminal")
        all_pairs.extend(p)
        skipped += sk
    return ParsedHistory(
        format_detected="opencode_json",
        conversations_scanned=convs,
        opening_prompts_skipped=skipped,
        pairs=all_pairs,
    )


def discover_sources(home_dir: Path | None = None, include_downloads: bool = True) -> list[dict]:
    """Return metadata and discovered file counts for every supported local source."""
    include_env_and_wsl = home_dir is None
    home = (home_dir or Path.home()).expanduser()
    report: list[dict] = []
    for meta in ALL_HARVEST_SOURCES:
        sid = meta["id"]
        if sid == "downloads" and not include_downloads:
            continue
        paths = _paths_for_source(sid, home, include_env_and_wsl=include_env_and_wsl)
        report.append(
            {
                "id": sid,
                "label": meta["label"],
                "hint": meta["hint"],
                "file_count": len(paths),
                "available": len(paths) > 0,
                "sample_paths": [str(p) for p in paths[:3]],
            }
        )
    return report


def _read_jsonl_capped(path: Path, max_line_bytes: int = 262_144) -> str:
    kept: list[str] = []
    with path.open("r", encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            if len(line) <= max_line_bytes:
                kept.append(line)
    return "".join(kept)


def _parse_single_source_path(source_id: str, path: Path) -> ParsedHistory:
    if source_id == "claude_code":
        raw = _read_jsonl_capped(path)
        if path.name.lower() == "history.jsonl":
            return parse_claude_code_history_jsonl(raw)
        parsed = parse_claude_code_jsonl(raw)
        if parsed.conversations_scanned == 0:
            from .importers import _detect_and_parse_jsonl

            return _detect_and_parse_jsonl(raw)
        return parsed
    if source_id == "codex":
        return parse_codex_jsonl(_read_jsonl_capped(path))
    if source_id == "antigravity":
        return _parse_antigravity_jsonl(_read_jsonl_capped(path))
    if source_id == "gemini_cli":
        data = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
        if isinstance(data, dict):
            return parse_gemini_cli_json(data)
        return ParsedHistory("gemini_cli_json", 0, 0, [])
    if source_id == "cursor":
        return _parse_cursor_vscdb(path)
    if source_id == "cline":
        data = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
        if isinstance(data, list):
            return parse_cline_json(data)
        return ParsedHistory("cline_json", 0, 0, [])
    if source_id == "opencode":
        return _parse_opencode_storage(path)
    return import_history_path(path)


def _collect_extra_dir_paths(extra_dirs: list[Path]) -> list[Path]:
    found: list[Path] = []
    for raw_dir in extra_dirs:
        root = Path(raw_dir).expanduser()
        if not root.exists():
            continue
        if root.is_file():
            found.append(root)
            continue
        for p in root.rglob("*"):
            if not p.is_file():
                continue
            low = p.name.lower()
            if low.endswith((".jsonl", ".json", ".zip", ".html", ".htm")) or low == "state.vscdb":
                try:
                    if p.stat().st_size <= _MAX_DOWNLOAD_BYTES:
                        found.append(p)
                except OSError:
                    continue
    return _dedupe_paths(found)


def harvest_local_history(
    sources: list[str] | None = None,
    *,
    home_dir: Path | None = None,
    include_downloads: bool = True,
    extra_dirs: list[Path] | None = None,
    max_files_per_source: int = 2000,
) -> HarvestBundle:
    """Scan local agent logs and downloaded exports across all selected sources."""
    include_env_and_wsl = home_dir is None
    home = (home_dir or Path.home()).expanduser()
    allowed = {s["id"] for s in ALL_HARVEST_SOURCES}
    selected = [s for s in sources if s in allowed] if sources else [s["id"] for s in ALL_HARVEST_SOURCES]
    if not include_downloads:
        selected = [s for s in selected if s != "downloads"]

    bundle = HarvestBundle()
    for meta in ALL_HARVEST_SOURCES:
        sid = meta["id"]
        if sid not in selected:
            continue
        paths = _paths_for_source(sid, home, include_env_and_wsl=include_env_and_wsl)[: max(1, int(max_files_per_source))]
        src_pairs = 0
        src_convs = 0
        src_skipped = 0
        src_files = 0
        src_errors = 0

        for path in paths:
            try:
                parsed = _parse_single_source_path(sid, path)
            except Exception as exc:
                src_errors += 1
                bundle.errors.append(f"{sid}:{path.name}: {exc}")
                continue
            src_files += 1
            src_convs += parsed.conversations_scanned
            src_skipped += parsed.opening_prompts_skipped
            src_pairs += len(parsed.pairs)
            bundle.pairs.extend(parsed.pairs)

        bundle.total_files_scanned += src_files
        bundle.total_conversations += src_convs
        bundle.total_opening_skipped += src_skipped
        bundle.sources_report.append(
            {
                "id": sid,
                "label": meta["label"],
                "files_found": len(paths),
                "files_scanned": src_files,
                "conversations_scanned": src_convs,
                "opening_prompts_skipped": src_skipped,
                "pairs_extracted": src_pairs,
                "errors": src_errors,
            }
        )

    if extra_dirs:
        extra_paths = _collect_extra_dir_paths(extra_dirs)[: max(1, int(max_files_per_source))]
        src_pairs = 0
        src_convs = 0
        src_skipped = 0
        src_files = 0
        src_errors = 0
        for path in extra_paths:
            try:
                if path.name.lower() == "state.vscdb":
                    parsed = _parse_cursor_vscdb(path)
                else:
                    parsed = import_history_path(path)
            except Exception as exc:
                src_errors += 1
                bundle.errors.append(f"extra_dirs:{path.name}: {exc}")
                continue
            src_files += 1
            src_convs += parsed.conversations_scanned
            src_skipped += parsed.opening_prompts_skipped
            src_pairs += len(parsed.pairs)
            bundle.pairs.extend(parsed.pairs)
        bundle.total_files_scanned += src_files
        bundle.total_conversations += src_convs
        bundle.total_opening_skipped += src_skipped
        bundle.sources_report.append(
            {
                "id": "extra_dirs",
                "label": "Extra Folders",
                "files_found": len(extra_paths),
                "files_scanned": src_files,
                "conversations_scanned": src_convs,
                "opening_prompts_skipped": src_skipped,
                "pairs_extracted": src_pairs,
                "errors": src_errors,
            }
        )

    return bundle


def _safe_extract_tar(tar_bytes: bytes, dest_dir: Path, max_bytes: int = _MAX_SSH_EXTRACT_BYTES) -> int:
    import io

    dest_resolved = dest_dir.resolve()
    total_extracted = 0
    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:*") as tf:
        for member in tf.getmembers():
            # Reject symlinks, hardlinks, devices, FIFOs, and path traversal.
            if not member.isfile():
                continue
            name = member.name.replace("\\", "/")
            if name.startswith("/") or ".." in Path(name).parts:
                continue
            target = (dest_resolved / name).resolve()
            if not target.is_relative_to(dest_resolved):
                continue
            if total_extracted + member.size > max_bytes:
                raise ValueError("Remote SSH archive exceeds 256 MB safety cap.")
            fobj = tf.extractfile(member)
            if fobj is None:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with fobj, target.open("wb") as out_fh:
                shutil.copyfileobj(fobj, out_fh)
            total_extracted += member.size
    return total_extracted


def harvest_ssh_hosts(hosts: list[str], *, max_files_per_source: int = 2000) -> HarvestBundle:
    """Pull Claude Code, Codex, Antigravity, Gemini CLI & OpenCode logs over read-only SSH."""
    merged = HarvestBundle()
    remote_cmd = (
        "dirs=''; "
        "for d in .claude/projects .claude/history.jsonl .codex/sessions .codex/archived_sessions "
        ".gemini/antigravity/brain .gemini/jetski/brain .gemini/tmp .gemini/history .local/share/opencode/storage; do "
        "if [ -e \"$HOME/$d\" ]; then dirs=\"$dirs $d\"; fi; done; "
        "if [ -n \"$dirs\" ]; then tar -C \"$HOME\" -czf - $dirs 2>/dev/null || true; fi"
    )
    for raw_host in hosts:
        host = str(raw_host or "").strip()
        if not host:
            continue
        if host.startswith("-") or not _SSH_HOST_RE.match(host):
            merged.errors.append(f"ssh:{host}: invalid host format")
            continue
        try:
            proc = subprocess.run(
                ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", host, remote_cmd],
                capture_output=True,
                timeout=45.0,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception as exc:
            merged.errors.append(f"ssh:{host}: {exc}")
            continue
        if proc.returncode != 0 and not proc.stdout:
            err = (proc.stderr or b"").decode("utf-8", errors="ignore").strip()[:160]
            merged.errors.append(f"ssh:{host}: exit {proc.returncode} {err}")
            continue
        if not proc.stdout:
            merged.sources_report.append(
                {
                    "id": f"ssh:{host}",
                    "label": f"SSH · {host}",
                    "files_found": 0,
                    "files_scanned": 0,
                    "conversations_scanned": 0,
                    "opening_prompts_skipped": 0,
                    "pairs_extracted": 0,
                    "errors": 0,
                }
            )
            continue
        with tempfile.TemporaryDirectory(prefix="p4m_ssh_") as tmp:
            tmp_home = Path(tmp)
            try:
                _safe_extract_tar(proc.stdout, tmp_home)
            except Exception as exc:
                merged.errors.append(f"ssh:{host}: extract failed ({exc})")
                continue
            sub = harvest_local_history(
                home_dir=tmp_home,
                include_downloads=False,
                max_files_per_source=max_files_per_source,
            )
            merged.pairs.extend(sub.pairs)
            merged.total_files_scanned += sub.total_files_scanned
            merged.total_conversations += sub.total_conversations
            merged.total_opening_skipped += sub.total_opening_skipped
            merged.errors.extend(f"{host}:{e}" for e in sub.errors)
            merged.sources_report.append(
                {
                    "id": f"ssh:{host}",
                    "label": f"SSH · {host}",
                    "files_found": sub.total_files_scanned,
                    "files_scanned": sub.total_files_scanned,
                    "conversations_scanned": sub.total_conversations,
                    "opening_prompts_skipped": sub.total_opening_skipped,
                    "pairs_extracted": len(sub.pairs),
                    "errors": len(sub.errors),
                }
            )
    return merged


def inspect_claude_code_retention(home_dir: Path | None = None) -> dict:
    """Report Claude Code log retention (`cleanupPeriodDays`, default 30) and all-time history.jsonl stats."""
    home = (home_dir or Path.home()).expanduser()
    claude_dir = home / ".claude"
    if home_dir is None:
        cfg_env = os.environ.get("CLAUDE_CONFIG_DIR", "").strip()
        if cfg_env:
            claude_dir = Path(cfg_env).expanduser()
    settings_path = claude_dir / "settings.json"
    history_path = claude_dir / "history.jsonl"
    proj_dir = claude_dir / "projects"

    cleanup_days: int | None = None
    settings_exists = settings_path.is_file()
    if settings_exists:
        try:
            data = json.loads(settings_path.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(data, dict) and isinstance(data.get("cleanupPeriodDays"), (int, float)):
                cleanup_days = int(data["cleanupPeriodDays"])
        except Exception:
            cleanup_days = None

    effective_days = cleanup_days if cleanup_days is not None else 30
    history_exists = history_path.is_file()
    history_bytes = 0
    history_lines = 0
    if history_exists:
        try:
            history_bytes = history_path.stat().st_size
            with history_path.open("r", encoding="utf-8", errors="ignore") as fh:
                history_lines = sum(1 for ln in fh if ln.strip())
        except OSError:
            pass

    proj_files = 0
    oldest_age_days = 0.0
    if proj_dir.is_dir():
        now = time.time()
        oldest_mtime = now
        for p in proj_dir.rglob("*.jsonl"):
            if p.is_file():
                proj_files += 1
                mt = _safe_mtime(p)
                if mt > 0 and mt < oldest_mtime:
                    oldest_mtime = mt
        if proj_files > 0:
            oldest_age_days = round(max(0.0, (now - oldest_mtime) / 86400.0), 1)

    return {
        "claude_dir": str(claude_dir),
        "settings_path": str(settings_path),
        "settings_exists": settings_exists,
        "cleanup_period_days": cleanup_days,
        "effective_cleanup_days": effective_days,
        "protected": effective_days >= 3650,
        "history_jsonl_exists": history_exists,
        "history_jsonl_bytes": history_bytes,
        "history_jsonl_prompts": history_lines,
        "project_session_files": proj_files,
        "oldest_session_age_days": oldest_age_days,
    }


def protect_claude_code_history(days: int = 99999, home_dir: Path | None = None) -> dict:
    """Set `cleanupPeriodDays` in `~/.claude/settings.json` atomically while preserving existing keys."""
    safe_days = max(1, int(days))
    home = (home_dir or Path.home()).expanduser()
    claude_dir = home / ".claude"
    if home_dir is None:
        cfg_env = os.environ.get("CLAUDE_CONFIG_DIR", "").strip()
        if cfg_env:
            claude_dir = Path(cfg_env).expanduser()
    claude_dir.mkdir(parents=True, exist_ok=True)
    settings_path = claude_dir / "settings.json"

    existing: dict = {}
    if settings_path.is_file():
        raw = settings_path.read_text(encoding="utf-8", errors="ignore").strip()
        if raw:
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                raise ValueError(f"{settings_path} is not a JSON object.")
            existing = parsed

    existing["cleanupPeriodDays"] = safe_days
    fd, tmp_name = tempfile.mkstemp(prefix=".p4m_claude_", suffix=".json", dir=str(claude_dir))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(existing, fh, indent=2)
            fh.write("\n")
        os.replace(tmp_name, settings_path)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass

    return inspect_claude_code_retention(home_dir=home_dir)

