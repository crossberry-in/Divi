"""The complete set of operations the UI may request.

There is deliberately no way to run a shell command, and raw protocol access
is limited to ``RAW_CDP``. Operations that destroy data live in dedicated
handlers which refuse to run without ``confirm: true``.
"""
from __future__ import annotations

import asyncio
import base64
import platform
import sys
from collections import deque
from typing import Any
from urllib.parse import urlsplit

import aiohttp
import websockets

from .browser_manager import BrowserManager, PageSession
from .cdp_manager import CDPError, CDPTimeout
from .connection_manager import ConnectionManager
from .utils import AppError, Settings, normalise_url
from .websocket_manager import Client

RAW_CDP = {
    "DOM.requestChildNodes", "DOM.describeNode", "DOM.resolveNode", "DOM.getBoxModel",
    "DOM.setAttributeValue", "DOM.setAttributesAsText", "DOM.removeAttribute", "DOM.setNodeValue",
    "DOM.getOuterHTML", "DOM.performSearch", "DOM.getSearchResults", "DOM.discardSearchResults",
    "DOM.pushNodesByBackendIdsToFrontend", "DOM.scrollIntoViewIfNeeded",
    "CSS.getMatchedStylesForNode", "CSS.getComputedStyleForNode", "CSS.setStyleTexts",
    "Overlay.highlightNode", "Overlay.hideHighlight", "Overlay.setInspectMode",
    "Runtime.getProperties", "Runtime.releaseObjectGroup", "Runtime.terminateExecution",
    "Page.handleJavaScriptDialog",
}
BODY_LIMIT = 1_000_000
STORAGE_TYPES = {"cookies", "local_storage", "session_storage", "indexeddb", "cache_storage",
                 "service_workers"}
METRICS_JS = """(() => ({
  innerWidth, innerHeight, dpr: devicePixelRatio, screenWidth: screen.width, screenHeight: screen.height,
  orientation: screen.orientation ? screen.orientation.type + ' (' + screen.orientation.angle + '°)' : null,
  touch: navigator.maxTouchPoints, ua: navigator.userAgent, platform: navigator.platform,
  mobile: navigator.userAgentData ? navigator.userAgentData.mobile : null, language: navigator.language,
  cores: navigator.hardwareConcurrency, memory: navigator.deviceMemory || null, online: navigator.onLine,
  visibility: document.visibilityState,
  pageWidth: document.documentElement.scrollWidth, pageHeight: document.documentElement.scrollHeight
}))()"""


def need(params: dict, key: str) -> str:
    value = params.get(key)
    if not isinstance(value, str) or not value:
        raise AppError(f"Missing value: {key}", "BAD_INPUT")
    return value


def confirmed(params: dict) -> None:
    if params.get("confirm") is not True:
        raise AppError("This deletes data and needs explicit confirmation", "CONFIRM_REQUIRED")


class Api:
    def __init__(self, link: ConnectionManager, browser: BrowserManager, settings: Settings,
                 log_lines: deque) -> None:
        self.link, self.browser, self.settings, self.log_lines = link, browser, settings, log_lines
        self.routes = {name[3:].replace("__", "."): getattr(self, name)
                       for name in dir(self) if name.startswith("do_")}

    async def dispatch(self, client: Client, method: str, params: dict) -> Any:
        handler = self.routes.get(method)
        if not handler:
            raise AppError(f"Unknown operation: {method}", "UNKNOWN_METHOD")
        return await handler(client, params)

    def hello(self) -> dict:
        return {"status": self.link.snapshot(), "targets": self.browser.public_targets(),
                "settings": self.public_settings()}

    def public_settings(self) -> dict:
        return {k: self.settings.get(k) for k in Settings.USER_EDITABLE}

    def _session(self, p: dict) -> PageSession:
        return self.browser.session(need(p, "targetId"))

    # -- connection ------------------------------------------------------------
    async def do_link__reconnect(self, _c, _p):
        self.link.reconnect()

    async def do_link__pair(self, _c, p):
        return await self.link.pair(need(p, "host"), p.get("port"), need(p, "code"))

    async def do_link__connect(self, _c, p):
        return await self.link.connect(need(p, "host"), p.get("port"))

    async def do_link__selectDevice(self, _c, p):
        self.link.select_device(need(p, "serial"))

    async def do_link__selectSocket(self, _c, p):
        self.link.select_socket(need(p, "socket"))

    async def do_link__openChrome(self, _c, p):
        await self.link.open_chrome(p.get("package") or next(iter(self.link.packages), ""))

    async def do_link__diagnostics(self, _c, _p):
        """Actively re-tests each layer instead of repeating cached state."""
        checks: list[dict] = []

        async def check(name: str, coro) -> Any:
            try:
                detail = await coro
                checks.append({"name": name, "status": "ok", "detail": str(detail)})
            except AppError as exc:
                checks.append({"name": name, "status": "fail",
                               "detail": " ".join(x for x in (exc.message, exc.hint) if x)})

        async def devices():
            found = await self.link.adb.devices()
            if not found:
                raise AppError("No devices are connected to adb")
            return ", ".join(f"{d.serial} [{d.state}]" for d in found)

        async def sockets():
            if not self.link.serial:
                raise AppError("Skipped: no device")
            names = await self.link.adb.devtools_sockets(self.link.serial)
            if not names:
                raise AppError("The device has no DevTools socket. Open Chrome.")
            return ", ".join(names)

        async def endpoint(kind: str):
            if not self.browser.endpoint:
                raise AppError("Skipped: Chrome is not connected")
            if kind == "version":
                return (await self.browser.endpoint.version())["Browser"]
            return f"{len(await self.browser.endpoint.targets())} targets"

        async def browser_ws():
            if not self.browser.conn:
                raise AppError("Skipped: Chrome is not connected")
            return (await self.browser.conn.call("Browser.getVersion", timeout=5))["product"]

        async def page_ws():
            if not self.browser.sessions:
                raise AppError("Skipped: no tab is being inspected")
            session = next(reversed(self.browser.sessions.values()))
            r = await session.call("Runtime.evaluate", {"expression": "1+1"}, timeout=5)
            return f"Runtime.evaluate(1+1) = {r['result'].get('value')}"

        async def runtime():
            return (f"Python {platform.python_version()}, aiohttp {aiohttp.__version__}, "
                    f"websockets {websockets.__version__}, {sys.platform}")

        await check("Runtime", runtime())
        await check("ADB devices", devices())
        await check("DevTools sockets", sockets())
        await check("/json/version", endpoint("version"))
        await check("/json/list", endpoint("list"))
        await check("Browser WebSocket", browser_ws())
        await check("Page WebSocket", page_ws())
        return {"checks": checks, "steps": self.link.steps}

    async def do_log__tail(self, _c, _p):
        return list(self.log_lines)

    async def do_settings__set(self, _c, p):
        for key, value in p.items():
            if not isinstance(value, Settings.USER_EDITABLE.get(key, ())):
                raise AppError(f"Unknown setting: {key}", "BAD_INPUT")
        self.settings.set(**p)
        if "auto_connect" in p:
            self.link.reconnect() if p["auto_connect"] else None
        return self.public_settings()

    # -- tabs ------------------------------------------------------------------
    async def do_tabs__refresh(self, _c, _p):
        await self.browser.refresh()
        return self.browser.public_targets()

    async def do_tabs__new(self, _c, p):
        return {"id": await self.browser.new_tab(normalise_url(p.get("url")))}

    async def do_tabs__close(self, _c, p):
        await self.browser.close_tab(need(p, "targetId"))

    async def do_tabs__activate(self, _c, p):
        await self.browser.activate(need(p, "targetId"))

    async def do_tabs__attach(self, client: Client, p):
        target_id = need(p, "targetId")
        # Subscribe first so nothing between the snapshot and the first live
        # event is lost. The UI ignores entries it already has.
        client.target = target_id
        s = await self.browser.attach(target_id)
        return {
            "id": s.id, "warnings": s.warnings, "dialog": s.dialog, "emulation": s.emulation,
            "console": list(s.logs.console.entries), "network": s.logs.network.list(),
            "websocket": s.logs.websocket.list(), "nav": await self._history(s),
        }

    async def do_tabs__detach(self, client: Client, p):
        client.target = None
        await self.browser.detach(need(p, "targetId"))

    async def _history(self, s: PageSession) -> dict:
        try:
            h = await s.call("Page.getNavigationHistory", timeout=5)
            i, entries = h["currentIndex"], h["entries"]
            return {"back": i > 0, "forward": i < len(entries) - 1, "supported": True}
        except (CDPError, CDPTimeout):
            return {"back": False, "forward": False, "supported": False}

    async def do_page__history(self, _c, p):
        return await self._history(self._session(p))

    async def do_page__navigate(self, _c, p):
        url = normalise_url(p.get("url"))
        if self.browser.is_self(url):
            raise AppError("That address is this app. Pick another page.", "SELF_TARGET")
        r = await self._session(p).call("Page.navigate", {"url": url}, timeout=30)
        return {"url": url, "error": r.get("errorText", "")}

    async def do_page__reload(self, _c, p):
        await self._session(p).call("Page.reload", {"ignoreCache": p.get("ignoreCache") is True})

    async def do_page__step(self, _c, p):
        s = self._session(p)
        delta = 1 if p.get("forward") else -1
        h = await s.call("Page.getNavigationHistory")
        index = h["currentIndex"] + delta
        if not 0 <= index < len(h["entries"]):
            raise AppError("There is no page to go to in that direction", "NO_HISTORY")
        await s.call("Page.navigateToHistoryEntry", {"entryId": h["entries"][index]["id"]})

    async def do_cdp(self, _c, p):
        method = need(p, "method")
        if method not in RAW_CDP:
            raise AppError(f"{method} is not permitted here", "NOT_ALLOWED")
        return await self._session(p).call(method, p.get("params") or {})

    # -- elements ----------------------------------------------------------------
    async def do_elements__open(self, _c, p):
        s = self._session(p)
        await s.call("DOM.enable")
        await asyncio.gather(s.call("CSS.enable"), s.call("Overlay.enable"))
        doc = await s.call("DOM.getDocument", {"depth": 3, "pierce": True})
        return {"root": doc["root"], "stylesheets": self._sheets(s)}

    @staticmethod
    def _sheets(s: PageSession) -> dict:
        return {k: {"url": h.get("sourceURL", ""), "origin": h.get("origin", ""),
                    "inline": h.get("isInline", False), "startLine": h.get("startLine", 0)}
                for k, h in s.stylesheets.items()}

    async def do_elements__stylesheets(self, _c, p):
        return self._sheets(self._session(p))

    # -- console -----------------------------------------------------------------
    async def do_console__eval(self, _c, p):
        s, expression = self._session(p), need(p, "expression")
        store = s.logs.console
        self.browser.publish("console.entry", s.id, store.add(kind="input", text=expression))
        try:
            # replMode gives DevTools semantics: top-level await, re-declaring let/const.
            r = await s.call("Runtime.evaluate", {
                "expression": expression, "replMode": True, "includeCommandLineAPI": True,
                "generatePreview": True, "userGesture": True, "objectGroup": "console",
                "allowUnsafeEvalBlockedByCSP": True}, timeout=300)
        except AppError as exc:
            entry = store.add(kind="result", level="error", text=exc.message)
        else:
            if details := r.get("exceptionDetails"):
                entry = store.add(**{**store.exception(details), "kind": "result", "failed": True})
            else:
                entry = store.add(kind="result", args=[r["result"]])
        self.browser.publish("console.entry", s.id, entry)
        return {"seq": entry["seq"]}

    async def do_console__clear(self, _c, p):
        s = self._session(p)
        s.logs.console.clear()
        self.browser.publish("console.cleared", s.id, None)
        await asyncio.gather(s.call("Runtime.discardConsoleEntries"), s.call("Log.clear"),
                             s.call("Runtime.releaseObjectGroup", {"objectGroup": "console"}))

    # -- network -----------------------------------------------------------------
    def _request(self, p: dict) -> tuple[PageSession, dict]:
        s = self._session(p)
        entry = s.logs.network.entries.get(need(p, "id"))
        if not entry:
            raise AppError("That request is no longer in the log", "NO_REQUEST")
        return s, entry

    async def do_network__detail(self, _c, p):
        s, e = self._request(p)
        if e["hasPostData"] and not e["postData"]:
            try:
                r = await s.call("Network.getRequestPostData", {"requestId": e["id"].split("~")[0]})
                e["postData"] = r["postData"][:200_000]
                e["postClipped"] = len(r["postData"]) > 200_000
            except CDPError as exc:
                return {**e, "postError": exc.message}
        return e

    async def do_network__body(self, _c, p):
        s, e = self._request(p)
        if e.get("redirectedTo"):
            raise AppError("Redirect responses have no stored body", "NO_BODY")
        if e["state"] == "pending":
            raise AppError("The response has not finished loading", "NO_BODY")
        try:
            r = await s.call("Network.getResponseBody", {"requestId": e["id"].split("~")[0]}, timeout=30)
        except CDPError as exc:
            raise AppError("Chrome no longer keeps the body of this response", "NO_BODY",
                           f"{exc.message}. Bodies are dropped after navigation or when large.") from None
        body, is_b64 = r["body"], r.get("base64Encoded", False)
        size = len(body) * 3 // 4 if is_b64 else len(body)
        is_image = e["mime"].startswith("image/")
        if is_b64 and not is_image:
            try:
                body, is_b64 = base64.b64decode(body).decode("utf-8"), False
            except (ValueError, UnicodeDecodeError):
                pass
        limit = BODY_LIMIT * 6 if is_image else BODY_LIMIT
        clipped = len(body) > limit
        if clipped and is_b64:
            return {"body": "", "base64": True, "size": size, "clipped": True, "mime": e["mime"]}
        return {"body": body[:limit], "base64": is_b64, "size": size, "clipped": clipped, "mime": e["mime"]}

    async def do_network__clear(self, _c, p):
        s = self._session(p)
        s.logs.network.clear()
        self.browser.publish("network.cleared", s.id, None)

    # -- websockets ----------------------------------------------------------------
    async def do_ws__frames(self, _c, p):
        sock = self._session(p).logs.websocket.sockets.get(need(p, "id"))
        if not sock:
            raise AppError("That WebSocket is no longer in the log", "NO_REQUEST")
        return {**sock, "frames": list(sock["frames"])}

    async def do_ws__clear(self, _c, p):
        s = self._session(p)
        s.logs.websocket.clear()
        self.browser.publish("ws.cleared", s.id, s.logs.websocket.list())

    # -- storage -------------------------------------------------------------------
    async def do_storage__origins(self, _c, p):
        s = self._session(p)
        tree = (await s.call("Page.getFrameTree"))["frameTree"]
        frames: list[dict] = []

        def walk(node: dict) -> None:
            frames.append(node["frame"])
            for child in node.get("childFrames", []):
                walk(child)
        walk(tree)
        found: dict[str, dict] = {}
        for f in frames:
            origin = f.get("securityOrigin", "")
            if origin in ("", "://", "null") or not origin.startswith(("http", "file")):
                continue
            try:
                key = (await s.call("Storage.getStorageKey", {"frameId": f["id"]}))["storageKey"]
            except CDPError:
                try:
                    key = (await s.call("Storage.getStorageKeyForFrame", {"frameId": f["id"]}))["storageKey"]
                except CDPError:
                    continue
            found.setdefault(key, {"origin": origin, "storageKey": key, "url": f["url"],
                                   "main": not f.get("parentId")})
        return list(found.values())

    async def do_storage__usage(self, _c, p):
        u = await self._session(p).call("Storage.getUsageAndQuota", {"origin": need(p, "origin")})
        return {"usage": u["usage"], "quota": u["quota"],
                "breakdown": [b for b in u.get("usageBreakdown", []) if b["usage"]]}

    async def do_storage__cookies(self, _c, p):
        return (await self._session(p).call("Network.getCookies", {"urls": [need(p, "url")]}))["cookies"]

    async def do_storage__setCookie(self, _c, p):
        s, old = self._session(p), p.get("cookie") or {}
        params: dict[str, Any] = {"name": need(p, "name"), "value": str(p.get("value", ""))}
        if old:     # editing keeps every other attribute as it was
            for key in ("domain", "path", "secure", "httpOnly", "sameSite", "priority",
                        "sourceScheme", "sourcePort", "partitionKey"):
                if old.get(key) not in (None, ""):
                    params[key] = old[key]
            if not old.get("session") and old.get("expires", -1) > 0:
                params["expires"] = old["expires"]
            if not old.get("domain", "").startswith("."):
                # Host-only cookie: passing a domain would widen its scope.
                params["url"] = need(p, "url")
                del params["domain"]
        else:
            params["url"] = need(p, "url")
        if not (await s.call("Network.setCookie", params)).get("success", True):
            raise AppError("Chrome rejected this cookie", "REJECTED",
                           "Check that the name, value and Secure/SameSite attributes are valid.")

    async def do_storage__deleteCookies(self, _c, p):
        confirmed(p)
        s = self._session(p)
        cookies = p.get("cookies")
        if cookies is None:
            cookies = await self.do_storage__cookies(None, p)
        for c in cookies:
            await s.call("Network.deleteCookies", {
                k: c[k] for k in ("name", "domain", "path", "partitionKey") if c.get(k)})
        return {"deleted": len(cookies)}

    @staticmethod
    def _dom_storage(p: dict) -> dict:
        return {"storageKey": need(p, "storageKey"), "isLocalStorage": p.get("local") is True}

    async def do_storage__items(self, _c, p):
        r = await self._session(p).call("DOMStorage.getDOMStorageItems", {"storageId": self._dom_storage(p)})
        return r["entries"]

    async def do_storage__setItem(self, _c, p):
        await self._session(p).call("DOMStorage.setDOMStorageItem", {
            "storageId": self._dom_storage(p), "key": need(p, "key"), "value": str(p.get("value", ""))})

    async def do_storage__removeItem(self, _c, p):
        confirmed(p)
        await self._session(p).call("DOMStorage.removeDOMStorageItem", {
            "storageId": self._dom_storage(p), "key": str(p.get("key", ""))})

    async def do_storage__clearItems(self, _c, p):
        confirmed(p)
        await self._session(p).call("DOMStorage.clear", {"storageId": self._dom_storage(p)})

    async def do_storage__databases(self, _c, p):
        s, key = self._session(p), need(p, "storageKey")
        await s.call("IndexedDB.enable")
        names = (await s.call("IndexedDB.requestDatabaseNames", {"storageKey": key}))["databaseNames"]
        out = []
        for name in names:
            db = (await s.call("IndexedDB.requestDatabase", {
                "storageKey": key, "databaseName": name}))["databaseWithObjectStores"]
            for store in db["objectStores"]:
                try:
                    meta = await s.call("IndexedDB.getMetadata", {
                        "storageKey": key, "databaseName": name, "objectStoreName": store["name"]})
                    store["count"] = meta["entriesCount"]
                except CDPError:
                    store["count"] = None
            out.append(db)
        return out

    async def do_storage__records(self, _c, p):
        s = self._session(p)
        query = {"storageKey": need(p, "storageKey"), "databaseName": need(p, "database"),
                 "objectStoreName": need(p, "store"), "skipCount": max(0, int(p.get("skip", 0))),
                 "pageSize": 50}
        try:
            r = await s.call("IndexedDB.requestData", query)
        except CDPError:    # older Chrome insists on an (empty) index name
            r = await s.call("IndexedDB.requestData", {**query, "indexName": ""})
        return {"entries": r["objectStoreDataEntries"], "more": r["hasMore"]}

    async def do_storage__clearStore(self, _c, p):
        confirmed(p)
        await self._session(p).call("IndexedDB.clearObjectStore", {
            "storageKey": need(p, "storageKey"), "databaseName": need(p, "database"),
            "objectStoreName": need(p, "store")})

    async def do_storage__deleteDatabase(self, _c, p):
        confirmed(p)
        await self._session(p).call("IndexedDB.deleteDatabase", {
            "storageKey": need(p, "storageKey"), "databaseName": need(p, "database")})

    async def do_storage__clearSite(self, _c, p):
        confirmed(p)
        s, types = self._session(p), set(p.get("types") or [])
        if not types or not types <= STORAGE_TYPES:
            raise AppError("Choose what to clear", "BAD_INPUT")
        if "session_storage" in types:      # not covered by Storage.clearData*
            await s.call("DOMStorage.clear", {"storageId": {
                "storageKey": need(p, "storageKey"), "isLocalStorage": False}})
        if "cookies" in types:
            await self.do_storage__deleteCookies(None, {**p, "cookies": None})
        rest = types - {"session_storage", "cookies"}
        if rest:
            await s.call("Storage.clearDataForStorageKey", {
                "storageKey": need(p, "storageKey"), "storageTypes": ",".join(sorted(rest))})

    # -- device ------------------------------------------------------------------
    @staticmethod
    async def _metrics(s: PageSession) -> dict:
        r = await s.call("Runtime.evaluate", {"expression": METRICS_JS, "returnByValue": True}, timeout=6)
        return r["result"].get("value") or {}

    async def do_device__info(self, _c, p):
        link, props, android = self.link, self.link.props, {}
        if link.serial:
            size = await link.adb.shell(link.serial, "wm size")
            density = await link.adb.shell(link.serial, "wm density")
            android = {
                "Manufacturer": props.get("ro.product.manufacturer"), "Model": props.get("ro.product.model"),
                "Android version": props.get("ro.build.version.release"),
                "API level": props.get("ro.build.version.sdk"),
                "Security patch": props.get("ro.build.version.security_patch"),
                "Build": props.get("ro.build.id"), "CPU ABI": props.get("ro.product.cpu.abi"),
                "Screen": size.out.strip().replace("Physical size: ", "").replace("\n", ", "),
                "Density": density.out.strip().replace("Physical density: ", "").replace("\n", ", "),
            }
        page = emulation = actual = None
        error = ""
        if p.get("targetId"):
            s = self._session(p)
            try:
                page = await self._metrics(s)
                if not s.emulation:
                    s.actual = page
                emulation, actual = s.emulation, s.actual
            except (CDPError, CDPTimeout) as exc:
                error = f"{exc.message}. {exc.hint}"
        return {"android": {k: v for k, v in android.items() if v}, "browser": self.browser.version,
                "page": page, "actual": actual, "emulation": emulation, "error": error}

    async def do_device__emulate(self, _c, p):
        """Applies overrides, then reads the page back to see whether they took."""
        s = self._session(p)
        width, height = int(p["width"]), int(p["height"])
        dpr, mobile, ua = float(p["dpr"]), p.get("mobile") is True, str(p.get("ua") or "")
        if not (100 <= width <= 5000 and 100 <= height <= 5000 and 0.5 <= dpr <= 6):
            raise AppError("Use a size of 100–5000 px and a scale factor of 0.5–6", "BAD_INPUT")
        if not s.emulation:
            s.actual = await self._metrics(s)
        landscape = width > height
        await s.call("Emulation.setDeviceMetricsOverride", {
            "width": width, "height": height, "deviceScaleFactor": dpr, "mobile": mobile,
            "screenWidth": width, "screenHeight": height, "screenOrientation": {
                "type": "landscapePrimary" if landscape else "portraitPrimary",
                "angle": 90 if landscape else 0}})
        s.emulation = {"width": width, "height": height, "dpr": dpr, "mobile": mobile, "ua": ua}
        problems = []
        for method, params in (
                ("Emulation.setTouchEmulationEnabled", {"enabled": mobile}),
                ("Network.setUserAgentOverride", {"userAgent": ua or s.actual["ua"]})):
            try:
                await s.call(method, params)
            except CDPError as exc:
                problems.append(f"{method}: {exc.message}")
        now = await self._metrics(s)
        if now.get("dpr") != dpr:
            problems.append(f"Scale factor is still {now.get('dpr')}")
        if now.get("screenWidth") != width:
            problems.append(f"Screen width is still {now.get('screenWidth')}")
        s.emulation["problems"] = problems
        return s.emulation

    async def do_device__reset(self, _c, p):
        s = self._session(p)
        await s.call("Emulation.clearDeviceMetricsOverride")
        await s.call("Emulation.setTouchEmulationEnabled", {"enabled": False})
        await s.call("Network.setUserAgentOverride", {"userAgent": ""})
        s.emulation = None
