# prompt4me

**Open-source, zero-API-key follow-up prompt prediction across ANY desktop surface — instant Tier-0 suggestions in `<2 ms`, KV-warm local LLM streaming in `~568 ms` via `llama.cpp`.**

Inspired by Codex Composer Predictions and Wispr Flow, `prompt4me` predicts what **you** will say *next* after an AI responds (Prompt #2, #3, #4+), learns your voice locally with **zero API keys**, floats as a native **machined-glass Electron pill** above ANY desktop window (**no browser extension required**), and injects editable drafts without ever auto-sending.

## Measured 100× Speed Architecture (`qwen3-0.6b`, 600-pair SQLite DB, 4-core CPU)

| Tier / Path | p50 Latency | p95 Latency | KV Hit % | Speedup vs Legacy |
| :--- | ---: | ---: | ---: | ---: |
| Legacy blocking JSON (`cache_prompt=False`) | `3,224.8 ms` | — | `0.0%` | `1.0×` baseline |
| **Tier-0A Exact & Near-Dup Cache** | **`0.114 ms`** | `0.140 ms` | — | **`28,260×` faster** |
| **Tier-0B Instant Personalized Local** | **`1.21 ms`** | `4.77 ms` | — | **`2,670×` faster** |
| **Tier-1 KV-Warm Streaming LLM (`qwen3-0.6b`)** | **`568.2 ms`** | TTFT `395.3 ms` | **`66.2%`** | **`5.7×` faster** (`36.9 tok/s`) |

Run the live benchmark yourself:
```bash
python3 scripts/benchmark_speed.py --model qwen3-0.6b --trials 16 --assert-sla
```

Why **`qwen3-0.6b`** is the new default: pure-attention Qwen3 `Q4_K_M` (`378 MB`) unlocks **`66–78%` KV-cache reuse** across evolving turns and surface switches in `llama-server`, whereas hybrid recurrent SSM architectures (`qwen3.5-0.8b`) fall back to `0%` prefix reuse on CPU.

## Quickstart (2 Commands)

### macOS / Linux
```bash
pip install -e . && prompt4me setup
cd desktop && npm install && node node_modules/electron/install.js && cd ..
prompt4me desktop
```

### Windows 11 (PowerShell 5.1 / 7)
```powershell
pip install -e . ; prompt4me setup
cd desktop ; npm install ; node node_modules/electron/install.js ; cd ..
prompt4me desktop
```

Run diagnostics at any time (runtime, models, SQLite WAL, Electron binary, discovered history logs):
```bash
prompt4me doctor
```

## Global Desktop Hotkeys (Conflict-Free)

Defaults never collide with VS Code / Cursor `Ctrl/⌘+Shift+P` Command Palette:

| Action | Windows / Linux | macOS |
| :--- | :--- | :--- |
| Inject Primary Draft (never presses Enter) | `Ctrl+Shift+Space` | `⌘+Shift+Space` |
| Inject Alternate 1 / 2 | `Ctrl+Alt+1` / `Ctrl+Alt+2` | `⌘+⌥+1` / `⌘+⌥+2` |
| Capture & Predict Now | `Ctrl+Alt+P` | `⌘+⌥+P` |
| Inline Quick-Tweak Pill | `Ctrl+Alt+E` | `⌘+⌥+E` |
| Undo Last Injection (6.5s window) | `Ctrl+Alt+Z` | `⌘+⌥+Z` |
| Toggle Snooze (15 min) | `Ctrl+Alt+M` | `⌘+⌥+M` |
| Show / Hide Floating Pill | `Ctrl+Alt+H` | `⌘+⌥+H` |

Inside the **Web Workbench / Overlay SDK**, use `Tab` (accept draft or 0ms inline prefix suffix), `Alt+→` (accept next word), `Alt+]` / `Alt+[` (cycle alternates), `Alt+1` / `Alt+2` (pick alternate), `Ctrl/⌘+Z` (native undo), `Alt+R` (regenerate), `Esc` (dismiss), and `Ctrl/⌘+I` (toggle Speed Waterfall Inspector).

## Key Capabilities

- **Machined-Glass Electron Floating Pill (`desktop/`)**:
  - Shadow-safe transparent canvas (`660×216`, top/bottom bezel snap, pure DIP multi-monitor drag, macOS vibrancy).
  - Auto-switches to dark obsidian glass over terminals and suppresses predictions in sensitive windows (password managers, 1Password, Bitwarden, SSH key prompts).
  - Native Windows `KEYEVENTF_UNICODE` direct terminal typing (zero clipboard clobber), smart modifier release (never fires blind `Alt`), `OpenClipboard` retry + async restore, Win32 Job Object orphan reaping, and `Ctrl+Alt+Z` undo.
- **Zero-Extension OS Watchers & Security (`prompt4me/adapters/`, `prompt4me/server.py`)**:
  - `os_window.py`, `os_clipboard.py` (lock-free `GetClipboardSequenceNumber()` polling), `os_injector.py`, `tmux_watcher.py`, `antigravity_watcher.py` (tails `~/.gemini/antigravity/brain` & `~/.gemini/jetski/brain`).
  - Scoped CORS & Private Network Access strictly on `/api/v1/harvest/web-ingest` with a per-daemon 128-bit `X-Prompt4Me-Sync-Token`; cross-origin requests to `/api/v1/desktop/*` and `/api/v1/adapters/*` return `403`.
  - Degraded zero-LLM mode serves Tier-0 Instant predictions immediately while `llama-server` boots in the background.
- **Universal Local & Web History Harvester (`prompt4me/personalization/`)**:
  - Read-only SHA-1 deduplicated scanning across **Claude Code**, **Codex CLI/App**, **Antigravity** (including Cortex step envelopes & Gemini `thought`-filtered `parts`), **Gemini CLI**, **Cursor** (indexed `cursorDiskKV` PK range scan + Lexical `richText`), **Cline / Roo Code**, **OpenCode**, and `~/Downloads` (ChatGPT/Claude/Gemini Takeout `.zip`, `MyActivity.html` with 20-min session splitting).
  - `prompt4me web-sync --copy` / `--bookmarklet` (`void((function(){...})())` safe wrapper) for **claude.ai**, **chatgpt.com**, **gemini.google.com**, **perplexity.ai**, **grok.com**, and **chat.deepseek.com** with automatic CSP clipboard/download fallback.
- **Calm Web Workbench & Master-Detail Style DNA Studio (`web/`)**:
  - Vanilla HTML/CSS/JS, local system UI typography, unified light/dark tokens, collapsed-by-default Inspector with proportional Speed Waterfall (`Retrieve · Prefill · Decode` + `KV %`), and a sticky-footer macOS Settings-style Studio (`Local Agents`, `Web Chat Sync`, `Style Extractor`, `Import File`, `Learned Memory`).
- **SQLite WAL + Cached Inverted-Index Retriever**:
  - `PRAGMA journal_mode=WAL`, `PRAGMA data_version` external-write cache invalidation, `ON CONFLICT DO UPDATE` foreign-key safety, Porter-lite stemmed inverted index, and round-robin balancing across `(surface, turn_stage)`.

## Local Model Catalog

| Model ID | Name | Quant | Disk Size | Est. RAM | Role |
| :--- | :--- | :--- | ---: | ---: | :--- |
| **`qwen3-0.6b`** | **Qwen3 0.6B** | `Q4_K_M` | **378 MB** | **~580 MB** | **Default** (`66–78%` KV cache reuse, fast desktop + mobile) |
| `qwen3.5-0.8b` | Qwen3.5 0.8B | `Q4_K_M` | 507 MB | ~780 MB | Optional hybrid SSM model (`0%` KV rollback on CPU) |
| `smollm2-360m` | SmolLM2 360M | `Q4_K_M` | 258 MB | ~420 MB | Ultra-lightweight mobile preset (`47.2 tok/s`, `64.5%` KV) |
| `qwen2.5-0.5b` | Qwen2.5 0.5B | `Q4_K_M` | 468 MB | ~690 MB | Reliable non-thinking instruct fallback (`67.2%` KV) |
| `qwen3-1.7b` | Qwen3 1.7B | `Q4_K_M` | 1,056 MB | ~1.5 GB | Desktop-pro tier (higher quality, slower CPU decode) |

## Useful CLI Commands

```bash
prompt4me harvest --dry-run                 # Preview discovered local sources
prompt4me harvest --new-profile --name "Me" # Harvest into your voice profile
prompt4me web-sync --copy                   # Copy zero-extension web extractor
prompt4me web-sync --bookmarklet            # Print draggable bookmarklet URL
prompt4me import ~/Downloads/export.zip     # Import .zip / .json / .html / .jsonl
prompt4me serve                             # Web workbench & API daemon only
pytest -q | prompt4me predict --stdin --surface terminal
```

### Shell Hooks (Bash / Zsh)
```bash
source /path/to/prompt4me/scripts/shell/prompt4me.bash   # Alt+P in Bash
source /path/to/prompt4me/scripts/shell/prompt4me.zsh    # Alt+P in Zsh
```

## License

Apache License 2.0 — see [LICENSE](LICENSE).