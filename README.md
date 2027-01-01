# prompt4me

**Open-source, zero-API-key follow-up prompt prediction across ANY desktop surface — powered by real local LLMs via `llama.cpp`.**

Inspired by Codex Composer Predictions and Wispr Flow, `prompt4me` predicts what **you** will say *next* after an AI responds (Prompt #2, #3, #4+), learns your voice with **zero API keys**, floats as a native always-on-top **Electron Wispr Flow pill** above ANY desktop window (**no browser extension required**), and injects editable drafts directly into the target app without ever auto-sending.

## Key Features

- **Real Desktop Always-On-Top Floating Pill (`desktop/`)**:
  - Cross-platform transparent Electron pill floating above **Antigravity Desktop**, **Chrome (ChatGPT/Claude with zero extension)**, **Terminal (`xterm` / `tmux` / `bash` / `zsh`)**, and **any native GUI app** (Slack, Cursor, VS Code, Notion, etc.).
  - Auto-switches between **light frosted glass** and **dark frosted obsidian** when focused on a terminal.
  - Global hotkeys: `Ctrl/Cmd+Shift+Space` (inject primary), `Ctrl/Cmd+Shift+1` / `2` (inject alternates), `Ctrl/Cmd+Shift+P` (capture & predict now), `Ctrl/Cmd+Shift+H` (show/hide).
- **Zero-Extension OS Watchers & Non-Destructive Injection (`prompt4me/adapters/`)**:
  - `os_window.py` — active OS window detection & surface classification (Linux X11, macOS `osascript`, Windows Win32).
  - `os_injector.py` — injects editable drafts via `xdotool type` in terminals or clipboard-preserving `Ctrl/Cmd+V` in GUI/browser windows (**never presses Enter**).
  - `os_clipboard.py` — OS clipboard watcher with self-write echo suppression & noise filtering.
  - `tmux_watcher.py` — tails live terminal output in `tmux` panes.
  - `antigravity_watcher.py` — live tails Antigravity `transcript.jsonl` files (with auto-discovery).
  - `desktop_controller.py` — per-window rolling multi-turn conversation memory + `/ws/overlay` broadcast bus.
- **Real Terminal Shell Hooks (`scripts/shell/`)**:
  - `prompt4me.bash` & `prompt4me.zsh`: press **`Alt+P`** to pre-fill `$READLINE_LINE` / `$BUFFER` at your live shell prompt (never auto-executes).
- **3-Tier Multi-Turn Context & Turn-Depth Adaptation**:
  - **Invariant DNA Prefix (KV-Cached)** keeps your `T2 / T3 / T4+` progression rules in the `system` prompt so `llama-server` reuses its KV cache across turns.
  - **Turn-Depth-Aware Retrieval** tags every example with `turn_number`, `turn_stage` (`early_steer` / `mid_verify` / `late_ship`), and `prior_user_prompt` (`1.30×` exact stage boost).
  - **Zero-LLM Rolling Thread Compressor** (`context_compressor.py`) anchors Prompt #1 (goal), digests middle turns into `T2: "…" -> "…"` arrows, preserves Prompt `#N-1`, and head+tail slices long AI replies in `<1ms`.
- **Zero-API-Key Personalization**:
  - **Style Extractor Meta-Prompt** (`prompt4me-dna-v2`) you paste into Claude/ChatGPT/Antigravity.
  - **Local History Importer** (ChatGPT `conversations.json`, Claude `conversations.json`, Antigravity `transcript.jsonl`, plain text) — skips opening prompts and computes turn-depth stylometry.
  - **Passive SQLite Learning** (`~/.prompt4me/prompt4me.db`) with seamless auto-migration.

## Local Model Catalog

| Model ID | Name | Quant | Disk Size | Est. RAM | Role |
| :--- | :--- | :--- | ---: | ---: | :--- |
| `qwen3.5-0.8b` | **Qwen3.5 0.8B** | `Q4_K_M` | 507 MB | ~780 MB | **Default desktop/edge model** (~41 tok/s on 4-core CPU, sharpest turn fidelity) |
| `qwen3-1.7b` | Qwen3 1.7B | `Q4_K_M` | 1,056 MB | ~1.5 GB | Desktop-pro tier (highest quality, slower CPU decode) |
| `qwen3-0.6b` | Qwen3 0.6B | `Q4_K_M` | 378 MB | ~580 MB | Balanced mobile/laptop option (thinking disabled) |
| `smollm2-360m` | SmolLM2 360M | `Q4_K_M` | 258 MB | ~420 MB | Ultra-lightweight mobile preset |
| `qwen2.5-0.5b` | Qwen2.5 0.5B | `Q4_K_M` | 468 MB | ~690 MB | Reliable non-thinking instruct fallback |

## Desktop Quickstart

```bash
# 1. Install Python package + download llama-server & local GGUF model
pip install -e .
prompt4me setup --models qwen3.5-0.8b qwen3-0.6b smollm2-360m

# 2. Install Electron floating pill
cd desktop && npm install && node node_modules/electron/install.js && cd ..

# 3. Launch daemon + OS watchers + always-on-top Electron floating pill
./scripts/launch_desktop.sh
# or:
prompt4me desktop
```

### Shell Hook (Bash / Zsh)

```bash
# Add to ~/.bashrc (press Alt+P to pre-fill a follow-up at your prompt)
source /path/to/prompt4me/scripts/shell/prompt4me.bash

# Add to ~/.zshrc
source /path/to/prompt4me/scripts/shell/prompt4me.zsh
```

### Universal History Harvester & Live Web Sync

Auto-harvest secondary follow-up turns (skipping opening prompts & tool-output noise) from every local AI coding tool and downloaded web export — zero API keys, zero cookies stolen, zero browser extension:

```bash
# Preview discovered local sources (Claude Code, Codex, Antigravity, Gemini CLI, Cursor, Cline, OpenCode, ~/Downloads)
prompt4me harvest --dry-run

# Harvest everything into your profile (idempotent SHA-1 deduplication)
prompt4me harvest --new-profile --name "Me"

# Copy the zero-extension live web extractor for Claude.ai, ChatGPT, Gemini, Perplexity, Grok, or DeepSeek
prompt4me web-sync --copy

# Emit a draggable javascript: bookmarklet URL
prompt4me web-sync --bookmarklet

# Import any official .zip / .json / .html / .jsonl export directly
prompt4me import ~/Downloads/chatgpt-export.zip
prompt4me import ~/Downloads/takeout-gemini.zip
prompt4me import ~/Downloads/conversations.json
```

> If a site's CSP or browser Local Network Access prompt blocks direct localhost sync, `web-extractor.js` automatically falls back to clipboard auto-ingest (while `prompt4me desktop` is running) plus a `prompt4me-web-sync-*.json` download to `~/Downloads`.

### CLI & Web Workbench

```bash
# Run web workbench only (Antigravity, ChatGPT, Claude, Terminal, Mobile views + Harvest & Web Sync Studio)
prompt4me serve

# Print copy-paste Style Extractor meta-prompt
prompt4me meta-prompt

# Pipe any terminal output directly
pytest -q | prompt4me predict --stdin --surface terminal

# Tail an Antigravity transcript.jsonl live
prompt4me watch-antigravity ~/.gemini/antigravity/transcript.jsonl
```

## License

Apache License 2.0 — see [LICENSE](LICENSE).