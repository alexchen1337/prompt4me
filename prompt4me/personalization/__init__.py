"""Personalization subsystem: Style DNA, history importers, harvester, web sync, retriever, SQLite store."""

from .harvester import ALL_HARVEST_SOURCES, discover_sources, harvest_local_history
from .importers import (
    SAMPLE_ANTIGRAVITY_TRANSCRIPT,
    WEB_SYNC_CLIPBOARD_PREFIX,
    analyze_stylometry,
    analyze_turn_stylometry,
    import_history_content,
    import_history_path,
    parse_web_sync_payload,
)
from .meta_prompt import (
    SAMPLE_CLAUDE_DNA_OUTPUT,
    STYLE_EXTRACTOR_META_PROMPT,
    parse_style_dna_payload,
)
from .retriever import retrieve_examples
from .store import LocalStore
from .web_extractor import build_bookmarklet, build_console_snippet

__all__ = [
    "ALL_HARVEST_SOURCES",
    "LocalStore",
    "SAMPLE_ANTIGRAVITY_TRANSCRIPT",
    "SAMPLE_CLAUDE_DNA_OUTPUT",
    "STYLE_EXTRACTOR_META_PROMPT",
    "WEB_SYNC_CLIPBOARD_PREFIX",
    "analyze_stylometry",
    "analyze_turn_stylometry",
    "build_bookmarklet",
    "build_console_snippet",
    "discover_sources",
    "harvest_local_history",
    "import_history_content",
    "import_history_path",
    "parse_style_dna_payload",
    "parse_web_sync_payload",
    "retrieve_examples",
]
