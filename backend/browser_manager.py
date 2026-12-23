"""The browser as the UI sees it: tabs plus one debugging session per open tab."""
from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from .cdp_manager import CDPClosed, CDPConnection, CDPEndpoint, CDPError, CDPTimeout
from .events import ConsoleStore, NetworkStore, WebSocketStore
from .utils import LOOPBACK_HOSTS, AppError, TaskGroupBag, cancel_and_wait

log = logging.getLogger("adtb.browser")
TAB_TYPES = {"page", "webview", "tab"}
Publish = Callable[[str, str | None, Any], None]    # (event, target id or None, data)

# Protocol events the panels consume directly.
FORWARDED = {
    "DOM.documentUpdated", "DOM.setChildNodes", "DOM.childNodeInserted", "DOM.childNodeRemoved",
    "DOM.childNodeCountUpdated", "DOM.attributeModified", "DOM.attributeRemoved",
    "DOM.characterDataModified", "DOM.shadowRootPushed", "DOM.shadowRootPopped",
    "DOM.pseudoElementAdded", "DOM.pseudoElementRemoved", "DOM.inlineStyleInvalidated",
    "CSS.styleSheetAdded", "CSS.styleSheetRemoved", "Overlay.inspectNodeRequested",
    "DOMStorage.domStorageItemAdded", "DOMStorage.domStorageItemRemoved",
    "DOMStorage.domStorageItemUpdated", "DOMStorage.domStorageItemsCleared",
    "Page.loadEventFired", "Page.javascriptDialogOpening", "Page.javascriptDialogClosed",
}


class TabLogs:
    """Logs outlive a session, so a reconnect does not wipe them."""

    def __init__(self) -> None:
        self.console, self.network, self.websocket = ConsoleStore(), NetworkStore(), WebSocketStore()


class PageSession:
    def __init__(self, target: dict, url: str, logs: TabLogs, owner: "BrowserManager") -> None:
        self.id, self.logs, self.owner = target["id"], logs, owner
        self.conn = CDPConnection(url, f"page:{self.id[:8]}", self._event, self._closed)
        self.main_frame = ""
        self.stylesheets: dict[str, dict] = {}
        self.warnings: list[str] = []
        self.dialog: dict | None = None
        self.emulation: dict | None = None
        self.actual: dict | None = None        # page metrics read before any emulation
        self.last_used = time.monotonic()

    async def call(self, method: str, params: dict | None = None, timeout: float = 15) -> dict:
        self.last_used = time.monotonic()
        return await self.conn.call(method, params, timeout)

    async def open(self) -> None:
        await self.conn.open()
        self.logs.console.begin_replay()

        async def enable(domain: str, params: dict | None = None) -> str:
            try:
                await self.conn.call(f"{domain}.enable", params, timeout=8)
                return ""
            except CDPTimeout:
                return f"{domain}: no answer"
            except CDPError as exc:
                return f"{domain}: {exc.message}"

        # The frame tree comes first so main-frame navigations are recognisable.
        frame = asyncio.create_task(self._load_frame())
        try:
            results = await asyncio.gather(
                enable("Page"), enable("Runtime"), enable("Log"), enable("Inspector"),
                enable("DOMStorage"), enable("Network", {"maxPostDataSize": 200_000}))
            await frame
        finally:
            await cancel_and_wait(frame)
        self.logs.console.end_replay()
        self.warnings = [r for r in results if r]
        if len(self.warnings) == len(results):
            raise AppError("This tab is not answering", "TAB_FROZEN",
                           "Android freezes background tabs. Tap Show in Chrome, wait a second, then retry.")

    async def _load_frame(self) -> None:
        try:
            tree = await self.conn.call("Page.getFrameTree", timeout=8)
            self.main_frame = tree["frameTree"]["frame"]["id"]
        except (CDPError, CDPTimeout):
            pass

    def _publish(self, event: str, data: Any) -> None:
        self.owner.publish(event, self.id, data)

    def _event(self, method: str, p: dict) -> None:
        logs = self.logs
        if method == "Network.requestWillBeSent" and p.get("type") == "Document" \
                and p.get("frameId") == self.main_frame and p.get("requestId") == p.get("loaderId") \
                and not p.get("redirectResponse") and not self.owner.preserve_log():
            for store in (logs.console, logs.network, logs.websocket):
                store.clear()
            self._publish("logs.navigated", {"url": p.get("documentURL", "")})
        if method.startswith("Network."):
            store = logs.websocket if method in WebSocketStore.METHODS else logs.network
        elif method.startswith(("Runtime.", "Log.")):
            store = logs.console
        else:
            store = None
        if store:
            for event, data in store.handle(method, p):
                self._publish(event, data)
            return
        if method == "CSS.styleSheetAdded":
            self.stylesheets[p["header"]["styleSheetId"]] = p["header"]
        elif method == "CSS.styleSheetRemoved":
            self.stylesheets.pop(p["styleSheetId"], None)
        elif method == "Page.frameNavigated" and not p["frame"].get("parentId"):
            self.main_frame, self.dialog = p["frame"]["id"], None
            url = p["frame"].get("url", "")
            self._publish("page.navigated", {"url": url})
            if self.owner.is_self(url):
                # Inspecting our own UI would feed its traffic back into itself.
                self.owner.tasks.spawn(self.owner.detach(self.id, "the tab opened this app"))
            self.owner.refresh_soon()
        elif method == "Page.javascriptDialogOpening":
            self.dialog = p
        elif method == "Page.javascriptDialogClosed":
            self.dialog = None
        elif method == "Inspector.targetCrashed":
            self._publish("session.crashed", {})
        if method in FORWARDED:
            self._publish("cdp", {"method": method, "params": p})

    def _closed(self, reason: str) -> None:
        self.owner.session_closed(self, reason)

    async def close(self) -> None:
        await self.conn.close()


class BrowserManager:
    MAX_SESSIONS = 5

    def __init__(self, publish: Publish, own_port: int, preserve_log: Callable[[], bool],
                 on_lost: Callable[[str], None]) -> None:
        self.publish, self.own_port = publish, own_port
        self.preserve_log, self.on_lost = preserve_log, on_lost
        self.endpoint: CDPEndpoint | None = None
        self.conn: CDPConnection | None = None
        self.version: dict = {}
        self.targets: list[dict] = []
        self.sessions: OrderedDict[str, PageSession] = OrderedDict()
        self.logs: dict[str, TabLogs] = {}
        self.tasks = TaskGroupBag(lambda e: log.error("background task failed: %r", e))
        self._locks: dict[str, asyncio.Lock] = {}
        self._refresh = asyncio.Event()
        self._poller: asyncio.Task | None = None

    @property
    def connected(self) -> bool:
        return self.conn is not None and not self.conn.closed

    # -- lifecycle -----------------------------------------------------------
    async def start(self, port: int) -> None:
        """Validates the endpoint and opens the browser-level WebSocket."""
        await self.stop()
        endpoint = CDPEndpoint(port)
        try:
            version = await endpoint.version()
            targets = await endpoint.targets()
            conn = CDPConnection(endpoint.check_ws_url(version["webSocketDebuggerUrl"]), "browser",
                                 self._browser_event, self._browser_closed)
            await conn.open()
        except BaseException:
            await endpoint.close()
            raise
        self.endpoint, self.conn, self.version = endpoint, conn, version
        self._set_targets(targets)
        try:
            await conn.call("Target.setDiscoverTargets", {"discover": True})
        except AppError as exc:
            log.info("no target events (%s), relying on polling", exc.message)
        self._poller = asyncio.create_task(self._poll(), name="target-poll")

    async def stop(self) -> None:
        await cancel_and_wait(self._poller)
        self._poller = None
        sessions, self.sessions = list(self.sessions.values()), OrderedDict()
        await asyncio.gather(*(s.close() for s in sessions), return_exceptions=True)
        for s in sessions:
            self.publish("session.closed", s.id, {"reason": "Chrome disconnected"})
        await self.tasks.cancel()
        if self.conn:
            await self.conn.close()
        if self.endpoint:
            await self.endpoint.close()
        self.conn = self.endpoint = None
        self.targets = []

    async def check(self) -> None:
        """Raises if Chrome has gone away."""
        if not self.connected or not self.endpoint:
            raise CDPClosed("Chrome closed the browser connection")
        self.version = await self.endpoint.version()

    def _browser_event(self, method: str, _params: dict) -> None:
        if method.startswith("Target."):
            self.refresh_soon()

    def _browser_closed(self, reason: str) -> None:
        self.on_lost(f"Browser connection lost: {reason}")

    # -- targets -------------------------------------------------------------
    def is_self(self, url: str) -> bool:
        try:
            parts = urlsplit(url)
            return parts.hostname in LOOPBACK_HOSTS and parts.port == self.own_port
        except ValueError:
            return False

    def refresh_soon(self) -> None:
        self._refresh.set()

    async def _poll(self) -> None:
        """Target events trigger a refresh. The slow poll covers title changes."""
        while True:
            try:
                async with asyncio.timeout(5):
                    await self._refresh.wait()
                await asyncio.sleep(0.15)      # coalesce bursts
            except TimeoutError:
                pass
            self._refresh.clear()
            try:
                await self.refresh()
            except AppError as exc:
                log.debug("target refresh failed: %s", exc.message)

    async def refresh(self) -> list[dict]:
        if not self.endpoint:
            raise AppError("Chrome is not connected", "NOT_CONNECTED")
        self._set_targets(await self.endpoint.targets())
        return self.targets

    def _set_targets(self, raw: list[dict]) -> None:
        targets = [{"id": t["id"], "type": t.get("type", ""), "title": t.get("title", ""),
                    "url": t.get("url", ""), "ws": t.get("webSocketDebuggerUrl"),
                    "tab": t.get("type") in TAB_TYPES, "self": self.is_self(t.get("url", ""))}
                   for t in raw]
        if targets != self.targets:
            self.targets = targets
            self.publish("targets", None, self.public_targets())
        alive = {t["id"] for t in targets}
        for gone in self.logs.keys() - alive - self.sessions.keys():
            del self.logs[gone]
            self._locks.pop(gone, None)

    def public_targets(self) -> list[dict]:
        return [{**{k: v for k, v in t.items() if k != "ws"}, "attached": t["id"] in self.sessions}
                for t in self.targets]

    def target(self, target_id: str) -> dict:
        for t in self.targets:
            if t["id"] == target_id:
                return t
        raise AppError("That tab no longer exists", "NO_TARGET")

    async def _browser_call(self, method: str, params: dict) -> dict | None:
        """Runs a browser-level command; None if this browser lacks it."""
        if not self.connected:
            raise AppError("Chrome is not connected", "NOT_CONNECTED")
        try:
            return await self.conn.call(method, params)
        except CDPError as exc:
            log.info("%s unavailable (%s), using the HTTP endpoint", method, exc.message)
            return None

    async def new_tab(self, url: str) -> str:
        result = await self._browser_call("Target.createTarget", {"url": url})
        target_id = result["targetId"] if result else (await self.endpoint.new(url))["id"]
        for _ in range(10):
            if any(t["id"] == target_id for t in await self.refresh()):
                break
            await asyncio.sleep(0.2)
        return target_id

    async def close_tab(self, target_id: str) -> None:
        self.target(target_id)
        result = await self._browser_call("Target.closeTarget", {"targetId": target_id})
        if result is None or result.get("success") is False:
            await self.endpoint.close_target(target_id)
        for _ in range(10):
            if all(t["id"] != target_id for t in await self.refresh()):
                return
            await asyncio.sleep(0.2)
        raise AppError("Chrome did not close the tab. The page may be asking for confirmation.", "NOT_CLOSED")

    async def activate(self, target_id: str) -> None:
        self.target(target_id)
        if await self._browser_call("Target.activateTarget", {"targetId": target_id}) is None:
            await self.endpoint.activate(target_id)

    # -- sessions ------------------------------------------------------------
    def session(self, target_id: str) -> PageSession:
        session = self.sessions.get(target_id)
        if not session:
            raise AppError("This tab is not being inspected", "NOT_ATTACHED")
        return session

    async def attach(self, target_id: str) -> PageSession:
        async with self._locks.setdefault(target_id, asyncio.Lock()):
            existing = self.sessions.get(target_id)
            if existing and not existing.conn.closed:
                self.sessions.move_to_end(target_id)
                return existing
            if not self.endpoint:
                raise AppError("Chrome is not connected", "NOT_CONNECTED")
            await self.refresh()
            target = self.target(target_id)
            if target["self"]:
                raise AppError("This tab is DevTools Browser itself", "SELF_TARGET",
                               "Inspecting it would create an endless loop. Pick another tab.")
            session = PageSession(target, self.endpoint.check_ws_url(target["ws"]),
                                  self.logs.setdefault(target_id, TabLogs()), self)
            try:
                await session.open()
            except BaseException:
                await session.close()
                raise
            if session.conn.closed:
                raise CDPClosed()
            self.sessions[target_id] = session
        # Keep recent tabs attached so their logs stay complete while switching.
        while len(self.sessions) > self.MAX_SESSIONS:
            await self.detach(next(iter(self.sessions)), "too many inspected tabs")
        self.publish("targets", None, self.public_targets())
        return session

    async def detach(self, target_id: str, reason: str = "detached") -> None:
        session = self.sessions.pop(target_id, None)
        if session:
            await session.close()
            self.publish("session.closed", target_id, {"reason": reason})
            self.publish("targets", None, self.public_targets())

    def session_closed(self, session: PageSession, reason: str) -> None:
        """One tab going away never affects the others."""
        if self.sessions.get(session.id) is session:
            del self.sessions[session.id]
            self.publish("session.closed", session.id, {"reason": reason})
            self.refresh_soon()
