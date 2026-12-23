"""WebSocket link between the UI and the backend (not Chrome's CDP sockets).

Client -> server: {"id": n, "method": "...", "params": {...}}
Server -> client: {"id": n, "result": ...} | {"id": n, "error": {...}}
                  {"event": "...", "target": id | null, "data": ...}
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiohttp import WSMsgType, web

from .utils import AppError, TaskGroupBag, cancel_and_wait

log = logging.getLogger("adtb.ui")


class Client:
    QUEUE = 5000

    def __init__(self, ws: web.WebSocketResponse) -> None:
        self.ws = ws
        self.target: str | None = None        # only this tab's events are sent
        self.queue: asyncio.Queue[str] = asyncio.Queue(self.QUEUE)
        self.overflowed = False

    def push(self, message: dict) -> None:
        try:
            self.queue.put_nowait(json.dumps(message, separators=(",", ":")))
        except asyncio.QueueFull:
            # The UI is not reading (backgrounded tab). Drop the link: it
            # reconnects and reloads from the backend logs.
            self.overflowed = True

    async def writer(self) -> None:
        while not self.overflowed:
            await self.ws.send_str(await self.queue.get())
        await self.ws.close(code=1013, message=b"client too slow")


Dispatch = Callable[[Client, str, dict], Awaitable[Any]]


class ClientHub:
    def __init__(self, dispatch: Dispatch) -> None:
        self.dispatch = dispatch
        self.clients: set[Client] = set()

    def publish(self, event: str, target: str | None, data: Any) -> None:
        for client in self.clients:
            if target is None or client.target == target:
                client.push({"event": event, "target": target, "data": data})

    async def handle(self, request: web.Request, hello: Callable[[], dict]) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=30, max_msg_size=8 * 1024 * 1024)
        await ws.prepare(request)
        client = Client(ws)
        self.clients.add(client)
        client.push({"event": "hello", "target": None, "data": hello()})
        writer = asyncio.create_task(client.writer(), name="ui-writer")
        calls = TaskGroupBag(lambda e: log.error("request task failed: %r", e))
        try:
            async for msg in ws:
                if msg.type is WSMsgType.TEXT:
                    calls.spawn(self._call(client, msg.data))
                elif msg.type is WSMsgType.ERROR:
                    break
        finally:
            self.clients.discard(client)
            await calls.cancel()
            await cancel_and_wait(writer)
        return ws

    async def _call(self, client: Client, raw: str) -> None:
        msg_id = method = None
        try:
            msg = json.loads(raw)
            msg_id, method, params = msg["id"], msg["method"], msg.get("params") or {}
            if not isinstance(method, str) or not isinstance(params, dict):
                raise ValueError
            client.push({"id": msg_id, "result": await self.dispatch(client, method, params)})
        except AppError as exc:
            client.push({"id": msg_id, "error": exc.as_dict()})
        except (ValueError, KeyError, TypeError) as exc:
            # Parameter values are never logged: they may hold page secrets.
            log.warning("bad request %s: %s", method, type(exc).__name__, exc_info=log.isEnabledFor(10))
            client.push({"id": msg_id, "error": AppError("Malformed request", "BAD_REQUEST").as_dict()})
        except Exception:
            log.exception("%s failed", method)
            client.push({"id": msg_id, "error": AppError(
                "Internal error. See the log in Settings.", "INTERNAL").as_dict()})

    async def close(self) -> None:
        await asyncio.gather(*(c.ws.close(code=1001, message=b"server stopping")
                               for c in list(self.clients)), return_exceptions=True)
