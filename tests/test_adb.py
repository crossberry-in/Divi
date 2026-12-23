"""ADB parsing, discovery, pairing and connection recovery."""
from __future__ import annotations

import asyncio
import stat
import time

import pytest

from backend import adb_manager
from backend.adb_manager import (AdbManager, parse_devices, parse_devtools_sockets, parse_mdns,
                                 probe_adbd)
from backend.utils import AppError, Settings, normalise_url, run_process, valid_host, valid_port

from .conftest import ADB
from .fake_device import FakeDevice


def test_parse_devices():
    text = """* daemon started successfully
List of devices attached
192.168.1.5:41234      device product:p model:Pixel_9 device:tokay transport_id:3
adb-39X (2)._adb-tls-connect._tcp offline transport_id:4
R5CT   unauthorized usb:1-1 transport_id:5
"""
    a, b, c = parse_devices(text)
    assert a.ready and a.info["model"] == "Pixel_9" and a.info["transport_id"] == "3"
    assert b.serial == "adb-39X (2)._adb-tls-connect._tcp" and b.state == "offline"
    assert c.state == "unauthorized"


def test_parse_mdns():
    text = ("List of discovered mdns services\n"
            "adb-39X-abc\t_adb-tls-connect._tcp\t192.168.1.5:41234\n"
            "adb-39X-abc\t_adb-tls-pairing._tcp.\t192.168.1.5:37001\n\n")
    connect, pairing = parse_mdns(text)
    assert (connect.name, connect.host, connect.port) == ("adb-39X-abc", "192.168.1.5", 41234)
    assert pairing.type == "_adb-tls-pairing._tcp"


def test_socket_list_uses_real_names_and_only_listeners():
    text = """Num       RefCount Protocol Flags    Type St Inode Path
0000000000000000: 00000002 00000000 00010000 0001 01 1 @webview_devtools_remote_991
0000000000000000: 00000003 00000000 00000000 0001 03 2 @chrome_devtools_remote_55
0000000000000000: 00000002 00000000 00010000 0001 01 3 @chrome_devtools_remote
0000000000000000: 00000002 00000000 00010000 0001 01 4 @Terrace_devtools_remote"""
    assert parse_devtools_sockets(text) == [
        "chrome_devtools_remote", "Terrace_devtools_remote", "webview_devtools_remote_991"]


@pytest.mark.parametrize("bad", ["", "-oProxy", "a;rm -rf", "1.2.3.4 -s", "$(id)", "a/b"])
def test_host_validation(bad):
    with pytest.raises(AppError):
        valid_host(bad)


def test_port_validation():
    assert valid_port(" 37123 ") == 37123
    for bad in ("0", "70000", "x", None, "1;2"):
        with pytest.raises(AppError):
            valid_port(bad)


@pytest.mark.parametrize("typed,expected", [
    ("example.com", "https://example.com"), ("localhost:3000/a", "http://localhost:3000/a"),
    ("192.168.1.9", "http://192.168.1.9"), ("https://a.b/c d", "https://a.b/c d"),
    ("about:blank", "about:blank"), ("", "about:blank"),
    ("what is css", "https://www.google.com/search?q=what+is+css"),
    ("console.log", "https://console.log")])
def test_address_bar(typed, expected):
    assert normalise_url(typed) == expected


def test_address_bar_refuses_javascript():
    with pytest.raises(AppError):
        normalise_url("JavaScript:alert(1)")


async def test_subprocess_is_killed_on_timeout_and_cancel():
    start = time.monotonic()
    with pytest.raises(AppError):
        await run_process("sleep", "20", timeout=0.2)
    task = asyncio.create_task(run_process("sleep", "20"))
    await asyncio.sleep(0.1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert time.monotonic() - start < 3


def stub_adb(tmp_path, answer: str, code: int = 0) -> tuple[AdbManager, object]:
    """Pairing needs Android's own TLS/SPAKE2 service, which the rig cannot
    offer, so this checks our side only: what we send and how we read replies."""
    seen = tmp_path / "seen"
    script = tmp_path / "adb"
    script.write_text(f'#!/bin/sh\necho "args:$*" > {seen}\nread code; echo "stdin:$code" >> {seen}\n'
                      f"echo 'Enter pairing code: {answer}'\nexit {code}\n")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return AdbManager(str(script)), seen


async def test_pairing_sends_code_on_stdin_only(tmp_path):
    adb, seen = stub_adb(tmp_path, "Successfully paired to 192.168.1.5:37001 [guid=adb-39X-abc]")
    assert await adb.pair("192.168.1.5", 37001, "123456") == {"guid": "adb-39X-abc"}
    assert seen.read_text() == "args:pair 192.168.1.5:37001\nstdin:123456\n"


async def test_pairing_failure_explains_itself(tmp_path):
    adb, _ = stub_adb(tmp_path, "Failed: Wrong password or connection was dropped.", 1)
    with pytest.raises(AppError) as exc:
        await adb.pair("192.168.1.5", 37001, "123456")
    assert exc.value.code == "PAIR_FAILED" and "expire" in exc.value.hint
    with pytest.raises(AppError):
        await adb.pair("192.168.1.5", 37001, "12a456")


async def test_real_adb_reports_failed_pairing(rig):
    with pytest.raises(AppError) as exc:
        await rig.server.link.adb.pair("127.0.0.1", 1, "123456")
    assert exc.value.code == "PAIR_FAILED"


# -- against real adb -----------------------------------------------------------
async def test_probe_and_scan_find_only_adbd(rig):
    assert await probe_adbd("127.0.0.1", rig.device.port) == "open"
    assert await probe_adbd("127.0.0.1", rig.chrome.port) is None
    start = time.monotonic()
    hits = await rig.server.link.adb.scan_loopback(set())
    print(f"scan took {time.monotonic() - start:.2f}s")
    assert (rig.device.port, "open") in hits


async def test_connected_state_is_truthful(rig, ui):
    snap = rig.server.link.snapshot()
    assert snap["phase"] == "connected" and snap["socket"] == "chrome_devtools_remote"
    assert snap["device"] == "TestRig Emulated adbd" and "Chrome" in snap["browser"]["Browser"]
    checks = {c["name"]: c for c in (await ui.call("link.diagnostics"))["checks"]}
    for name in ("ADB devices", "DevTools sockets", "/json/version", "/json/list", "Browser WebSocket"):
        assert checks[name]["status"] == "ok", checks[name]


async def test_second_device_is_never_disconnected(rig, ui):
    other = FakeDevice(props={"ro.serialno": "OTHER"})
    await other.start()
    try:
        await rig.server.link.adb.connect("127.0.0.1", other.port)
        await ui.call("link.reconnect")
        await asyncio.sleep(0.5)
        await ui.phase("connected")
        assert rig.server.link.serial == f"127.0.0.1:{rig.device.port}"      # the remembered one
        assert f"127.0.0.1:{other.port}" in {d.serial for d in await rig.server.link.adb.devices() if d.ready}
        await rig.server.link.adb.forget(f"127.0.0.1:{other.port}")
    finally:
        await other.stop()


async def test_busy_local_port_is_not_stolen(rig, ui):
    adb = rig.server.link.adb
    server = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
    busy = server.sockets[0].getsockname()[1]
    try:
        port, created = await adb.forward(rig.server.link.serial, "localabstract:something_else", busy)
        assert created and port != busy
        assert await adb.forward(rig.server.link.serial, "localabstract:something_else", busy) == (port, False)
        await adb.remove_forward(rig.server.link.serial, port)
    finally:
        server.close()


async def test_device_moves_to_another_port(rig, ui):
    """Wi-Fi drops and Wireless Debugging returns on a new port."""
    old = rig.device.port
    await rig.device.stop()
    await ui.until(lambda: rig.server.link.phase in ("no_device", "offline", "error"), 40)
    assert rig.server.link.phase != "connected"
    await rig.device.start()
    assert rig.device.port != old
    await ui.call("link.reconnect")
    await ui.phase("connected", 40)
    assert rig.server.link.serial.endswith(str(rig.device.port))
    assert rig.server.link.method == "port scan of this phone"


async def test_app_restart_reuses_the_connection(rig, ui):
    await ui.close()
    await rig.server.stop()
    rig.server = await rig.new_server()
    link = rig.server.link
    for _ in range(200):
        if link.phase == "connected":
            break
        await asyncio.sleep(0.05)
    assert link.phase == "connected" and link.method == "already connected in adb"
    assert not any("pair" in s["name"].lower() for s in link.steps)
    # hand the fixture something to close
    await ui.open()


async def test_unpaired_phone_is_reported_as_such(rig):
    """Wireless Debugging answers with STLS and then rejects an unknown host."""
    phone = FakeDevice(tls_only=True)
    await phone.start()
    try:
        assert await probe_adbd("127.0.0.1", phone.port) == "tls"
        link = rig.server.link
        with pytest.raises(AppError) as exc:
            await link.connect("127.0.0.1", phone.port)
        assert exc.value.code == "NOT_PAIRED"
    finally:
        await phone.stop()


async def test_nothing_found_is_not_success(monkeypatch, tmp_path):
    """No device anywhere: every step must say so."""
    from backend.browser_manager import BrowserManager
    from backend.connection_manager import ConnectionManager
    monkeypatch.setenv("ANDROID_ADB_SERVER_PORT", "5098")
    monkeypatch.setattr(adb_manager, "ephemeral_range", lambda: (61010, 61020))
    adb = AdbManager(ADB)
    browser = BrowserManager(lambda *a: None, 1, lambda: False, lambda r: None)
    link = ConnectionManager(adb, browser, Settings(tmp_path / "s.json"), lambda s: None, 1)
    link.start()
    for _ in range(200):
        if link.phase not in ("starting", "connecting"):
            break
        await asyncio.sleep(0.05)
    assert link.phase == "no_device"
    assert not any(s["status"] == "ok" for s in link.steps if s["name"] != "adb")
    await link.stop()
    await run_process(ADB, "kill-server")


async def test_missing_adb_is_explained(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(AppError) as exc:
        await AdbManager().ensure_server()
    assert exc.value.code == "ADB_MISSING" and "android-tools" in exc.value.hint
