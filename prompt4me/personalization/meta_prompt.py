"""Zero-API-key Style Extractor meta-prompt (v2 with turn-depth progression) and resilient parser."""

from __future__ import annotations

import json
import re
import time
import uuid

from ..schemas import FollowUpExample, StyleProfile, VoiceStyle, classify_turn_stage

STYLE_EXTRACTOR_META_PROMPT = """Analyze my past conversations with you (memory + chat history) and extract a compact JSON "Prompt DNA" profile describing HOW I write secondary follow-up messages — NOT my initial opening prompts, only what I say AFTER you respond.

Focus on:
1. How terse or detailed my follow-ups are (average word count).
2. My casing and punctuation habits (e.g., all lowercase, no trailing periods, sentence case).
3. How my follow-ups shift across turns:
   - turn_2: how I steer right after your first draft/plan
   - turn_3: how I verify, probe edge cases, or tighten details after you adjust
   - turn_4_plus: how I wrap up, diff, or ship late in a thread
4. Phrases I actually repeat, and things I NEVER say.
5. 6 short anonymized example pairs with turn_number (2, 3, or 4) and optional prior_user_prompt.

Return ONLY valid JSON matching this schema (no commentary):
{
  "schema": "prompt4me-dna-v2",
  "name": "Short label for my style",
  "tagline": "One-line summary",
  "voice": {
    "tone": "3-5 adjectives",
    "avg_words": 9,
    "casing": "lowercase | sentence | mixed",
    "trailing_punctuation": "none | minimal | standard",
    "directness": "high | medium",
    "question_ratio": 0.25
  },
  "turn_progression": {
    "turn_2": "how I steer right after the first AI draft",
    "turn_3": "how I verify or dig into edge cases on turn 3",
    "turn_4_plus": "how I ship, diff, or finalize on turn 4+"
  },
  "signature_phrases": ["...", "...", "..."],
  "anti_patterns": ["...", "...", "..."],
  "followup_habits": ["...", "...", "..."],
  "few_shot_pairs": [
    {
      "turn_number": 2,
      "prior_user_prompt": "optional summary of my previous prompt",
      "assistant_context": "1-sentence summary of what the AI just responded",
      "user_followup": "exact short follow-up in my voice",
      "tags": ["coding"]
    }
  ]
}"""

SAMPLE_CLAUDE_DNA_OUTPUT = """Sure — based on our past threads, here is your extracted Prompt DNA JSON:

```json
{
  "schema": "prompt4me-dna-v2",
  "name": "Jordan · Ship-Fast Architect",
  "tagline": "Blunt, lowercase, turn-aware follow-ups that cut scope early and benchmark before shipping.",
  "voice": {
    "tone": "blunt, pragmatic, fast-moving, allergic to fluff",
    "avg_words": 8,
    "casing": "lowercase",
    "trailing_punctuation": "none",
    "directness": "high",
    "question_ratio": 0.3
  },
  "turn_progression": {
    "turn_2": "cuts heavy abstractions and narrows scope to the smallest local slice",
    "turn_3": "asks to time latency, run tests, and check failure modes",
    "turn_4_plus": "reviews the diff and ships cleanly with zero extra polish"
  },
  "signature_phrases": [
    "wait why",
    "strip that down",
    "prove it with",
    "nice, now",
    "keep it local"
  ],
  "anti_patterns": [
    "Could you please",
    "Thank you for",
    "As an AI",
    "multi-paragraph framing",
    "trailing exclamation marks"
  ],
  "followup_habits": [
    "asks for the smallest runnable diff first",
    "challenges unnecessary abstractions or cloud dependencies",
    "pushes to benchmark latency before polishing",
    "asks for mobile/edge footprint numbers"
  ],
  "few_shot_pairs": [
    {
      "turn_number": 2,
      "prior_user_prompt": "Build a caching layer for prediction results",
      "assistant_context": "I added a caching layer with Redis, connection pooling, and a config wrapper.",
      "user_followup": "too heavy, strip redis and just use sqlite locally",
      "tags": ["simplify", "architecture"]
    },
    {
      "turn_number": 2,
      "prior_user_prompt": "Sketch the onboarding flow for prompt4me",
      "assistant_context": "Drafted the onboarding flow with four configuration screens.",
      "user_followup": "cut it to one screen, copy-paste prompt + drop zone",
      "tags": ["simplify", "ux"]
    },
    {
      "turn_number": 3,
      "prior_user_prompt": "strip redis and use sqlite locally",
      "assistant_context": "The endpoint passes unit tests and returns predictions in JSON.",
      "user_followup": "nice, now time it on cpu and print tok/s",
      "tags": ["verify", "perf"]
    },
    {
      "turn_number": 3,
      "prior_user_prompt": "quantize the sub-1B candidates",
      "assistant_context": "I quantized the model options for desktop and phone deployment.",
      "user_followup": "which one actually fits comfortably under 500mb ram on mobile",
      "tags": ["probe", "mobile"]
    },
    {
      "turn_number": 4,
      "prior_user_prompt": "time it on cpu and print tok/s",
      "assistant_context": "Refactored the retry loop, ran pytest (14 passed), and updated error messages.",
      "user_followup": "show git diff then ship it",
      "tags": ["ship", "verify"]
    },
    {
      "turn_number": 4,
      "prior_user_prompt": "keep it surface-agnostic with a local daemon",
      "assistant_context": "Wired the daemon and WebSocket relay; all integration checks are green.",
      "user_followup": "looks clean, lock it in and update the readme",
      "tags": ["ship", "docs"]
    }
  ]
}
```

Let me know if you want to tweak any of those habits before pasting into prompt4me."""


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug[:36] or f"custom-{uuid.uuid4().hex[:6]}"


def _extract_json_object(raw_text: str) -> dict:
    cleaned = raw_text.strip()
    if not cleaned:
        raise ValueError("Style DNA input is empty.")

    for match in re.finditer(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, flags=re.DOTALL | re.IGNORECASE):
        try:
            return json.loads(match.group(1))
        except json.JSONDecodeError:
            continue

    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        try:
            parsed = json.loads(cleaned[start : end + 1])
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError as exc:
            raise ValueError(f"Could not parse JSON inside pasted Style DNA: {exc}") from exc

    raise ValueError("No valid JSON object found. Paste the JSON output from the Style Extractor prompt.")


def parse_style_dna_payload(raw_text: str) -> tuple[StyleProfile, list[FollowUpExample]]:
    data = _extract_json_object(raw_text)
    now = time.time()

    name = str(data.get("name") or "Imported Style DNA").strip()[:60]
    profile_id = _slugify(name)
    handle = "@" + profile_id.replace("-", "")[:18]
    tagline = str(data.get("tagline") or "Extracted from your past follow-up prompts.").strip()[:140]

    voice_raw = data.get("voice") if isinstance(data.get("voice"), dict) else {}
    casing = str(voice_raw.get("casing") or "lowercase").lower()
    if casing not in ("lowercase", "sentence", "mixed"):
        casing = "mixed"
    punct = str(voice_raw.get("trailing_punctuation") or "none").lower()
    if punct not in ("none", "minimal", "standard"):
        punct = "minimal"
    try:
        avg_words = float(voice_raw.get("avg_words") or 9.0)
    except (TypeError, ValueError):
        avg_words = 9.0
    avg_words = max(3.0, min(35.0, avg_words))
    try:
        q_ratio = float(voice_raw.get("question_ratio") or 0.25)
    except (TypeError, ValueError):
        q_ratio = 0.25
    q_ratio = max(0.0, min(1.0, q_ratio))

    voice = VoiceStyle(
        tone=str(voice_raw.get("tone") or "direct, pragmatic").strip()[:120],
        avg_words=round(avg_words, 1),
        casing=casing,  # type: ignore[arg-type]
        trailing_punctuation=punct,  # type: ignore[arg-type]
        directness=str(voice_raw.get("directness") or "high").strip()[:40],
        question_ratio=round(q_ratio, 2),
    )

    tp_raw = data.get("turn_progression") if isinstance(data.get("turn_progression"), dict) else {}
    turn_progression = {
        "turn_2": str(tp_raw.get("turn_2") or "steers direction and trims unnecessary complexity").strip()[:120],
        "turn_3": str(tp_raw.get("turn_3") or "verifies behavior, runs tests, or probes edge cases").strip()[:120],
        "turn_4_plus": str(tp_raw.get("turn_4_plus") or "reviews diff and wraps up to ship cleanly").strip()[:120],
    }

    def _str_list(key: str, limit: int = 8) -> list[str]:
        val = data.get(key)
        if not isinstance(val, list):
            return []
        return [str(x).strip()[:100] for x in val if str(x).strip()][:limit]

    profile = StyleProfile(
        id=profile_id,
        name=name,
        handle=handle,
        tagline=tagline,
        voice=voice,
        signature_phrases=_str_list("signature_phrases", 8),
        anti_patterns=_str_list("anti_patterns", 8),
        followup_habits=_str_list("followup_habits", 8),
        turn_progression=turn_progression,
        source="dna",
        updated_at=now,
    )

    examples: list[FollowUpExample] = []
    raw_pairs = data.get("few_shot_pairs") or data.get("examples") or []
    if isinstance(raw_pairs, list):
        for idx, item in enumerate(raw_pairs[:20]):
            if not isinstance(item, dict):
                continue
            asst = str(item.get("assistant_context") or item.get("assistant") or "").strip()
            user = str(item.get("user_followup") or item.get("user") or "").strip()
            if not asst or not user:
                continue
            try:
                turn_num = max(2, int(item.get("turn_number") or (2 + (idx % 3))))
            except (TypeError, ValueError):
                turn_num = 2 + (idx % 3)
            prior = str(item.get("prior_user_prompt") or "").strip()[:200]
            tags = item.get("tags") if isinstance(item.get("tags"), list) else []
            examples.append(
                FollowUpExample(
                    id=f"{profile_id}-dna-{idx}-{uuid.uuid4().hex[:6]}",
                    profile_id=profile_id,
                    assistant_context=asst[:400],
                    user_followup=user[:280],
                    surface="generic",
                    tags=[str(t).strip().lower() for t in tags[:4] if str(t).strip()],
                    source="dna",
                    weight=1.4,
                    created_at=now,
                    turn_number=turn_num,
                    turn_stage=classify_turn_stage(turn_num),
                    prior_user_prompt=prior,
                )
            )

    return profile, examples
