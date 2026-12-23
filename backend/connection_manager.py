"""Keeps the chain  adb -> device -> DevTools socket -> browser  alive.

A single supervisor task owns every transition. Everything else (UI requests,
"browser lost" callbacks) only records what changed and wakes it up. Each pass
rebuilds ``steps``: a truthful list of what was tried and what came of it.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable

from .adb_manager import (TLS_CONNECT, AdbManager, Device, local_addresses, probe_adbd)
from .browser_manager import BrowserManager
from .utils import AppError, Settings, cancel_and_wait, valid_host, valid_port

log = logging.getLogger("adtb.link")

CHROMIUM_PACKAGES = {
    "com.android.chrome": "Chrome",
    "com.chrome.beta": "Chrome Beta",
    "com.chrome.dev": "Chrome Dev",
    "com.chrome.canary": "Chrome Canary",
    "org.chromium.chrome": "Chromium",
    "com.brave.browser": "Brave",
    "com.microsoft.emmx": "Edge",
    "com.vivaldi.browser": "Vivaldi",
}


class ConnectionManager:
    HEALTH_INTERVAL = 10

    def __init__(self, adb: AdbManager, browser: BrowserManager, settings: Settings,
                 on_change: Callable[[dict], None], own_port: int, cdp_port: int = 9222) -> None:
        self.adb, self.browser, self.settings = adb, browser, settings
        self.on_change, self.own_port, self.cdp_port = on_change, own_port, cdp_port
        self.phase, self.message, self.hint = "starting", "Starting", ""
        self.devices: list[Device] = []
        self.steps: list[dict] = []
        self.serial: str | None = None
        self.props: dict[str, str] = {}
        self.sockets: list[str] = []
        self.socket: str | None = None
        self.port: int | None = None
        self.packages: list[str] = []
        self.pairing_ports: list[dict] = []
        self.method = ""                      # how the device was found this time
        self.connected_since: float | None = None
        self.reconnects = 0
        self._selected: str | None = None
        self._owned: set[tuple[str, int]] = set()   # forwards created by us
        self._props_cache: dict[tuple[str, str], dict[str, str]] = {}
        self._wake = asyncio.Event()
        self._restart = self._manual = False
        self._failures = 0
        self._next_scan, self._scan_gap = 0.0, 10.0
        self._task: asyncio.Task | None = None
        self._last_snapshot: dict | None = None

    # -- public --------------------------------------------------------------
    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="connection-supervisor")

    async def stop(self) -> None:
        await cancel_and_wait(self._task)
        await self.browser.stop()
        for serial, port in list(self._owned):
            try:
                await self.adb.remove_forward(serial, port)
            except AppError as exc:
                log.info("could not remove forward %d: %s", port, exc.message)
        self._owned.clear()

    def snapshot(self) -> dict:
        return {
            "phase": self.phase, "message": self.message, "hint": self.hint,
            "adb": {"version": self.adb.version, "available": bool(self.adb.binary),
                    "mdns": self.adb.mdns_available},
            "devices": [d.as_dict() for d in self.devices],
            "serial": self.serial, "method": self.method,
            "device": self.device_name(), "sockets": self.sockets, "socket": self.socket,
            "port": self.port, "packages": {p: CHROMIUM_PACKAGES[p] for p in self.packages},
            "pairing": self.pairing_ports, "steps": list(self.steps),
            "browser": self.browser.version if self.phase == "connected" else {},
            "since": self.connected_since, "reconnects": self.reconnects,
        }

    def device_name(self) -> str:
        p = self.props
        return " ".join(x for x in (p.get("ro.product.manufacturer"), p.get("ro.product.model")) if x)

    def reconnect(self) -> None:
        """User asked for a fresh attempt, including a port scan."""
        self._restart = self._manual = True
        self._failures, self._next_scan, self._scan_gap = 0, 0.0, 10.0
        self._wake.set()

    def lost(self, reason: str) -> None:
        log.warning("%s", reason)
        self._wake.set()

    def select_device(self, serial: str) -> None:
        if all(d.serial != serial for d in self.devices):
            raise AppError("That device is no longer connected", "NO_DEVICE")
        self._selected = serial
        self.reconnect()

    def select_socket(self, name: str) -> None:
        if name not in self.sockets:
            raise AppError("That debugging socket is not available", "NO_SOCKET")
        self.settings.set(preferred_socket=name)
        self.reconnect()

    async def pair(self, host: str, port, code: str) -> dict:
        result = await self.adb.pair(valid_host(host), valid_port(port), str(code or "").strip())
        if guid := result["guid"]:
            known = [g for g in self.settings.get("known_guids") if g != guid]
            self.settings.set(known_guids=[*known, guid][-10:])
        log.info("pairing succeeded")
        self.reconnect()
        return {"paired": True}

    async def connect(self, host: str, port) -> dict:
        host, port = valid_host(host), valid_port(port)
        kind = await probe_adbd(host, port, 4)
        if not kind:
            raise AppError(f"No ADB service answered at {host}:{port}", "NO_ADBD",
                           "Copy the IP address & port shown on the main Wireless debugging screen.")
        try:
            serial = await self.adb.connect(host, port)
        except AppError as exc:
            if kind == "tls":
                raise AppError("Wireless debugging is on, but this app is not paired with it yet",
                               "NOT_PAIRED", "Pair once with a pairing code, then connect.") from exc
            raise
        self._selected, self.method = serial, "entered manually"
        self.reconnect()
        return {"serial": serial}

    async def open_chrome(self, package: str) -> None:
        if not self.serial:
            raise AppError("No Android device is connected", "NO_DEVICE")
        if package not in CHROMIUM_PACKAGES or package not in self.packages:
            raise AppError("That browser is not installed on the device", "BAD_INPUT")
        res = await self.adb.shell(
            self.serial, "am start -a android.intent.action.MAIN -c android.intent.category.LAUNCHER "
                         f"-p {package}")
        if res.code or "Error" in res.text:
            res = await self.adb.shell(
                self.serial, f"monkey -p {package} -c android.intent.category.LAUNCHER 1")
            if res.code or "No activities" in res.text:
                raise AppError(f"Android refused to open it: {res.text[:200]}", "OPEN_FAILED",
                               "Open Chrome yourself; this screen updates on its own.")
        self._failures = 0
        self._wake.set()

    # -- supervisor ------------------------------------------------------------
    async def _run(self) -> None:
        while True:
            try:
                delay = await self._cycle()
            except AppError as exc:
                phase = "adb_missing" if exc.code == "ADB_MISSING" else "error"
                delay = self._fail(phase, exc.message, exc.hint)
            except Exception:
                log.exception("connection cycle failed")
                delay = self._fail("error", "Unexpected error while connecting", "See the log in Settings.")
            self._manual = False
            self._notify()
            try:
                async with asyncio.timeout(delay):
                    await self._wake.wait()
            except TimeoutError:
                pass
            self._wake.clear()

    def _notify(self) -> None:
        snap = self.snapshot()
        if snap != self._last_snapshot:
            self._last_snapshot = snap
            self.on_change(snap)

    def _set(self, phase: str, message: str, hint: str = "") -> None:
        if phase != self.phase:
            log.info("%s: %s", phase, message)
        self.phase, self.message, self.hint = phase, message, hint
        if phase != "connected":
            self.connected_since = None

    def _fail(self, phase: str, message: str, hint: str = "", slowest: float = 15) -> float:
        self._set(phase, message, hint)
        self._failures += 1
        return min(slowest, 2 * 1.4 ** (self._failures - 1))

    def _step(self, name: str, status: str, detail: str) -> None:
        self.steps.append({"name": name, "status": status, "detail": detail})
        self._notify()      # show progress while slower steps run

    async def _cycle(self) -> float:
        if self.phase == "connected" and not self._restart:
            try:
                await self.browser.check()
                return self.HEALTH_INTERVAL
            except AppError as exc:
                log.info("health check failed: %s", exc.message)
                self.reconnects += 1
        self._restart = False
        if self.phase == "connected" or self.browser.conn:
            await self.browser.stop()
            self._set("connecting", "Reconnecting to Chrome")
            self._notify()
        self.steps, self.pairing_ports = [], []
        self.serial = self.socket = self.port = None
        if not self.settings.get("auto_connect") and not self._manual:
            self._set("paused", "Automatic connection is off", "Tap Connect to look for the device now.")
            return 3600

        await self.adb.ensure_server()
        self._step("adb", "ok", f"adb {self.adb.version} is running")
        device = await self._find_device()
        if not device:
            return self._no_device()
        self.serial = device.serial
        self.props = await self._props(device)
        self._step("Device", "ok", f"{self.device_name() or device.serial} ({device.serial})")
        return await self._attach_browser(device)

    # -- step 1: a usable device -------------------------------------------------
    async def _props(self, device: Device) -> dict[str, str]:
        key = (device.serial, device.info.get("transport_id", ""))
        if key not in self._props_cache:
            self._props_cache = {key: await self.adb.getprops(device.serial), **self._props_cache}
            while len(self._props_cache) > 8:
                self._props_cache.popitem()
        return self._props_cache[key]

    async def _find_device(self) -> Device | None:
        self.devices = await self.adb.devices()
        ready = [d for d in self.devices if d.ready]
        if self._selected:
            if picked := next((d for d in ready if d.serial == self._selected), None):
                self.method = self.method or "chosen in Settings"
                return picked
            self._selected = None
        if ready:
            self.method = "already connected in adb"
            return await self._prefer_last(ready)
        last = self.settings.get("last_device") or {}
        for d in self.devices:
            # Only our own dead link is dropped. Other devices are left alone.
            if d.state == "offline" and d.serial in (last.get("endpoint"), last.get("serial")):
                self._step("Stale connection", "info", f"{d.serial} is offline, dialling again")
                await self.adb.forget(d.serial)
        if any(d.state in ("unauthorized", "authorizing") for d in self.devices):
            return None
        serial = await self._discover(last)
        self.devices = await self.adb.devices()
        return next((d for d in self.devices if d.serial == serial and d.ready), None)

    async def _prefer_last(self, ready: list[Device]) -> Device:
        if len(ready) == 1:
            return ready[0]
        wanted = (self.settings.get("last_device") or {}).get("serialno")
        for d in ready:
            try:
                if wanted and (await self._props(d)).get("ro.serialno") == wanted:
                    return d
            except AppError:
                continue
        self._step("Several devices", "info",
                   f"{len(ready)} devices are connected, using {ready[0].serial}. Change it in Settings.")
        return ready[0]

    async def _discover(self, last: dict) -> str | None:
        """Looks for an *already authorised* device. Never pairs by itself."""
        self._unpaired: list[str] = []
        tried: set[tuple[str, int]] = set()

        async def dial(name: str, host: str, port: int, known_kind: str | None = None) -> str | None:
            if (host, port) in tried:
                return None
            tried.add((host, port))
            kind = known_kind or await probe_adbd(host, port)
            if not kind:
                self._step(name, "fail", f"{host}:{port} does not answer any more")
                return None
            try:
                serial = await self.adb.connect(host, port)
            except AppError as exc:
                self._step(name, "fail", f"{host}:{port} is ADB, but refused us: {exc.message}")
                self._unpaired.append(f"{host}:{port}")
                return None
            self._step(name, "ok", f"Connected to {serial}")
            self.method = name.lower()
            return serial

        if endpoint := last.get("endpoint"):
            host, _, port = endpoint.rpartition(":")
            if port.isdigit() and (serial := await dial("Last known address", host, int(port))):
                return serial

        services = await self.adb.mdns_services()
        if self.adb.mdns_available is False:
            self._step("Network discovery (mDNS)", "skip", "This adb build has no mDNS support")
        else:
            mine, guids = local_addresses(), set(self.settings.get("known_guids"))
            guids.add(last.get("guid"))
            self.pairing_ports = [{"host": s.host, "port": s.port} for s in services
                                  if s.type.startswith("_adb-tls-pairing") and s.host in mine]
            connects = [s for s in services if s.type == TLS_CONNECT]
            for s in connects:
                if s.host not in mine and s.name not in guids:
                    self._step("Network discovery (mDNS)", "info",
                               f"Ignored {s.host}: it is not this phone or a device you paired")
                elif serial := await dial("Network discovery (mDNS)", s.host, s.port):
                    return serial
            if not connects:
                self._step("Network discovery (mDNS)", "fail", "No Wireless debugging service was announced")

        now = time.monotonic()
        if not self._manual and now < self._next_scan:
            self._step("Port scan of this phone", "skip", f"Next scan in {self._next_scan - now:.0f}s")
            return None
        hits = await self.adb.scan_loopback({5037, self.own_port, self.cdp_port})
        self._next_scan = time.monotonic() + self._scan_gap
        self._scan_gap = min(60, self._scan_gap * 1.5)
        if not hits:
            self._step("Port scan of this phone", "fail", "No ADB service is listening on 127.0.0.1")
        for port, kind in hits:
            if serial := await dial("Port scan of this phone", "127.0.0.1", port, kind):
                return serial
        return None

    def _no_device(self) -> float:
        states = {d.state for d in self.devices}
        if states & {"unauthorized", "authorizing"}:
            return self._fail("unauthorized", "Your phone is asking whether to allow debugging",
                              "Unlock the phone and accept the “Allow debugging?” prompt.", 4)
        if getattr(self, "_unpaired", None):
            return self._fail("needs_pairing", "Wireless debugging is on, but not paired with this app",
                              "Pair once with a 6-digit code. Android remembers it afterwards.", 8)
        if "offline" in states:
            return self._fail("offline", "The device is listed by adb but not responding",
                              "Turn Wireless debugging off and on again.", 8)
        if self.settings.get("last_device"):
            return self._fail("no_device", "Your phone’s Wireless debugging was not found",
                              "Check that Wi-Fi and Wireless debugging are both on. Android turns it "
                              "off after a reboot or when Wi-Fi drops. You should not need to pair again.", 10)
        return self._fail("no_device", "Connect this app to Android’s Wireless debugging",
                          "Turn it on in Developer options, then pair once.", 10)

    # -- step 2: the browser -------------------------------------------------------
    async def _attach_browser(self, device: Device) -> float:
        serial = device.serial
        self.sockets = await self.adb.devtools_sockets(serial)
        if not self.packages or not self.sockets:
            listed = (await self.adb.shell(serial, "pm list packages")).out
            installed = {line.removeprefix("package:").strip() for line in listed.splitlines()}
            self.packages = [p for p in CHROMIUM_PACKAGES if p in installed]
        if not self.sockets:
            self._step("DevTools socket", "fail", "No *_devtools_remote socket exists on the device")
            if not self.packages:
                return self._fail("no_chrome", "No supported Chromium browser is installed",
                                  "Install Chrome from the Play Store.")
            running = (await self.adb.shell(serial, f"pidof {self.packages[0]}")).out.strip()
            name = CHROMIUM_PACKAGES[self.packages[0]]
            if running:
                return self._fail("no_socket", f"{name} is running but has not opened its debugging socket",
                                  "Bring it to the front. If that does not help, force-stop and reopen it "
                                  "while Wireless debugging is on.", 6)
            return self._fail("chrome_closed", f"{name} is not running", "Open it to continue.", 6)
        preferred = self.settings.get("preferred_socket")
        self.socket = preferred if preferred in self.sockets else self.sockets[0]
        self._step("DevTools socket", "ok", f"{self.socket} ({len(self.sockets)} available)")

        self.port, created = await self.adb.forward(serial, f"localabstract:{self.socket}", self.cdp_port)
        if created:
            self._owned.add((serial, self.port))
        self._step("Port forward", "ok",
                   f"127.0.0.1:{self.port} to {self.socket} ({'created' if created else 'reused'})")
        try:
            await self.browser.start(self.port)
        except AppError as exc:
            self._step("Chrome DevTools", "fail", exc.message)
            return self._fail("cdp_error", exc.message, exc.hint or "Bring Chrome to the front.", 6)
        self._step("Chrome DevTools", "ok", f"{self.browser.version['Browser']}, "
                                            f"{len(self.browser.targets)} targets")
        guid = serial.split("." + TLS_CONNECT)[0] if TLS_CONNECT in serial else \
            (self.settings.get("last_device") or {}).get("guid")
        self.settings.set(last_device={
            "serialno": self.props.get("ro.serialno", ""), "name": self.device_name(), "serial": serial,
            "endpoint": serial if serial.rpartition(":")[2].isdigit() else None, "guid": guid})
        self._failures, self._scan_gap, self._next_scan = 0, 10.0, 0.0
        self.connected_since = time.time()
        self._set("connected", f"Connected to {self.device_name() or serial}")
        return self.HEALTH_INTERVAL
