"""The UI link: authentication, origin checks and command restrictions."""
from __future__ import annotations

import json
import logging
import stat

import aiohttp
import pytest

from backend.server import COOKIE, Server


async def fetch(rig, path="/", *, cookie=True, method="GET", **kw):
    base = f"http://127.0.0.1:{rig.server.port}"
    jar = aiohttp.CookieJar(unsafe=True)
    async with aiohttp.ClientSession(cookies={COOKIE: rig.server.token} if cookie else None, cookie_jar=jar) as s:
        async with s.request(method, base + path, allow_redirects=False, **kw) as r:
            return r.status, r.headers, await r.text()


async def ws_status(rig, *, cookie=True, **headers):
    base = f"http://127.0.0.1:{rig.server.port}"
    headers.setdefault("Origin", base)
    if cookie:
        headers["Cookie"] = f"{COOKIE}={rig.server.token}"
    async with aiohttp.ClientSession() as s:
        try:
            async with s.ws_connect(base + "/ws", headers={k: v for k, v in headers.items() if v}):
                return 101
        except aiohttp.WSServerHandshakeError as exc:
            return exc.status


async def test_login_is_required(rig):
    status, headers, _ = await fetch(rig, cookie=False)
    assert status == 302 and headers["Location"] == "/login"
    assert (await fetch(rig, "/api/status", cookie=False))[0] == 401
    assert (await fetch(rig, "/js/app.js", cookie=False))[0] == 401
    assert (await fetch(rig, "/login", cookie=False))[0] == 200
    assert (await fetch(rig, "/?token=wrong", cookie=False))[1]["Location"] == "/login?wrong=1"
    status, headers, _ = await fetch(rig, "/?token=" + rig.server.token, cookie=False)
    assert status == 303 and headers["Location"] == "/" and "HttpOnly" in headers["Set-Cookie"]
    assert (await fetch(rig, "/api/status"))[0] == 200


async def test_websocket_origin_and_auth(rig):
    assert await ws_status(rig) == 101
    assert await ws_status(rig, cookie=False) == 401
    for origin in ("https://evil.example", "null", "", "http://127.0.0.1:1"):
        assert await ws_status(rig, Origin=origin) == 403, origin


async def test_dns_rebinding_and_csrf(rig):
    assert (await fetch(rig, headers={"Host": f"evil.example:{rig.server.port}"}))[0] == 403
    assert (await fetch(rig, "/login", method="POST", data={"token": rig.server.token},
                        headers={"Origin": "https://evil.example"}))[0] == 403


async def test_response_headers(rig):
    _, headers, _ = await fetch(rig)
    assert "default-src 'none'" in headers["Content-Security-Policy"]
    assert headers["X-Frame-Options"] == "DENY" and "Access-Control-Allow-Origin" not in headers


def test_refuses_public_bind(tmp_path):
    with pytest.raises(ValueError):
        Server(tmp_path, "0.0.0.0", 1)


async def test_secrets_are_private_files(rig, ui):
    for name in ("token", "settings.json"):
        assert stat.S_IMODE((rig.home / name).stat().st_mode) == 0o600
    assert not {"code", "pairing_code"} & set(json.loads((rig.home / "settings.json").read_text()))


async def test_commands_are_restricted(rig, ui):
    tab = await ui.tab(rig.site)

    async def cdp(method):
        return (await ui.error("cdp", **{"targetId": tab, "method": method}))["code"]

    for method in ("Storage.clearCookies", "Network.clearBrowserCookies", "Browser.close",
                   "Page.setDownloadBehavior", "Runtime.evaluate", "Target.createTarget"):
        assert await cdp(method) == "NOT_ALLOWED"
    assert (await ui.error("shell", command="id"))["code"] == "UNKNOWN_METHOD"
    assert (await ui.error("link.openChrome", package="com.x; reboot"))["code"] == "BAD_INPUT"
    assert "reboot" not in str(rig.device.commands)
    await ui.ws.send_str("not json")
    await ui.ws.send_str('{"id": 1}')
    assert (await ui.eval(tab, "3"))["args"][0]["value"] == 3      # link survives garbage


async def test_own_ui_cannot_be_inspected(rig, ui):
    own = f"http://127.0.0.1:{rig.server.port}/login"
    tab = (await ui.call("tabs.new", url=own))["id"]
    await ui.until(lambda: any(t["id"] == tab and t["self"] for t in rig.server.browser.public_targets()))
    assert (await ui.error("tabs.attach", targetId=tab))["code"] == "SELF_TARGET"
    # A tab that wanders onto the app while inspected is let go.
    other = await ui.tab(rig.site)
    await rig.server.browser.sessions[other].call("Page.navigate", {"url": own})
    await ui.until(lambda: other not in rig.server.browser.sessions)


async def test_secrets_do_not_reach_the_log(rig, ui, caplog):
    caplog.set_level(logging.DEBUG, logger="adtb")
    tab = await ui.tab(rig.site)
    await ui.eval(tab, "document.cookie + 'tok-secret-1'")
    await ui.raw("network.detail", targetId=tab, id="tok-secret-2")
    await ui.raw("link.pair", host="127.0.0.1", port=1, code="987654")
    assert not any(s in caplog.text for s in ("s3cret", "tok-secret", "987654", rig.server.token))
