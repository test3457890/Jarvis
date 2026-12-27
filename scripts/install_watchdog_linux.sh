#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
PYTHON="$ROOT/.venv/bin/python"
[[ -x "$PYTHON" ]] || PYTHON="$(command -v python3)"
DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
UNIT="$DIR/jarvis-watchdog.service"
if [[ "${1:-}" == "--uninstall" ]]; then
  systemctl --user disable --now jarvis-watchdog.service || true
  rm -f -- "$UNIT"; systemctl --user daemon-reload; exit 0
fi
mkdir -p "$DIR"
"$PYTHON" - "$UNIT" "$ROOT" "$PYTHON" <<'PY'
import sys
p,root,exe=sys.argv[1:]
def quote(s):
    if "\n" in s or "\r" in s: raise ValueError("Invalid path")
    return '"'+s.replace("\\","\\\\").replace('"','\\"').replace('%','%%').replace('$','$$')+'"'
with open(p,"w") as f:
    f.write("[Unit]\nDescription=Jarvis watchdog\n[Service]\nType=simple\nWorkingDirectory="+quote(root)+"\nExecStart="+quote(exe)+" -m jarvis watchdog --no-voice\n[Install]\nWantedBy=default.target\n")
PY
systemctl --user daemon-reload
systemctl --user enable --now jarvis-watchdog.service
