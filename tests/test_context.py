"""Tests for rolling conversation compressor and anti-repetition guard."""

from prompt4me.engine.context_compressor import compress_conversation
from prompt4me.engine.prompt_builder import sanitize_prediction
from prompt4me.personalization import LocalStore
from prompt4me.schemas import ChatMessage


def test_compress_turn_2_no_prior_or_middle():
    msgs = [
        ChatMessage(role="user", content="Add rate limiting to the API."),
        ChatMessage(role="assistant", content="I implemented Redis rate limiting with a config wrapper."),
    ]
    ctx = compress_conversation(msgs)
    assert ctx.next_turn_number == 2
    assert ctx.turn_stage == "early_steer"
    assert ctx.turn_stage_label == "Prompt #2 · Steer"
    assert ctx.goal_prompt == "Add rate limiting to the API."
    assert ctx.previous_user_prompt == ""
    assert ctx.middle_digest == ""
    assert "Prior user prompt:" not in ctx.rendered_prompt
    assert "Earlier:" not in ctx.rendered_prompt


def test_compress_turn_3_anchors_goal_and_prior():
    msgs = [
        ChatMessage(role="user", content="Add rate limiting to the API."),
        ChatMessage(role="assistant", content="I implemented Redis rate limiting."),
        ChatMessage(role="user", content="too heavy, drop redis and keep it in-memory"),
        ChatMessage(role="assistant", content="Dropped Redis and added tests. Not run yet."),
    ]
    ctx = compress_conversation(msgs)
    assert ctx.next_turn_number == 3
    assert ctx.turn_stage == "mid_verify"
    assert ctx.turn_stage_label == "Prompt #3 · Verify"
    assert ctx.goal_prompt == "Add rate limiting to the API."
    assert ctx.previous_user_prompt == "too heavy, drop redis and keep it in-memory"
    assert ctx.middle_digest == ""
    assert "Prior user prompt:" in ctx.rendered_prompt


def test_compress_12_turn_conversation_preserves_tail_question_and_caps_budget():
    msgs = [ChatMessage(role="user", content="Build a resilient offline sync engine for mobile notes.")]
    for i in range(1, 6):
        msgs.append(ChatMessage(role="assistant", content=f"Iteration {i}: " + ("details " * 30) + f"completed step {i}."))
        msgs.append(ChatMessage(role="user", content=f"steer step {i} keep sqlite simple and fast"))
    long_last_ai = (
        "Final summary of sync engine changes with WAL mode and conflict resolution. "
        + ("implementation detail explaining queue flush batching and retry jitter. " * 25)
        + "All 22 tests passed in 0.7s. Ready to inspect git diff or ship it?"
    )
    msgs.append(ChatMessage(role="assistant", content=long_last_ai))

    ctx = compress_conversation(msgs)
    assert ctx.next_turn_number == 7
    assert ctx.turn_stage == "late_ship"
    assert ctx.middle_digest != ""
    assert ctx.estimated_tokens < 320
    assert ctx.compression_ratio > 0.3
    assert "Ready to inspect git diff or ship it?" in ctx.latest_assistant
    assert "Build a resilient offline sync engine" in ctx.goal_prompt


def test_anti_repetition_rejects_prior_user_prompt(tmp_path):
    store = LocalStore(tmp_path / "t.db")
    profile = store.get_profile("alex-builder")
    prior = "too heavy, drop redis and keep it flat"
    primary, alts, _, cleaned = sanitize_prediction(
        '{"primary": "too heavy, drop redis and keep it flat", "alternates": ["drop redis and keep it flat", "run pytest and show failures"], "intent": "verify"}',
        profile=profile,
        surface="antigravity",
        assistant_echo="Removed Redis and added tests.",
        previous_user_prompt=prior,
        turn_stage="mid_verify",
    )
    assert cleaned is True
    assert primary.lower() != prior.lower()
    assert len(alts) == 2
    assert all(a.lower() != prior.lower() for a in alts)
