#!/usr/bin/env bash
# Starts the backend in the background.
#   --no-open     do not open the browser
#   --wake-lock   keep the CPU awake (Termux only; uses more battery)
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
open=1 wake=0
for arg in "$@"; do
  case "$arg" in
    --no-open) open=0 ;;
    --wake-lock) wake=1 ;;
    *) sed -n '2,4p' "$0"; exit 2 ;;
  esac
done

announce() {
  echo "Open:  $(login_link)"
  echo "       The link signs you in. Afterwards $URL is enough."
  [ "$open" = 1 ] && { open_link || true; }
}

[ -n "$PY" ] || { echo "Python is missing. Run: ./scripts/install.sh"; exit 1; }
if ! "$PY" -c 'import aiohttp, websockets.asyncio.client' 2>/dev/null; then
  echo "Python packages are missing. Run: ./scripts/install.sh"; exit 1
fi
command -v adb >/dev/null || echo "Warning: adb is missing. In Termux run: pkg install android-tools"

if pid="$(supervisor_pid)" && healthy; then
  echo "Already running (pid $pid)."; announce; exit 0
fi
if pid="$(server_pid)"; then
  # Its supervisor was killed; replace it with a supervised one.
  echo "Replacing a leftover backend (pid $pid)."
  "$ROOT/scripts/stop.sh" >/dev/null
fi
rm -f "$PIDFILE"

[ "$wake" = 1 ] && command -v termux-wake-lock >/dev/null && { termux-wake-lock; touch "$ADTB_HOME/wake-lock"; }
detach="$(command -v setsid || true)"
umask 077
$detach nohup bash "$ROOT/scripts/supervise.sh" </dev/null >"$OUTFILE" 2>&1 &
echo $! > "$PIDFILE"
disown 2>/dev/null || true

for _ in $(seq 60); do
  if healthy; then echo "Started (pid $(cat "$PIDFILE")). Log: $LOGFILE"; announce; exit 0; fi
  supervisor_pid >/dev/null || break
  sleep 0.25
done
echo "The backend did not start. Last lines of $OUTFILE:"
tail -n 15 "$OUTFILE"
"$ROOT/scripts/stop.sh" >/dev/null
exit 1
