#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
PYTHON="$ROOT/.venv/bin/python"
[[ -x "$PYTHON" ]] || PYTHON="$(command -v python3)"
PLIST="$HOME/Library/LaunchAgents/com.jarvis.watchdog.plist"
DOMAIN="gui/$(id -u)"
if [[ "${1:-}" == "--uninstall" ]]; then
  launchctl bootout "$DOMAIN" "$PLIST" 2>/dev/null || true
  rm -f -- "$PLIST"; exit 0
fi
mkdir -p "$(dirname "$PLIST")"
"$PYTHON" - "$PLIST" "$ROOT" "$PYTHON" <<'PY'
import plistlib,sys
path,root,python=sys.argv[1:]
with open(path,"wb") as f:
    plistlib.dump({"Label":"com.jarvis.watchdog","ProgramArguments":[python,"-m","jarvis","watchdog","--no-voice"],"RunAtLoad":True,"WorkingDirectory":root},f)
PY
launchctl bootout "$DOMAIN" "$PLIST" 2>/dev/null || true
launchctl bootstrap "$DOMAIN" "$PLIST"
