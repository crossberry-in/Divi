#!/usr/bin/env bash
# Shows whether the backend runs and what it is connected to.
#   --open   open the signed-in page in the browser
#   --log    print the last 40 log lines
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
case "${1:-}" in
  --log) exec tail -n 40 "$LOGFILE" ;;
  --open|'') ;;
  *) sed -n '2,4p' "$0"; exit 2 ;;
esac
sup="$(supervisor_pid)"; srv="$(server_pid)"
if [ -z "$srv" ]; then
  if [ -n "$sup" ]; then echo "Restarting after a crash (supervisor pid $sup). See ./status.sh --log"; exit 1; fi
  if [ -e "$PIDFILE" ]; then echo "Not running: it ended unexpectedly. Start it again with ./start.sh"; else echo "Not running."; fi
  exit 3
fi
echo "Running    pid $srv${sup:+, supervisor $sup}"
[ -n "$sup" ] || echo "Warning    no supervisor: it will not restart after a crash. Run ./start.sh"
"$PY" - "$URL/api/status" "$ADTB_HOME/token" <<'PYEOF'
import json, sys, urllib.request
req = urllib.request.Request(sys.argv[1], headers={"Cookie": "adtb_session=" + open(sys.argv[2]).read().strip()})
try:
    s = json.load(urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=4))
except OSError as exc:
    sys.exit(f"Backend    not answering ({exc})")
print(f"Connection {s['phase']}: {s['message']}")
if s["hint"]:
    print(f"           {s['hint']}")
if s["phase"] == "connected":
    print(f"Device     {s['device']} ({s['serial']}), {s['method']}")
    print(f"Browser    {s['browser'].get('Browser')} via 127.0.0.1:{s['port']} -> {s['socket']}")
PYEOF
echo "Address    $URL"
echo "Sign in    $(login_link)"
if [ "${1:-}" = --open ]; then open_link || echo "No way to open a browser from here. Copy the link above."; fi
exit 0
