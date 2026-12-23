"""HTTP entry point: static UI, login, and the UI WebSocket.

Run with:  python -m backend.server
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import fcntl
import hmac
import logging
import logging.handlers
import os
import secrets
import signal
import sys
from collections import deque
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import web

from .adb_manager import AdbManager
from .api import Api
from .browser_manager import BrowserManager
from .connection_manager import ConnectionManager
from .utils import LOOPBACK_HOSTS, Settings, state_dir, write_private
from .websocket_manager import ClientHub

log = logging.getLogger("adtb.server")
FRONTEND = Path(__file__).resolve().parent.parent / "frontend"
COOKIE = "adtb_session"
PUBLIC_PATHS = {"/healthz", "/login", "/css/style.css", "/js/login.js", "/icon.svg"}


def load_token(home: Path) -> str:
    """Any app on the phone can reach 127.0.0.1, so localhost alone proves
    nothing. This secret, readable only by Termux, is what grants access."""
    path = home / "token"
    with contextlib.suppress(OSError):
        if len(token := path.read_text().strip()) >= 32:
            return token
    token = secrets.token_urlsafe(32)
    write_private(path, token)
    return token


class Server:
    def __init__(self, home: Path, host: str, port: int, *, cdp_port: int = 9222,
                 adb: AdbManager | None = None, log_lines: deque | None = None) -> None:
        if host not in LOOPBACK_HOSTS:
            raise ValueError("Refusing to listen beyond this device: the server controls your browser")
        self.home, self.host, self.port = home, host, port
        self.token = load_token(home)
        self.settings = Settings(home / "settings.json")
        self.hub = ClientHub(lambda c, m, p: self.api.dispatch(c, m, p))
        self.browser = BrowserManager(self.hub.publish, port, lambda: self.settings.get("preserve_log"),
                                      lambda reason: self.link.lost(reason))
        self.link = ConnectionManager(adb or AdbManager(), self.browser, self.settings,
                                      lambda s: self.hub.publish("status", None, s), port, cdp_port)
        self.api = Api(self.link, self.browser, self.settings, log_lines if log_lines is not None else deque())
        self.runner: web.AppRunner | None = None

    # -- security ----------------------------------------------------------------
    def _authorised(self, request: web.Request) -> bool:
        return hmac.compare_digest(request.cookies.get(COOKIE, "").encode(), self.token.encode())

    def _own_origin(self, request: web.Request) -> bool:
        parts = urlsplit(request.headers.get("Origin", ""))
        return parts.scheme == "http" and parts.netloc == request.host

    @web.middleware
    async def guard(self, request: web.Request, handler) -> web.StreamResponse:
        # An exact Host check defeats DNS rebinding.
        if request.host not in {f"127.0.0.1:{self.port}", f"localhost:{self.port}", f"[::1]:{self.port}"}:
            raise web.HTTPForbidden(text="Unexpected Host header")
        if (request.method != "GET" or request.path == "/ws") and not self._own_origin(request):
            raise web.HTTPForbidden(text="Cross-origin request refused")
        if request.path not in PUBLIC_PATHS and not self._authorised(request):
            if request.path == "/" and (token := request.query.get("token")):
                return self._login(token)
            if request.path == "/":
                raise web.HTTPFound("/login")
            raise web.HTTPUnauthorized(text="Not signed in")
        if request.path == "/" and "token" in request.query:
            raise web.HTTPSeeOther("/")
        return await handler(request)

    def _login(self, token: str) -> web.Response:
        if not hmac.compare_digest(token.strip().encode(), self.token.encode()):
            raise web.HTTPFound("/login?wrong=1")
        response = web.Response(status=303, headers={"Location": "/"})
        # Lax, not Strict: Chrome treats links opened from another Android app
        # (termux-open-url) as cross-site. The Origin check covers CSRF.
        response.set_cookie(COOKIE, self.token, httponly=True, samesite="Lax", max_age=365 * 86400, path="/")
        return response

    async def _headers(self, request: web.Request, response: web.StreamResponse) -> None:
        response.headers.update({
            "Content-Security-Policy":
                "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                f"connect-src 'self' ws://{request.host}; manifest-src 'self'; base-uri 'none'; "
                "form-action 'self'; frame-ancestors 'none'",
            "X-Frame-Options": "DENY", "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "same-origin", "Cache-Control": "no-cache",
            "Cross-Origin-Resource-Policy": "same-origin"})

    # -- app ---------------------------------------------------------------------
    def build(self) -> web.Application:
        app = web.Application(middlewares=[self.guard], client_max_size=64 * 1024)
        app.on_response_prepare.append(self._headers)

        def page(name: str):
            async def serve(_request: web.Request) -> web.StreamResponse:
                return web.FileResponse(FRONTEND / name)
            return serve

        async def login(request: web.Request) -> web.StreamResponse:
            return self._login(str((await request.post()).get("token", "")))

        async def health(_request: web.Request) -> web.Response:
            return web.json_response({"app": "android-devtools-browser", "pid": os.getpid()})

        async def ws(request: web.Request) -> web.StreamResponse:
            return await self.hub.handle(request, self.api.hello)

        async def status(_request: web.Request) -> web.Response:
            return web.json_response(self.link.snapshot())

        app.router.add_get("/", page("index.html"))
        app.router.add_get("/login", page("login.html"))
        app.router.add_post("/login", login)
        app.router.add_get("/icon.svg", page("icon.svg"))
        app.router.add_get("/manifest.webmanifest", page("manifest.webmanifest"))
        app.router.add_get("/healthz", health)
        app.router.add_get("/api/status", status)
        app.router.add_get("/ws", ws)
        app.router.add_static("/css", FRONTEND / "css")
        app.router.add_static("/js", FRONTEND / "js")
        return app

    async def start(self) -> None:
        self.runner = web.AppRunner(self.build(), access_log=None, shutdown_timeout=3)
        await self.runner.setup()
        await web.TCPSite(self.runner, self.host, self.port).start()
        self.link.start()

    async def stop(self) -> None:
        await self.hub.close()
        await self.link.stop()
        if self.runner:
            await self.runner.cleanup()


class LineBuffer(logging.Handler):
    def __init__(self, lines: deque) -> None:
        super().__init__()
        self.lines = lines

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(self.format(record))


def setup_logging(home: Path, verbose: bool) -> deque:
    lines: deque = deque(maxlen=300)
    file = logging.handlers.RotatingFileHandler(home / "server.log", maxBytes=512_000, backupCount=2)
    os.chmod(home / "server.log", 0o600)
    handlers = [file, LineBuffer(lines), logging.StreamHandler()]
    for h in handlers:
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s"))
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO, handlers=handlers)
    # These libraries log headers and payloads at DEBUG level.
    for name in ("websockets", "aiohttp", "asyncio"):
        logging.getLogger(name).setLevel(logging.WARNING)
    return lines


async def serve(server: Server) -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        loop.add_signal_handler(sig, stop.set)
    await server.start()
    log.info("ready on http://%s:%d (pid %d)", server.host, server.port, os.getpid())
    try:
        await stop.wait()
    finally:
        log.info("stopping")
        await server.stop()
        log.info("stopped")


def main() -> int:
    ap = argparse.ArgumentParser(description="Android DevTools Browser backend")
    ap.add_argument("--host", default="127.0.0.1", choices=sorted(LOOPBACK_HOSTS))
    ap.add_argument("--port", type=int, default=int(os.environ.get("ADTB_PORT") or 8765))
    ap.add_argument("--cdp-port", type=int, default=int(os.environ.get("ADTB_CDP_PORT") or 9222))
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()
    home = state_dir()
    lines = setup_logging(home, args.verbose)

    # Opened without truncating: the file holds the running instance's pid.
    lock = open(home / "server.lock", "a+")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log.error("another instance is already running")
        return 3
    lock.truncate(0)
    lock.write(str(os.getpid()))
    lock.flush()
    try:
        asyncio.run(serve(Server(home, args.host, args.port, cdp_port=args.cdp_port, log_lines=lines)))
    except OSError as exc:
        log.error("cannot listen on %s:%d: %s", args.host, args.port, exc.strerror or exc)
        return 4
    return 0


if __name__ == "__main__":
    sys.exit(main())
