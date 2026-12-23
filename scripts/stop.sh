#!/usr/bin/env bash
# Stops the backend gracefully. The adb server and other devices are untouched.
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
sup="$(supervisor_pid)"; srv="$(server_pid)"
if [ -z "$sup$srv" ]; then
  rm -f "$PIDFILE"; echo "Not running."; exit 0
fi
kill -TERM ${sup:-$srv} 2>/dev/null
for _ in $(seq 48); do
  { [ -n "$sup" ] && kill -0 "$sup" 2>/dev/null; } || { [ -n "$srv" ] && kill -0 "$srv" 2>/dev/null; } || break
  sleep 0.25
done
for pid in $sup $srv; do
  if kill -0 "$pid" 2>/dev/null; then echo "Forcing pid $pid to stop."; kill -KILL "$pid" 2>/dev/null; fi
done
rm -f "$PIDFILE"
if [ -e "$ADTB_HOME/wake-lock" ]; then rm -f "$ADTB_HOME/wake-lock"; command -v termux-wake-unlock >/dev/null && termux-wake-unlock; fi
echo "Stopped."
