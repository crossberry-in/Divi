"""Chrome DevTools Protocol transport.

* ``CDPEndpoint``   - the HTTP side (/json/version, /json/list, ...).
* ``CDPConnection`` - one WebSocket to one target: either the *browser* target
  (URL from /json/version) or a single *page* target (URL from /json/list).
  The two accept different commands and are never mixed.
"""
from __future__ import annotations

import asyncio
import itertools
import json
import logging
from collections.abc import Callable
from typing import Any
from urllib.parse import quote, urlsplit

import aiohttp
from websockets.asyncio.client import connect as ws_connect
from websockets.exceptions import ConnectionClosed, WebSocketException

from .utils import LOOPBACK_HOSTS, AppError, cancel_and_wait

log = logging.getLogger("adtb.cdp")
MAX_MESSAGE = 128 * 1024 * 1024


class CDPError(AppError):
    """Chrome answered a command with an error."""

    def __init__(self, method: str, error: dict) -> None:
        super().__init__(error.get("message", "Unknown protocol error"), "CDP_ERROR",
                         str(error.get("data") or ""))
        self.method, self.cdp_code = method, error.get("code")


class CDPClosed(AppError):
    def __init__(self, message: str = "The connection to the tab was closed") -> None:
        super().__init__(message, "CDP_CLOSED")


class CDPTimeout(AppError):
    def __init__(self, method: str, timeout: float) -> None:
        super().__init__(f"{method} got no answer within {timeout:g}s", "CDP_TIMEOUT",
                         "Android freezes background tabs. Bring the tab to the front and retry.")


class CDPEndpoint:
    """HTTP discovery endpoint reached through ``adb forward``."""

    def __init__(self, port: int, host: str = "127.0.0.1") -> None:
        self.host, self.port = host, port
        # A fresh connection per request: adb accepts TCP connections even when
        # Chrome is gone, so pooled ones go stale without notice.
        self._http = aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(force_close=True),
            timeout=aiohttp.ClientTimeout(total=6), trust_env=False)

    async def close(self) -> None:
        await self._http.close()

    async def _request(self, path: str, method: str = "GET") -> str:
        try:
            async with self._http.request(method, f"http://{self.host}:{self.port}{path}") as resp:
                body = await resp.text(errors="replace")
                if resp.status != 200:
                    raise AppError(f"Chrome answered HTTP {resp.status} for {path.split('?')[0]}: "
                                   f"{body[:200]}", "CDP_HTTP")
                return body
        except aiohttp.ServerDisconnectedError:
            raise AppError("Chrome's debugging socket closed the connection", "CDP_UNAVAILABLE",
                           "Chrome is probably not running. Open Chrome and retry.") from None
        except (aiohttp.ClientError, TimeoutError, OSError) as exc:
            raise AppError(f"Could not reach Chrome's debugging endpoint "
                           f"({type(exc).__name__})", "CDP_UNAVAILABLE") from None

    async def _json(self, path: str, method: str = "GET") -> Any:
        try:
            return json.loads(await self._request(path, method))
        except ValueError:
            raise AppError(f"{path.split('?')[0]} did not return valid JSON", "CDP_BAD_JSON") from None

    async def version(self) -> dict:
        data = await self._json("/json/version")
        if not isinstance(data, dict) or "Browser" not in data or "webSocketDebuggerUrl" not in data:
            raise AppError("/json/version is not a Chrome DevTools answer", "CDP_BAD_JSON")
        return data

    async def targets(self) -> list[dict]:
        data = await self._json("/json/list")
        if not isinstance(data, list):
            raise AppError("/json/list is not a list of targets", "CDP_BAD_JSON")
        return [t for t in data if isinstance(t, dict) and isinstance(t.get("id"), str)]

    async def new(self, url: str) -> dict:
        return await self._json("/json/new?" + quote(url, safe=""), "PUT")

    async def activate(self, target_id: str) -> None:
        await self._request("/json/activate/" + quote(target_id, safe=""))

    async def close_target(self, target_id: str) -> None:
        await self._request("/json/close/" + quote(target_id, safe=""))

    def check_ws_url(self, url: str | None) -> str:
        """Accepts only debugger URLs that point back at this same endpoint."""
        parts = urlsplit(url or "")
        if parts.scheme != "ws" or parts.hostname not in LOOPBACK_HOSTS or parts.port != self.port \
                or not parts.path.startswith("/devtools/"):
            raise AppError("Chrome returned no usable debugger URL for this target", "CDP_NO_WS",
                           "The tab may be suspended. Open it in Chrome and retry.")
        return url


class CDPConnection:
    def __init__(self, url: str, name: str,
                 on_event: Callable[[str, dict], None],
                 on_close: Callable[[str], None]) -> None:
        self.url, self.name = url, name
        self._on_event, self._on_close = on_event, on_close
        self._ids = itertools.count(1)
        self._pending: dict[int, tuple[str, asyncio.Future]] = {}
        self._ws = None
        self._reader: asyncio.Task | None = None
        self.closed = False

    async def open(self) -> None:
        try:
            self._ws = await ws_connect(
                self.url,
                max_size=MAX_MESSAGE,
                compression=None,       # loopback: compressing only costs battery
                ping_interval=None,     # a busy or frozen tab must not look like a dead link
                open_timeout=10, close_timeout=2,
                proxy=None,             # websockets >= 15 would honour http_proxy
                user_agent_header=None)
        except (OSError, TimeoutError, WebSocketException, EOFError) as exc:
            raise AppError(f"Could not open the debugging WebSocket ({type(exc).__name__})",
                           "CDP_CONNECT") from exc
        self._reader = asyncio.create_task(self._read(), name=f"cdp-read-{self.name}")

    async def _read(self) -> None:
        reason = "connection closed"
        try:
            async for raw in self._ws:
                msg = json.loads(raw)
                if "id" in msg:
                    method, future = self._pending.pop(msg["id"], ("", None))
                    if future and not future.done():
                        if "error" in msg:
                            future.set_exception(CDPError(method, msg["error"]))
                        else:
                            future.set_result(msg.get("result", {}))
                elif "method" in msg:
                    if msg["method"] == "Inspector.detached":
                        reason = msg.get("params", {}).get("reason", reason)
                    try:
                        self._on_event(msg["method"], msg.get("params", {}))
                    except Exception:
                        log.exception("%s: handler for %s failed", self.name, msg["method"])
        except ConnectionClosed as exc:
            reason = f"connection lost ({type(exc).__name__})"
        except (ValueError, TypeError):
            log.exception("%s: malformed protocol message", self.name)
            reason = "malformed protocol message"
        finally:
            self.closed = True
            for _, future in self._pending.values():
                if not future.done():
                    future.set_exception(CDPClosed())
            self._pending.clear()
            self._on_close(reason)

    async def call(self, method: str, params: dict | None = None, timeout: float = 15) -> dict:
        if self.closed or self._ws is None:
            raise CDPClosed()
        msg_id = next(self._ids)
        future = asyncio.get_running_loop().create_future()
        self._pending[msg_id] = (method, future)
        try:
            async with asyncio.timeout(timeout):
                await self._ws.send(json.dumps({"id": msg_id, "method": method, "params": params or {}}))
                return await future
        except TimeoutError:
            raise CDPTimeout(method, timeout) from None
        except ConnectionClosed:
            raise CDPClosed() from None
        finally:
            self._pending.pop(msg_id, None)
            if future.done() and not future.cancelled():
                future.exception()      # mark retrieved if we lost a race with close

    async def close(self) -> None:
        """Closes without firing ``on_close``: the owner asked for it."""
        self._on_close = lambda reason: None
        if self._ws is not None:
            try:
                await self._ws.close()
            except (OSError, WebSocketException):
                pass
        await cancel_and_wait(self._reader)
        self.closed = True
