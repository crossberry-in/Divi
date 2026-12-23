"""Shared helpers: paths, settings, subprocesses and input validation."""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


class AppError(Exception):
    """An expected failure whose message is safe and useful to show the user."""

    def __init__(self, message: str, code: str = "ERROR", hint: str = "") -> None:
        super().__init__(message)
        self.message, self.code, self.hint = message, code, hint

    def as_dict(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message, "hint": self.hint}


def state_dir() -> Path:
    """Private (0700) directory for the token, settings, pid file and logs."""
    path = Path(os.environ.get("ADTB_HOME") or Path.home() / ".android-devtools-browser")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


def write_private(path: Path, text: str) -> None:
    """Atomically writes a 0600 file."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


class Settings:
    """Small JSON-backed store. Never holds pairing codes or page data."""

    DEFAULTS: dict[str, Any] = {
        "auto_connect": True,
        "preserve_log": False,
        "preferred_socket": None,
        "last_device": None,     # {serialno, name, endpoint, guid}
        "known_guids": [],       # mDNS instance names of devices paired from here
    }
    USER_EDITABLE = {"auto_connect": bool, "preserve_log": bool}

    def __init__(self, path: Path) -> None:
        self.path = path
        self.data = dict(self.DEFAULTS)
        with contextlib.suppress(OSError, ValueError):
            loaded = json.loads(path.read_text("utf-8"))
            if isinstance(loaded, dict):
                self.data.update({k: v for k, v in loaded.items() if k in self.DEFAULTS})

    def get(self, key: str) -> Any:
        return self.data[key]

    def set(self, **values: Any) -> None:
        if all(self.data.get(k) == v for k, v in values.items()):
            return
        self.data.update(values)
        write_private(self.path, json.dumps(self.data, indent=2))


@dataclass(slots=True)
class ProcResult:
    code: int
    out: str
    err: str

    @property
    def text(self) -> str:
        return "\n".join(x for x in (self.out.strip(), self.err.strip()) if x)


async def run_process(*argv: str, timeout: float = 10, stdin: str | None = None) -> ProcResult:
    """Runs a program without a shell and without blocking the event loop.

    The child is always reaped: on timeout or task cancellation it is killed.
    """
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        async with asyncio.timeout(timeout):
            out, err = await proc.communicate(stdin.encode() if stdin is not None else None)
    except TimeoutError:
        raise AppError(f"`{Path(argv[0]).name} {argv[1] if len(argv) > 1 else ''}` timed out "
                       f"after {timeout:g}s", "PROCESS_TIMEOUT") from None
    finally:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await asyncio.shield(proc.wait())
    return ProcResult(proc.returncode or 0, out.decode("utf-8", "replace"),
                      err.decode("utf-8", "replace"))


async def cancel_and_wait(*tasks: asyncio.Task | None) -> None:
    live = [t for t in tasks if t and not t.done() and t is not asyncio.current_task()]
    for task in live:
        task.cancel()
    if live:
        await asyncio.gather(*live, return_exceptions=True)


class TaskGroupBag:
    """Holds strong references to background tasks and cancels them together."""

    def __init__(self, on_error: Callable[[BaseException], None]) -> None:
        self._tasks: set[asyncio.Task] = set()
        self._on_error = on_error

    def spawn(self, coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._done)
        return task

    def _done(self, task: asyncio.Task) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and (exc := task.exception()):
            self._on_error(exc)

    async def cancel(self) -> None:
        await cancel_and_wait(*self._tasks)


# -- validation ---------------------------------------------------------------
_HOST = re.compile(r"^(?!-)[A-Za-z0-9.-]{1,253}$")
_IPV6 = re.compile(r"^\[?[0-9A-Fa-f:]{2,45}(%[\w.-]+)?\]?$")


def valid_host(value: Any) -> str:
    host = str(value or "").strip()
    if not (_HOST.match(host) or (":" in host and _IPV6.match(host))):
        raise AppError("Enter a valid IP address, for example 192.168.1.20", "BAD_INPUT")
    return host


def valid_port(value: Any) -> int:
    try:
        port = int(str(value).strip())
    except ValueError:
        port = 0
    if not 1 <= port <= 65535:
        raise AppError("Port must be a number between 1 and 65535", "BAD_INPUT")
    return port


def host_port(host: str, port: int) -> str:
    return f"[{host.strip('[]')}]:{port}" if ":" in host else f"{host}:{port}"


_SCHEME = re.compile(r"^(https?|file|data|blob|about|chrome|chrome-native|view-source|content):", re.I)
_LOCAL = re.compile(r"^(localhost|127(\.\d+){3}|10(\.\d+){3}|192\.168(\.\d+){2}|\[::1\])([:/?#]|$)", re.I)
_DOMAIN = re.compile(r"^[^\s/?#]+\.[^\s/?#.]{2,}(:\d+)?([/?#]|$)|^\d+(\.\d+){3}(:\d+)?([/?#]|$)")


def normalise_url(value: Any) -> str:
    """Turns address-bar input into a URL (or a web search), as a browser would."""
    from urllib.parse import quote_plus
    text = str(value or "").strip()
    if not text:
        return "about:blank"
    if len(text) > 100_000:
        raise AppError("That address is too long", "BAD_INPUT")
    if text.lower().startswith("javascript:"):
        raise AppError("Run JavaScript from the Console instead of the address bar", "BAD_INPUT")
    if _SCHEME.match(text):
        return text
    if _LOCAL.match(text):
        return "http://" + text
    if _DOMAIN.match(text) and " " not in text:
        return "https://" + text
    return "https://www.google.com/search?q=" + quote_plus(text)
