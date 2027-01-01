"""Regression tests for prompt-anchored floating bar detector & all-time history sync."""

from __future__ import annotations

import io
import json
import socket
import tarfile
import threading
import time
import zipfile
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
import uvicorn

from prompt4me.adapters.os_caret import (
    AnchorRect,
    _windows_anchor_from_apis,
    compute_window_composer_anchor,
    parse_xdotool_shell_kv,
)
from prompt4me.config import Settings
from prompt4me.personalization import (
    LocalStore,
    build_console_snippet,
    harvest_local_history,
    harvest_ssh_hosts,
    import_history_content,
    inspect_claude_code_retention,
    parse_claude_code_history_jsonl,
    protect_claude_code_history,
)
from prompt4me.personalization.harvester import _safe_extract_tar
from prompt4me.personalization.retriever import RetrieverIndex
from prompt4me.schemas import FollowUpExample
from prompt4me.server import create_app


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_compute_window_composer_anchor_gui_and_terminal():
    gui = compute_window_composer_anchor(win_x=100, win_y=50, win_w=900, win_h=700, is_terminal=False)
    term = compute_window_composer_anchor(win_x=100, win_y=50, win_w=900, win_h=700, is_terminal=True)
    assert isinstance(gui, AnchorRect)
    assert gui.kind == "window_composer"
    assert gui.x + gui.width // 2 == 550
    assert term.y > gui.y  # terminal composer sits lower than rich GUI composer


def test_parse_xdotool_shell_kv():
    parsed = parse_xdotool_shell_kv("WINDOW=12345\nX=240\nY=110\nWIDTH=880\nHEIGHT=640\n")
    assert parsed == {"WINDOW": 12345, "X": 240, "Y": 110, "WIDTH": 880, "HEIGHT": 640}


def test_windows_anchor_from_apis_caret_and_dpi():
    import ctypes

    class FakeUser32:
        def __init__(self, has_caret: bool = True):
            self.has_caret = has_caret

        def GetWindowRect(self, _hwnd, rect_ptr):
            r = rect_ptr._obj
            r.left, r.top, r.right, r.bottom = 100, 80, 1100, 880
            return 1

        def GetDpiForWindow(self, _hwnd):
            return 144

        def GetWindowThreadProcessId(self, _hwnd, _pid_ptr):
            return 777

        def GetGUIThreadInfo(self, _tid, info_ptr):
            if not self.has_caret:
                return 0
            g = info_ptr._obj
            g.hwndCaret = 99
            g.rcCaret.left, g.rcCaret.top, g.rcCaret.right, g.rcCaret.bottom = 120, 400, 122, 420
            return 1

        def ClientToScreen(self, _hwnd, pt_ptr):
            p = pt_ptr._obj
            p.x += 100
            p.y += 80
            return 1

    rect = _windows_anchor_from_apis(42, is_terminal=False, user32=FakeUser32(has_caret=True))
    assert rect is not None
    assert rect.kind == "caret"
    assert rect.x == 220
    assert rect.y == 480
    assert rect.dpi_scale == pytest.approx(1.5)
    assert rect.physical_pixels is True

    uia_rect = _windows_anchor_from_apis(
        42,
        is_terminal=False,
        user32=FakeUser32(has_caret=False),
        uia_query=lambda: (220, 560, 640, 58, "ControlType.Edit"),
    )
    assert uia_rect is not None
    assert uia_rect.kind == "focused_input"
    assert uia_rect.x == 220
    assert uia_rect.y == 560
    assert uia_rect.width == 640
    assert uia_rect.height == 58


def test_parse_claude_code_history_jsonl_sessions_and_gaps():
    lines = [
        # Session A: opening + follow-up + slash command (noise skipped!)
        json.dumps({"display": "refactor the websocket broadcaster", "timestamp": 1700000000000, "project": "/home/alex/prompt4me", "sessionId": "s1"}),
        json.dumps({"display": "/compact", "timestamp": 1700000010000, "project": "/home/alex/prompt4me", "sessionId": "s1"}),
        json.dumps({"display": "strip the queue helper and keep it flat", "timestamp": 1700000060000, "project": "/home/alex/prompt4me", "sessionId": "s1"}),
        json.dumps({"display": "run pytest and show diff", "timestamp": 1700000120000, "project": "/home/alex/prompt4me", "sessionId": "s1"}),
        # No sessionId, grouped by project + 25-min gap (1500s)
        json.dumps({"display": "build tiny auth module", "timestamp": 1700001000000, "project": "/home/alex/api"}),
        json.dumps({"display": "drop jwt library use hmac", "timestamp": 1700001300000, "project": "/home/alex/api"}),
        # 40 minutes later -> new session, so this becomes a skipped opening prompt!
        json.dumps({"display": "fresh unrelated opening prompt", "timestamp": 1700004000000, "project": "/home/alex/api"}),
    ]
    parsed = parse_claude_code_history_jsonl("\n".join(lines))
    assert parsed.format_detected == "claude_code_history_jsonl"
    assert parsed.conversations_scanned == 3
    assert parsed.opening_prompts_skipped == 3
    followups = [p.user_followup for p in parsed.pairs]
    assert followups == [
        "strip the queue helper and keep it flat",
        "run pytest and show diff",
        "drop jwt library use hmac",
    ]
    assert all(p.surface == "claude" for p in parsed.pairs)
    assert "prompt4me" in parsed.pairs[0].assistant_context


def test_multi_shard_chatgpt_zip_combines_all_shards():
    buf = io.BytesIO()
    shard0 = [
        {
            "mapping": {
                "a": {"parent": None, "message": {"author": {"role": "user"}, "content": {"parts": ["Start shard 0"]}}},
                "b": {"parent": "a", "message": {"author": {"role": "assistant"}, "content": {"parts": ["Reply 0"]}}},
                "c": {"parent": "b", "message": {"author": {"role": "user"}, "content": {"parts": ["from shard zero keep it crisp"]}}},
            }
        }
    ]
    shard1 = [
        {
            "mapping": {
                "a": {"parent": None, "message": {"author": {"role": "user"}, "content": {"parts": ["Start shard 1"]}}},
                "b": {"parent": "a", "message": {"author": {"role": "assistant"}, "content": {"parts": ["Reply 1"]}}},
                "c": {"parent": "b", "message": {"author": {"role": "user"}, "content": {"parts": ["from shard one add tests"]}}},
            }
        }
    ]
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("conversations-000.json", json.dumps(shard0))
        zf.writestr("conversations-001.json", json.dumps(shard1))
    parsed = import_history_content("chatgpt-alltime.zip", buf.getvalue())
    assert parsed.conversations_scanned == 2
    assert {p.user_followup for p in parsed.pairs} == {
        "from shard zero keep it crisp",
        "from shard one add tests",
    }


def test_claude_retention_inspect_and_protect_preserves_keys(tmp_path: Path):
    claude_dir = tmp_path / ".claude"
    claude_dir.mkdir(parents=True)
    settings_file = claude_dir / "settings.json"
    settings_file.write_text(json.dumps({"model": "sonnet", "permissions": {"allow": ["Bash"]}}), encoding="utf-8")
    (claude_dir / "history.jsonl").write_text(
        json.dumps({"display": "first", "timestamp": 1700000000000, "project": "/repo"}) + "\n",
        encoding="utf-8",
    )

    before = inspect_claude_code_retention(home_dir=tmp_path)
    assert before["protected"] is False
    assert before["effective_cleanup_days"] == 30
    assert before["history_jsonl_prompts"] == 1

    after = protect_claude_code_history(days=99999, home_dir=tmp_path)
    assert after["protected"] is True
    assert after["effective_cleanup_days"] == 99999

    saved = json.loads(settings_file.read_text(encoding="utf-8"))
    assert saved["cleanupPeriodDays"] == 99999
    assert saved["model"] == "sonnet"
    assert saved["permissions"] == {"allow": ["Bash"]}


def test_harvester_reads_alltime_history_and_extra_dirs(tmp_path: Path):
    claude_dir = tmp_path / ".claude"
    claude_dir.mkdir(parents=True)
    (claude_dir / "history.jsonl").write_text(
        "\n".join([
            json.dumps({"display": "open", "timestamp": 1700000000000, "project": "/app", "sessionId": "x1"}),
            json.dumps({"display": "from alltime history jsonl", "timestamp": 1700000050000, "project": "/app", "sessionId": "x1"}),
        ]),
        encoding="utf-8",
    )
    extra = tmp_path / "backup_exports"
    extra.mkdir()
    (extra / "extra.p4m.json").write_text(
        json.dumps({
            "schema": "prompt4me-bundle-v1",
            "examples": [{"assistant_context": "Done.", "user_followup": "from extra backup folder", "surface": "claude", "turn_number": 3}],
        }),
        encoding="utf-8",
    )
    bundle = harvest_local_history(["claude_code"], home_dir=tmp_path, include_downloads=False, extra_dirs=[extra])
    followups = {p.user_followup for p in bundle.pairs}
    assert "from alltime history jsonl" in followups
    assert "from extra backup folder" in followups


def test_ssh_host_validation_and_safe_tar_extract(tmp_path: Path):
    res = harvest_ssh_hosts(["-oProxyCommand=evil"])
    assert any("invalid host format" in e for e in res.errors)

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        # Malicious traversal entry
        bad = tarfile.TarInfo(name="../escape.txt")
        bad.size = 4
        tf.addfile(bad, io.BytesIO(b"nope"))
        # Malicious absolute entry
        abs_info = tarfile.TarInfo(name="/tmp/abs.txt")
        abs_info.size = 4
        tf.addfile(abs_info, io.BytesIO(b"nope"))
        # Malicious symlink
        sym = tarfile.TarInfo(name=".claude/link")
        sym.type = tarfile.SYMTYPE
        sym.linkname = "/etc/passwd"
        tf.addfile(sym)
        # Valid entry
        good = tarfile.TarInfo(name=".claude/history.jsonl")
        payload = b'{"display":"ok"}\n'
        good.size = len(payload)
        tf.addfile(good, io.BytesIO(payload))

    _safe_extract_tar(buf.getvalue(), tmp_path)
    assert (tmp_path / ".claude" / "history.jsonl").is_file()
    assert not (tmp_path / ".claude" / "link").exists()
    assert not (tmp_path.parent / "escape.txt").exists()


def test_bundle_export_import_dedupe(tmp_path: Path):
    store1 = LocalStore(tmp_path / "a.db")
    store1.import_history(
        "t.jsonl",
        "\n".join([
            json.dumps({"role": "user", "content": "Build cache"}),
            json.dumps({"role": "assistant", "content": "Built Redis cache"}),
            json.dumps({"role": "user", "content": "drop redis keep it flat"}),
        ]),
        create_new_profile=True,
        new_profile_name="Me",
    )
    bundle = store1.export_bundle()
    assert bundle["schema"] == "prompt4me-bundle-v1"

    store2 = LocalStore(tmp_path / "b.db")
    r1 = store2.import_bundle(bundle, create_new_profile=True)
    assert r1["new_pairs_added"] == 1
    r2 = store2.import_bundle(bundle, profile_id=r1["profile_id"])
    assert r2["new_pairs_added"] == 0
    assert r2["duplicates_skipped"] == 1


def test_retriever_index_10k_alltime_pairs_stays_sub_10ms():
    examples = [
        FollowUpExample(
            id=f"ex-{i}",
            profile_id="p1",
            assistant_context=f"Updated module_{i % 50} with retry logic cache token parser {i % 7}",
            user_followup=f"check edge case {i} and run pytest",
            surface="claude" if i % 2 == 0 else "chatgpt",
            turn_number=2 + (i % 3),
            turn_stage=("early_steer", "mid_verify", "late_ship")[i % 3],
            created_at=float(1700000000 + i),
        )
        for i in range(10_000)
    ]
    idx = RetrieverIndex(examples)
    # Warm once then measure p95 across 30 queries.
    idx.query("Updated module_12 with retry logic and cache", k=3, surface="claude", target_turn_number=3)
    times = []
    for j in range(30):
        t0 = time.perf_counter()
        hits = idx.query(f"Updated module_{j % 50} with retry logic cache token parser", k=3, surface="claude", target_turn_number=3)
        times.append((time.perf_counter() - t0) * 1000.0)
        assert len(hits) == 3
    times.sort()
    p95 = times[int(len(times) * 0.95)]
    assert p95 < 10.0, f"Expected p95 < 10ms on 10k pairs, got {p95:.2f}ms"


def test_playwright_alltime_pagination_and_incremental_skip(tmp_path: Path):
    pw = pytest.importorskip("playwright.sync_api")
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    cfg = Settings(
        home_dir=tmp_path / "p4m_home",
        daemon_host="127.0.0.1",
        daemon_port=port,
        llama_host="127.0.0.1",
        llama_port=port + 1,
        default_model_id="qwen3-0.6b",
        threads=2,
        context_size=1024,
    )
    app = create_app(cfg, start_engine=False)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    try:
        for _ in range(40):
            try:
                if httpx.get(f"{base_url}/api/v1/health", timeout=0.5).status_code == 200:
                    break
            except Exception:
                pass
            time.sleep(0.1)

        snippet = build_console_snippet(
            daemon_url=base_url,
            max_conversations=0,
            sync_token=app.state.sync_token,
        ).replace('"paceMs": 140', '"paceMs": 0').replace('"batchSize": 15', '"batchSize": 2')

        # Record how many times ChatGPT detail endpoints are hit across run 1 and run 2!
        chatgpt_detail_hits = []
        claude_detail_hits = []

        # Create 100 fake items on page 0 + 1 item on page 1 -> forces multi-page fetch!
        page0_items = [{"id": "g-p0", "title": "Page 0"}] + [{"id": f"skip-{i}", "title": "Empty"} for i in range(99)]

        with pw.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(accept_downloads=True)
            for origin in ("https://chatgpt.com", "https://claude.ai"):
                context.grant_permissions(["local-network-access"], origin=origin)
            page = context.new_page()

            def _router(route):
                url = route.request.url
                if url.startswith(base_url):
                    route.continue_()
                    return
                if url == "https://chatgpt.com/":
                    route.fulfill(status=200, content_type="text/html", body="<!doctype html><html><body>CGPT</body></html>")
                elif url == "https://chatgpt.com/api/auth/session":
                    route.fulfill(status=200, content_type="application/json", body=json.dumps({"accessToken": "tok"}))
                elif url.startswith("https://chatgpt.com/backend-api/conversations"):
                    if "is_archived=true" in url:
                        route.fulfill(status=200, content_type="application/json", body=json.dumps({"items": [{"id": "g-arch", "title": "Archived"}], "total": 1}))
                    elif "offset=0" in url:
                        route.fulfill(status=200, content_type="application/json", body=json.dumps({"items": page0_items, "total": 101}))
                    else:
                        route.fulfill(status=200, content_type="application/json", body=json.dumps({"items": [{"id": "g-p1", "title": "Page 1"}], "total": 101}))
                elif url.startswith("https://chatgpt.com/backend-api/gizmos/snorlax/sidebar"):
                    route.fulfill(status=200, content_type="application/json", body=json.dumps({
                        "items": [{"gizmo": {"gizmo": {"id": "g-proj"}}}]
                    }))
                elif url.startswith("https://chatgpt.com/backend-api/gizmos/g-proj/conversations"):
                    route.fulfill(status=200, content_type="application/json", body=json.dumps({
                        "items": [{"id": "g-proj1", "title": "Project Chat"}]
                    }))
                elif url.startswith("https://chatgpt.com/backend-api/conversation/"):
                    cid = url.rsplit("/", 1)[-1]
                    chatgpt_detail_hits.append(cid)
                    if cid in ("g-p0", "g-p1", "g-arch", "g-proj1"):
                        route.fulfill(
                            status=200,
                            content_type="application/json",
                            body=json.dumps({
                                "current_node": "n3",
                                "mapping": {
                                    "n1": {"parent": None, "message": {"author": {"role": "user"}, "content": {"parts": [f"Open {cid}"]}}},
                                    "n2": {"parent": "n1", "message": {"author": {"role": "assistant"}, "content": {"parts": [f"Done {cid}"]}}},
                                    "n3": {"parent": "n2", "message": {"author": {"role": "user"}, "content": {"parts": [f"followup from {cid}"]}}},
                                },
                            }),
                        )
                    else:
                        route.fulfill(status=200, content_type="application/json", body=json.dumps({"mapping": {}}))
                elif url == "https://claude.ai/":
                    route.fulfill(status=200, content_type="text/html", body="<!doctype html><html><body>Claude</body></html>")
                elif url == "https://claude.ai/api/organizations":
                    route.fulfill(status=200, content_type="application/json", body=json.dumps([
                        {"uuid": "org-a", "capabilities": ["chat"]},
                        {"uuid": "org-b", "capabilities": ["code"]},
                    ]))
                elif "chat_conversations?" in url:
                    if "org-a" in url and "offset=0" in url:
                        route.fulfill(status=200, content_type="application/json", body=json.dumps([{"uuid": "c-a1", "name": "A1"}]))
                    elif "org-b" in url and "offset=0" in url:
                        route.fulfill(status=200, content_type="application/json", body=json.dumps([{"uuid": "c-b1", "name": "B1"}]))
                    else:
                        route.fulfill(status=200, content_type="application/json", body=json.dumps([]))
                elif "/chat_conversations/" in url:
                    assert "tree=True" in url
                    cid = url.split("/chat_conversations/")[1].split("?")[0]
                    claude_detail_hits.append(cid)
                    route.fulfill(status=200, content_type="application/json", body=json.dumps({
                        "chat_messages": [
                            {"sender": "human", "text": f"Open {cid}"},
                            {"sender": "assistant", "text": f"Reply {cid}"},
                            {"sender": "human", "text": f"followup from {cid}"},
                        ]
                    }))
                elif "code_sessions?" in url and "org-b" in url:
                    route.fulfill(status=200, content_type="application/json", body=json.dumps({
                        "data": [
                            {
                                "id": "cc-1",
                                "title": "Remote Cloud Session",
                                "messages": [
                                    {"role": "user", "content": "Open cloud"},
                                    {"role": "assistant", "content": "Patched repo"},
                                    {"role": "user", "content": "followup from claude code cloud"},
                                ],
                            }
                        ]
                    }))
                elif url == "https://claude.ai/v1/sessions":
                    route.fulfill(status=200, content_type="application/json", body=json.dumps({
                        "data": [{"id": "ev-1", "title": "Events Fallback"}]
                    }))
                elif url == "https://claude.ai/v1/sessions/ev-1/events":
                    route.fulfill(status=200, content_type="application/json", body=json.dumps({
                        "data": [
                            {"role": "user", "content": "Open events session"},
                            {"role": "assistant", "content": "Fetched session events"},
                            {"role": "user", "content": "followup from v1 events fallback"},
                        ]
                    }))
                else:
                    route.fulfill(status=404, body="")

            page.route("**/*", _router)

            # Run 1 on ChatGPT: pulls page 0 + page 1 + archived + project gizmo!
            page.goto("https://chatgpt.com/")
            page.evaluate(snippet)
            page.wait_for_function("() => window.__PROMPT4ME_LAST_SYNC__ && window.__PROMPT4ME_LAST_SYNC__.ok === true", timeout=15000)
            r1 = page.evaluate("() => window.__PROMPT4ME_LAST_SYNC__")
            assert r1["mode"] == "direct_post"
            assert r1["result"]["new_pairs_added"] == 4
            assert {"g-p0", "g-p1", "g-arch", "g-proj1"}.issubset(set(chatgpt_detail_hits))

            # Run 2 on ChatGPT: synced-ids skips g-p0, g-p1, g-arch, g-proj1 without refetching details!
            chatgpt_detail_hits.clear()
            page.goto("https://chatgpt.com/")
            page.evaluate(snippet)
            page.wait_for_function("() => window.__PROMPT4ME_LAST_SYNC__ && window.__PROMPT4ME_LAST_SYNC__.ok === true", timeout=15000)
            r2 = page.evaluate("() => window.__PROMPT4ME_LAST_SYNC__")
            assert r2["skippedExisting"] == 4
            for skip_id in ("g-p0", "g-p1", "g-arch", "g-proj1"):
                assert skip_id not in chatgpt_detail_hits

            # Run on Claude.ai: iterates BOTH org-a and org-b + Claude Code cloud sessions + /v1/sessions/{id}/events!
            page.goto("https://claude.ai/")
            page.evaluate(snippet)
            page.wait_for_function("() => window.__PROMPT4ME_LAST_SYNC__ && window.__PROMPT4ME_LAST_SYNC__.ok === true", timeout=15000)
            rc = page.evaluate("() => window.__PROMPT4ME_LAST_SYNC__")
            assert rc["mode"] == "direct_post"
            assert rc["result"]["new_pairs_added"] == 4
            assert set(claude_detail_hits) == {"c-a1", "c-b1"}

            browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def test_claude_code_paths_orders_project_sessions_before_history_jsonl(tmp_path: Path):
    import os

    from prompt4me.personalization.harvester import _claude_code_paths

    claude_dir = tmp_path / ".claude"
    proj_dir = claude_dir / "projects" / "repo-a"
    proj_dir.mkdir(parents=True)
    hist_file = claude_dir / "history.jsonl"
    sess_file = proj_dir / "sess-1.jsonl"
    sess_file.write_text('{"type":"user","message":{"role":"user","content":"hi"}}\n', encoding="utf-8")
    hist_file.write_text('{"display":"old","timestamp":1700000000000,"project":"/repo-a"}\n', encoding="utf-8")
    # Make history.jsonl strictly NEWER than sess-1.jsonl to prove ordering is enforced!
    now = time.time()
    os.utime(sess_file, (now - 3600, now - 3600))
    os.utime(hist_file, (now, now))

    paths = _claude_code_paths(tmp_path)
    assert paths[0].name == "sess-1.jsonl"
    assert paths[-1].name == "history.jsonl"


def test_agent_session_watcher_claude_code_and_codex_live_tail_and_passive_learning(tmp_path: Path):
    import asyncio

    from prompt4me.adapters.agent_watcher import AgentSessionWatcher

    claude_proj = tmp_path / "claude" / "projects" / "app"
    claude_proj.mkdir(parents=True)
    codex_sess = tmp_path / "codex" / "sessions"
    codex_sess.mkdir(parents=True)

    claude_file = claude_proj / "live.jsonl"
    codex_file = codex_sess / "rollout.jsonl"
    claude_file.write_text(json.dumps({"type": "user", "message": {"role": "user", "content": "Refactor cache"}}) + "\n", encoding="utf-8")
    codex_file.write_text(json.dumps({"type": "event_msg", "payload": {"type": "user_message", "message": "Fix flaky test"}}) + "\n", encoding="utf-8")

    asst_events = []
    learned_events = []

    async def _run():
        watcher = AgentSessionWatcher(
            poll_interval=0.08,
            claude_projects_dir=tmp_path / "claude" / "projects",
            codex_sessions_dir=codex_sess,
        )

        async def on_asst(src, msgs):
            asst_events.append((src, msgs[-1].content))

        async def on_user(src, asst_ctx, followup, tnum, prior):
            learned_events.append((src, asst_ctx, followup, tnum, prior))

        await watcher.start(on_assistant_turn=on_asst, on_user_followup=on_user)
        try:
            await asyncio.sleep(0.15)
            with claude_file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": "Removed Redis wrapper and kept cache flat."}}) + "\n")
            with codex_file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"type": "event_msg", "payload": {"type": "agent_message", "message": "Stabilized the timeout test and ran pytest."}}) + "\n")
            await asyncio.sleep(0.3)

            with claude_file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"type": "user", "message": {"role": "user", "content": "nice, add a unit test and run pytest"}}) + "\n")
            with codex_file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"type": "event_msg", "payload": {"type": "user_message", "message": "show git diff then ship it"}}) + "\n")
            await asyncio.sleep(0.35)
        finally:
            await watcher.stop()

    asyncio.run(_run())
    assert {s for s, _ in asst_events} == {"claude_code", "codex"}
    learned_by_src = {e[0]: e for e in learned_events}
    assert set(learned_by_src.keys()) == {"claude_code", "codex"}
    assert learned_by_src["claude_code"][2] == "nice, add a unit test and run pytest"
    assert learned_by_src["codex"][2] == "show git diff then ship it"


def test_windows_anchor_dpi_scaling_and_minimized_guard():
    phys = compute_window_composer_anchor(
        win_x=0, win_y=0, win_w=1920, win_h=1080, is_terminal=False, physical_pixels=True, dpi_scale=1.5
    )
    logical = compute_window_composer_anchor(
        win_x=0, win_y=0, win_w=1920, win_h=1080, is_terminal=False, physical_pixels=False, dpi_scale=1.5
    )
    assert phys.width == 1020
    assert phys.height == 84
    assert phys.y == 1080 - int(round(134 * 1.5))
    assert logical.width == 680
    assert logical.height == 56
    assert logical.y == 1080 - 134

    class FakeMinimizedUser32:
        def __init__(self, *, iconic: bool = False, coords=(-32000, -32000, -31840, -31972)):
            self.iconic = iconic
            self.coords = coords

        def IsIconic(self, _hwnd):
            return 1 if self.iconic else 0

        def GetWindowRect(self, _hwnd, rect_ptr):
            r = rect_ptr._obj
            r.left, r.top, r.right, r.bottom = self.coords
            return 1

        def GetDpiForWindow(self, _hwnd):
            return 144

        def GetWindowThreadProcessId(self, _hwnd, _pid_ptr):
            return 0

    assert _windows_anchor_from_apis(1, is_terminal=False, user32=FakeMinimizedUser32(iconic=True, coords=(0, 0, 1200, 800))) is None
    assert _windows_anchor_from_apis(1, is_terminal=False, user32=FakeMinimizedUser32(iconic=False)) is None

    unaware = _windows_anchor_from_apis(
        2,
        is_terminal=False,
        user32=FakeMinimizedUser32(iconic=False, coords=(100, 80, 1300, 900)),
        uia_query=lambda: None,
        physical_pixels=False,
    )
    assert unaware is not None
    assert unaware.physical_pixels is False
    assert unaware.width == 680


def test_windows_shell_chrome_filter():
    from prompt4me.adapters.os_window import ActiveWindow, is_shell_chrome

    assert is_shell_chrome(ActiveWindow("1", "", "explorer", "generic")) is True
    assert is_shell_chrome(ActiveWindow("2", "Program Manager", "explorer", "generic")) is True
    assert is_shell_chrome(ActiveWindow("3", "Taskbar", "explorer", "generic")) is True
    assert is_shell_chrome(ActiveWindow("4", "Quick settings", "ShellExperienceHost", "generic")) is True
    assert is_shell_chrome(ActiveWindow("5", "Start", "StartMenuExperienceHost", "generic")) is True
    assert is_shell_chrome(ActiveWindow("6", "Documents", "explorer", "generic")) is False
    assert is_shell_chrome(ActiveWindow("7", "ChatGPT", "chrome", "chatgpt")) is False


def test_desktop_controller_tier0_broadcasts_final_flag():
    import asyncio

    from prompt4me.adapters.desktop_controller import DesktopController
    from prompt4me.adapters.os_window import ActiveWindow
    from prompt4me.schemas import ChatMessage, PredictionTelemetry, PredictResponse

    events: list[tuple[str, dict]] = []
    fake_win = ActiveWindow(
        window_id="12345",
        title="ChatGPT",
        app_class="chrome",
        surface="chatgpt",
        is_terminal=False,
        is_self=False,
    )
    tel = PredictionTelemetry(
        model_id="qwen3-0.6b",
        model_name="Qwen3 0.6B",
        model_size_mb=378,
        mobile_ram_mb=550,
        latency_ms=2.1,
        tier="instant",
        engine_state="unavailable",
    )
    tier0_resp = PredictResponse(
        primary="drop the wrapper and keep it flat",
        alternates=["run pytest and show diff"],
        surface="chatgpt",
        profile_id="p1",
        profile_name="Me",
        telemetry=tel,
        prediction_id="pred-t0",
        tier="instant",
    )

    async def fake_llm(_req):
        return tier0_resp

    async def fake_broadcast(event, data):
        events.append((event, data))

    ctrl = DesktopController(
        run_prediction=fake_llm,
        run_instant_prediction=lambda _req, target_window_id=None: tier0_resp,
        record_feedback=lambda **_kw: {},
        broadcast=fake_broadcast,
    )

    async def _run():
        with patch("prompt4me.adapters.desktop_controller.get_prompt_anchor", return_value=None):
            await ctrl._predict_for_window(
                win=fake_win,
                messages=[ChatMessage(role="assistant", content="Added retry wrapper.")],
                source_event="clipboard",
            )

    asyncio.run(_run())
    drafts = [d for ev, d in events if ev == "desktop_draft"]
    finals = [d for ev, d in events if ev == "desktop_prediction"]
    assert len(drafts) == 1
    assert drafts[0]["final"] is False
    assert len(finals) == 1
    assert finals[0]["tier"] == 0
    assert finals[0]["final"] is True
