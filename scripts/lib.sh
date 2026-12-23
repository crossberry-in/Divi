# Shared by the scripts in this folder. Needs only bash, python and coreutils.
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export ADTB_HOME="${ADTB_HOME:-$HOME/.android-devtools-browser}"
export ADTB_PORT="${ADTB_PORT:-8765}"
PIDFILE="$ADTB_HOME/supervisor.pid"
LOCKFILE="$ADTB_HOME/server.lock"
LOGFILE="$ADTB_HOME/server.log"
OUTFILE="$ADTB_HOME/console.log"
URL="http://127.0.0.1:$ADTB_PORT"
mkdir -p "$ADTB_HOME" && chmod 700 "$ADTB_HOME"

if [ -x "$ROOT/.venv/bin/python" ]; then PY="$ROOT/.venv/bin/python"
else PY="$(command -v python3 || command -v python || true)"; fi

# Prints the pid in file $1 if that process exists and its command line
# contains $2. A recycled pid therefore never looks like ours.
live_pid() {
  local pid
  pid="$(cat "$1" 2>/dev/null)" || return 1
  case "$pid" in ''|*[!0-9]*) return 1 ;; esac
  { tr '\0' ' ' < "/proc/$pid/cmdline"; } 2>/dev/null | grep -qF -- "$2" || return 1
  echo "$pid"
}
supervisor_pid() { live_pid "$PIDFILE" "supervise.sh"; }
server_pid() { live_pid "$LOCKFILE" "backend.server"; }

# True when *our* server answers (not merely something on that port).
healthy() {
  "$PY" - "$URL/healthz" <<'PYEOF' 2>/dev/null
import json, sys, urllib.request
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
sys.exit(json.load(opener.open(sys.argv[1], timeout=2)).get("app") != "android-devtools-browser")
PYEOF
}

login_link() { echo "$URL/?token=$(cat "$ADTB_HOME/token")"; }

open_link() {
  if command -v termux-open-url >/dev/null; then termux-open-url "$(login_link)" && return 0; fi
  if command -v xdg-open >/dev/null; then xdg-open "$(login_link)" >/dev/null 2>&1 && return 0; fi
  return 1
}
