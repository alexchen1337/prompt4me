"""SQLite local store for Style DNA profiles, turn-aware follow-up examples, and passive learning."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import uuid
from pathlib import Path

from ..schemas import (
    ExampleSource,
    FeedbackAction,
    FollowUpExample,
    StyleProfile,
    VoiceStyle,
    classify_turn_stage,
)
from .harvester import harvest_local_history
from .importers import (
    ExtractedPair,
    analyze_stylometry,
    analyze_turn_stylometry,
    import_history_content,
    parse_web_sync_payload,
)


def _starter_personas(now: float) -> list[tuple[StyleProfile, list[FollowUpExample]]]:
    personas: list[tuple[StyleProfile, list[FollowUpExample]]] = []

    alex = StyleProfile(
        id="alex-builder",
        name="Alex · Terse Builder",
        handle="@alex",
        tagline="Lowercase, rapid-fire follow-ups that cut bloat early, test on turn 3, and ship on turn 4+.",
        voice=VoiceStyle(
            tone="terse, direct, impatient with fluff, builder-native",
            avg_words=8.0,
            casing="lowercase",
            trailing_punctuation="none",
            directness="very high",
            question_ratio=0.18,
        ),
        signature_phrases=["sick,", "too heavy,", "wire up", "keep it flat", "ship it", "run it"],
        anti_patterns=["Could you please", "Thank you so much", "Would it be possible", "formal paragraphs"],
        followup_habits=[
            "cuts unnecessary wrappers and extra abstractions immediately",
            "asks to wire up tests and run them in one shot",
            "favors local/sqlite over cloud services or heavy dependencies",
            "pushes straight to working diffs before polish",
        ],
        turn_progression={
            "turn_2": "strips bloat, drops heavy wrappers, picks the flat local path",
            "turn_3": "runs pytest, checks edge cases, times latency on CPU",
            "turn_4_plus": "shows git diff and ships cleanly without extra refactor",
        },
        avg_words_by_turn={"2": 9.3, "3": 7.5, "4+": 6.3},
        source="seeded",
        updated_at=now,
    )
    alex_pairs = [
        # Turn 2: Steer
        ("I implemented the rate limiter with a Redis backend, decorator wrapper, and config class.", "too heavy, drop redis and keep it in-memory + flat", "antigravity", ["simplify"], 2, "Add rate limiting to the local API"),
        ("Here are three architectural options: browser extension, Electron wrapper, or local daemon.", "skip the extension, go local daemon + tiny overlay sdk", "chatgpt", ["pivot", "architecture"], 2, "Pick how prompt4me attaches to AI apps"),
        ("I wrote a summary explaining why sub-1B quantized models fit mobile RAM.", "just give me the size + ram table for the top 3", "claude", ["simplify", "mobile"], 2, "Compare tiny local LLMs for phones"),
        # Turn 3: Verify
        ("Added token bucket tests in tests/test_limiter.py. I have not run them yet.", "sick, run pytest and fix anything red", "antigravity", ["verify", "testing"], 3, "drop redis and keep it in-memory + flat"),
        ("Created the API endpoint returning predicted follow-up prompts as JSON.", "now hook it up to the composer and print latency in ms", "antigravity", ["verify", "perf"], 3, "keep it flat with a FastAPI predict route"),
        ("Updated the floating pill component and CSS variables for desktop light mode.", "nice, check mobile width + keyboard escape too", "antigravity", ["verify", "mobile"], 3, "build the frosted floating pill above the input"),
        # Turn 4+: Ship
        ("Fixed the failing websocket reconnect test after the timeout change. 14 passed in 0.5s.", "show git diff then ship it", "terminal", ["ship"], 4, "run pytest and fix anything red"),
        ("The script parses ChatGPT exports, skips opening prompts, and all tests pass.", "clean, wire up the cli flag and update readme", "antigravity", ["ship", "docs"], 4, "filter out first prompts, only keep follow-up replies"),
        ("All checks are green with 2 modified files remaining in the working tree.", "looks good, wrap it up and leave git clean", "antigravity", ["ship"], 4, "run the full suite once more"),
    ]
    personas.append((
        alex,
        [
            FollowUpExample(
                id=f"alex-seed-{i}",
                profile_id=alex.id,
                assistant_context=asst,
                user_followup=user,
                surface=surf,  # type: ignore[arg-type]
                tags=tags,
                source="seeded",
                weight=1.0,
                created_at=now - (20 - i),
                turn_number=tnum,
                turn_stage=classify_turn_stage(tnum),
                prior_user_prompt=prior,
            )
            for i, (asst, user, surf, tags, tnum, prior) in enumerate(alex_pairs)
        ],
    ))

    maya = StyleProfile(
        id="maya-reviewer",
        name="Maya · Staff Reviewer",
        handle="@maya",
        tagline="Crisp, invariant-driven questions that tighten architecture, verify edge cases, and gate merges.",
        voice=VoiceStyle(
            tone="analytical, calm, rigorous, staff-engineer precision",
            avg_words=16.0,
            casing="sentence",
            trailing_punctuation="standard",
            directness="high",
            question_ratio=0.62,
        ),
        signature_phrases=["What happens if", "Where is the invariant", "Prove that with", "Before we merge,", "Bound the"],
        anti_patterns=["sick", "yolo", "ship it", "missing punctuation", "vague requests"],
        followup_habits=[
            "probes crash/restart/concurrency failure modes",
            "asks for explicit caps, timeouts, and cleanup guarantees",
            "requests targeted regression tests and measured latency budgets",
            "checks privacy boundaries and local-only guarantees",
        ],
        turn_progression={
            "turn_2": "challenges assumptions, permission surface, and missing invariants",
            "turn_3": "demands targeted regression tests, eviction bounds, and crash recovery proof",
            "turn_4_plus": "audits diff hygiene, observability, and rollout safety before sign-off",
        },
        avg_words_by_turn={"2": 16.0, "3": 15.7, "4+": 14.3},
        source="seeded",
        updated_at=now,
    )
    maya_pairs = [
        # Turn 2: Steer
        ("I implemented the rate limiter with a sliding window dictionary and TTL sweep.", "What happens if traffic spikes faster than the sweep runs? Bound memory explicitly first.", "antigravity", ["probe", "safety"], 2, "Add rate limiting to the daemon"),
        ("Here are three architectural options: browser extension, Electron wrapper, or local daemon.", "Compare their OS permission surface and failure isolation before we commit to the daemon protocol.", "chatgpt", ["probe", "architecture"], 2, "Choose how to attach prompt4me"),
        ("I wrote a summary explaining why sub-1B quantized models fit mobile RAM.", "Include peak KV-cache memory under a 2K context window, not just quantized weight size.", "claude", ["probe", "mobile"], 2, "Evaluate mobile LLM options"),
        # Turn 3: Verify
        ("Added token bucket tests in tests/test_limiter.py. I have not run them yet.", "Run the suite with clock skew edge cases, and confirm zero flaky timing assertions.", "antigravity", ["verify", "testing"], 3, "Bound memory explicitly and add tests"),
        ("Created the API endpoint returning predicted follow-up prompts as JSON.", "How does the endpoint behave when llama-server restarts mid-request? Add a clean error path and retry test.", "antigravity", ["probe", "reliability"], 3, "Expose prediction over FastAPI"),
        ("Updated the floating pill component and CSS variables for desktop light mode.", "Verify focus trapping and keyboard escape behavior so pressing Tab never hijacks real form navigation.", "antigravity", ["verify", "a11y"], 3, "Implement the floating pill and ghost text"),
        # Turn 4+: Ship
        ("Fixed the failing websocket reconnect test after the timeout change. 14 passed.", "Before we merge, verify disconnected clients release references cleanly and summarize the diff.", "terminal", ["ship", "reliability"], 4, "Add a retry cap and leak test"),
        ("The script parses ChatGPT exports and skips opening prompts; all tests pass.", "Confirm malformed nodes emit actionable errors, then document the migration contract clearly.", "antigravity", ["ship", "docs"], 4, "Test malformed ChatGPT tree nodes"),
        ("All checks are green with 2 modified files remaining in the working tree.", "Confirm no debug artifacts remain and provide a brief rollback note before approval.", "antigravity", ["ship"], 4, "Summarize test coverage and edge cases"),
    ]
    personas.append((
        maya,
        [
            FollowUpExample(
                id=f"maya-seed-{i}",
                profile_id=maya.id,
                assistant_context=asst,
                user_followup=user,
                surface=surf,  # type: ignore[arg-type]
                tags=tags,
                source="seeded",
                weight=1.0,
                created_at=now - (20 - i),
                turn_number=tnum,
                turn_stage=classify_turn_stage(tnum),
                prior_user_prompt=prior,
            )
            for i, (asst, user, surf, tags, tnum, prior) in enumerate(maya_pairs)
        ],
    ))

    sam = StyleProfile(
        id="sam-designer",
        name="Sam · Product Designer",
        handle="@sam",
        tagline="Warm, sharp visual critiques across hierarchy, spacing, mobile ergonomics, and launch polish.",
        voice=VoiceStyle(
            tone="warm, discerning, visual, product-minded",
            avg_words=13.0,
            casing="sentence",
            trailing_punctuation="standard",
            directness="high",
            question_ratio=0.45,
        ),
        signature_phrases=["Nice direction —", "Can we soften", "How does this feel on", "Let's trim the", "Give the"],
        anti_patterns=["overly harsh tone", "raw backend jargon without UX impact", "dense walls of copy"],
        followup_habits=[
            "tightens visual hierarchy and whitespace around the composer",
            "checks mobile ergonomics and thumb reach above the keyboard",
            "cuts noisy badges and prefers calm editorial micro-copy",
            "tests how empty, loading, and pre-filled states read at a glance",
        ],
        turn_progression={
            "turn_2": "steers layout calm, hierarchy, and keycap breathing room",
            "turn_3": "checks loading, empty, error, and mobile thumb states",
            "turn_4_plus": "tightens micro-copy and signs off on visual polish",
        },
        avg_words_by_turn={"2": 14.0, "3": 13.5, "4+": 11.5},
        source="seeded",
        updated_at=now,
    )
    sam_pairs = [
        ("Updated the floating pill component and CSS variables for desktop light mode.", "Nice direction — can we soften the pill shadow and give the Tab keycap a bit more breathing room?", "antigravity", ["refine", "ux"], 2, "Build the floating pill UI"),
        ("I implemented the rate limiter with a sliding window dictionary and TTL sweep.", "Makes sense technically; how should we surface a calm, non-alarming hint if predictions pause?", "antigravity", ["probe", "copy"], 2, "Protect daemon against burst load"),
        ("Here are three architectural options: browser extension, Electron wrapper, or local daemon.", "The floating pill feels magical — let's keep the chrome quiet so it never fights the host UI.", "chatgpt", ["refine", "ux"], 2, "Decide how to overlay apps"),
        ("Created the API endpoint returning predicted follow-up prompts as JSON.", "Great — let's make sure the loading state avoids layout jump when the suggestion fades in.", "antigravity", ["verify", "motion"], 3, "Keep the chrome quiet and airy"),
        ("Added token bucket tests in tests/test_limiter.py. I have not run them yet.", "Once those pass, let's check the empty and dismissed composer states side by side on a phone viewport.", "antigravity", ["verify", "mobile"], 3, "Soften pill shadow and spacing"),
        ("I wrote a summary explaining why sub-1B quantized models fit mobile RAM.", "Can we turn that into a simple one-line badge in the model picker so non-ML users get it immediately?", "claude", ["simplify", "copy"], 3, "Compare mobile model sizes"),
        ("The script parses ChatGPT exports and prints the extracted conversation count.", "Let's show two real extracted pairs right after import so users feel the personalization click instantly.", "antigravity", ["ship", "onboarding"], 4, "Check empty and loaded states"),
        ("Fixed the failing websocket reconnect test after the timeout change. 14 passed.", "Awesome — swap the technical reconnect label for a subtle dot and call it ready.", "terminal", ["ship", "copy"], 4, "Check mobile viewport polish"),
    ]
    personas.append((
        sam,
        [
            FollowUpExample(
                id=f"sam-seed-{i}",
                profile_id=sam.id,
                assistant_context=asst,
                user_followup=user,
                surface=surf,  # type: ignore[arg-type]
                tags=tags,
                source="seeded",
                weight=1.0,
                created_at=now - (20 - i),
                turn_number=tnum,
                turn_stage=classify_turn_stage(tnum),
                prior_user_prompt=prior,
            )
            for i, (asst, user, surf, tags, tnum, prior) in enumerate(sam_pairs)
        ],
    ))

    return personas


class LocalStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()
        self._seed_if_empty()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _ensure_column(self, conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
        existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS profiles (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    handle TEXT NOT NULL,
                    tagline TEXT NOT NULL,
                    voice_json TEXT NOT NULL,
                    signature_phrases_json TEXT NOT NULL,
                    anti_patterns_json TEXT NOT NULL,
                    followup_habits_json TEXT NOT NULL,
                    turn_progression_json TEXT NOT NULL DEFAULT '{}',
                    avg_words_by_turn_json TEXT NOT NULL DEFAULT '{}',
                    source TEXT NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS examples (
                    id TEXT PRIMARY KEY,
                    profile_id TEXT NOT NULL,
                    assistant_context TEXT NOT NULL,
                    user_followup TEXT NOT NULL,
                    surface TEXT NOT NULL,
                    tags_json TEXT NOT NULL,
                    source TEXT NOT NULL,
                    weight REAL NOT NULL,
                    created_at REAL NOT NULL,
                    turn_number INTEGER NOT NULL DEFAULT 2,
                    turn_stage TEXT NOT NULL DEFAULT 'early_steer',
                    prior_user_prompt TEXT NOT NULL DEFAULT '',
                    FOREIGN KEY(profile_id) REFERENCES profiles(id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS feedback_events (
                    id TEXT PRIMARY KEY,
                    profile_id TEXT NOT NULL,
                    surface TEXT NOT NULL,
                    action TEXT NOT NULL,
                    assistant_context TEXT NOT NULL,
                    predicted_text TEXT NOT NULL,
                    final_text TEXT NOT NULL,
                    turn_number INTEGER NOT NULL DEFAULT 2,
                    prior_user_prompt TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS kv_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_examples_profile ON examples(profile_id);
                """
            )
            # Seamless auto-migration for existing prompt4me.db files created before turn-depth tracking.
            self._ensure_column(conn, "profiles", "turn_progression_json", "TEXT NOT NULL DEFAULT '{}'")
            self._ensure_column(conn, "profiles", "avg_words_by_turn_json", "TEXT NOT NULL DEFAULT '{}'")
            self._ensure_column(conn, "examples", "turn_number", "INTEGER NOT NULL DEFAULT 2")
            self._ensure_column(conn, "examples", "turn_stage", "TEXT NOT NULL DEFAULT 'early_steer'")
            self._ensure_column(conn, "examples", "prior_user_prompt", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "feedback_events", "turn_number", "INTEGER NOT NULL DEFAULT 2")
            self._ensure_column(conn, "feedback_events", "prior_user_prompt", "TEXT NOT NULL DEFAULT ''")

    def _seed_if_empty(self) -> None:
        with self._connect() as conn:
            count = conn.execute("SELECT COUNT(*) FROM profiles").fetchone()[0]
            if count > 0:
                return
            now = time.time()
            for profile, examples in _starter_personas(now):
                self._upsert_profile_conn(conn, profile)
                for ex in examples:
                    self._insert_example_conn(conn, ex)
            conn.execute(
                "INSERT OR REPLACE INTO kv_settings(key, value) VALUES (?, ?)",
                ("active_profile_id", "alex-builder"),
            )

    def _upsert_profile_conn(self, conn: sqlite3.Connection, profile: StyleProfile) -> None:
        conn.execute(
            """
            INSERT OR REPLACE INTO profiles (
                id, name, handle, tagline, voice_json,
                signature_phrases_json, anti_patterns_json, followup_habits_json,
                turn_progression_json, avg_words_by_turn_json,
                source, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                profile.id,
                profile.name,
                profile.handle,
                profile.tagline,
                profile.voice.model_dump_json(),
                json.dumps(profile.signature_phrases),
                json.dumps(profile.anti_patterns),
                json.dumps(profile.followup_habits),
                json.dumps(profile.turn_progression),
                json.dumps(profile.avg_words_by_turn),
                profile.source,
                profile.updated_at or time.time(),
            ),
        )

    def _insert_example_conn(self, conn: sqlite3.Connection, ex: FollowUpExample) -> None:
        conn.execute(
            """
            INSERT OR REPLACE INTO examples (
                id, profile_id, assistant_context, user_followup,
                surface, tags_json, source, weight, created_at,
                turn_number, turn_stage, prior_user_prompt
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ex.id,
                ex.profile_id,
                ex.assistant_context,
                ex.user_followup,
                ex.surface,
                json.dumps(ex.tags),
                ex.source,
                ex.weight,
                ex.created_at or time.time(),
                max(2, int(ex.turn_number)),
                ex.turn_stage or classify_turn_stage(ex.turn_number),
                ex.prior_user_prompt or "",
            ),
        )

    def _row_to_profile(self, row: sqlite3.Row) -> StyleProfile:
        keys = row.keys()
        return StyleProfile(
            id=row["id"],
            name=row["name"],
            handle=row["handle"],
            tagline=row["tagline"],
            voice=VoiceStyle.model_validate_json(row["voice_json"]),
            signature_phrases=json.loads(row["signature_phrases_json"]),
            anti_patterns=json.loads(row["anti_patterns_json"]),
            followup_habits=json.loads(row["followup_habits_json"]),
            turn_progression=json.loads(row["turn_progression_json"]) if "turn_progression_json" in keys else {},
            avg_words_by_turn=json.loads(row["avg_words_by_turn_json"]) if "avg_words_by_turn_json" in keys else {},
            source=row["source"],
            updated_at=row["updated_at"],
        )

    def _row_to_example(self, row: sqlite3.Row) -> FollowUpExample:
        keys = row.keys()
        turn_num = int(row["turn_number"]) if "turn_number" in keys and row["turn_number"] else 2
        turn_stage = row["turn_stage"] if "turn_stage" in keys and row["turn_stage"] else classify_turn_stage(turn_num)
        return FollowUpExample(
            id=row["id"],
            profile_id=row["profile_id"],
            assistant_context=row["assistant_context"],
            user_followup=row["user_followup"],
            surface=row["surface"],
            tags=json.loads(row["tags_json"]),
            source=row["source"],
            weight=row["weight"],
            created_at=row["created_at"],
            turn_number=turn_num,
            turn_stage=turn_stage,
            prior_user_prompt=row["prior_user_prompt"] if "prior_user_prompt" in keys and row["prior_user_prompt"] else "",
        )

    def _refresh_stylometry_conn(self, conn: sqlite3.Connection, profile: StyleProfile, now: float) -> StyleProfile:
        rows = conn.execute(
            "SELECT turn_number, user_followup FROM examples WHERE profile_id = ? ORDER BY created_at DESC LIMIT 250",
            (profile.id,),
        ).fetchall()
        all_followups = [r["user_followup"] for r in rows]
        turn_pairs = [(int(r["turn_number"] or 2), r["user_followup"]) for r in rows]
        updated_voice, openers = analyze_stylometry(all_followups, existing=profile.voice)
        profile.voice = updated_voice
        profile.avg_words_by_turn = analyze_turn_stylometry(turn_pairs)
        if not profile.turn_progression and len(rows) >= 3:
            w2 = profile.avg_words_by_turn.get("2", updated_voice.avg_words)
            w3 = profile.avg_words_by_turn.get("3", updated_voice.avg_words)
            w4 = profile.avg_words_by_turn.get("4+", updated_voice.avg_words)
            profile.turn_progression = {
                "turn_2": f"early steer (~{w2:.0f}w avg), narrows scope and rejects bloat",
                "turn_3": f"mid verify (~{w3:.0f}w avg), checks tests, edge cases, and details",
                "turn_4_plus": f"late ship (~{w4:.0f}w avg), closes diffs and wraps up cleanly",
            }
        profile.signature_phrases = list(dict.fromkeys(profile.signature_phrases + openers))[:10]
        profile.updated_at = now
        self._upsert_profile_conn(conn, profile)
        return profile

    def get_setting(self, key: str, default: str | None = None) -> str | None:
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM kv_settings WHERE key = ?", (key,)).fetchone()
            return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self._connect() as conn:
            conn.execute("INSERT OR REPLACE INTO kv_settings(key, value) VALUES (?, ?)", (key, value))

    def list_profiles(self) -> list[StyleProfile]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM profiles ORDER BY updated_at DESC").fetchall()
            return [self._row_to_profile(r) for r in rows]

    def get_profile(self, profile_id: str | None = None) -> StyleProfile:
        pid = profile_id or self.get_setting("active_profile_id", "alex-builder")
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM profiles WHERE id = ?", (pid,)).fetchone()
            if row is None:
                row = conn.execute("SELECT * FROM profiles ORDER BY updated_at DESC LIMIT 1").fetchone()
            if row is None:
                raise RuntimeError("No profiles found in LocalStore")
            return self._row_to_profile(row)

    def set_active_profile(self, profile_id: str) -> StyleProfile:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM profiles WHERE id = ?", (profile_id,)).fetchone()
            if row is None:
                raise KeyError(f"Profile not found: {profile_id}")
            conn.execute(
                "INSERT OR REPLACE INTO kv_settings(key, value) VALUES (?, ?)",
                ("active_profile_id", profile_id),
            )
            return self._row_to_profile(row)

    def get_examples(self, profile_id: str | None = None) -> list[FollowUpExample]:
        profile = self.get_profile(profile_id)
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM examples WHERE profile_id = ? ORDER BY created_at DESC",
                (profile.id,),
            ).fetchall()
            return [self._row_to_example(r) for r in rows]

    def count_examples(self, profile_id: str) -> int:
        with self._connect() as conn:
            return int(
                conn.execute("SELECT COUNT(*) FROM examples WHERE profile_id = ?", (profile_id,)).fetchone()[0]
            )

    def save_dna_profile(
        self,
        profile: StyleProfile,
        examples: list[FollowUpExample],
        activate: bool = True,
    ) -> StyleProfile:
        with self._connect() as conn:
            if examples and not profile.avg_words_by_turn:
                profile.avg_words_by_turn = analyze_turn_stylometry([(e.turn_number, e.user_followup) for e in examples])
            self._upsert_profile_conn(conn, profile)
            conn.execute(
                "DELETE FROM examples WHERE profile_id = ? AND source = 'dna'",
                (profile.id,),
            )
            for ex in examples:
                self._insert_example_conn(conn, ex)
            if activate:
                conn.execute(
                    "INSERT OR REPLACE INTO kv_settings(key, value) VALUES (?, ?)",
                    ("active_profile_id", profile.id),
                )
        return profile

    @staticmethod
    def _select_balanced_pairs(pairs: list[ExtractedPair], max_pairs: int) -> list[ExtractedPair]:
        if len(pairs) <= max_pairs:
            return pairs
        buckets: dict[str, list[ExtractedPair]] = {"early_steer": [], "mid_verify": [], "late_ship": []}
        for p in pairs:
            buckets.setdefault(p.turn_stage, []).append(p)
        selected: list[ExtractedPair] = []
        order = ("early_steer", "mid_verify", "late_ship")
        idx = 0
        while len(selected) < max_pairs:
            added_any = False
            for stage in order:
                bucket = buckets.get(stage) or []
                if idx < len(bucket):
                    selected.append(bucket[idx])
                    added_any = True
                    if len(selected) >= max_pairs:
                        break
            if not added_any:
                break
            idx += 1
        return selected

    @staticmethod
    def _example_dedupe_id(profile_id: str, assistant_context: str, user_followup: str) -> str:
        norm_a = " ".join((assistant_context or "")[:140].lower().split())
        norm_u = " ".join((user_followup or "").lower().split())
        digest = hashlib.sha1(f"{profile_id}|{norm_a}|{norm_u}".encode("utf-8")).hexdigest()[:16]
        return f"{profile_id}-h-{digest}"

    def import_extracted_pairs(
        self,
        pairs: list[ExtractedPair],
        *,
        format_detected: str,
        conversations_scanned: int,
        opening_prompts_skipped: int,
        source_tag: str = "imported",
        profile_id: str | None = None,
        create_new_profile: bool = False,
        new_profile_name: str | None = None,
        max_pairs: int = 600,
    ) -> dict:
        now = time.time()
        chosen = self._select_balanced_pairs(pairs, max(1, int(max_pairs)))

        if create_new_profile:
            label = (new_profile_name or f"Imported ({format_detected})").strip()[:50]
            slug = "imp-" + uuid.uuid4().hex[:8]
            voice, openers = analyze_stylometry([p.user_followup for p in chosen])
            target_profile = StyleProfile(
                id=slug,
                name=label,
                handle="@" + slug[:12],
                tagline=f"Learned from {len(chosen)} secondary follow-ups ({format_detected}).",
                voice=voice,
                signature_phrases=openers,
                anti_patterns=["generic assistant phrasing"],
                followup_habits=["inferred locally from chat history"],
                avg_words_by_turn=analyze_turn_stylometry(chosen),
                source="imported",
                updated_at=now,
            )
            with self._connect() as conn:
                self._upsert_profile_conn(conn, target_profile)
                conn.execute(
                    "INSERT OR REPLACE INTO kv_settings(key, value) VALUES (?, ?)",
                    ("active_profile_id", target_profile.id),
                )
        else:
            target_profile = self.get_profile(profile_id)

        new_pairs_added = 0
        duplicates_skipped = 0
        with self._connect() as conn:
            existing_ids = {
                row["id"]
                for row in conn.execute(
                    "SELECT id FROM examples WHERE profile_id = ?", (target_profile.id,)
                ).fetchall()
            }
            for idx, pair in enumerate(chosen):
                ex_id = self._example_dedupe_id(target_profile.id, pair.assistant_context, pair.user_followup)
                if ex_id in existing_ids:
                    duplicates_skipped += 1
                    continue
                existing_ids.add(ex_id)
                new_pairs_added += 1
                ex = FollowUpExample(
                    id=ex_id,
                    profile_id=target_profile.id,
                    assistant_context=pair.assistant_context,
                    user_followup=pair.user_followup,
                    surface=pair.surface if pair.surface in ("antigravity", "chatgpt", "claude", "terminal", "mobile") else "generic",  # type: ignore[arg-type]
                    tags=[source_tag, format_detected.split("_")[0], f"t{min(4, pair.turn_number)}"],
                    source="imported",
                    weight=1.25,
                    created_at=now + idx * 0.001,
                    turn_number=pair.turn_number,
                    turn_stage=pair.turn_stage,
                    prior_user_prompt=pair.prior_user_prompt,
                )
                self._insert_example_conn(conn, ex)

            target_profile = self._refresh_stylometry_conn(conn, target_profile, now)

        return {
            "format_detected": format_detected,
            "conversations_scanned": conversations_scanned,
            "secondary_pairs_extracted": len(pairs),
            "opening_prompts_skipped": opening_prompts_skipped,
            "new_pairs_added": new_pairs_added,
            "duplicates_skipped": duplicates_skipped,
            "profile_id": target_profile.id,
            "updated_voice": target_profile.voice,
            "avg_words_by_turn": target_profile.avg_words_by_turn,
            "sample_pairs": [
                {
                    "assistant_context": p.assistant_context,
                    "user_followup": p.user_followup,
                    "surface": p.surface,
                    "turn_number": p.turn_number,
                    "turn_stage": p.turn_stage,
                    "prior_user_prompt": p.prior_user_prompt,
                }
                for p in chosen[:5]
            ],
            "total_examples": self.count_examples(target_profile.id),
        }

    def import_history(
        self,
        filename: str,
        content: str | bytes,
        profile_id: str | None = None,
        create_new_profile: bool = False,
        new_profile_name: str | None = None,
        max_pairs: int = 600,
    ) -> dict:
        parsed = import_history_content(filename, content)
        return self.import_extracted_pairs(
            parsed.pairs,
            format_detected=parsed.format_detected,
            conversations_scanned=parsed.conversations_scanned,
            opening_prompts_skipped=parsed.opening_prompts_skipped,
            source_tag="imported",
            profile_id=profile_id,
            create_new_profile=create_new_profile,
            new_profile_name=new_profile_name,
            max_pairs=max_pairs,
        )

    def import_web_sync(
        self,
        raw_payload: str | bytes | dict,
        *,
        profile_id: str | None = None,
        create_new_profile: bool = False,
        new_profile_name: str | None = None,
        max_pairs: int = 600,
    ) -> dict:
        parsed = parse_web_sync_payload(raw_payload)
        return self.import_extracted_pairs(
            parsed.pairs,
            format_detected=parsed.format_detected,
            conversations_scanned=parsed.conversations_scanned,
            opening_prompts_skipped=parsed.opening_prompts_skipped,
            source_tag="web-sync",
            profile_id=profile_id,
            create_new_profile=create_new_profile,
            new_profile_name=new_profile_name,
            max_pairs=max_pairs,
        )

    def harvest_machine(
        self,
        sources: list[str] | None = None,
        *,
        home_dir: Path | None = None,
        include_downloads: bool = True,
        profile_id: str | None = None,
        create_new_profile: bool = False,
        new_profile_name: str | None = None,
        max_pairs: int = 600,
    ) -> dict:
        bundle = harvest_local_history(
            sources,
            home_dir=home_dir,
            include_downloads=include_downloads,
        )
        res = self.import_extracted_pairs(
            bundle.pairs,
            format_detected="local_harvest",
            conversations_scanned=bundle.total_conversations,
            opening_prompts_skipped=bundle.total_opening_skipped,
            source_tag="harvest",
            profile_id=profile_id,
            create_new_profile=create_new_profile,
            new_profile_name=new_profile_name,
            max_pairs=max_pairs,
        )
        res["sources_report"] = bundle.sources_report
        res["total_files_scanned"] = bundle.total_files_scanned
        res["errors"] = bundle.errors[:20]
        return res

    def record_feedback(
        self,
        profile_id: str | None,
        surface: str,
        action: FeedbackAction,
        assistant_context: str,
        predicted_text: str,
        final_text: str,
        turn_number: int = 2,
        prior_user_prompt: str = "",
    ) -> dict:
        profile = self.get_profile(profile_id)
        now = time.time()
        asst = assistant_context.strip()[:360]
        pred = predicted_text.strip()[:260]
        final = final_text.strip()[:260]
        turn_num = max(2, int(turn_number or 2))
        prior = (prior_user_prompt or "").strip()[:220]

        saved_example_id: str | None = None
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO feedback_events(
                    id, profile_id, surface, action, assistant_context,
                    predicted_text, final_text, turn_number, prior_user_prompt, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (f"fb-{uuid.uuid4().hex[:10]}", profile.id, surface, action, asst, pred, final, turn_num, prior, now),
            )

            if asst and action in ("accepted", "accepted_edited", "manual"):
                text_to_learn = final if final else pred
                if text_to_learn and len(text_to_learn.split()) >= 2:
                    existing = conn.execute(
                        "SELECT id, weight FROM examples WHERE profile_id = ? AND lower(user_followup) = lower(?) LIMIT 1",
                        (profile.id, text_to_learn),
                    ).fetchone()
                    if existing:
                        new_weight = min(3.0, float(existing["weight"]) + (0.25 if action == "accepted" else 0.35))
                        conn.execute(
                            "UPDATE examples SET weight = ?, created_at = ?, turn_number = ?, turn_stage = ?, prior_user_prompt = ? WHERE id = ?",
                            (new_weight, now, turn_num, classify_turn_stage(turn_num), prior, existing["id"]),
                        )
                        saved_example_id = existing["id"]
                    else:
                        source_map: dict[str, ExampleSource] = {
                            "accepted": "accepted",
                            "accepted_edited": "edited",
                            "manual": "manual",
                        }
                        weight_map = {
                            "accepted": 1.35,
                            "accepted_edited": 1.8,
                            "manual": 1.5,
                        }
                        ex = FollowUpExample(
                            id=f"{profile.id}-lrn-{uuid.uuid4().hex[:8]}",
                            profile_id=profile.id,
                            assistant_context=asst,
                            user_followup=text_to_learn,
                            surface=surface if surface in ("antigravity", "chatgpt", "claude", "terminal", "mobile") else "generic",  # type: ignore[arg-type]
                            tags=["learned", action, f"t{min(4, turn_num)}"],
                            source=source_map[action],
                            weight=weight_map[action],
                            created_at=now,
                            turn_number=turn_num,
                            turn_stage=classify_turn_stage(turn_num),
                            prior_user_prompt=prior,
                        )
                        self._insert_example_conn(conn, ex)
                        saved_example_id = ex.id

                    if action in ("accepted_edited", "manual"):
                        self._refresh_stylometry_conn(conn, profile, now)

        return {
            "ok": True,
            "profile_id": profile.id,
            "action": action,
            "turn_number": turn_num,
            "turn_stage": classify_turn_stage(turn_num),
            "saved_example_id": saved_example_id,
            "total_examples": self.count_examples(profile.id),
        }

    def stats(self, profile_id: str | None = None) -> dict:
        profile = self.get_profile(profile_id)
        with self._connect() as conn:
            total_ex = conn.execute(
                "SELECT COUNT(*) FROM examples WHERE profile_id = ?", (profile.id,)
            ).fetchone()[0]
            total_fb = conn.execute(
                "SELECT COUNT(*) FROM feedback_events WHERE profile_id = ?", (profile.id,)
            ).fetchone()[0]
            accepted = conn.execute(
                "SELECT COUNT(*) FROM feedback_events WHERE profile_id = ? AND action IN ('accepted', 'accepted_edited')",
                (profile.id,),
            ).fetchone()[0]
        return {
            "total_examples": int(total_ex),
            "total_feedback": int(total_fb),
            "accepted_count": int(accepted),
        }
