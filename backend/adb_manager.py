"""Asynchronous wrapper around the ``adb`` command plus device discovery.

Nothing here ever passes user input through a local shell, and nothing ever
runs a bare ``adb disconnect`` or ``adb kill-server``: other ADB devices and
sessions belong to the user.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import shutil
import socket
import struct
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .utils import AppError, host_port, run_process

log = logging.getLogger("adtb.adb")

DEVICE_STATES = ("device", "offline", "unauthorized", "authorizing", "connecting", "recovery",
                 "sideload", "bootloader", "host", "rescue", "no permissions")
_DEVICE_LINE = re.compile(rf"^(\S.*?)\s+({'|'.join(DEVICE_STATES)})\b(.*)$")
_SOCKET_LINE = re.compile(r"^\S+:\s+\S+\s+\S+\s+(\S+)\s+\S+\s+(\S+)\s+\d+\s+@(\S*devtools_remote\S*)$")
TLS_CONNECT = "_adb-tls-connect._tcp"


@dataclass(slots=True)
class Device:
    serial: str
    state: str
    info: dict[str, str] = field(default_factory=dict)

    @property
    def ready(self) -> bool:
        return self.state == "device"

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass(slots=True, frozen=True)
class MdnsService:
    name: str
    type: str
    host: str
    port: int


def parse_devices(text: str) -> list[Device]:
    devices = []
    for line in text.splitlines():
        if line.startswith(("*", "List of devices")):
            continue
        if m := _DEVICE_LINE.match(line):
            info = dict(p.split(":", 1) for p in m[3].split() if ":" in p)
            devices.append(Device(m[1], m[2], info))
    return devices


def parse_mdns(text: str) -> list[MdnsService]:
    found = []
    for line in text.splitlines():
        m = re.match(r"^(\S.*?)\s+(_adb[\w-]*\._tcp)\.?\s+(\S+):(\d+)\s*$", line)
        if m:
            found.append(MdnsService(m[1], m[2], m[3].strip("[]"), int(m[4])))
    return found


def parse_devtools_sockets(text: str) -> list[str]:
    """Names of *listening* abstract sockets that look like DevTools servers."""
    names: list[str] = []
    for line in text.splitlines():
        m = _SOCKET_LINE.match(line.strip())
        # Flags 00010000 == __SO_ACCEPTCON, i.e. a listening socket.
        if m and int(m[1], 16) & 0x10000 and m[3] not in names:
            names.append(m[3])
    return sorted(names, key=lambda n: (n != "chrome_devtools_remote", not n.startswith("chrome"), n))


def parse_getprop(text: str) -> dict[str, str]:
    return dict(re.findall(r"^\[([^\]]+)\]: \[(.*)\]\s*$", text, re.M))


def local_addresses() -> set[str]:
    """This device's own addresses. The UDP connect only consults routing; no packet is sent."""
    found = {"127.0.0.1", "localhost", "::1"}
    for family, dest in ((socket.AF_INET, "192.0.2.1"), (socket.AF_INET6, "2001:db8::1")):
        with contextlib.suppress(OSError), socket.socket(family, socket.SOCK_DGRAM) as s:
            s.connect((dest, 9))
            found.add(s.getsockname()[0])
    return found


def ephemeral_range() -> tuple[int, int]:
    """Range Wireless Debugging picks its port from. Often unreadable from Termux."""
    try:
        low, high = map(int, Path("/proc/sys/net/ipv4/ip_local_port_range").read_text().split())
    except (OSError, ValueError):
        low, high = 32768, 60999
    return min(low, 30000), high


def _open_loopback_ports(ports, skip: set[int]) -> list[int]:
    """Blocking connect scan of 127.0.0.1 only. Closed ports refuse instantly."""
    hits = []
    for port in ports:
        if port in skip:
            continue
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.2)
            try:
                if s.connect_ex(("127.0.0.1", port)) != 0:
                    continue
                # Loopback quirk: the kernel may pick `port` as our own source
                # port and connect the socket to itself.
                if s.getsockname() != s.getpeername():
                    hits.append(port)
            except OSError:
                continue
    return hits


async def probe_adbd(host: str, port: int, timeout: float = 1.5) -> str | None:
    """Asks whatever listens on host:port whether it is adbd.

    Returns ``tls`` (Wireless Debugging), ``auth`` / ``open`` (classic
    ``adb tcpip``), or None. No credentials are sent.
    """
    payload = b"host::\0"
    header = struct.pack("<6I", 0x4E584E43, 0x01000000, 4096, len(payload), sum(payload),
                         0x4E584E43 ^ 0xFFFFFFFF)
    writer = None
    try:
        async with asyncio.timeout(timeout):
            reader, writer = await asyncio.open_connection(host.strip("[]"), port)
            writer.write(header + payload)
            await writer.drain()
            reply = await reader.readexactly(4)
        return {b"STLS": "tls", b"AUTH": "auth", b"CNXN": "open"}.get(reply)
    except (OSError, TimeoutError, asyncio.IncompleteReadError):
        return None
    finally:
        if writer:
            writer.close()


class AdbManager:
    def __init__(self, binary: str | None = None) -> None:
        self.binary = binary or shutil.which("adb")
        self.version = ""
        self.mdns_available: bool | None = None

    async def _adb(self, *args: str, timeout: float = 10, stdin: str | None = None):
        if not self.binary:
            raise AppError("The adb command was not found", "ADB_MISSING",
                           "In Termux run: pkg install android-tools")
        try:
            return await run_process(self.binary, *args, timeout=timeout, stdin=stdin)
        except FileNotFoundError:
            self.binary = None
            return await self._adb(*args)

    async def ensure_server(self) -> None:
        """Starts the adb server if needed.

        Output goes to /dev/null because the daemon inherits our pipes, and it
        gets its own session so stopping this app never takes adb down with it.
        """
        self.binary = self.binary or shutil.which("adb")
        if not self.binary:
            await self._adb("version")
        proc = await asyncio.create_subprocess_exec(
            self.binary, "start-server", stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True)
        try:
            async with asyncio.timeout(20):
                code = await proc.wait()
        except TimeoutError:
            proc.kill()
            await proc.wait()
            raise AppError("The adb server did not start", "ADB_SERVER") from None
        if code:
            raise AppError("The adb server could not be started", "ADB_SERVER",
                           "Run `adb start-server` in Termux to see the reason")
        if not self.version:
            m = re.search(r"^Version (\S+)", (await self._adb("version")).out, re.M)
            self.version = m[1] if m else "unknown"

    async def devices(self) -> list[Device]:
        res = await self._adb("devices", "-l")
        if res.code:
            raise AppError(f"adb devices failed: {res.text}", "ADB_ERROR")
        return parse_devices(res.out)

    async def mdns_services(self) -> list[MdnsService]:
        if self.mdns_available is None:
            check = await self._adb("mdns", "check")
            self.mdns_available = check.code == 0 and "daemon version" in check.out
        if not self.mdns_available:
            return []
        return parse_mdns((await self._adb("mdns", "services")).out)

    async def scan_loopback(self, skip: set[int]) -> list[tuple[int, str]]:
        """Finds adbd on this phone. Only 127.0.0.1 is ever scanned."""
        low, high = ephemeral_range()
        ports = [5555, *range(low, high + 1)]
        opened = await asyncio.to_thread(_open_loopback_ports, ports, skip)
        kinds = await asyncio.gather(*(probe_adbd("127.0.0.1", p) for p in opened))
        return [(p, k) for p, k in zip(opened, kinds) if k]

    async def connect(self, host: str, port: int) -> str:
        """Connects and returns the serial, or raises.

        The exit code of ``adb connect`` is 0 even on failure, so the text and
        then ``adb devices`` are what count.
        """
        serial = host_port(host, port)
        res = await self._adb("connect", serial, timeout=15)
        if not re.search(r"^(already )?connected to ", res.out, re.M):
            raise AppError(res.text or "adb connect failed", "ADB_CONNECT_FAILED")
        for _ in range(10):
            state = next((d.state for d in await self.devices() if d.serial == serial), None)
            if state == "device":
                return serial
            if state == "unauthorized":
                break
            await asyncio.sleep(0.3)
        raise AppError(f"{serial} answered but is {state or 'not listed by adb'}",
                       "ADB_CONNECT_FAILED")

    async def forget(self, serial: str) -> None:
        """Drops one stale network transport so it can be re-dialled."""
        if ":" in serial or TLS_CONNECT in serial:
            await self._adb("disconnect", serial)

    async def pair(self, host: str, port: int, code: str) -> dict:
        """Pairs using the code the user read from Android's own dialog.

        The code travels over stdin (never argv, logs or disk).
        """
        if not re.fullmatch(r"\d{6}", code):
            raise AppError("The pairing code is the 6 digits Android displays", "BAD_INPUT")
        res = await self._adb("pair", host_port(host, port), timeout=30, stdin=code + "\n")
        text = res.text.replace("Enter pairing code:", "").strip()
        if m := re.search(r"Successfully paired to \S+(?: \[guid=([^\]]+)\])?", text):
            return {"guid": m[1]}
        lower = text.lower()
        if "wrong password" in lower or "connection was dropped" in lower:
            hint = "Codes expire when the dialog closes. Keep it open (split screen) and use the current code."
        elif "unable to start" in lower or "refused" in lower or "protocol fault" in lower:
            hint = "Use the port shown inside the pairing dialog. It differs from the port on the main Wireless debugging screen."
        else:
            hint = ""
        raise AppError(f"Pairing failed: {text or 'adb gave no reason'}", "PAIR_FAILED", hint)

    # -- per-device operations ----------------------------------------------
    async def shell(self, serial: str, command: str, timeout: float = 10):
        """Runs a command *defined in this code base* on the device."""
        return await self._adb("-s", serial, "shell", command, timeout=timeout)

    async def getprops(self, serial: str) -> dict[str, str]:
        res = await self.shell(serial, "getprop")
        if res.code:
            raise AppError(f"Could not query the device: {res.text}", "ADB_ERROR")
        return parse_getprop(res.out)

    async def devtools_sockets(self, serial: str) -> list[str]:
        res = await self.shell(serial, "cat /proc/net/unix")
        if res.code and not res.out:
            raise AppError(f"Could not list device sockets: {res.text}", "ADB_ERROR")
        return parse_devtools_sockets(res.out)

    async def forwards(self, serial: str) -> list[tuple[str, str]]:
        res = await self._adb("forward", "--list")
        rows = [line.rsplit(None, 2) for line in res.out.splitlines()]
        return [(r[1], r[2]) for r in rows if len(r) == 3 and r[0] == serial]

    async def forward(self, serial: str, remote: str, preferred: int = 9222) -> tuple[int, bool]:
        """Forwards a local TCP port to a device socket -> (port, created).

        An existing identical forward is reused. A port that already serves
        something else is left alone and adb picks a free one instead.
        """
        existing = await self.forwards(serial)
        for local, target in sorted(existing, key=lambda f: f[0] != f"tcp:{preferred}"):
            if target == remote and local.startswith("tcp:"):
                return int(local[4:]), False
        res = await self._adb("-s", serial, "forward", "--no-rebind", f"tcp:{preferred}", remote)
        if res.code == 0:
            return preferred, True
        log.info("port %d is taken, asking adb for a free one", preferred)
        res = await self._adb("-s", serial, "forward", "tcp:0", remote)
        if res.code or not res.out.strip().isdigit():
            raise AppError(f"adb forward failed: {res.text}", "ADB_FORWARD")
        return int(res.out), True

    async def remove_forward(self, serial: str, port: int) -> None:
        await self._adb("-s", serial, "forward", "--remove", f"tcp:{port}")
