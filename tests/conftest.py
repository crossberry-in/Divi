"""Test rig: real adb + real Chromium, joined by an emulated adbd.

ADTB_TEST_CHROME  path to a Chromium/Chrome binary (default: look on PATH)
ADTB_TEST_ADB     path to adb                       (default: look on PATH)
"""
from __future__ import annotations

import asyncio
import contextlib
import inspect
import os
import shutil
import signal
import socket
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

import aiohttp
import pytest
from aiohttp import web

from backend.adb_manager import AdbManager
from backend.server import COOKIE, Server

from . import site
from .fake_device import FakeDevice

# A private adb server: the tests never see, or touch, your real devices.
os.environ["ANDROID_ADB_SERVER_PORT"] = "5099"
CHROME = os.environ.get("ADTB_TEST_CHROME") or next(
    filter(None, map(shutil.which, ("chromium", "chromium-browser", "google-chrome"))), None)
ADB = os.environ.get("ADTB_TEST_ADB") or shutil.which("adb")

_loop = asyncio.new_event_loop()


def pytest_pyfunc_call(pyfuncitem):
    if inspect.iscoroutinefunction(pyfuncitem.obj):
        args = {k: pyfuncitem.funcargs[k] for k in pyfuncitem._fixtureinfo.argnames}
        _loop.run_until_complete(asyncio.wait_for(pyfuncitem.obj(**args), 90))
        return True
    return None


def free_port() -> int:
    """Outside the range scanned for adbd, so ports never collide with it."""
    for port in range(20000, 29000):
        with socket.socket() as s, contextlib.suppress(OSError):
            s.bind(("127.0.0.1", port))
            return port
    raise RuntimeError("no free port")


class Chromium:
    def __init__(self) -> None:
        self.port = free_port()
        self.profile = tempfile.mkdtemp(prefix="adtb-chrome-")
        self.proc: subprocess.Popen | None = None

    def start(self) -> None:
        self.proc = subprocess.Popen(
            [CHROME, "--headless", "--no-sandbox", "--no-zygote", "--disable-gpu", "--no-first-run",
             f"--remote-debugging-port={self.port}", f"--user-data-dir={self.profile}",
             "--window-size=412,915", "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        for _ in range(100):
            with contextlib.suppress(OSError):
                urllib.request.urlopen(f"http://127.0.0.1:{self.port}/json/version", timeout=1).read()
                return
            time.sleep(0.1)
        raise RuntimeError("Chromium did not start")

    def stop(self) -> None:
        if self.proc:
            os.killpg(self.proc.pid, signal.SIGKILL)
            self.proc.wait()
            self.proc = None


class UI:
    """Speaks the same WebSocket protocol as the real frontend."""

    def __init__(self, server: Server) -> None:
        self.server, self.events, self._n, self._waiting = server, [], 0, {}
        self.base = f"http://127.0.0.1:{server.port}"

    async def open(self) -> "UI":
        self.http = aiohttp.ClientSession(cookies={COOKIE: self.server.token},
                                          cookie_jar=aiohttp.CookieJar(unsafe=True))
        self.ws = await self.http.ws_connect(self.base + "/ws", headers={"Origin": self.base})
        self.reader = asyncio.create_task(self._read())
        await self.until(lambda: any(e["event"] == "hello" for e in self.events))
        return self

    async def _read(self) -> None:
        async for m in self.ws:
            msg = m.json()
            if "event" in msg:
                self.events.append(msg)
            elif msg["id"] in self._waiting:
                self._waiting.pop(msg["id"]).set_result(msg)

    async def raw(self, op: str, /, **params) -> dict:
        self._n += 1
        fut = self._waiting[self._n] = asyncio.get_running_loop().create_future()
        await self.ws.send_json({"id": self._n, "method": op, "params": params})
        return await asyncio.wait_for(fut, 40)

    async def call(self, op: str, /, **params):
        msg = await self.raw(op, **params)
        assert "error" not in msg, f"{op}: {msg.get('error')}"
        return msg["result"]

    async def error(self, op: str, /, **params) -> dict:
        msg = await self.raw(op, **params)
        assert "error" in msg, f"{op} unexpectedly succeeded: {msg}"
        return msg["error"]

    def named(self, event: str) -> list:
        return [e["data"] for e in self.events if e["event"] == event]

    async def until(self, check, timeout: float = 20):
        """Waits for check() to return something truthy (it may be async)."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            result = check()
            if inspect.isawaitable(result):
                result = await result
            if result:
                return result
            await asyncio.sleep(0.05)
        raise AssertionError(f"condition not met; phase={self.server.link.phase} "
                             f"steps={self.server.link.steps}")

    async def phase(self, name: str, timeout: float = 25) -> None:
        await self.until(lambda: self.server.link.phase == name, timeout)

    async def tab(self, url: str) -> str:
        """Opens and attaches a tab, then loads url so nothing is missed."""
        tab = (await self.call("tabs.new", url="about:blank"))["id"]
        await self.call("tabs.attach", targetId=tab)
        await self.call("page.navigate", targetId=tab, url=url)
        await self.until(lambda: any(
            e["event"] == "cdp" and e["target"] == tab and e["data"]["method"] == "Page.loadEventFired"
            for e in self.events))
        return tab

    async def eval(self, tab: str, expression: str) -> dict:
        seq = (await self.call("console.eval", targetId=tab, expression=expression))["seq"]
        return next(e for e in self.server.browser.sessions[tab].logs.console.entries if e["seq"] == seq)

    async def close(self) -> None:
        self.reader.cancel()
        await self.ws.close()
        await self.http.close()


class Rig:
    def __init__(self, home: Path) -> None:
        self.home, self.chrome, self.device = home, Chromium(), None
        self.server: Server | None = None

    async def start(self) -> None:
        self.chrome.start()
        self.runner = web.AppRunner(site.build(), shutdown_timeout=5)
        await self.runner.setup()
        port = free_port()
        await web.TCPSite(self.runner, "127.0.0.1", port).start()
        self.site = f"http://127.0.0.1:{port}"
        self.device = FakeDevice(self.chrome.port)
        await self.device.start()
        self.server = await self.new_server()

    async def new_server(self) -> Server:
        server = Server(self.home, "127.0.0.1", free_port(), cdp_port=19222, adb=AdbManager(ADB))
        await server.start()
        return server

    async def stop(self) -> None:
        await self.server.stop()
        await self.device.stop()
        await self.runner.cleanup()
        self.chrome.stop()


@pytest.fixture(scope="session")
def rig(tmp_path_factory):
    if not (CHROME and ADB):
        pytest.skip("needs a Chromium binary (ADTB_TEST_CHROME) and adb")
    r = Rig(tmp_path_factory.mktemp("home"))
    _loop.run_until_complete(r.start())
    yield r
    _loop.run_until_complete(r.stop())
    subprocess.run([ADB, "kill-server"], check=False, capture_output=True)   # port 5099 only
    leftovers = [t for t in asyncio.all_tasks(_loop) if not t.done()]
    assert not leftovers, f"tasks still pending after shutdown: {leftovers}"


@pytest.fixture
def ui(rig):
    client = _loop.run_until_complete(UI(rig.server).open())
    _loop.run_until_complete(client.phase("connected"))
    yield client
    _loop.run_until_complete(client.close())
