#!/usr/bin/env bash
# Keeps the backend running: restarts it after a crash, not after a clean stop.
# Started by start.sh in its own session. Android has no systemd to do this.
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
cd "$ROOT" || exit 1
stopping=0 child=
trap 'stopping=1; [ -n "$child" ] && kill -TERM "$child" 2>/dev/null' TERM INT
trap '' HUP
quick=0
while :; do
  began=$(date +%s)
  "$PY" -m backend.server &
  child=$!
  wait "$child"; code=$?
  # A trapped signal interrupts `wait`; wait again for the real exit.
  while kill -0 "$child" 2>/dev/null; do wait "$child"; code=$?; done
  [ "$stopping" = 1 ] && break
  case "$code" in 0|2|3|4) break ;; esac     # stopped, bad option, already running, port in use
  if [ $(( $(date +%s) - began )) -lt 10 ]; then quick=$((quick + 1)); else quick=0; fi
  if [ "$quick" -ge 5 ]; then echo "$(date '+%F %T') backend keeps crashing, giving up"; break; fi
  echo "$(date '+%F %T') backend exited with code $code, restarting"
  sleep $((1 + quick)) & wait $!
  [ "$stopping" = 1 ] && break
done
[ "$(cat "$PIDFILE" 2>/dev/null)" = "$$" ] && rm -f "$PIDFILE"
exit "${code:-0}"
