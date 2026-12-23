# Testing report

23 December 2026. **No physical phone was available.** Everything below ran on a Linux x86-64 machine with:

- the real `adb` 36.0.0 program,
- `tests/fake_device.py`: an emulated phone that speaks the ADB network protocol, without encryption,
- desktop Chromium 158.0.8127.0 (headless) as the browser behind the phone's DevTools socket,
- CPython 3.13.18, aiohttp 3.14.5, websockets 17.4.

Result: **72 of 72 automated tests passed** (54 s, asyncio debug mode, no pending-task warnings), and
**19 of 19 interface checks** in `tests/ui/check.mjs`.

## Required tests

| # | Test | On the test machine | On a real phone |
| --- | --- | --- | --- |
| 1 | ADB discovery | Pass: `adb devices`, last address, port scan (3.7 s). mDNS: parser only | Not tested |
| 2 | Wireless connection | Pass over TCP; TLS as used by Wireless debugging was **not** exercised | Not tested |
| 3 | Pairing reuse | Pass: reconnects after an app restart without pairing. A *successful* pairing ran only against a stand-in `adb`; a failed one against the real one | Not tested |
| 4 | CDP forwarding | Pass, including a busy port | Not tested by us |
| 5 | `/json/version` | Pass | You reported it works |
| 6 | `/json/list` | Pass | You reported it works |
| 7 | Browser WebSocket | Pass | Not tested |
| 8 | Page WebSocket | Pass | Not tested |
| 9 | `Runtime.evaluate` | Pass: await, errors, stopping an endless loop | Not tested |
| 10 | `DOM.getDocument` | Pass: tree, editing, search, picker | Not tested |
| 11 | CSS inspection | Pass: rules, computed values, editing | Not tested |
| 12 | Network capture | Pass: headers, payload, bodies, redirects, failures | Not tested |
| 13 | Switching tabs | Pass | Not tested |
| 14 | WebSocket frames | Pass: text and binary, both ways | Not tested |
| 15 | Chrome restart | Pass with desktop Chromium | Not tested |
| 16 | Network interruption | Pass: phone vanishes and returns on another port | Not tested (real Wi-Fi loss) |
| 17 | Background execution | Pass on Linux: detached, survives crashes and killed supervisors | **Not tested; Android's process killer is the main risk** |
| 18 | Python 3.13 | Pass | Not tested on Termux's Python |

`install.sh` was run on Linux in both modes. The pure-Python packages also built with the compiler disabled.
`pkg install` itself was not run.

Under load (20,000 elements, 401 requests, 3,000 console lines, about 200 WebSocket frames a second):
Elements opened in 0.13 to 0.24 s, a search deep in the page took 1.3 s, and the backend used 51 MB.
Idle, it used about 0.05 % CPU and 42 MB. A phone will be slower.

## Check on your phone

1. `./scripts/install.sh && ./start.sh`: the app opens signed in.
2. It connects by itself if `adb` is already authorised. Otherwise pair once.
3. `./stop.sh && ./start.sh`: it connects without pairing.
4. Turn Wireless debugging off and on (the port changes): it reconnects.
5. Turn Wi-Fi off for 30 seconds: it recovers once Wireless debugging is on again.
6. Force-stop Chrome, tap **Open Chrome**: the tabs return.
7. Open a site, then go through Elements, Console, Network (after a reload), Storage and WebSocket.
8. Leave Termux in the background for 15 minutes, then run `./status.sh`.
9. Reboot, turn Wireless debugging on, `./start.sh`: no pairing.

If a step fails, **Settings › Run checks** and `./status.sh --log` show where.

## Run the tests

On a PC, with the app stopped (its emulated phones would otherwise be found by each other):

```sh
pip install -r requirements-dev.txt
ADTB_TEST_CHROME=/path/to/chrome ADTB_TEST_ADB=/path/to/adb python -X dev -m pytest tests
```

The tests use their own `adb` server on port 5099 and leave yours alone. The interface check is described
at the top of `tests/ui/check.mjs`.

## The original script

`devtools.py` from lyc8503/AndroidChromeDevTools was run against the same setup. Confirmed problems, all avoided here:

- it disconnects every ADB device at start;
- its proxy accepted a connection from a foreign website's `Origin` and ran JavaScript in the page;
- an unknown tab gives an unhandled exception;
- it exits (code 255, with a pending task destroyed) when Chrome goes away.

From reading it: it has no pairing or discovery, needs root or a PC to enable ADB over TCP, blocks the event loop with `os.system`,
and assumes one socket name.
