# prompt4me zsh integration — press Alt+P to pre-fill a follow-up prompt into your ZLE buffer.
# NEVER auto-executes. Reads recent tmux pane output if inside tmux, else cwd + last command.

PROMPT4ME_URL="${PROMPT4ME_URL:-http://127.0.0.1:47821}"

_prompt4me_suggest_zsh() {
  local output=""
  local last_cmd=""
  if [[ -n "${TMUX:-}" ]]; then
    output="$(tmux capture-pane -p -S -30 2>/dev/null || true)"
  fi
  last_cmd="$(fc -ln -1 2>/dev/null | sed 's/^[[:space:]]*//' || true)"

  local suggestion
  suggestion="$(python3 - "$PROMPT4ME_URL" "$last_cmd" "$PWD" "$output" <<'PY'
import json, sys, urllib.request
url, cmd, cwd, out = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
payload = json.dumps({"command": cmd, "cwd": cwd, "output": out}).encode("utf-8")
req = urllib.request.Request(
    f"{url}/api/v1/adapters/terminal/ingest",
    data=payload,
    headers={"Content-Type": "application/json"},
    method="POST",
)
try:
    with urllib.request.urlopen(req, timeout=12) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        print(data.get("primary", "").replace("\n", " ").strip())
except Exception:
    pass
PY
)"
  if [[ -n "$suggestion" ]]; then
    BUFFER="$suggestion"
    CURSOR=${#BUFFER}
  fi
  zle reset-prompt
}

if [[ -o interactive ]]; then
  zle -N _prompt4me_suggest_zsh
  bindkey '^[p' _prompt4me_suggest_zsh
fi
