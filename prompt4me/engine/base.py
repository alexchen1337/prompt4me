"""Pluggable inference engine interface for prompt4me.

Desktop/CLI uses `LlamaServerEngine` (local `llama-server` over loopback HTTP).
Mobile/browser targets can swap in:
- iOS/Android: `llama.rn` / `llama.cpp` native binding (Metal / Vulkan)
- Browser/PWA: `wllama` (WASM GGUF) or Transformers.js (WebGPU/ONNX)
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from ..models.registry import ModelSpec
from ..schemas import ChatMessage, PredictResponse, RetrievedExample, StyleProfile, SurfaceType


class InferenceEngine(ABC):
    @property
    @abstractmethod
    def active_model(self) -> ModelSpec:
        """Currently loaded model specification."""

    @abstractmethod
    async def start(self) -> None:
        """Start local inference backend."""

    @abstractmethod
    async def stop(self) -> None:
        """Stop local inference backend cleanly."""

    @abstractmethod
    async def switch_model(self, model_id: str) -> ModelSpec:
        """Hot-swap the active local model."""

    @abstractmethod
    async def health(self) -> dict:
        """Return backend readiness and metadata."""

    @abstractmethod
    async def predict(
        self,
        *,
        profile: StyleProfile,
        retrieved: list[RetrievedExample],
        messages: list[ChatMessage],
        surface: SurfaceType,
        draft_prefix: str = "",
        temperature: float = 0.35,
        compressed=None,
    ) -> PredictResponse:
        """Generate a personalized follow-up prompt prediction."""
