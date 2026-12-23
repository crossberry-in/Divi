"""CDP transport, Chrome restarts and clean asyncio shutdown."""
from __future__ import annotations

import asyncio
import json

import pytest
from websockets.asyncio.server import serve

from backend.cdp_manager import CDPClosed, CDPConnection, CDPEndpoint, CDPError, CDPTimeout
from backend.events import ConsoleStore, NetworkStore
from backend.utils import AppError


async def test_endpoint_and_browser_socket(rig):
    endpoint = CDPEndpoint(rig.chrome.port)
    try:
        version = await endpoint.version()
        assert version["webSocketDebuggerUrl"].startswith("ws://127.0.0.1:")
        assert any(t["type"] == "page" for t in await endpoint.targets())
        conn = CDPConnection(endpoint.check_ws_url(version["webSocketDebuggerUrl"]), "t",
                             lambda m, p: None, lambda r: None)
        await conn.open()
        results = await asyncio.gather(*(conn.call("Browser.getVersion") for _ in range(50)))
        assert all("Chrome" in r["product"] for r in results)
        with pytest.raises(CDPError):       # page command on the browser target
            await conn.call("Page.reload")
        await conn.close()
    finally:
        await endpoint.close()


async def test_foreign_debugger_urls_are_refused():
    endpoint = CDPEndpoint(9222)
    for bad in (None, "", "ws://evil.example:9222/devtools/page/1", "ws://127.0.0.1:1/devtools/page/1",
                "http://127.0.0.1:9222/devtools/page/1", "ws://127.0.0.1:9222/other"):
        with pytest.raises(AppError):
            endpoint.check_ws_url(bad)
    await endpoint.close()


async def test_dead_socket_behind_adb_is_a_clear_error(rig):
    """adb accepts and then drops: the original ServerDisconnectedError."""
    adb, serial = rig.server.link.adb, rig.server.link.serial
    port, _ = await adb.forward(serial, "localabstract:gone_devtools_remote", 19555)
    endpoint = CDPEndpoint(port)
    with pytest.raises(AppError) as exc:
        await endpoint.version()
    assert exc.value.code == "CDP_UNAVAILABLE" and "Chrome" in str(exc.value)
    await endpoint.close()
    await adb.remove_forward(serial, port)


async def test_correlation_timeout_and_close():
    """Answers arrive out of order, one never comes, then the peer vanishes."""
    async def peer(ws):
        a, b = json.loads(await ws.recv()), json.loads(await ws.recv())
        await ws.send(json.dumps({"method": "Some.event", "params": {"x": 1}}))
        await ws.send(json.dumps({"id": b["id"], "result": {"for": b["method"]}}))
        await ws.send(json.dumps({"id": a["id"], "result": {"for": a["method"]}}))
        await ws.recv()
        await ws.recv()
        await ws.close()

    events, closed = [], []

    def handler(method, params):
        events.append(method)
        raise RuntimeError("a faulty handler must not kill the connection")

    async with serve(peer, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        conn = CDPConnection(f"ws://127.0.0.1:{port}/", "t", handler, closed.append)
        await conn.open()
        a, b = await asyncio.gather(conn.call("A.a"), conn.call("B.b"))
        assert (a["for"], b["for"], events) == ("A.a", "B.b", ["Some.event"])
        with pytest.raises(CDPTimeout):
            await conn.call("Never.answers", timeout=0.1)
        with pytest.raises(CDPClosed):
            await conn.call("Cut.off")
        assert len(closed) == 1 and conn.closed
        with pytest.raises(CDPClosed):
            await conn.call("After.close")


async def test_one_tab_closing_leaves_others_working(rig, ui):
    a, b = await ui.tab(rig.site), await ui.tab(rig.site + "/second")
    await ui.call("tabs.close", targetId=a)
    await ui.until(lambda: a not in rig.server.browser.sessions)
    assert (await ui.eval(b, "document.title"))["args"][0]["value"] == "Second"
    assert rig.server.link.phase == "connected"


async def test_chrome_restart_recovery(rig, ui):
    """Chrome dies, its socket disappears, the user opens it again."""
    await ui.tab(rig.site)
    port = rig.device.sockets.pop("chrome_devtools_remote")
    rig.chrome.stop()
    await ui.phase("chrome_closed")
    assert not rig.server.browser.sessions
    assert ui.named("status")[-1]["packages"] == {"com.android.chrome": "Chrome"}

    def opened():
        rig.chrome.start()
        rig.device.sockets["chrome_devtools_remote"] = port

    rig.device.on_open_chrome = opened
    await ui.call("link.openChrome")
    assert "com.android.chrome" in rig.device.commands[-1] or "am start" in str(rig.device.commands[-5:])
    await ui.phase("connected")
    tab = await ui.tab(rig.site)
    assert (await ui.eval(tab, "1 + 1"))["args"][0]["value"] == 2


async def test_chrome_restart_without_socket_change(rig, ui):
    """Socket name stays but every connection breaks."""
    rig.chrome.stop()
    await ui.until(lambda: rig.server.link.phase != "connected")
    rig.chrome.start()
    await ui.phase("connected")


async def test_unopened_socket_diagnostic(rig, ui):
    original = rig.device.shell
    rig.device.shell = lambda c: (b"77\n", 0) if c.startswith("pidof") else original(c)
    port = rig.device.sockets.pop("chrome_devtools_remote")
    try:
        await ui.call("link.reconnect")
        await ui.phase("no_socket")
    finally:
        rig.device.shell = original
        rig.device.sockets["chrome_devtools_remote"] = port
    await ui.phase("connected")


def test_console_replay_is_not_duplicated():
    store = ConsoleStore()
    event = {"type": "log", "timestamp": 100.0, "args": [{"type": "string", "value": "x"}]}
    assert store.handle("Runtime.consoleAPICalled", event)
    store.begin_replay()
    assert not store.handle("Runtime.consoleAPICalled", event)
    assert store.handle("Runtime.consoleAPICalled", {**event, "timestamp": 101.0})
    store.end_replay()
    assert len(store.entries) == 2


def test_network_log_is_bounded_and_extra_info_may_come_first():
    store = NetworkStore()
    store.handle("Network.requestWillBeSentExtraInfo", {"requestId": "e", "headers": {"cookie": "real"}})
    for i in range(store.LIMIT + 10):
        store.handle("Network.requestWillBeSent", {
            "requestId": str(i), "timestamp": 1, "wallTime": 1, "request": {"url": "u", "method": "GET"}})
    assert len(store.entries) == store.LIMIT == len(store._hops)
    store.handle("Network.requestWillBeSent", {
        "requestId": "e", "timestamp": 1, "wallTime": 1, "request": {"url": "u", "method": "GET", "headers": {}}})
    assert store.entries["e"]["reqHeaders"] == {"cookie": "real"}


def test_failed_navigation_stays_failed():
    """Chrome reports its error page as `loadingFinished` with the failed request's id."""
    from backend.events import NetworkStore
    store = NetworkStore()
    store.handle("Network.requestWillBeSent", {"requestId": "1", "timestamp": 1, "request": {"url": "https://x/"}})
    store.handle("Network.loadingFailed", {"requestId": "1", "timestamp": 2, "errorText": "net::ERR_X"})
    assert store.handle("Network.loadingFinished", {"requestId": "1", "timestamp": 3, "encodedDataLength": 0}) == []
    assert store.list()[0]["state"] == "failed"
