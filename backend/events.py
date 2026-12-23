"""Turns raw CDP events into the logs shown by the Console, Network and
WebSocket panels.

Each store lives on the backend so nothing is lost while the UI tab is in the
background. ``handle`` returns the small updates to push to the UI. All stores
are bounded.
"""
from __future__ import annotations

import time
from collections import OrderedDict, deque
from typing import Any

Update = tuple[str, Any]


def _clip(text: Any, limit: int) -> tuple[str, bool]:
    text = text if isinstance(text, str) else ""
    return (text[:limit], True) if len(text) > limit else (text, False)


def _clip_object(obj: dict, limit: int = 10_000) -> dict:
    if obj.get("type") == "string" and len(obj.get("value", "")) > limit:
        return {**obj, "value": obj["value"][:limit], "clipped": len(obj["value"])}
    return obj


class ConsoleStore:
    LIMIT = 1000
    LEVELS = {"error": "error", "assert": "error", "warning": "warning", "debug": "verbose",
              "verbose": "verbose", "info": "info"}

    def __init__(self) -> None:
        self.entries: deque[dict] = deque(maxlen=self.LIMIT)
        self._seq = 0
        self._last_ts = 0.0
        self._replay_until = 0.0

    def begin_replay(self) -> None:
        """Runtime.enable re-sends old messages. Skip those we already have."""
        self._replay_until = self._last_ts

    def end_replay(self) -> None:
        self._replay_until = 0.0

    def add(self, **entry: Any) -> dict:
        self._seq += 1
        entry = {"seq": self._seq, "ts": time.time() * 1000, "level": "log", "args": [], **entry}
        if entry["kind"] not in ("input", "result"):
            self._last_ts = max(self._last_ts, entry["ts"])
        self.entries.append(entry)
        return entry

    def clear(self) -> None:
        self.entries.clear()

    @staticmethod
    def _stack(trace: dict | None) -> list[dict]:
        return [{"fn": f.get("functionName", ""), "url": f.get("url", ""),
                 "line": f.get("lineNumber", 0) + 1, "col": f.get("columnNumber", 0) + 1}
                for f in (trace or {}).get("callFrames", [])[:20]]

    def handle(self, method: str, p: dict) -> list[Update]:
        if method == "Runtime.consoleAPICalled":
            ts, kind = p.get("timestamp", 0), p.get("type", "log")
            if ts <= self._replay_until:
                return []
            if kind == "clear":
                self.clear()
                return [("console.cleared", None)]
            return [("console.entry", self.add(
                kind="api", api=kind, ts=ts, level=self.LEVELS.get(kind, "log"),
                args=[_clip_object(a) for a in p.get("args", [])], stack=self._stack(p.get("stackTrace"))))]
        if method == "Runtime.exceptionThrown":
            ts = p.get("timestamp", 0)
            if ts <= self._replay_until:
                return []
            return [("console.entry", self.add(ts=ts, **self.exception(p.get("exceptionDetails", {}))))]
        if method == "Log.entryAdded":
            e = p.get("entry", {})
            if e.get("timestamp", 0) <= self._replay_until:
                return []
            return [("console.entry", self.add(
                kind="log", source=e.get("source", ""), ts=e.get("timestamp", 0),
                level=self.LEVELS.get(e.get("level", ""), "log"), text=e.get("text", ""),
                stack=[{"fn": "", "url": e["url"], "line": e.get("lineNumber", 0) + 1, "col": 1}]
                if e.get("url") else []))]
        return []

    @classmethod
    def exception(cls, d: dict) -> dict:
        exc = d.get("exception") or {}
        text = d.get("text", "Uncaught")
        desc = exc.get("description")
        if desc is None and "value" in exc:
            desc = str(exc["value"])
        stack = cls._stack(d.get("stackTrace")) or [
            {"fn": "", "url": d.get("url", ""), "line": d.get("lineNumber", 0) + 1,
             "col": d.get("columnNumber", 0) + 1}]
        return {"kind": "exception", "level": "error", "text": f"{text} {desc}" if desc else text,
                "args": [exc] if exc.get("objectId") else [], "stack": stack}


class NetworkStore:
    LIMIT = 1500

    def __init__(self) -> None:
        self.entries: OrderedDict[str, dict] = OrderedDict()
        self._hops: dict[str, list[str]] = {}          # requestId -> entry ids (redirect chain)
        self._extra: dict[str, tuple[list, list]] = {}  # requestId -> (request, response) extra info

    def clear(self) -> None:
        self.entries.clear()
        self._hops.clear()
        self._extra.clear()

    @staticmethod
    def summary(e: dict) -> dict:
        return {k: v for k, v in e.items() if k not in
                ("reqHeaders", "resHeaders", "timing", "postData", "security", "hasExtra", "startTs")}

    def list(self) -> list[dict]:
        return [self.summary(e) for e in self.entries.values()]

    def _latest(self, request_id: str) -> dict | None:
        hops = self._hops.get(request_id)
        return self.entries.get(hops[-1]) if hops else None

    def _response(self, e: dict, r: dict, has_extra: bool | None) -> None:
        e.update(status=r.get("status"), statusText=r.get("statusText", ""), mime=r.get("mimeType", ""),
                 protocol=r.get("protocol", ""), resHeaders=r.get("headers", {}), timing=r.get("timing"),
                 remote=f"{r['remoteIPAddress']}:{r.get('remotePort', '')}" if r.get("remoteIPAddress") else "",
                 cached="memory" if r.get("fromDiskCache") is None and r.get("fromMemoryCache")
                 else "disk" if r.get("fromDiskCache") else "service worker" if r.get("fromServiceWorker")
                 else e.get("cached", ""),
                 security=r.get("securityState", ""), hasExtra=has_extra)
        if r.get("requestHeaders"):
            e["reqHeaders"] = r["requestHeaders"]

    def _apply_extra(self, request_id: str) -> None:
        """The *ExtraInfo events carry the headers actually sent and received,
        may arrive before or after their request, and come in redirect order."""
        req, res = self._extra.get(request_id, ([], []))
        hops = [self.entries[h] for h in self._hops.get(request_id, []) if h in self.entries]
        hops = [h for h in hops if h.get("hasExtra") is not False]
        for hop, extra in zip(hops, req):
            hop["reqHeaders"] = extra.get("headers", {})
        for hop, extra in zip(hops, res):
            hop["resHeaders"] = extra.get("headers", {})
            hop["status"] = extra.get("statusCode") or hop.get("status")

    def handle(self, method: str, p: dict) -> list[Update]:
        rid = p.get("requestId", "")
        if method == "Network.requestWillBeSent":
            out: list[Update] = []
            previous = self._latest(rid)
            if previous and p.get("redirectResponse"):
                self._response(previous, p["redirectResponse"], p.get("redirectHasExtraInfo"))
                previous.update(state="done", redirectedTo=p["request"].get("url", ""),
                                duration=max(0, (p["timestamp"] - previous["startTs"]) * 1000))
                self._apply_extra(rid)
                out.append(("network.update", self.summary(previous)))
            hops = self._hops.setdefault(rid, [])
            entry_id = rid if not hops else f"{rid}~{len(hops)}"
            r = p.get("request", {})
            post, clipped = _clip(r.get("postData"), 200_000)
            initiator = p.get("initiator", {})
            entry = {
                "id": entry_id, "url": r.get("url", "") + r.get("urlFragment", ""),
                "method": r.get("method", ""), "type": p.get("type") or "Other", "state": "pending",
                "started": p.get("wallTime", 0) * 1000, "startTs": p.get("timestamp", 0),
                "duration": None, "status": None, "statusText": "", "mime": "", "size": 0,
                "cached": "", "error": "", "reqHeaders": r.get("headers", {}), "resHeaders": {},
                "hasPostData": bool(r.get("hasPostData") or post), "postData": post,
                "postClipped": clipped, "initiator": initiator.get("type", ""),
                "initiatorUrl": initiator.get("url", ""), "timing": None, "hasExtra": None,
            }
            hops.append(entry_id)
            self.entries[entry_id] = entry
            self._apply_extra(rid)
            while len(self.entries) > self.LIMIT:
                old, _ = self.entries.popitem(last=False)
                self._hops.pop(old.split("~")[0], None)
                self._extra.pop(old.split("~")[0], None)
            return [*out, ("network.update", self.summary(entry))]

        if method in ("Network.requestWillBeSentExtraInfo", "Network.responseReceivedExtraInfo"):
            if len(self._extra) > self.LIMIT * 2:
                self._extra.pop(next(iter(self._extra)))
            slot = self._extra.setdefault(rid, ([], []))
            slot["response" in method].append(p)
            self._apply_extra(rid)
            return []

        entry = self._latest(rid)
        if not entry:
            return []
        if method == "Network.requestServedFromCache":
            entry["cached"] = "memory"
        elif method == "Network.responseReceived":
            entry["type"] = p.get("type") or entry["type"]
            self._response(entry, p.get("response", {}), p.get("hasExtraInfo"))
            self._apply_extra(rid)
        elif method == "Network.dataReceived":
            entry["size"] += p.get("encodedDataLength", 0)
            return []
        elif method == "Network.loadingFinished":
            if entry["state"] == "failed":
                return []       # Chrome's own error page finished loading under the same id
            entry.update(state="done", duration=max(0, (p["timestamp"] - entry["startTs"]) * 1000),
                         size=p.get("encodedDataLength") or entry["size"])
        elif method == "Network.loadingFailed":
            entry.update(state="failed", duration=max(0, (p["timestamp"] - entry["startTs"]) * 1000),
                         error=p.get("blockedReason") or p.get("corsErrorStatus", {}).get("corsError")
                         or p.get("errorText", "failed"), canceled=bool(p.get("canceled")))
        else:
            return []
        return [("network.update", self.summary(entry))]


class WebSocketStore:
    LIMIT, FRAMES, PAYLOAD = 100, 500, 64 * 1024
    METHODS = {"Network.webSocketCreated", "Network.webSocketWillSendHandshakeRequest",
               "Network.webSocketHandshakeResponseReceived", "Network.webSocketFrameSent",
               "Network.webSocketFrameReceived", "Network.webSocketFrameError", "Network.webSocketClosed"}

    def __init__(self) -> None:
        self.sockets: OrderedDict[str, dict] = OrderedDict()
        self._offset: float | None = None      # monotonic -> wall clock

    def clear(self) -> None:
        """Forgets closed sockets and all frames. Open connections stay listed."""
        for sid in [k for k, s in self.sockets.items() if s["state"] == "closed"]:
            del self.sockets[sid]
        for s in self.sockets.values():
            s["frames"].clear()

    @staticmethod
    def summary(s: dict) -> dict:
        return {k: v for k, v in s.items() if k not in ("frames", "reqHeaders", "resHeaders")}

    def list(self) -> list[dict]:
        return [self.summary(s) for s in self.sockets.values()]

    def _wall(self, ts: float) -> float:
        return (ts + self._offset) * 1000 if self._offset is not None else time.time() * 1000

    def handle(self, method: str, p: dict) -> list[Update]:
        if method not in self.METHODS:
            return []
        rid = p["requestId"]
        if method == "Network.webSocketCreated":
            self.sockets[rid] = {"id": rid, "url": p.get("url", ""), "state": "connecting",
                                 "created": time.time() * 1000, "closed": None, "status": None,
                                 "error": "", "sent": 0, "received": 0, "seq": 0,
                                 "reqHeaders": {}, "resHeaders": {}, "frames": deque(maxlen=self.FRAMES)}
            while len(self.sockets) > self.LIMIT:
                self.sockets.popitem(last=False)
            return [("ws.update", self.summary(self.sockets[rid]))]
        s = self.sockets.get(rid)
        if not s:
            return []
        if method == "Network.webSocketWillSendHandshakeRequest":
            self._offset = p["wallTime"] - p["timestamp"]
            s.update(created=p["wallTime"] * 1000, reqHeaders=p.get("request", {}).get("headers", {}))
        elif method == "Network.webSocketHandshakeResponseReceived":
            r = p.get("response", {})
            s.update(state="open" if r.get("status") == 101 else "error", status=r.get("status"),
                     resHeaders=r.get("headers", {}))
            if r.get("requestHeaders"):
                s["reqHeaders"] = r["requestHeaders"]
        elif method == "Network.webSocketClosed":
            s.update(state="closed", closed=self._wall(p["timestamp"]))
        else:
            s["seq"] += 1
            frame: dict[str, Any] = {"seq": s["seq"], "ts": self._wall(p["timestamp"])}
            if method == "Network.webSocketFrameError":
                s["error"] = p.get("errorMessage", "error")
                frame.update(dir="error", data=s["error"], opcode=1, size=0)
            else:
                sent = method == "Network.webSocketFrameSent"
                s["sent" if sent else "received"] += 1
                f = p.get("response", {})
                data, clipped = _clip(f.get("payloadData"), self.PAYLOAD)
                raw = len(f.get("payloadData", ""))
                frame.update(dir="sent" if sent else "received", opcode=f.get("opcode", 1), data=data,
                             clipped=clipped, size=raw * 3 // 4 if f.get("opcode") == 2 else raw)
            s["frames"].append(frame)
            return [("ws.frame", {"id": rid, "frame": frame}), ("ws.update", self.summary(s))]
        return [("ws.update", self.summary(s))]
