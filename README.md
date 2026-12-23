# Android DevTools Browser

Chrome DevTools for the Chrome that is already on your phone. It runs in Termux, without root and
without a PC. The backend finds the phone's own Wireless debugging service, forwards Chrome's
DevTools socket and serves an interface at `http://127.0.0.1:8765`.

Panels: Browser, Elements, Console, Network, Storage, WebSocket, Device, Settings.

What has been tested, and what has not, is in [TESTING.md](TESTING.md).

## Install (Termux)

Use Termux from F-Droid or GitHub. The Play Store build differs and is untested.

```sh
pkg update && pkg install -y git
git clone -b arena/5d88e6cb-divi https://github.com/crossberry-in/Divi.git
cd Divi
./scripts/install.sh
./start.sh
```

`install.sh` adds `python` and `android-tools` if they are missing, then `aiohttp` and `websockets`.
It asks for pure-Python builds, so no compiler is needed.

`start.sh` prints a sign-in link and opens it. Afterwards `http://127.0.0.1:8765` is enough in that browser.

## Pair once

1. Settings › About phone: tap **Build number** seven times.
2. Settings › Developer options: turn on **Wireless debugging**. It needs Wi-Fi.
3. Put Settings and the app in **split screen**. Android closes the pairing dialog when you leave it.
4. Tap **Pair device with pairing code**. Enter its port and code in the app. Leave the IP as `127.0.0.1`.

Android remembers the pairing. From then on the app finds the connect port itself, also when it changes.
The code is passed to `adb` on standard input and is never stored or logged.

If the phone is already authorised in `adb`, there is nothing to pair.

## Daily use

| Command | Effect |
| --- | --- |
| `./start.sh` | Start in the background and open the app |
| `./start.sh --wake-lock` | Same, and keep the CPU awake (uses more battery) |
| `./start.sh --no-open` | Start without opening a browser |
| `./status.sh` | What is running and connected (`--log` for the log, `--open` to open the app) |
| `./stop.sh` | Stop cleanly |

A crashed backend restarts itself. After five quick crashes in a row it stops trying.

Options are environment variables: `ADTB_PORT` (8765), `ADTB_CDP_PORT` (9222) and `ADTB_HOME`
(`~/.android-devtools-browser`: token, settings, logs).

## Good to know

- **Android turns Wireless debugging off** after a reboot and usually when Wi-Fi drops. No app without
  root can turn it on again. Turn it on yourself; you do not need to pair again.
- **Recording starts when you select a tab.** Reload the page to see requests made before that. New tabs
  opened from the app are recorded from the start.
- **Response bodies** come from Chrome's memory. Chrome drops them when it needs space or the page
  navigates. The app then says so.
- **Background tabs are slowed down** by Chrome. If the app is a tab in the same Chrome, the page you
  inspect is a background tab. Split screen helps, and the element picker needs the page visible.
- **Emulation** changes what the page sees, not the phone. The Device panel shows actual and emulated
  values separately and lists anything Chrome did not apply.
- Up to five tabs are recorded at once. The one unused for longest is detached first.

## Troubleshooting

**Settings › Run checks** tests every link of the chain and says which one failed.

| You see | Do this |
| --- | --- |
| Wireless debugging was not found | Check that Wi-Fi and Wireless debugging are on, then **Look again**. If it stays, use **Connect by address** with the IP and port from the Wireless debugging screen. |
| Wireless debugging is on, but not paired with this app | Pair it. This also happens after *Revoke authorisations*, or when Termux's data was cleared. |
| Pairing failed | Use the port inside the pairing *dialog*, not the one on the main screen. Codes expire when the dialog closes. |
| Chrome is not running | Tap **Open Chrome**. |
| Chrome is running but has not opened its debugging socket | Open a normal page in Chrome and wait a few seconds. Force-stop Chrome once if it persists. |
| Cannot listen on 127.0.0.1:8765 | `ADTB_PORT=8770 ./start.sh` |
| Port 9222 is in use | Nothing. The app takes a free port and shows it in Settings. |
| It stops when Termux is in the background | Set Termux's battery use to *Unrestricted* and use `--wake-lock`. On Android 12 and later, *Signal 9* means the system killed Termux's child processes: turn on **Disable child process restrictions** in Developer options where it exists. |
| Python packages are missing | `./scripts/install.sh`, also after a Termux Python upgrade |
| Sign-in page appears | `./status.sh --open` |

`./status.sh --log` shows the backend log. It has no cookies, headers, tokens or pairing codes.

## Security

DevTools access means full control of your browser session, cookies included. So:

- the server listens on loopback only and refuses public addresses;
- every request needs the token, an exact `Host` and, for the WebSocket, an exact `Origin`;
- the interface can send only the DevTools commands on an allowlist, and no shell commands;
- deleting data needs a confirmation that the server checks too;
- nothing is sent anywhere else: no CDN, no telemetry.

Other apps on the phone can reach the forwarded port 9222 itself while it exists. That is how `adb forward`
works. Run `./stop.sh` when you are done. It removes the forward it created.

The app never runs `adb kill-server` and never disconnects other devices.

## Code

```
backend/   connection_manager  finds the phone and Chrome, reconnects
           adb_manager         adb, discovery, pairing, forwards
           cdp_manager         DevTools HTTP and WebSocket connections
           browser_manager     tabs and their sessions
           events              console, network and WebSocket records
           api, websocket_manager, server    interface API, clients, HTTP
frontend/  plain HTML, CSS and JavaScript modules; no build step
scripts/   install, start, stop, status, supervise
tests/     see TESTING.md
```
