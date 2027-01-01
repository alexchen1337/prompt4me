"""Generators for zero-extension web chat console snippets and bookmarklets."""

from __future__ import annotations

import json
import re
from urllib.parse import quote

from ..config import WEB_DIR


def load_web_extractor_source() -> str:
    path = WEB_DIR / "web-extractor.js"
    return path.read_text(encoding="utf-8")


def build_console_snippet(
    daemon_url: str = "http://127.0.0.1:47821",
    max_conversations: int = 30,
    scan_sidebar: bool = False,
    sync_token: str = "",
) -> str:
    opts = {
        "daemonUrl": daemon_url.rstrip("/"),
        "maxConversations": int(max_conversations),
        "scanSidebar": bool(scan_sidebar),
        "autoDownloadOnCsp": True,
        "syncToken": sync_token,
    }
    body = load_web_extractor_source().strip()
    return f"window.__PROMPT4ME_SYNC_OPTS={json.dumps(opts)};\n{body}"


def build_bookmarklet(
    daemon_url: str = "http://127.0.0.1:47821",
    max_conversations: int = 30,
    scan_sidebar: bool = False,
    sync_token: str = "",
) -> str:
    snippet = build_console_snippet(
        daemon_url=daemon_url,
        max_conversations=max_conversations,
        scan_sidebar=scan_sidebar,
        sync_token=sync_token,
    )
    # Only drop full-line // comments so URLs like http://127.0.0.1 stay untouched.
    # Wrap in void(...) so async IIFEs returning a Promise never replace the host page with [object Promise]!
    lines = [
        line.strip()
        for line in snippet.splitlines()
        if line.strip() and not re.match(r"^\s*//", line)
    ]
    compact = "void((function(){" + " ".join(lines) + "})());"
    return "javascript:" + quote(compact, safe="()!~*'()")
