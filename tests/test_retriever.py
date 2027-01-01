"""Tests for BM25/cosine retriever and SQLite passive learning feedback boost."""

from pathlib import Path

from prompt4me.personalization import LocalStore, retrieve_examples


def test_retriever_ranks_relevant_followup_first(tmp_path: Path):
    store = LocalStore(tmp_path / "test.db")
    examples = store.get_examples("alex-builder")
    retrieved = retrieve_examples(
        "I added token bucket tests in tests/test_limiter.py and need to run pytest.",
        examples,
        k=3,
        surface="antigravity",
    )
    assert len(retrieved) == 3
    assert "pytest" in retrieved[0].example.user_followup.lower()


def test_feedback_reinforces_edited_and_manual_replies(tmp_path: Path):
    store = LocalStore(tmp_path / "test.db")
    before = len(store.get_examples("alex-builder"))

    res_edit = store.record_feedback(
        profile_id="alex-builder",
        surface="antigravity",
        action="accepted_edited",
        assistant_context="Added YAML loader and circuit breaker class for daemon.",
        predicted_text="sick, run tests now",
        final_text="strip yaml and keep it flat, then run pytest",
    )
    assert res_edit["ok"] is True
    assert res_edit["total_examples"] == before + 1

    examples = store.get_examples("alex-builder")
    top = retrieve_examples("YAML loader and circuit breaker class", examples, k=1)[0]
    assert top.example.user_followup == "strip yaml and keep it flat, then run pytest"
    assert top.example.weight == 1.8
    assert top.example.source == "edited"

    # Second accepted hit should boost weight further without duplicating.
    res_acc = store.record_feedback(
        profile_id="alex-builder",
        surface="antigravity",
        action="accepted",
        assistant_context="YAML loader and circuit breaker",
        predicted_text="strip yaml and keep it flat, then run pytest",
        final_text="strip yaml and keep it flat, then run pytest",
    )
    assert res_acc["total_examples"] == before + 1
    refreshed = [e for e in store.get_examples("alex-builder") if e.id == res_edit["saved_example_id"]][0]
    assert refreshed.weight > 1.8


def test_retriever_promotes_matching_turn_stage(tmp_path: Path):
    store = LocalStore(tmp_path / "test_turns.db")
    examples = store.get_examples("alex-builder")

    t2 = retrieve_examples(
        "I drafted the module with multiple options and tests.",
        examples,
        k=1,
        target_turn_number=2,
    )
    t4 = retrieve_examples(
        "All checks are green and files are ready.",
        examples,
        k=1,
        target_turn_number=5,
    )
    assert t2[0].example.turn_stage == "early_steer"
    assert t4[0].example.turn_stage == "late_ship"


def test_sqlite_auto_migration_from_v1_schema(tmp_path: Path):
    import sqlite3

    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE profiles (
            id TEXT PRIMARY KEY, name TEXT, handle TEXT, tagline TEXT,
            voice_json TEXT, signature_phrases_json TEXT, anti_patterns_json TEXT,
            followup_habits_json TEXT, source TEXT, updated_at REAL
        );
        CREATE TABLE examples (
            id TEXT PRIMARY KEY, profile_id TEXT, assistant_context TEXT,
            user_followup TEXT, surface TEXT, tags_json TEXT, source TEXT,
            weight REAL, created_at REAL
        );
        CREATE TABLE feedback_events (
            id TEXT PRIMARY KEY, profile_id TEXT, surface TEXT, action TEXT,
            assistant_context TEXT, predicted_text TEXT, final_text TEXT, created_at REAL
        );
        CREATE TABLE kv_settings (key TEXT PRIMARY KEY, value TEXT);
        INSERT INTO profiles VALUES (
            'legacy-user', 'Legacy', '@legacy', 'Old v1 profile',
            '{}', '[]', '[]', '[]', 'seeded', 1.0
        );
        INSERT INTO examples VALUES (
            'legacy-ex-1', 'legacy-user', 'AI replied.', 'keep it simple',
            'generic', '[]', 'seeded', 1.0, 1.0
        );
        """
    )
    conn.close()

    # Opening with LocalStore should migrate missing columns cleanly without losing v1 rows.
    store = LocalStore(db_path)
    conn = sqlite3.connect(db_path)
    ex_cols = {r[1] for r in conn.execute("PRAGMA table_info(examples)").fetchall()}
    prof_cols = {r[1] for r in conn.execute("PRAGMA table_info(profiles)").fetchall()}
    conn.close()
    assert {"turn_number", "turn_stage", "prior_user_prompt"}.issubset(ex_cols)
    assert {"turn_progression_json", "avg_words_by_turn_json"}.issubset(prof_cols)
    assert store.get_profile("legacy-user").turn_progression == {}
    exs = store.get_examples("legacy-user")
    assert len(exs) == 1
    assert exs[0].turn_number == 2
    assert exs[0].turn_stage == "early_steer"

