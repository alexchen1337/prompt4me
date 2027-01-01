"""Tests for local chat history importers, stylometry, and Style DNA parser."""

import json

import pytest

from prompt4me.personalization import (
    SAMPLE_ANTIGRAVITY_TRANSCRIPT,
    SAMPLE_CLAUDE_DNA_OUTPUT,
    analyze_stylometry,
    import_history_content,
    parse_style_dna_payload,
)


def test_chatgpt_export_skips_opening_prompts():
    export = [
        {
            "current_node": "n4",
            "mapping": {
                "n1": {
                    "parent": None,
                    "message": {"author": {"role": "user"}, "content": {"parts": ["Build me a CLI parser"]}},
                },
                "n2": {
                    "parent": "n1",
                    "message": {"author": {"role": "assistant"}, "content": {"parts": ["I wrote parser.py with argparse."]}},
                },
                "n3": {
                    "parent": "n2",
                    "message": {"author": {"role": "user"}, "content": {"parts": ["drop argparse and keep it tiny"]}},
                },
                "n4": {
                    "parent": "n3",
                    "message": {"author": {"role": "assistant"}, "content": {"parts": ["Switched to a lightweight parser."]}},
                },
            },
        }
    ]
    parsed = import_history_content("conversations.json", json.dumps(export))
    assert parsed.format_detected == "chatgpt_json"
    assert parsed.opening_prompts_skipped == 1
    assert len(parsed.pairs) == 1
    assert parsed.pairs[0].user_followup == "drop argparse and keep it tiny"
    assert "Build me a CLI parser" not in parsed.pairs[0].user_followup


def test_claude_export_extracts_secondary_followups():
    export = [
        {
            "chat_messages": [
                {"sender": "human", "text": "Design a lightweight cache"},
                {"sender": "assistant", "text": "Here is an LRU cache with TTL."},
                {"sender": "human", "text": "Add a max size cap and test eviction."},
                {"sender": "assistant", "text": "Added max_entries and test_eviction."},
                {"sender": "human", "text": "What happens under concurrent writes?"},
            ]
        }
    ]
    parsed = import_history_content("claude.json", json.dumps(export))
    assert parsed.format_detected == "claude_json"
    assert parsed.opening_prompts_skipped == 1
    assert len(parsed.pairs) == 2
    assert parsed.pairs[0].user_followup == "Add a max size cap and test eviction."


def test_antigravity_jsonl_sample():
    from prompt4me.personalization import analyze_turn_stylometry

    parsed = import_history_content("transcript.jsonl", SAMPLE_ANTIGRAVITY_TRANSCRIPT)
    assert parsed.format_detected == "antigravity_jsonl"
    assert parsed.opening_prompts_skipped == 1
    assert len(parsed.pairs) == 5
    assert [p.turn_number for p in parsed.pairs] == [2, 3, 4, 5, 6]
    assert parsed.pairs[0].turn_stage == "early_steer"
    assert parsed.pairs[1].turn_stage == "mid_verify"
    assert parsed.pairs[2].turn_stage == "late_ship"
    assert "Scaffold a fast local websocket relay" in parsed.pairs[0].prior_user_prompt
    by_turn = analyze_turn_stylometry(parsed.pairs)
    assert set(by_turn.keys()) == {"2", "3", "4+"}


def test_plain_text_transcript():
    raw = "User: Initial cold prompt\nAssistant: Implemented the API.\nUser: sick, run tests now\n"
    parsed = import_history_content("notes.txt", raw)
    assert parsed.format_detected == "plain_transcript"
    assert parsed.opening_prompts_skipped == 1
    assert len(parsed.pairs) == 1
    assert parsed.pairs[0].user_followup == "sick, run tests now"
    assert parsed.pairs[0].turn_number == 2


def test_stylometry_detects_terse_lowercase():
    voice, openers = analyze_stylometry([
        "run it now",
        "too heavy, drop redis",
        "run it with pytest",
        "nice, wire up the ui",
    ])
    assert voice.casing == "lowercase"
    assert voice.trailing_punctuation == "none"
    assert voice.avg_words < 6
    assert "run it" in openers


def test_parse_style_dna_from_fenced_markdown():
    profile, examples = parse_style_dna_payload(SAMPLE_CLAUDE_DNA_OUTPUT)
    assert "Jordan" in profile.name
    assert profile.voice.casing == "lowercase"
    assert "turn_2" in profile.turn_progression
    assert "turn_4_plus" in profile.turn_progression
    assert len(examples) == 6
    assert examples[0].source == "dna"
    assert {e.turn_stage for e in examples} == {"early_steer", "mid_verify", "late_ship"}


def test_parse_style_dna_invalid_raises():
    with pytest.raises(ValueError):
        parse_style_dna_payload("no json here at all")
