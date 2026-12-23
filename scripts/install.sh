#!/usr/bin/env bash
# Installs what the app needs. Safe to run again.
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
set -e
if [ -n "${TERMUX_VERSION:-}" ] || [ -d /data/data/com.termux ]; then
  need=()
  command -v python >/dev/null || need+=(python)
  command -v adb >/dev/null || need+=(android-tools)
  [ ${#need[@]} -eq 0 ] || pkg install -y "${need[@]}"
  PY="$(command -v python)"
  if ! "$PY" -c 'import aiohttp, websockets.asyncio.client' 2>/dev/null; then
    # Pure-Python builds: no compiler needed on the phone. Speed is irrelevant here.
    AIOHTTP_NO_EXTENSIONS=1 MULTIDICT_NO_EXTENSIONS=1 YARL_NO_EXTENSIONS=1 \
    FROZENLIST_NO_EXTENSIONS=1 PROPCACHE_NO_EXTENSIONS=1 \
      "$PY" -m pip install -r "$ROOT/requirements.txt"
  fi
else
  command -v adb >/dev/null || echo "Install Android platform-tools so that 'adb' is on your PATH."
  [ -x "$ROOT/.venv/bin/python" ] || "$PY" -m venv "$ROOT/.venv"
  PY="$ROOT/.venv/bin/python"
  "$PY" -m pip install -q -r "$ROOT/requirements.txt"
fi
"$PY" - <<'PYEOF'
import sys
if sys.version_info < (3, 11):
    sys.exit("Python 3.11 or newer is required (3.13 recommended).")
import aiohttp, websockets
print(f"Python {sys.version.split()[0]}, aiohttp {aiohttp.__version__}, websockets {websockets.__version__}")
PYEOF
chmod +x "$ROOT"/*.sh "$ROOT"/scripts/*.sh
echo "Ready. Start with: ./start.sh"
