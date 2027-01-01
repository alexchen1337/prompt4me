"""Regression tests for Antigravity Windows fixes, Cursor Lexical richText, Takeout session split, and bookmarklet."""

from __future__ import annotations

import json
import sqlite3
from urllib.parse import unquote

from prompt4me.personalization.harvester import _parse_cursor_conn
from prompt4me.personalization.importers import (
    _parse_antigravity_jsonl,
    parse_gemini_takeout_html,
)
from prompt4me.personalization.web_extractor import build_bookmarklet


def test_antigravity_empty_user_response_notify_user_thought_skip_and_length():
    long_followup = "keep the sqlite wal setup flat and verify cold start timing across all four core windows builds " + ("without extra wrappers " * 18)
    assert len(long_followup) > 400

    raw = "\n".join(
        json.dumps(x)
        for x in [
            {
                "conversation_id": "win-1",
                "type": "CORTEX_STEP_TYPE_USER_INPUT",
                "userInput": {
                    "userResponse": "",
                    "items": [{"text": "<SYSTEM_MESSAGE>ignored noise</SYSTEM_MESSAGE><USER_REQUEST>Build the local tray pill</USER_REQUEST><ACTIVE_DOCUMENT>a.py</ACTIVE_DOCUMENT>"}],
                },
            },
            {
                "conversation_id": "win-1",
                "type": "CORTEX_STEP_TYPE_NOTIFY_USER",
                "notifyUser": {
                    "parts": [
                        {"thought": True, "text": "INTERNAL_THOUGHT_MUST_NOT_APPEAR"},
                        {"text": "Created the tray pill with SQLite WAL storage and local hotkeys."},
                    ]
                },
            },
            {
                "conversation_id": "win-1",
                "type": "CORTEX_STEP_TYPE_USER_INPUT",
                "userInput": {
                    "userResponse": "",
                    "items": [{"text": f"<USER_REQUEST>{long_followup}</USER_REQUEST>"}],
                },
            },
        ]
    )
    parsed = _parse_antigravity_jsonl(raw)
    assert parsed.conversations_scanned == 1
    assert parsed.opening_prompts_skipped == 1
    assert len(parsed.pairs) == 1
    pair = parsed.pairs[0]
    assert "INTERNAL_THOUGHT_MUST_NOT_APPEAR" not in pair.assistant_context
    assert "Created the tray pill" in pair.assistant_context
    assert "SYSTEM_MESSAGE" not in pair.user_followup
    assert pair.user_followup.startswith("keep the sqlite wal setup flat")
    assert 200 <= len(pair.user_followup) <= 280


def test_cursor_lexical_richtext_and_composer_data():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE cursorDiskKV (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("CREATE TABLE ItemTable (key TEXT PRIMARY KEY, value TEXT)")

    lexical_reply = json.dumps(
        {
            "root": {
                "children": [
                    {"children": [{"text": "skip the wrapper"}]},
                    {"children": [{"text": "and keep it flat"}]},
                ]
            }
        }
    )
    conn.execute(
        "INSERT INTO cursorDiskKV VALUES (?, ?)",
        (
            "composerData:lex1",
            json.dumps(
                {
                    "composerId": "lex1",
                    "fullConversationHeadersOnly": [
                        {"bubbleId": "b1", "type": 1},
                        {"bubbleId": "b2", "type": 2},
                        {"bubbleId": "b3", "type": 1},
                    ],
                }
            ),
        ),
    )
    conn.execute("INSERT INTO cursorDiskKV VALUES (?, ?)", ("bubbleId:lex1:b1", json.dumps({"text": "Build fast cache"})))
    conn.execute("INSERT INTO cursorDiskKV VALUES (?, ?)", ("bubbleId:lex1:b2", json.dumps({"text": "Added LRU cache class."})))
    conn.execute("INSERT INTO cursorDiskKV VALUES (?, ?)", ("bubbleId:lex1:b3", json.dumps({"richText": lexical_reply})))

    # Also test legacy composer.composerData inside ItemTable
    conn.execute(
        "INSERT INTO ItemTable VALUES (?, ?)",
        (
            "composer.composerData",
            json.dumps(
                {
                    "allComposers": [
                        {
                            "conversation": [
                                {"type": 1, "text": "Fix timeout bug"},
                                {"type": 2, "text": "Added 3s request timeout."},
                                {"type": 1, "text": "add retry test too"},
                            ]
                        }
                    ]
                }
            ),
        ),
    )

    convs = _parse_cursor_conn(conn)
    conn.close()
    joined = json.dumps(convs)
    assert "skip the wrapper and keep it flat" in joined
    assert "add retry test too" in joined


def test_takeout_html_splits_sessions_on_20_min_gap():
    html = """<!DOCTYPE html><html><body>
    <div class="outer-cell"><div class="content-cell">Prompted ship second session Jan 1, 2027, 2:05 PM PST<br>Shipped cleanly.</div></div>
    <div class="outer-cell"><div class="content-cell">Prompted start second session Jan 1, 2027, 2:00 PM PST<br>Second session reply.</div></div>
    <div class="outer-cell"><div class="content-cell">Prompted followup first session Jan 1, 2027, 1:05 PM PST<br>First followup done.</div></div>
    <div class="outer-cell"><div class="content-cell">Prompted start first session Jan 1, 2027, 1:00 PM PST<br>First session reply.</div></div>
    </body></html>"""
    parsed = parse_gemini_takeout_html(html)
    assert parsed.conversations_scanned == 2
    assert parsed.opening_prompts_skipped == 2
    followups = [p.user_followup for p in parsed.pairs]
    assert followups == ["followup first session", "ship second session"]


def test_bookmarklet_void_wrapper_and_url_preservation():
    bm = build_bookmarklet(daemon_url="http://127.0.0.1:47821", max_conversations=12, sync_token="tok-abc")
    assert bm.startswith("javascript:")
    decoded = unquote(bm[len("javascript:") :])
    assert decoded.startswith("void((function(){")
    assert decoded.endswith("})());")
    assert "http://127.0.0.1:47821" in decoded
    assert "tok-abc" in decoded
