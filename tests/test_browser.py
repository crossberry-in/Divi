"""Tabs and every inspector, end to end against a real Chromium."""
from __future__ import annotations

import asyncio


async def test_tabs_are_real(rig, ui):
    first = await ui.tab(rig.site)
    tabs = {t["id"]: t for t in await ui.call("tabs.refresh")}
    assert tabs[first]["title"] == "Test page" and tabs[first]["attached"]
    await ui.call("page.navigate", targetId=first, url=rig.site + "/second")
    await ui.until(lambda: ui.named("page.navigated")[-1]["url"].endswith("/second"))
    nav = await ui.call("page.history", targetId=first)
    assert nav["back"] and not nav["forward"]
    await ui.call("page.step", targetId=first)
    await ui.until(lambda: ui.named("page.navigated")[-1]["url"] == rig.site + "/")
    assert (await ui.call("page.history", targetId=first))["forward"]
    await ui.call("page.step", targetId=first, forward=True)
    await ui.call("tabs.activate", targetId=first)
    await ui.call("page.reload", targetId=first, ignoreCache=True)
    await ui.call("tabs.close", targetId=first)
    assert first not in {t["id"] for t in await ui.call("tabs.refresh")}
    assert (await ui.error("tabs.close", targetId=first))["code"] == "NO_TARGET"


async def test_failed_navigation_is_reported(ui):
    tab = (await ui.call("tabs.new", url="about:blank"))["id"]
    await ui.call("tabs.attach", targetId=tab)
    r = await ui.call("page.navigate", targetId=tab, url="http://127.0.0.1:1/")
    assert r["error"].startswith("net::ERR_")


async def test_switching_tabs_keeps_logs_and_context(rig, ui):
    a, b = await ui.tab(rig.site), await ui.tab(rig.site + "/second")
    assert (await ui.eval(a, "document.title"))["args"][0]["value"] == "Test page"
    assert (await ui.eval(b, "document.title"))["args"][0]["value"] == "Second"
    # ui is subscribed to b; events of a must not leak into it, yet are recorded.
    ui.events.clear()
    await rig.server.browser.sessions[a].call("Runtime.evaluate", {"expression": "console.log('from a')"})
    snapshot = await ui.call("tabs.attach", targetId=a)
    assert "from a" in str(snapshot["console"])
    assert "from a" not in str(ui.events)


async def test_console(rig, ui):
    tab = await ui.tab(rig.site)
    entries = (await ui.call("tabs.attach", targetId=tab))["console"]
    assert {"warning", "error", "log"} <= {e["level"] for e in entries}
    ready = next(e for e in entries if e["args"] and e["args"][0].get("value") == "page ready")
    props = await ui.call("cdp", targetId=tab, method="Runtime.getProperties",
                          params={"objectId": ready["args"][1]["objectId"], "ownProperties": True})
    assert {p["name"]: p["value"].get("value") for p in props["result"]}["answer"] == 42

    assert (await ui.eval(tab, "6 * 7"))["args"][0]["value"] == 42
    awaited = await ui.eval(tab, "await new Promise(r => setTimeout(() => r('later'), 50))")
    assert awaited["args"][0]["value"] == "later"
    await ui.eval(tab, "let x = 1")
    assert (await ui.eval(tab, "let x = 2; x"))["args"][0]["value"] == 2      # re-declaration
    failed = await ui.eval(tab, "null.boom")
    assert failed["failed"] and "TypeError" in failed["text"]
    await ui.eval(tab, "setTimeout(() => { throw new Error('async oops') }, 0)")
    await ui.until(lambda: any(e["kind"] == "exception" and "async oops" in e["text"] for e in ui.named("console.entry")))
    await ui.call("console.clear", targetId=tab)
    assert (await ui.call("tabs.attach", targetId=tab))["console"] == []


async def test_endless_loop_can_be_stopped(rig, ui):
    tab = await ui.tab(rig.site)
    loop = asyncio.create_task(ui.call("console.eval", targetId=tab, expression="while (true) {}"))
    await asyncio.sleep(0.5)
    await ui.call("cdp", targetId=tab, method="Runtime.terminateExecution")
    await asyncio.wait_for(loop, 10)
    assert (await ui.eval(tab, "1"))["args"][0]["value"] == 1


async def test_dialog_can_be_answered(rig, ui):
    tab = await ui.tab(rig.site)
    waiting = asyncio.create_task(ui.eval(tab, "prompt('name?', 'x')"))
    await ui.until(lambda: any(e["method"] == "Page.javascriptDialogOpening" for e in ui.named("cdp")))
    await ui.call("cdp", targetId=tab, method="Page.handleJavaScriptDialog",
                  params={"accept": True, "promptText": "Asha"})
    assert (await waiting)["args"][0]["value"] == "Asha"


def find(node: dict, name: str) -> dict:
    if node.get("localName") == name:
        return node
    for child in [*node.get("children", []), *node.get("shadowRoots", [])]:
        if hit := find(child, name):
            return hit
    return {}


async def test_elements(rig, ui):
    tab = await ui.tab(rig.site)

    async def cdp(method, **params):
        return await ui.call("cdp", targetId=tab, method=method, params=params)

    opened = await ui.call("elements.open", targetId=tab)
    h1 = find(opened["root"], "h1")
    assert h1["attributes"][:2] == ["id", "title"]
    await cdp("DOM.requestChildNodes", nodeId=h1["nodeId"], depth=1)
    kids = await ui.until(lambda: next((e["params"]["nodes"] for e in ui.named("cdp")
                                        if e["method"] == "DOM.setChildNodes"
                                        and e["params"]["parentId"] == h1["nodeId"]), h1.get("children")))
    await cdp("DOM.setNodeValue", nodeId=kids[0]["nodeId"], value="Edited ")
    await cdp("DOM.setAttributeValue", nodeId=h1["nodeId"], name="data-role", value="changed")
    got = await ui.eval(tab, "document.getElementById('title').textContent + '|' + "
                             "document.getElementById('title').dataset.role")
    assert got["args"][0]["value"] == "Edited DevTools|changed"
    await ui.until(lambda: any(e["method"] == "DOM.attributeModified" for e in ui.named("cdp")))

    styles = await cdp("CSS.getMatchedStylesForNode", nodeId=h1["nodeId"])
    selectors = [r["rule"]["selectorList"]["text"] for r in styles["matchedCSSRules"]]
    assert {"h1", "#title", ".card"} <= set(selectors)
    rule = next(r["rule"] for r in styles["matchedCSSRules"] if r["rule"]["selectorList"]["text"] == ".card")
    await cdp("CSS.setStyleTexts", edits=[{"styleSheetId": rule["style"]["styleSheetId"],
                                           "range": rule["style"]["range"], "text": "color: rgb(9, 9, 9)"}])
    inline = styles["inlineStyle"]
    await cdp("CSS.setStyleTexts", edits=[{"styleSheetId": inline["styleSheetId"],
                                           "range": inline["range"], "text": "width: 123px;"}])
    computed = {c["name"]: c["value"] for c in
                (await cdp("CSS.getComputedStyleForNode", nodeId=h1["nodeId"]))["computedStyle"]}
    assert computed["color"] == "rgb(9, 9, 9)" and computed["width"] == "123px"
    assert (await cdp("DOM.getBoxModel", nodeId=h1["nodeId"]))["model"]["width"] == 123
    await cdp("Overlay.highlightNode", nodeId=h1["nodeId"],
              highlightConfig={"contentColor": {"r": 1, "g": 1, "b": 1, "a": .5}})
    await cdp("Overlay.hideHighlight")
    found = await cdp("DOM.performSearch", query="li")
    assert found["resultCount"] >= 3


async def test_element_picker(rig, ui):
    tab = await ui.tab(rig.site)
    await ui.call("elements.open", targetId=tab)
    await ui.call("cdp", targetId=tab, method="Overlay.setInspectMode", params={
        "mode": "searchForNode", "highlightConfig": {"contentColor": {"r": 1, "g": 1, "b": 1, "a": .5}}})
    session = rig.server.browser.sessions[tab]
    for kind in ("mouseMoved", "mousePressed", "mouseReleased"):
        await session.call("Input.dispatchMouseEvent",
                           {"type": kind, "x": 30, "y": 25, "button": "left", "clickCount": 1})
    event = await ui.until(lambda: next((e["params"] for e in ui.named("cdp")
                                         if e["method"] == "Overlay.inspectNodeRequested"), None))
    ids = await ui.call("cdp", targetId=tab, method="DOM.pushNodesByBackendIdsToFrontend",
                        params={"backendNodeIds": [event["backendNodeId"]]})
    assert ids["nodeIds"][0] > 0


async def test_network(rig, ui):
    tab = await ui.tab(rig.site)
    await ui.eval(tab, """await fetch('/data', {method: 'POST', body: 'payload', headers: {'X-A': 'b'}});
        await fetch('/redirect'); await fetch('/missing');
        const c = new AbortController(); setTimeout(() => c.abort(), 50);
        await fetch('/slow', {signal: c.signal}).catch(() => 0);
        await fetch('http://127.0.0.1:2/').catch(() => 0); 1""")

    async def rows():
        return (await ui.call("tabs.attach", targetId=tab))["network"]

    def row(items, path, method="GET"):
        return next(r for r in items if r["url"].endswith(path) and r["method"] == method)

    items = await rows()
    assert {"Document", "Stylesheet", "Image", "Fetch"} <= {r["type"] for r in items}
    post = await ui.call("network.detail", targetId=tab, id=row(items, "/data", "POST")["id"])
    assert post["postData"] == "payload" and post["status"] == 200 and post["duration"] > 0
    assert {k.lower(): v for k, v in post["resHeaders"].items()}["x-test"] == "yes"
    sent = {k.lower(): v for k, v in post["reqHeaders"].items()}
    assert sent["x-a"] == "b" and "s3cret" in sent["cookie"]       # headers as really sent
    body = await ui.call("network.body", targetId=tab, id=post["id"])
    assert '"got": "payload"' in body["body"]
    hop = row(items, "/redirect")
    assert hop["status"] == 302 and hop["redirectedTo"].endswith("/data")
    detail = await ui.call("network.detail", targetId=tab, id=hop["id"])
    assert {k.lower(): v for k, v in detail["resHeaders"].items()}["x-hop"] == "1"
    assert (await ui.error("network.body", targetId=tab, id=hop["id"]))["code"] == "NO_BODY"
    assert row(items, "/missing")["status"] == 404
    assert row(items, "/slow")["canceled"] and row(items, "/slow")["state"] == "failed"
    assert "ERR_" in row(items, ":2/")["error"]
    image = await ui.call("network.body", targetId=tab, id=row(items, "/pixel.png")["id"])
    assert image["base64"] and image["mime"] == "image/png"

    await ui.call("settings.set", preserve_log=True)
    await ui.call("page.navigate", targetId=tab, url="about:blank")
    err = await ui.raw("network.body", targetId=tab, id=post["id"])
    assert "result" in err or err["error"]["code"] == "NO_BODY"      # Chrome decides; never a crash
    assert any(r["id"] == post["id"] for r in await rows())          # preserved
    await ui.call("settings.set", preserve_log=False)
    await ui.call("page.navigate", targetId=tab, url=rig.site + "/second")
    await ui.until(lambda: any(d["url"].endswith("/second") for d in ui.named("logs.navigated")))
    assert all(r["id"] != post["id"] for r in await rows())          # cleared on navigation


async def test_websocket_frames(rig, ui):
    tab = await ui.tab(rig.site)
    assert (await ui.eval(tab, "await openSocket()"))["args"][0]["value"] == 2
    sock = (await ui.call("tabs.attach", targetId=tab))["websocket"][0]
    assert sock["state"] == "open" and sock["status"] == 101 and sock["url"].endswith("/socket")
    full = await ui.call("ws.frames", targetId=tab, id=sock["id"])
    assert sorted((f["dir"], f["opcode"], f["data"]) for f in full["frames"]) == [
        ("received", 1, "echo:hello"), ("received", 2, "AQL/"), ("sent", 1, "hello"), ("sent", 2, "AQL/")]
    assert all(abs(f["ts"] / 1000 - full["created"] / 1000) < 30 for f in full["frames"])
    await ui.eval(tab, "sock.close()")
    await ui.until(lambda: ui.named("ws.update")[-1]["state"] == "closed")
    await ui.eval(tab, "new WebSocket('ws://127.0.0.1:2/'); 1")
    await ui.until(lambda: any(s["error"] for s in ui.named("ws.update")))


async def test_storage(rig, ui):
    tab = await ui.tab(rig.site)
    await ui.eval(tab, "await db")
    main = (await ui.call("storage.origins", targetId=tab))[0]
    assert main["origin"] == rig.site and main["main"]
    at = {"targetId": tab, "storageKey": main["storageKey"], "url": main["url"], "origin": main["origin"]}

    cookies = {c["name"]: c for c in await ui.call("storage.cookies", **at)}
    assert cookies["session"]["httpOnly"] and cookies["lang"]["value"] == "en"
    await ui.call("storage.setCookie", **at, name="session", value="new", cookie=cookies["session"])
    edited = {c["name"]: c for c in await ui.call("storage.cookies", **at)}["session"]
    assert edited["value"] == "new" and edited["httpOnly"]
    await ui.call("storage.setCookie", **at, name="added", value="1")
    assert (await ui.error("storage.deleteCookies", **at))["code"] == "CONFIRM_REQUIRED"
    await ui.call("storage.deleteCookies", **at, cookies=[cookies["lang"]], confirm=True)
    assert {c["name"] for c in await ui.call("storage.cookies", **at)} == {"session", "added"}

    assert await ui.call("storage.items", **at, local=True) == [["theme", "dark"]]
    assert await ui.call("storage.items", **at, local=False) == [["step", "1"]]
    await ui.call("storage.setItem", **at, local=True, key="theme", value="light")
    assert (await ui.eval(tab, "localStorage.theme"))["args"][0]["value"] == "light"
    assert (await ui.error("storage.removeItem", **at, local=True, key="theme"))["code"] == "CONFIRM_REQUIRED"
    await ui.call("storage.removeItem", **at, local=True, key="theme", confirm=True)
    assert await ui.call("storage.items", **at, local=True) == []

    db = (await ui.call("storage.databases", **at))[0]
    assert db["name"] == "shop" and db["objectStores"][0]["count"] == 1
    records = await ui.call("storage.records", **at, database="shop", store="items")
    assert "apple" in str(records["entries"][0]["value"]["preview"])
    assert (await ui.call("storage.usage", **at))["quota"] > 0

    everything = ["cookies", "local_storage", "session_storage", "indexeddb"]
    assert (await ui.error("storage.clearSite", **at, types=everything))["code"] == "CONFIRM_REQUIRED"
    await ui.call("storage.clearSite", **at, types=everything, confirm=True)
    assert await ui.call("storage.cookies", **at) == []
    assert await ui.call("storage.items", **at, local=False) == []
    assert await ui.call("storage.databases", **at) == []


async def test_device_and_emulation(rig, ui):
    tab = await ui.tab(rig.site)
    info = await ui.call("device.info", targetId=tab)
    assert info["android"]["Model"] == "Emulated adbd" and info["android"]["Screen"] == "1080x2400"
    assert "Chrome" in info["browser"]["Browser"]
    real = info["page"]
    applied = await ui.call("device.emulate", targetId=tab, width=390, height=844, dpr=3, mobile=True,
                            ua="Mozilla/5.0 (Test)")
    assert applied["problems"] == []
    info = await ui.call("device.info", targetId=tab)
    assert info["page"]["dpr"] == 3 and info["page"]["ua"] == "Mozilla/5.0 (Test)"
    assert info["actual"]["screenWidth"] == real["screenWidth"] != info["page"]["screenWidth"]
    await ui.call("device.reset", targetId=tab)
    info = await ui.call("device.info", targetId=tab)
    assert info["emulation"] is None
    assert (info["page"]["screenWidth"], info["page"]["ua"]) == (real["screenWidth"], real["ua"])
