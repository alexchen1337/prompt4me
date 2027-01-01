"""End-to-end tests for universal local history harvester, ZIP/Takeout parsers, and live Chromium web-sync."""

from __future__ import annotations

import asyncio
import io
import json
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path
from urllib.parse import unquote

import httpx
import uvicorn
from playwright.sync_api import sync_playwright

from prompt4me.adapters import DesktopController
from prompt4me.config import Settings
from prompt4me.personalization import (
    WEB_SYNC_CLIPBOARD_PREFIX,
    LocalStore,
    build_bookmarklet,
    build_console_snippet,
    discover_sources,
)
from prompt4me.server import create_app


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _make_zip_bytes(entries: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
    return buf.getvalue()


def _populate_fake_home(home: Path) -> None:
    # 1. Claude Code JSONL (includes tool_result, isMeta, command-name noise, and T2/T3/T4+ turns)
    cc_file = home / ".claude" / "projects" / "myrepo" / "session-1.jsonl"
    cc_file.parent.mkdir(parents=True)
    cc_lines = [
        {"type": "user", "sessionId": "cc-1", "isMeta": True, "message": {"role": "user", "content": "meta ignore me"}},
        {"type": "user", "sessionId": "cc-1", "message": {"role": "user", "content": "<command-name>/clear</command-name>"}},
        {"type": "user", "sessionId": "cc-1", "message": {"role": "user", "content": "Add SQLite caching to the CLI"}},
        {"type": "assistant", "sessionId": "cc-1", "message": {"role": "assistant", "content": [{"type": "thinking", "text": "hmm"}, {"type": "text", "text": "Added a SQLite cache wrapper with a YAML config loader and pool manager."}]}},
        {"type": "user", "sessionId": "cc-1", "message": {"role": "user", "content": [{"type": "tool_result", "content": "ignored tool output"}]}},
        {"type": "user", "sessionId": "cc-1", "message": {"role": "user", "content": "too heavy, drop yaml and keep sqlite flat"}},
        {"type": "assistant", "sessionId": "cc-1", "message": {"role": "assistant", "content": "Simplified to flat sqlite3 with zero extra dependencies."}},
        {"type": "user", "sessionId": "cc-1", "message": {"role": "user", "content": "run pytest and check cold start"}},
        {"type": "assistant", "sessionId": "cc-1", "message": {"role": "assistant", "content": "pytest passed: 11/11 in 0.28s, cold start is 18ms."}},
        {"type": "user", "sessionId": "cc-1", "message": {"role": "user", "content": "show git diff then ship it"}},
    ]
    cc_file.write_text("\n".join(json.dumps(x) for x in cc_lines), encoding="utf-8")

    # 2. Codex CLI rollout JSONL (duplicate response_item + event_msg, environment_context noise)
    cx_file = home / ".codex" / "sessions" / "2026" / "12" / "31" / "rollout-001.jsonl"
    cx_file.parent.mkdir(parents=True)
    cx_lines = [
        {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "<environment_context><cwd>/repo</cwd></environment_context>"}]}},
        {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "# AGENTS.md instructions\nfollow rules"}]}},
        {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Refactor the websocket heartbeat loop"}]}},
        {"type": "event_msg", "payload": {"type": "user_message", "message": "Refactor the websocket heartbeat loop"}},
        {"type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Refactored heartbeat with a 10s ping timer and exponential backoff class."}]}},
        {"type": "event_msg", "payload": {"type": "agent_message", "message": "Refactored heartbeat with a 10s ping timer and exponential backoff class."}},
        {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "skip the backoff class, keep a flat 3s retry"}]}},
        {"type": "event_msg", "payload": {"type": "user_message", "message": "skip the backoff class, keep a flat 3s retry"}},
    ]
    cx_file.write_text("\n".join(json.dumps(x) for x in cx_lines), encoding="utf-8")

    # 3. Antigravity transcript.jsonl (with <USER_REQUEST> & <ADDITIONAL_METADATA> & <SYSTEM_MESSAGE>)
    ag_file = home / ".gemini" / "jetski" / "brain" / "sess-1" / ".system_generated" / "logs" / "transcript.jsonl"
    ag_file.parent.mkdir(parents=True)
    ag_lines = [
        {"role": "user", "content": "<USER_REQUEST>Build a local desktop tray pill</USER_REQUEST><ADDITIONAL_METADATA>time=now</ADDITIONAL_METADATA>"},
        {"role": "assistant", "content": "Built Electron tray pill with light and dark frosted themes."},
        {"role": "user", "content": "<SYSTEM_MESSAGE>task finished</SYSTEM_MESSAGE>"},
        {"role": "user", "content": "<USER_REQUEST>nice, test dark mode contrast on xterm</USER_REQUEST><ADDITIONAL_METADATA>time=later</ADDITIONAL_METADATA>"},
    ]
    ag_file.write_text("\n".join(json.dumps(x) for x in ag_lines), encoding="utf-8")

    # 4. Gemini CLI session JSON
    gm_file = home / ".gemini" / "tmp" / "proj1" / "chats" / "session-001.json"
    gm_file.parent.mkdir(parents=True)
    gm_data = {
        "sessionId": "gcli-1",
        "messages": [
            {"type": "info", "content": "Connected to workspace"},
            {"type": "user", "content": [{"text": "Explain why Qwen3.5 0.8B fits edge CPUs"}]},
            {"type": "gemini", "content": [{"text": "At Q4_K_M quantization it is 507 MB on disk and streams cleanly at ~41 tok/s on 4 AVX-512 cores."}]},
            {"type": "user", "content": [{"text": "give me the ram table for top 3 models"}]},
        ],
    }
    gm_file.write_text(json.dumps(gm_data), encoding="utf-8")

    # 5. Cursor SQLite state.vscdb (both cursorDiskKV and legacy ItemTable)
    cursor_db = home / ".config" / "Cursor" / "User" / "globalStorage" / "state.vscdb"
    cursor_db.parent.mkdir(parents=True)
    conn = sqlite3.connect(cursor_db)
    conn.execute("CREATE TABLE cursorDiskKV (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("CREATE TABLE ItemTable (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute(
        "INSERT INTO cursorDiskKV VALUES (?, ?)",
        (
            "composerData:comp1",
            json.dumps(
                {
                    "composerId": "comp1",
                    "fullConversationHeadersOnly": [
                        {"bubbleId": "b1", "type": 1},
                        {"bubbleId": "b2", "type": 2},
                        {"bubbleId": "b3", "type": 1},
                    ],
                }
            ),
        ),
    )
    conn.execute("INSERT INTO cursorDiskKV VALUES (?, ?)", ("bubbleId:comp1:b1", json.dumps({"text": "Write a CLI flag for dry-run mode"})))
    conn.execute("INSERT INTO cursorDiskKV VALUES (?, ?)", ("bubbleId:comp1:b2", json.dumps({"text": "Added --dry-run flag and formatted output table."})))
    conn.execute("INSERT INTO cursorDiskKV VALUES (?, ?)", ("bubbleId:comp1:b3", json.dumps({"text": "add json output option too"})))
    conn.execute(
        "INSERT INTO ItemTable VALUES (?, ?)",
        (
            "workbench.panel.aichat.view.aichat.chatdata",
            json.dumps(
                {
                    "tabs": [
                        {
                            "bubbles": [
                                {"type": "user", "text": "Fix flaky clipboard test"},
                                {"type": "ai", "text": "Added a 300ms settle wait to the clipboard assertion."},
                                {"type": "user", "text": "cool, rerun pytest across the whole folder"},
                            ]
                        }
                    ]
                }
            ),
        ),
    )
    conn.commit()
    conn.close()

    # 6. Cline / Roo Code api_conversation_history.json
    cline_file = (
        home / ".config" / "Code" / "User" / "globalStorage" / "saoudrizwan.claude-dev" / "tasks" / "t1" / "api_conversation_history.json"
    )
    cline_file.parent.mkdir(parents=True)
    cline_data = [
        {"role": "user", "content": [{"type": "text", "text": "<task>Fix CORS headers</task><environment_details>ignore</environment_details>"}]},
        {"role": "assistant", "content": [{"type": "tool_use", "name": "read_file"}, {"type": "text", "text": "Enabled CORSMiddleware for local desktop sync."}]},
        {"role": "user", "content": [{"type": "tool_result", "content": "ok"}, {"type": "text", "text": "verify preflight OPTIONS with httpx<environment_details>noise</environment_details>"}]},
    ]
    cline_file.write_text(json.dumps(cline_data), encoding="utf-8")

    # 7. OpenCode storage (message + part directories)
    oc_msg = home / ".local" / "share" / "opencode" / "storage" / "message" / "sess-oc"
    oc_part = home / ".local" / "share" / "opencode" / "storage" / "part"
    oc_msg.mkdir(parents=True)
    oc_msgs = [
        ("m1", "user", 1, "Add sha1 dedupe to store"),
        ("m2", "assistant", 2, "Added deterministic sha1 IDs for imported pairs."),
        ("m3", "user", 3, "test running harvest twice back to back"),
    ]
    for mid, role, ts, text in oc_msgs:
        (oc_msg / f"{mid}.json").write_text(
            json.dumps({"id": mid, "sessionID": "sess-oc", "role": role, "time": {"created": ts}}),
            encoding="utf-8",
        )
        pdir = oc_part / mid
        pdir.mkdir(parents=True)
        (pdir / "p1.json").write_text(json.dumps({"type": "text", "text": text}), encoding="utf-8")

    # 8. ~/Downloads exports: ChatGPT .zip, Claude .zip, Gemini Takeout .zip (MyActivity.json), MyActivity.html, web-sync JSON
    dl = home / "Downloads"
    dl.mkdir(parents=True)

    chatgpt_conv = [
        {
            "current_node": "n3",
            "mapping": {
                "n1": {"parent": None, "message": {"author": {"role": "user"}, "content": {"parts": ["Compare SQLite vs DuckDB"]}}},
                "n2": {"parent": "n1", "message": {"author": {"role": "assistant"}, "content": {"parts": ["SQLite excels at point writes; DuckDB shines on analytics."]}}},
                "n3": {"parent": "n2", "message": {"author": {"role": "user"}, "content": {"parts": ["stick with sqlite wal for local daemon"]}}},
            },
        }
    ]
    (dl / "chatgpt-export-2026.zip").write_bytes(_make_zip_bytes({"conversations-000.json": json.dumps(chatgpt_conv)}))

    claude_conv = [
        {
            "chat_messages": [
                {"sender": "human", "text": "Design a lightweight pill UI"},
                {"sender": "assistant", "text": "Here is a frosted pill with primary suggestion and 2 alternates."},
                {"sender": "human", "text": "soften the shadow and trim extra badges"},
            ]
        }
    ]
    (dl / "claude-data-export.zip").write_bytes(_make_zip_bytes({"conversations.json": json.dumps(claude_conv)}))

    takeout_json = [
        {
            "header": "Gemini Apps",
            "title": "Prompted tighten up the mobile spacing",
            "time": "2026-12-30T10:05:00Z",
            "safeHtmlItem": [{"html": "<p>Tightened vertical padding and raised tap targets to 44px.</p>"}],
        },
        {
            "header": "Gemini Apps",
            "title": "Prompted Review my responsive drawer CSS",
            "time": "2026-12-30T10:00:00Z",
            "safeHtmlItem": [{"html": "<p>The drawer clips long code blocks on 375px viewports.</p>"}],
        },
    ]
    (dl / "takeout-gemini-2026.zip").write_bytes(
        _make_zip_bytes({"Takeout/My Activity/Gemini Apps/MyActivity.json": json.dumps(takeout_json)})
    )

    takeout_html = """<!DOCTYPE html><html><body>
    <div class="outer-cell"><div class="content-cell">Prompted ship it after checking diff Jan 1, 2027, 1:05 AM PST<br>Diff looks clean and minimal.</div></div>
    <div class="outer-cell"><div class="content-cell">Prompted Summarize git status Jan 1, 2027, 1:00 AM PST<br>Two modified files with all tests passing.</div></div>
    </body></html>"""
    (dl / "MyActivity.html").write_text(takeout_html, encoding="utf-8")

    web_sync = {
        "schema": "prompt4me-web-sync-v1",
        "source": "claude_web",
        "conversations": [
            {
                "id": "ws-1",
                "messages": [
                    {"role": "user", "content": "Help plan the open-source README"},
                    {"role": "assistant", "content": "I wrote a long marketing intro and 4 feature tables."},
                    {"role": "user", "content": "cut the fluff and lead with quickstart"},
                ],
            }
        ],
    }
    (dl / "prompt4me-web-sync-claude.json").write_text(json.dumps(web_sync), encoding="utf-8")


def test_all_local_harvesters_and_deduplication(tmp_path):
    _populate_fake_home(tmp_path)

    discovered = discover_sources(home_dir=tmp_path, include_downloads=True)
    assert len(discovered) == 8
    assert all(s["available"] for s in discovered), discovered

    store = LocalStore(tmp_path / "harvest.db")
    first = store.harvest_machine(
        home_dir=tmp_path,
        include_downloads=True,
        create_new_profile=True,
        new_profile_name="All Sources Me",
    )
    assert first["total_files_scanned"] >= 12
    assert first["new_pairs_added"] >= 13
    assert first["duplicates_skipped"] == 0
    assert first["opening_prompts_skipped"] >= 10
    assert first["errors"] == [], first["errors"]

    by_src = {r["id"]: r["pairs_extracted"] for r in first["sources_report"]}
    for src_id, count in by_src.items():
        assert count >= 1, f"Expected pairs from {src_id}, got report: {first['sources_report']}"

    examples = store.get_examples(first["profile_id"])
    followups = [e.user_followup.lower() for e in examples]
    joined = " | ".join(followups)
    # Confirm real follow-ups arrived from every source & noise was stripped
    assert "too heavy, drop yaml and keep sqlite flat" in joined
    assert "run pytest and check cold start" in joined
    assert "show git diff then ship it" in joined
    assert "skip the backoff class, keep a flat 3s retry" in joined
    assert "nice, test dark mode contrast on xterm" in joined
    assert "give me the ram table for top 3 models" in joined
    assert "add json output option too" in joined
    assert "cool, rerun pytest across the whole folder" in joined
    assert "verify preflight options with httpx" in joined
    assert "test running harvest twice back to back" in joined
    assert "stick with sqlite wal for local daemon" in joined
    assert "soften the shadow and trim extra badges" in joined
    assert "tighten up the mobile spacing" in joined
    assert "cut the fluff and lead with quickstart" in joined
    assert "environment_context" not in joined
    assert "tool_result" not in joined
    assert "command-name" not in joined
    assert first["avg_words_by_turn"]

    profile = store.get_profile(first["profile_id"])
    assert profile.turn_progression

    # Second identical harvest must be 100% idempotent
    second = store.harvest_machine(
        home_dir=tmp_path,
        include_downloads=True,
        profile_id=first["profile_id"],
    )
    assert second["new_pairs_added"] == 0
    assert second["duplicates_skipped"] == first["new_pairs_added"]


def test_web_extractor_js_real_chromium_claude_chatgpt_gemini_and_csp(tmp_path):
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"

    class TestSettings(Settings):
        @property
        def db_path(self) -> Path:
            return tmp_path / "web_sync.db"

    cfg = TestSettings(
        home_dir=tmp_path,
        daemon_host="127.0.0.1",
        daemon_port=port,
        llama_host="127.0.0.1",
        llama_port=_free_port(),
        default_model_id="qwen3.5-0.8b",
        threads=2,
        context_size=2048,
    )
    app = create_app(cfg, start_engine=False)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    try:
        ready = False
        for _ in range(40):
            try:
                if httpx.get(f"{base_url}/api/v1/health", timeout=0.5).status_code == 200:
                    ready = True
                    break
            except Exception:
                pass
            time.sleep(0.1)
        assert ready, "Test FastAPI daemon failed to start"

        snippet = build_console_snippet(
            daemon_url=base_url,
            max_conversations=5,
            sync_token=app.state.sync_token,
        ).replace('"autoDownloadOnCsp": true', '"autoDownloadOnCsp": true, "paceMs": 0')
        bm = build_bookmarklet(
            daemon_url=base_url,
            max_conversations=5,
            sync_token=app.state.sync_token,
        )
        assert bm.startswith("javascript:")
        bm_js = unquote(bm[len("javascript:") :])
        assert "http://127.0.0.1:" in bm_js
        assert "void((function(){" in bm_js

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(accept_downloads=True)
            for allowed_origin in ("https://claude.ai", "https://chatgpt.com", "https://gemini.google.com"):
                context.grant_permissions(["local-network-access"], origin=allowed_origin)
            page = context.new_page()

            # Verify bookmarklet JS syntax parses cleanly inside real Chromium
            assert page.evaluate(f"() => {{ new Function({json.dumps(bm_js)}); return true; }}") is True

            # Route fake https://claude.ai, chatgpt.com, gemini.google.com while letting 127.0.0.1 pass through real HTTP
            def _router(route):
                url = route.request.url
                if url.startswith(base_url):
                    route.continue_()
                    return
                if url == "https://claude.ai/":
                    route.fulfill(status=200, content_type="text/html", body="<!doctype html><html><body>Claude Mock</body></html>")
                elif url == "https://claude.ai/api/organizations":
                    route.fulfill(status=200, content_type="application/json", body=json.dumps([{"uuid": "org-1"}]))
                elif url.startswith("https://claude.ai/api/organizations/org-1/chat_conversations?"):
                    route.fulfill(status=200, content_type="application/json", body=json.dumps([{"uuid": "c1", "name": "Test"}]))
                elif url.startswith("https://claude.ai/api/organizations/org-1/chat_conversations/c1"):
                    route.fulfill(
                        status=200,
                        content_type="application/json",
                        body=json.dumps(
                            {
                                "chat_messages": [
                                    {"sender": "human", "text": "Draft a tiny daemon"},
                                    {"sender": "assistant", "text": "Created daemon with extra abstractions."},
                                    {"sender": "human", "text": "from claude web drop the extra wrapper"},
                                ]
                            }
                        ),
                    )
                elif url == "https://chatgpt.com/":
                    route.fulfill(status=200, content_type="text/html", body="<!doctype html><html><body>ChatGPT Mock</body></html>")
                elif url == "https://chatgpt.com/api/auth/session":
                    route.fulfill(status=200, content_type="application/json", body=json.dumps({"accessToken": "tok-mem"}))
                elif url.startswith("https://chatgpt.com/backend-api/conversations"):
                    if "is_archived=true" in url:
                        route.fulfill(status=200, content_type="application/json", body=json.dumps({"items": [], "total": 0}))
                    else:
                        route.fulfill(status=200, content_type="application/json", body=json.dumps({"items": [{"id": "g1", "title": "Eval"}], "total": 1}))
                elif url == "https://chatgpt.com/backend-api/conversation/g1":
                    route.fulfill(
                        status=200,
                        content_type="application/json",
                        body=json.dumps(
                            {
                                "current_node": "n3",
                                "mapping": {
                                    "n1": {"parent": None, "message": {"author": {"role": "user"}, "content": {"parts": ["Compare tiny models"]}}},
                                    "n2": {"parent": "n1", "message": {"author": {"role": "assistant"}, "content": {"parts": ["Qwen3.5 0.8B is fastest at good quality."]}}},
                                    "n3": {"parent": "n2", "message": {"author": {"role": "user"}, "content": {"parts": ["from chatgpt web benchmark kv cache"]}}},
                                },
                            }
                        ),
                    )
                elif url == "https://gemini.google.com/":
                    route.fulfill(
                        status=200,
                        content_type="text/html",
                        body="""<!doctype html><html><body>
                        <user-query><div class="query-text">Summarize the desktop pill UI</div></user-query>
                        <model-response><div class="model-response-text">It floats above any window with zero extension.</div></model-response>
                        <user-query><div class="query-text">from gemini web check dark mode contrast</div></user-query>
                        </body></html>""",
                    )
                elif url == "https://strict-csp.example/":
                    route.fulfill(
                        status=200,
                        content_type="text/html",
                        headers={"Content-Security-Policy": "default-src 'self' 'unsafe-inline'; connect-src 'self'"},
                        body="""<!doctype html><html><body>
                        <div data-message-author-role="user">Start strict csp test</div>
                        <div data-message-author-role="assistant">Direct localhost POST is blocked by CSP.</div>
                        <div data-message-author-role="user">from strict csp fallback copy and download</div>
                        </body></html>""",
                    )
                else:
                    route.abort()

            page.route("**/*", _router)

            # 1. Claude.ai real direct POST
            page.goto("https://claude.ai/")
            page.evaluate(snippet)
            page.wait_for_function("() => window.__PROMPT4ME_LAST_SYNC__ && window.__PROMPT4ME_LAST_SYNC__.ok === true", timeout=8000)
            res_claude = page.evaluate("() => window.__PROMPT4ME_LAST_SYNC__")
            assert res_claude["mode"] == "direct_post"
            assert res_claude["result"]["new_pairs_added"] == 1

            # 2. ChatGPT real direct POST
            page.goto("https://chatgpt.com/")
            page.evaluate(snippet)
            page.wait_for_function("() => window.__PROMPT4ME_LAST_SYNC__ && window.__PROMPT4ME_LAST_SYNC__.ok === true", timeout=8000)
            res_gpt = page.evaluate("() => window.__PROMPT4ME_LAST_SYNC__")
            assert res_gpt["mode"] == "direct_post"
            assert res_gpt["result"]["new_pairs_added"] == 1

            # 3. Gemini DOM real direct POST
            page.goto("https://gemini.google.com/")
            page.evaluate(snippet)
            page.wait_for_function("() => window.__PROMPT4ME_LAST_SYNC__ && window.__PROMPT4ME_LAST_SYNC__.ok === true", timeout=8000)
            res_gem = page.evaluate("() => window.__PROMPT4ME_LAST_SYNC__")
            assert res_gem["mode"] == "direct_post"
            assert res_gem["result"]["new_pairs_added"] == 1

            # Verify all 3 landed in SQLite via HTTP API
            examples = httpx.get(f"{base_url}/api/v1/profile/examples", timeout=5.0).json()["examples"]
            texts = " | ".join(e["user_followup"].lower() for e in examples)
            assert "from claude web drop the extra wrapper" in texts
            assert "from chatgpt web benchmark kv cache" in texts
            assert "from gemini web check dark mode contrast" in texts

            # 4. Strict CSP fallback -> clipboard prefix + JSON download
            page.goto("https://strict-csp.example/")
            with page.expect_download() as dl_info:
                page.evaluate(snippet)
                page.wait_for_function("() => window.__PROMPT4ME_LAST_SYNC__ && window.__PROMPT4ME_LAST_SYNC__.mode === 'csp_fallback'", timeout=8000)
            download = dl_info.value
            assert download.suggested_filename.startswith("prompt4me-web-sync-")
            res_csp = page.evaluate("() => window.__PROMPT4ME_LAST_SYNC__")
            clip_text = res_csp["clipText"]
            assert clip_text.startswith(WEB_SYNC_CLIPBOARD_PREFIX)

            browser.close()

        # Feed CSP clipboard payload directly into DesktopController._on_clipboard_change
        # and confirm it ingests WITHOUT calling run_prediction!
        called = {"predict": 0, "events": []}

        async def fake_predict(_req):
            called["predict"] += 1
            raise AssertionError("run_prediction must NOT be called for web-sync clipboard payloads")

        async def fake_broadcast(evt, data):
            called["events"].append((evt, data))

        ctrl = DesktopController(
            run_prediction=fake_predict,
            record_feedback=lambda **_kw: {"ok": True},
            broadcast=fake_broadcast,
            on_web_sync=app.state.store.import_web_sync,
        )
        asyncio.run(ctrl._on_clipboard_change(clip_text))
        assert called["predict"] == 0
        assert any(evt == "web_sync_imported" and data["new_pairs_added"] == 1 for evt, data in called["events"])
        final_texts = " | ".join(e.user_followup.lower() for e in app.state.store.get_examples())
        assert "from strict csp fallback copy and download" in final_texts
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def test_cli_harvest_and_web_sync_commands(tmp_path):
    r_dry = subprocess.run(
        [sys.executable, "-m", "prompt4me.cli", "harvest", "--dry-run", "--json"],
        capture_output=True,
        text=True,
        check=True,
    )
    data = json.loads(r_dry.stdout)
    ids = {s["id"] for s in data["sources"]}
    assert {"claude_code", "codex", "antigravity", "gemini_cli", "cursor", "cline", "opencode", "downloads"} <= ids

    r_bm = subprocess.run(
        [sys.executable, "-m", "prompt4me.cli", "web-sync", "--bookmarklet", "--max-conversations", "5"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert r_bm.stdout.strip().startswith("javascript:")

    sample_zip = tmp_path / "claude-export.zip"
    claude_conv = [
        {
            "chat_messages": [
                {"sender": "human", "text": "Build cli zip importer"},
                {"sender": "assistant", "text": "Added ZipFile reader."},
                {"sender": "human", "text": "nice, check nested folders too"},
            ]
        }
    ]
    sample_zip.write_bytes(_make_zip_bytes({"conversations.json": json.dumps(claude_conv)}))
    import os

    env = {**os.environ, "PROMPT4ME_HOME": str(tmp_path / "p4m_home")}
    r_imp = subprocess.run(
        [sys.executable, "-m", "prompt4me.cli", "import", str(sample_zip), "--new-profile", "--name", "ZipTestCLI"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    imp_data = json.loads(r_imp.stdout)
    assert imp_data["format_detected"] == "zip_claude_json"
    assert imp_data["new_pairs_added"] == 1


def test_antigravity_cortex_step_envelopes():
    from prompt4me.personalization.importers import _parse_antigravity_jsonl

    raw = "\n".join(
        json.dumps(x)
        for x in [
            {
                "conversation_id": "ag-c1",
                "type": "CORTEX_STEP_TYPE_USER_INPUT",
                "userInput": {"userResponse": "Build a Windows pill launcher"},
            },
            {
                "conversation_id": "ag-c1",
                "step": {
                    "type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
                    "plannerResponse": {"response": "Added npm.cmd fallback and a PowerShell wrapper."},
                },
            },
            {
                "conversation_id": "ag-c1",
                "type": "CORTEX_STEP_TYPE_USER_INPUT",
                "userInput": {"items": [{"text": "skip powershell and use win32 ctypes directly"}]},
            },
            {"conversation_id": "ag-c2", "event": "user_turn", "prompt": "Add DLL search path on Windows"},
            {"conversation_id": "ag-c2", "event": "model_turn", "response": "Prepended bin_dir to PATH before spawning llama-server.exe."},
            {"conversation_id": "ag-c2", "event": "user_turn", "prompt": "suppress the console window too"},
        ]
    )
    parsed = _parse_antigravity_jsonl(raw)
    assert parsed.conversations_scanned == 2
    assert parsed.opening_prompts_skipped == 2
    followups = [p.user_followup for p in parsed.pairs]
    assert followups == [
        "skip powershell and use win32 ctypes directly",
        "suppress the console window too",
    ]
