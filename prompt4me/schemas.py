"""Pydantic schemas for prompt4me API, personalization, and adapters."""

from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, Field

SurfaceType = Literal["antigravity", "chatgpt", "claude", "terminal", "mobile", "generic"]
IntentType = Literal["refine", "ship", "probe", "verify", "pivot", "simplify"]
TurnStage = Literal["early_steer", "mid_verify", "late_ship"]
ExampleSource = Literal["seeded", "dna", "imported", "accepted", "edited", "manual"]
FeedbackAction = Literal["accepted", "accepted_edited", "dismissed", "manual"]


def classify_turn_stage(turn_number: int) -> TurnStage:
    if turn_number <= 2:
        return "early_steer"
    if turn_number == 3:
        return "mid_verify"
    return "late_ship"


def turn_stage_label(turn_number: int) -> str:
    if turn_number <= 2:
        return "Prompt #2 · Steer"
    if turn_number == 3:
        return "Prompt #3 · Verify"
    return f"Prompt #{turn_number} · Ship"


def turn_stage_short(turn_number: int) -> str:
    if turn_number <= 2:
        return "T2"
    if turn_number == 3:
        return "T3"
    return "T4+"


class VoiceStyle(BaseModel):
    tone: str = "direct, pragmatic, conversational"
    avg_words: float = 9.0
    median_words: float = 0.0
    casing: Literal["lowercase", "sentence", "mixed"] = "lowercase"
    trailing_punctuation: Literal["none", "minimal", "standard"] = "none"
    directness: str = "high"
    question_ratio: float = 0.25
    connector_style: str = "and"


class StyleProfile(BaseModel):
    id: str
    name: str
    handle: str
    tagline: str
    voice: VoiceStyle = Field(default_factory=VoiceStyle)
    signature_phrases: list[str] = Field(default_factory=list)
    anti_patterns: list[str] = Field(default_factory=list)
    followup_habits: list[str] = Field(default_factory=list)
    turn_progression: dict[str, str] = Field(default_factory=dict)
    avg_words_by_turn: dict[str, float] = Field(default_factory=dict)
    source: str = "seeded"
    updated_at: float = 0.0


class FollowUpExample(BaseModel):
    id: str
    profile_id: str
    assistant_context: str
    user_followup: str
    surface: SurfaceType = "antigravity"
    tags: list[str] = Field(default_factory=list)
    source: ExampleSource = "seeded"
    weight: float = 1.0
    created_at: float = 0.0
    turn_number: int = 2
    turn_stage: TurnStage = "early_steer"
    prior_user_prompt: str = ""


class RetrievedExample(BaseModel):
    example: FollowUpExample
    score: float


class ChatMessage(BaseModel):
    role: Literal["user", "assistant", "system", "tool"]
    content: str


class ThreadContextTelemetry(BaseModel):
    next_turn_number: int = 2
    turn_stage: TurnStage = "early_steer"
    effective_stage: str = "early_steer"
    turn_stage_label: str = "Prompt #2 · Steer"
    total_messages: int = 0
    raw_words: int = 0
    compressed_words: int = 0
    estimated_tokens: int = 0
    compression_ratio: float = 0.0
    goal_prompt: str = ""
    previous_user_prompt: str = ""
    latest_assistant: str = ""


class PredictRequest(BaseModel):
    surface: SurfaceType = "antigravity"
    messages: list[ChatMessage] = Field(default_factory=list)
    draft_prefix: str = ""
    profile_id: str | None = None
    model_id: str | None = None
    conversation_id: str | None = None
    temperature: float = 0.25
    mode: Literal["llm", "instant", "hybrid"] = "llm"
    bypass_cache: bool = False
    scope: Literal["desktop", "workbench", "api"] = "api"
    request_seq: int = 0


class PredictionTelemetry(BaseModel):
    model_id: str
    model_name: str
    model_size_mb: int
    mobile_ram_mb: int
    latency_ms: float
    ttfa_ms: float = 0.0
    ttft_ms: float = 0.0
    retrieval_ms: float = 0.0
    prompt_ms: float = 0.0
    predicted_ms: float = 0.0
    tokens_per_sec: float = 0.0
    prompt_tokens: int = 0
    cached_tokens: int = 0
    cache_hit_ratio: float = 0.0
    predicted_tokens: int = 0
    tier: Literal["cache", "instant", "llm"] = "llm"
    engine: str = "llama.cpp"
    engine_state: str = "ready"
    local_only: bool = True


class PredictResponse(BaseModel):
    primary: str
    alternates: list[str] = Field(default_factory=list)
    intent: IntentType = "refine"
    surface: SurfaceType = "antigravity"
    profile_id: str
    profile_name: str
    matched_cues: list[str] = Field(default_factory=list)
    retrieved_examples: list[RetrievedExample] = Field(default_factory=list)
    telemetry: PredictionTelemetry
    context: ThreadContextTelemetry | None = None
    raw_cleaned: bool = False
    prediction_id: str = ""
    request_seq: int = 0
    tier: Literal["cache", "instant", "llm"] = "llm"
    scope: str = "api"
    target_window_id: str | None = None


class FeedbackRequest(BaseModel):
    profile_id: str | None = None
    surface: SurfaceType = "antigravity"
    action: FeedbackAction
    assistant_context: str
    predicted_text: str = ""
    final_text: str = ""
    turn_number: int = 2
    prior_user_prompt: str = ""


class ProfileSelectRequest(BaseModel):
    profile_id: str


class StyleDnaImportRequest(BaseModel):
    raw_text: str
    activate: bool = True


class HistoryImportRequest(BaseModel):
    filename: str = "conversations.json"
    content: str
    encoding: Literal["text", "base64"] = "text"
    profile_id: str | None = None
    create_new_profile: bool = False
    new_profile_name: str | None = None


class HarvestScanRequest(BaseModel):
    sources: list[str] | None = None
    include_downloads: bool = True
    extra_dirs: list[str] | None = None
    profile_id: str | None = None
    create_new_profile: bool = False
    new_profile_name: str | None = None
    max_pairs: int = 50_000


class SshHarvestRequest(BaseModel):
    hosts: list[str] = Field(default_factory=list)
    profile_id: str | None = None
    create_new_profile: bool = False
    new_profile_name: str | None = None
    max_pairs: int = 50_000


class ClaudeRetentionProtectRequest(BaseModel):
    days: int = 99999


class WebSyncIngestRequest(BaseModel):
    model_config = {"populate_by_name": True}

    schema_version: str = Field(default="prompt4me-web-sync-v1", alias="schema")
    source: str = "generic_web"
    host: str = ""
    conversations: list[dict] = Field(default_factory=list)
    raw_payload: str | None = None
    profile_id: str | None = None
    create_new_profile: bool = False
    new_profile_name: str | None = None


class HistoryImportResult(BaseModel):
    format_detected: str
    conversations_scanned: int
    secondary_pairs_extracted: int
    opening_prompts_skipped: int
    new_pairs_added: int = 0
    duplicates_skipped: int = 0
    profile_id: str
    updated_voice: VoiceStyle
    avg_words_by_turn: dict[str, float] = Field(default_factory=dict)
    sample_pairs: list[dict] = Field(default_factory=list)
    total_examples: int = 0


class ModelSelectRequest(BaseModel):
    model_id: str


class ClipboardIngestRequest(BaseModel):
    text: str
    source_app: str = "ChatGPT Desktop"
    surface: SurfaceType = "chatgpt"
    draft_prefix: str = ""


class AntigravityIngestRequest(BaseModel):
    transcript_text: str | None = None
    transcript_path: str | None = None
    draft_prefix: str = ""


class SurfaceAdapterInfo(BaseModel):
    id: str
    name: str
    surface: str
    mode: Literal["active", "ready", "protocol"]
    description: str
    capabilities: list[str] = Field(default_factory=list)
    endpoint: str | None = None
