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

## Prompt-Anchored Pop-Up & Global Hotkeys

The bar stays **completely invisible** until a prediction is ready, then springs up **directly above your active prompt box** (Windows `GetGUIThreadInfo` + `UIAutomationClient`, macOS Accessibility, Linux X11 `xdotool`). Press **`Tab`** or **click** the suggestion to autofill (never auto-sends), watch the `✓ Filled · edit freely [Undo]` micro-capsule appear, and it dissolves back to calm.

In **terminals**, `Tab` is **never hijacked** (shell completion stays intact) — the strip auto-switches to smoked obsidian glass and shows the honest **`Ctrl ⇧ Space`** / **`⌘ ⇧ Space`** keycap instead.

| Action | Windows / Linux | macOS |
| :--- | :--- | :--- |
| Autofill Primary Draft (Chat & IDE) | `Tab` or **1-click** | `Tab` or **1-click** |
| Autofill Primary Draft (Terminals / Fallback) | `Ctrl+Shift+Space` | `⌘+Shift+Space` |
| Autofill Alternate 1 / 2 | `Ctrl+Alt+1` / `Ctrl+Alt+2` | `⌘+⌥+1` / `⌘+⌥+2` |
| Cycle Primary ↔ Alternates (then `Tab`) | `Alt+↓` / `Alt+↑` | `⌥+↓` / `⌥+↑` |
| Dismiss Pop-Up Bar (auto-fades after 20s) | `Esc` | `Esc` |
| Capture & Predict Now | `Ctrl+Alt+P` | `⌘+⌥+P` |
| Inline Quick-Tweak Draft | `Ctrl+Alt+E` | `⌘+⌥+E` |
| Undo Last Autofill (6.5s window) | `Ctrl+Alt+Z` | `⌘+⌥+Z` |
| Toggle Snooze (15 min) | `Ctrl+Alt+M` | `⌘+⌥+M` |
| Show / Hide Bar Manually | `Ctrl+Alt+H` | `⌘+⌥+H` |

Inside the **Web Workbench / Overlay SDK**, use `Tab` (accept draft or 0ms inline prefix suffix), `Alt+→` (accept next word), `Alt+]` / `Alt+[` (cycle alternates), `Alt+1` / `Alt+2` (pick alternate), `Ctrl/⌘+Z` (native undo), `Alt+R` (regenerate), `Esc` (dismiss), and `Ctrl/⌘+I` (toggle Speed Waterfall Inspector).

## Key Capabilities

- **Prompt-Anchored Machined-Glass Electron Strip (`desktop/`)**:
  - Sleek 2-line frosted optical glass bar (`700×172` shadow-safe transparent canvas, graceful 2-line wrapping on GUI windows, Win32 DIP multi-monitor support, macOS vibrancy).
  - Invisible until ready (auto-fades after 20s if untouched; hides instantly on window switch), zero-flicker `Tab` accept, JS-managed hover disclosure (`@voice`, speed telemetry, regen, edit, dismiss), `Alt+↓`/`Alt+↑` cycling across alternates, `✦ refined` lock-in when hovered, and honest dynamic keycaps.
  - Auto-switches to dark obsidian glass over terminals and suppresses predictions in sensitive windows (password managers, 1Password, Bitwarden, SSH key prompts).
  - Native Windows `KEYEVENTF_UNICODE` direct terminal typing (zero clipboard clobber), smart modifier release (never fires blind `Alt`), `OpenClipboard` retry + async restore, Win32 Job Object orphan reaping, and `Ctrl+Alt+Z` undo.
- **Native Prompt/Caret Anchor & Live Zero-Copy Watchers (`prompt4me/adapters/`, `prompt4me/server.py`)**:
  - `os_caret.py` (Win32 `GetGUIThreadInfo` caret + persistent `UIAutomationClient` helper + smart composer fallback, macOS `AXFocusedUIElement`, Linux X11 `xdotool`), `agent_watcher.py` (live-tails active **Claude Code** & **Codex** JSONL logs for predictions + passive secondary follow-up learning), `os_window.py`, `os_clipboard.py`, `os_injector.py`, `tmux_watcher.py`, and `antigravity_watcher.py`.
  - Scoped CORS & Private Network Access strictly on `/api/v1/harvest/web-ingest` and `/api/v1/harvest/synced-ids` with a per-daemon 128-bit `X-Prompt4Me-Sync-Token`; cross-origin requests to `/api/v1/desktop/*` and `/api/v1/adapters/*` return `403`.
  - Degraded zero-LLM mode serves Tier-0 Instant predictions immediately while `llama-server` boots in the background.
- **All-Time History Sync (`prompt4me/personalization/`, `web/web-extractor.js`)**:
  - **All-Time Claude Code**: reads `~/.claude/projects/**/*.jsonl`, **`CLAUDE_CONFIG_DIR`**, Claude Desktop folders, and Windows↔WSL cross-discovery ahead of never-swept all-time **`~/.claude/history.jsonl`** backfill so rich assistant replies are preserved.
  - **Claude Code Retention Guard**: `prompt4me protect-claude` (or 1-click in Studio) atomically sets `cleanupPeriodDays: 99999` in `~/.claude/settings.json` so future session logs are never deleted after 30 days.
  - **All-Time Web Extractor (Zero Extension)**: paginates every chat across **claude.ai** (all orgs + `?tree=True&rendering_mode=messages&render_all_tools=true` + Claude Code Cloud `/code_sessions`, `/claude_code/sessions`, and `/v1/sessions/{id}/events`), **chatgpt.com** (active + `is_archived=true` + **Projects** + **Codex Cloud** `/backend-api/wham/tasks/list`), **gemini.google.com**, **perplexity.ai**, **grok.com**, and **chat.deepseek.com** with `429 Retry-After` backoff, incremental `synced-ids` skipping, streaming batch flushes, `Stop & Save` button, and automatic CSP clipboard/download fallback.
  - **Multi-Machine & Full Exports**: pull other machines read-only via `--ssh HOST`, scan extra folders with `--extra-dir PATH`, merge portable `.p4m.json` bundles (`prompt4me bundle export/import`), or drop multi-shard ChatGPT/Claude/Takeout `.zip` exports (up to `512 MB` per shard) into `Import File` or `~/Downloads`.
- **Calm Web Workbench & Master-Detail Style DNA Studio (`web/`)**:
  - Vanilla HTML/CSS/JS, local system UI typography, unified light/dark tokens, collapsed-by-default Inspector with proportional Speed Waterfall (`Retrieve · Prefill · Decode` + `KV %`), and a sticky-footer macOS Settings-style Studio (`Local Agents`, `All-Time Sync`, `Style Extractor`, `Import File`, `Learned Memory`).
- **SQLite WAL + Sub-3ms Inverted-Index Retriever (10,000+ All-Time Pairs)**:
  - `PRAGMA journal_mode=WAL`, `PRAGMA data_version` external-write cache invalidation, `ON CONFLICT DO UPDATE` foreign-key safety, precomputed BM25 posting contributions with top-IDF pruning + `heapq.nlargest(128)` (`<10 ms` p95 on `10,000` pairs), and `max_pairs=50,000`.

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
prompt4me harvest --dry-run                       # Preview discovered local sources
prompt4me harvest --new-profile --name "Me"       # Harvest all-time local history (up to 50k pairs)
prompt4me harvest --ssh macbook.local --ssh dev   # Pull logs read-only from other machines
prompt4me harvest --extra-dir /path/to/backups    # Scan backup/synced directories
prompt4me protect-claude                          # Set cleanupPeriodDays=99999 in ~/.claude/settings.json
prompt4me bundle export ~/me.p4m.json             # Export portable deduplicated history bundle
prompt4me bundle import ~/me.p4m.json             # Merge bundle on another machine (SHA-1 dedupe)
prompt4me web-sync --copy                         # Copy zero-extension ALL-TIME web extractor
prompt4me web-sync --bookmarklet                  # Print draggable all-time bookmarklet URL
prompt4me import ~/Downloads/export.zip           # Import multi-shard .zip / .json / .html / .jsonl
prompt4me serve                                   # Web workbench & API daemon only
pytest -q | prompt4me predict --stdin --surface terminal
```

### Shell Hooks (Bash / Zsh)
```bash
source /path/to/prompt4me/scripts/shell/prompt4me.bash   # Alt+P in Bash
source /path/to/prompt4me/scripts/shell/prompt4me.zsh    # Alt+P in Zsh
```

## License

Apache License 2.0 — see [LICENSE](LICENSE).