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
import shutil
import sqlite3
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from .importers import (
    ExtractedPair,
    ParsedHistory,
    _clean_text,
    _dedupe_consecutive_turns,
    _is_noise_user_turn,
    _strip_agent_noise,
    _turns_to_secondary_pairs,
    import_history_path,
    parse_claude_code_jsonl,
    parse_cline_json,
    parse_codex_jsonl,
    parse_gemini_cli_json,
)

_MAX_DOWNLOAD_BYTES = 150 * 1024 * 1024

ALL_HARVEST_SOURCES: list[dict[str, str]] = [
    {"id": "claude_code", "label": "Claude Code", "hint": "~/.claude/projects/**/*.jsonl"},
    {"id": "codex", "label": "Codex CLI / App", "hint": "~/.codex/sessions/**/*.jsonl"},
    {"id": "antigravity", "label": "Antigravity", "hint": "~/.gemini/{antigravity,jetski}/brain/**/transcript*.jsonl"},
    {"id": "gemini_cli", "label": "Gemini CLI", "hint": "~/.gemini/tmp/*/chats/session-*.json"},
    {"id": "cursor", "label": "Cursor IDE", "hint": "Cursor User/**/state.vscdb"},
    {"id": "cline", "label": "Cline / Roo Code", "hint": "globalStorage/*/tasks/*/api_conversation_history.json"},
    {"id": "opencode", "label": "OpenCode", "hint": "~/.local/share/opencode/storage"},
    {"id": "downloads", "label": "Downloads & Exports", "hint": "~/Downloads (ChatGPT/Claude/Takeout .zip & web-sync JSON)"},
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


def _claude_code_paths(home: Path) -> list[Path]:
    root = home / ".claude" / "projects"
    if not root.exists():
        return []
    return _dedupe_paths([p for p in root.rglob("*.jsonl") if p.is_file()])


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
            or (low.endswith(".zip") and any(k in low for k in ("chatgpt", "claude", "takeout", "gemini")))
            or low in ("conversations.json", "myactivity.json", "myactivity.html")
        )
        if match:
            found.append(p)
    return _dedupe_paths(found)


def _paths_for_source(source_id: str, home: Path) -> list[Path]:
    if source_id == "claude_code":
        return _claude_code_paths(home)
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


def _extract_cursor_bubble_text(bubble: dict) -> str:
    for key in ("text", "rawText", "richText"):
        val = bubble.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _parse_cursor_vscdb(db_path: Path) -> ParsedHistory:
    """Safely copy Cursor's `state.vscdb` (+ WAL/SHM) to a temp dir and parse conversations."""
    conversations: list[list[tuple[str, str]]] = []
    with tempfile.TemporaryDirectory(prefix="p4m_cursor_") as tmp:
        tmp_db = Path(tmp) / "state.vscdb"
        shutil.copy2(db_path, tmp_db)
        for suffix in ("-wal", "-shm"):
            sidecar = Path(str(db_path) + suffix)
            if sidecar.exists():
                shutil.copy2(sidecar, Path(str(tmp_db) + suffix))

        conn = sqlite3.connect(f"file:{tmp_db}?mode=ro", uri=True)
        try:
            tables = {
                row[0]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }

            if "cursorDiskKV" in tables:
                bubbles: dict[str, dict] = {}
                for key, val in conn.execute("SELECT key, value FROM cursorDiskKV WHERE key LIKE 'bubbleId:%'"):
                    if not val:
                        continue
                    try:
                        obj = json.loads(val if isinstance(val, str) else val.decode("utf-8", errors="ignore"))
                    except (json.JSONDecodeError, ValueError):
                        continue
                    if isinstance(obj, dict):
                        bubbles[str(key)] = obj
                        parts = str(key).split(":")
                        if len(parts) >= 3:
                            bubbles[parts[-1]] = obj

                for key, val in conn.execute("SELECT key, value FROM cursorDiskKV WHERE key LIKE 'composerData:%'"):
                    if not val:
                        continue
                    try:
                        comp = json.loads(val if isinstance(val, str) else val.decode("utf-8", errors="ignore"))
                    except (json.JSONDecodeError, ValueError):
                        continue
                    if not isinstance(comp, dict):
                        continue
                    composer_id = str(comp.get("composerId") or str(key).split(":")[-1])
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
                            bubble = bubbles.get(f"bubbleId:{composer_id}:{b_id}") or bubbles.get(b_id)
                            if not bubble:
                                continue
                            text = _clean_text(_extract_cursor_bubble_text(bubble), limit=480)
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
                            text = _clean_text(_extract_cursor_bubble_text(msg), limit=480)
                            if text:
                                turns.append((role, text))

                    turns = _dedupe_consecutive_turns(turns)
                    if turns:
                        conversations.append(turns)

            if "ItemTable" in tables:
                row = conn.execute(
                    "SELECT value FROM ItemTable WHERE key = 'workbench.panel.aichat.view.aichat.chatdata'"
                ).fetchone()
                if row and row[0]:
                    try:
                        chatdata = json.loads(row[0] if isinstance(row[0], str) else row[0].decode("utf-8", errors="ignore"))
                    except (json.JSONDecodeError, ValueError):
                        chatdata = None
                    if isinstance(chatdata, dict):
                        for tab in chatdata.get("tabs") or []:
                            if not isinstance(tab, dict):
                                continue
                            turns = []
                            for bubble in tab.get("bubbles") or []:
                                if not isinstance(bubble, dict):
                                    continue
                                btype = str(bubble.get("type") or "").lower()
                                role = "user" if btype in ("user", "human") else "assistant" if btype in ("ai", "assistant") else ""
                                if not role:
                                    continue
                                text = _clean_text(_extract_cursor_bubble_text(bubble), limit=480)
                                if text:
                                    turns.append((role, text))
                            turns = _dedupe_consecutive_turns(turns)
                            if turns:
                                conversations.append(turns)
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


def _parse_opencode_storage(storage_dir: Path) -> ParsedHistory:
    msg_root = storage_dir / "message"
    if not msg_root.is_dir():
        return ParsedHistory("opencode_json", 0, 0, [])

    sessions: dict[str, list[tuple[float, str, str, str]]] = {}
    for mf in msg_root.rglob("*.json"):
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
            if _is_noise_user_turn(text):
                continue
            text = _strip_agent_noise(text)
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
    home = (home_dir or Path.home()).expanduser()
    report: list[dict] = []
    for meta in ALL_HARVEST_SOURCES:
        sid = meta["id"]
        if sid == "downloads" and not include_downloads:
            continue
        paths = _paths_for_source(sid, home)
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


def _parse_single_source_path(source_id: str, path: Path) -> ParsedHistory:
    if source_id == "claude_code":
        return parse_claude_code_jsonl(path.read_text(encoding="utf-8", errors="ignore"))
    if source_id == "codex":
        return parse_codex_jsonl(path.read_text(encoding="utf-8", errors="ignore"))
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


def harvest_local_history(
    sources: list[str] | None = None,
    *,
    home_dir: Path | None = None,
    include_downloads: bool = True,
    max_files_per_source: int = 120,
) -> HarvestBundle:
    """Scan local agent logs and downloaded exports across all selected sources."""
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
        paths = _paths_for_source(sid, home)[: max(1, int(max_files_per_source))]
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

    return bundle
