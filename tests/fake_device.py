"""A stand-in for an Android phone, used only by the test-suite.

It speaks the real ADB wire protocol (the adbd side), so the *real* ``adb``
binary can ``connect`` to it, run ``shell`` commands and ``forward`` ports.
``localabstract:<name>`` streams are bridged to a TCP port on which a real
Chromium is listening, which gives the code under test the same path it uses
on a phone:

    backend -> adb server -> adbd (this file) -> Chromium's CDP server

What it does NOT emulate: Android itself, wireless-debugging TLS/pairing
cryptography, Chrome-for-Android's tab model or background-tab freezing.

Stand-alone use:  python tests/fake_device.py --port 38123 --chrome 9333
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import re
import struct

HDR = struct.Struct("<6I")
A_CNXN, A_OPEN, A_OKAY, A_CLSE, A_WRTE, A_STLS = (
    int.from_bytes(x, "little") for x in (b"CNXN", b"OPEN", b"OKAY", b"CLSE", b"WRTE", b"STLS"))
VERSION, MAXDATA = 0x01000001, 256 * 1024

PROPS = {
    "ro.serialno": "FAKE0123456789",
    "ro.product.manufacturer": "TestRig",
    "ro.product.model": "Emulated adbd",
    "ro.product.device": "testrig",
    "ro.build.version.release": "16",
    "ro.build.version.sdk": "36",
    "ro.build.version.security_patch": "2026-12-05",
    "ro.product.cpu.abi": "x86_64",
    "ro.build.id": "TEST.0001",
}


class Stream:
    def __init__(self, local: int, remote: int) -> None:
        self.local, self.remote = local, remote
        self.ready = asyncio.Event()
        self.writer: asyncio.StreamWriter | None = None
        self.task: asyncio.Task | None = None


class FakeDevice:
    def __init__(self, chrome_port: int | None = None, *, tls_only: bool = False,
                 props: dict | None = None) -> None:
        self.sockets: dict[str, int] = {}
        if chrome_port:
            self.sockets["chrome_devtools_remote"] = chrome_port
        self.props = {**PROPS, **(props or {})}
        self.tls_only = tls_only          # behaves like Wireless Debugging for an unpaired host
        self.commands: list[str] = []     # every shell command received
        self.on_open_chrome = None        # callback fired by `am start`
        self.port = 0
        self._server: asyncio.Server | None = None
        self._conns: set[asyncio.Task] = set()

    async def start(self, port: int = 0) -> int:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", port)
        self.port = self._server.sockets[0].getsockname()[1]
        return self.port

    async def stop(self) -> None:
        """Drops the listener and every connection, like Wi-Fi going away."""
        if self._server:
            self._server.close()
            self._server = None
        for task in list(self._conns):
            task.cancel()
        await asyncio.gather(*self._conns, return_exceptions=True)

    # -- transport ---------------------------------------------------------
    async def _serve(self, reader, writer) -> None:
        self._conns.add(asyncio.current_task())
        streams: dict[int, Stream] = {}
        lock = asyncio.Lock()
        next_id = 1

        async def send(cmd, a0, a1, data=b"") -> None:
            async with lock:
                writer.write(HDR.pack(cmd, a0, a1, len(data), 0, cmd ^ 0xFFFFFFFF) + data)
                await writer.drain()

        try:
            while True:
                cmd, a0, a1, size, _crc, _magic = HDR.unpack(await reader.readexactly(24))
                data = await reader.readexactly(size) if size else b""
                if cmd == A_CNXN:
                    if self.tls_only:
                        await send(A_STLS, 0x01000000, 0)
                        await reader.read(1)   # a TLS ClientHello we cannot answer
                        return
                    p = self.props
                    banner = (f"device::ro.product.name={p['ro.product.device']};"
                              f"ro.product.model={p['ro.product.model']};"
                              f"ro.product.device={p['ro.product.device']};features=shell_v2,cmd")
                    await send(A_CNXN, VERSION, MAXDATA, banner.encode())
                elif cmd == A_OPEN:
                    stream = Stream(next_id, a0)
                    next_id += 1
                    streams[stream.local] = stream
                    stream.task = asyncio.create_task(
                        self._open(stream, data.rstrip(b"\0").decode(), send, streams))
                elif cmd == A_OKAY and a1 in streams:
                    streams[a1].ready.set()
                elif cmd == A_WRTE:
                    stream = streams.get(a1)
                    if stream:
                        if stream.writer:
                            stream.writer.write(data)
                            with contextlib.suppress(ConnectionError):
                                await stream.writer.drain()
                        await send(A_OKAY, stream.local, stream.remote)
                elif cmd == A_CLSE:
                    stream = streams.pop(a1, None)
                    if stream and stream.task:
                        stream.task.cancel()
        except (asyncio.IncompleteReadError, ConnectionError, asyncio.CancelledError):
            pass
        finally:
            for stream in streams.values():
                stream.task.cancel()
            writer.close()
            self._conns.discard(asyncio.current_task())

    async def _open(self, st: Stream, dest: str, send, streams) -> None:
        async def write(data: bytes) -> None:
            for i in range(0, len(data), 64 * 1024):
                st.ready.clear()
                await send(A_WRTE, st.local, st.remote, data[i:i + 64 * 1024])
                await st.ready.wait()

        try:
            if dest.startswith("localabstract:"):
                port = self.sockets.get(dest.split(":", 1)[1])
                try:
                    if port is None:
                        raise ConnectionRefusedError
                    reader, st.writer = await asyncio.open_connection("127.0.0.1", port)
                except OSError:
                    await send(A_CLSE, 0, st.remote)
                    return
                await send(A_OKAY, st.local, st.remote)
                while chunk := await reader.read(64 * 1024):
                    await write(chunk)
            elif m := re.match(r"shell(,[^:]*)?:(.*)", dest, re.S):
                await send(A_OKAY, st.local, st.remote)
                out, code = self.shell(m[2])
                if "v2" in (m[1] or ""):
                    if out:
                        await write(struct.pack("<BI", 1, len(out)) + out)
                    await write(struct.pack("<BIB", 3, 1, code))
                elif out:
                    await write(out)
            else:
                await send(A_CLSE, 0, st.remote)
                return
            await send(A_CLSE, st.local, st.remote)
        finally:
            if st.writer:
                st.writer.close()
            streams.pop(st.local, None)

    # -- the handful of shell commands the backend uses ----------------------
    def shell(self, cmd: str) -> tuple[bytes, int]:
        self.commands.append(cmd)
        if cmd.startswith("getprop"):
            return "".join(f"[{k}]: [{v}]\n" for k, v in self.props.items()).encode(), 0
        if "/proc/net/unix" in cmd:
            rows = ["Num       RefCount Protocol Flags    Type St Inode Path",
                    "0000000000000000: 00000002 00000000 00010000 0001 01 11111 /dev/socket/adbd"]
            rows += [f"0000000000000000: 00000002 00000000 00010000 0001 01 {20000 + i} @{name}"
                     for i, name in enumerate(self.sockets)]
            return ("\n".join(rows) + "\n").encode(), 0
        if cmd.startswith("pidof"):
            return (b"4242\n", 0) if self.sockets else (b"", 1)
        if cmd.startswith("pm list packages"):
            return b"package:com.android.chrome\npackage:com.android.settings\n", 0
        if cmd.startswith("wm size"):
            return b"Physical size: 1080x2400\n", 0
        if cmd.startswith("wm density"):
            return b"Physical density: 420\n", 0
        if cmd.startswith("am start"):
            if self.on_open_chrome:
                self.on_open_chrome()
            return b"Starting: Intent { }\n", 0
        return f"/system/bin/sh: {cmd.split()[0]}: not found\n".encode(), 127


async def _main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=38123)
    ap.add_argument("--chrome", type=int, default=9333)
    ap.add_argument("--tls-only", action="store_true")
    a = ap.parse_args()
    dev = FakeDevice(a.chrome, tls_only=a.tls_only)
    print("fake adbd on", await dev.start(a.port), flush=True)
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(_main())
