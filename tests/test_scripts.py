"""start.sh, stop.sh and status.sh against real processes."""
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def alive(pid):
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def until(check, seconds=12):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if value := check():
            return value
        time.sleep(0.1)
    raise AssertionError("timed out")


class Scripts:
    def __init__(self, tmp):
        self.home = tmp / "state"
        bin_dir = tmp / "bin"
        bin_dir.mkdir()
        (bin_dir / "python3").symlink_to(sys.executable)
        # A stand-in adb: these tests are about processes, not about phones.
        self.calls = tmp / "calls"
        for name in ("adb", "termux-wake-lock", "termux-wake-unlock", "termux-open-url"):
            tool = bin_dir / name
            tool.write_text(f'#!/bin/sh\necho "{name} $*" >> "{self.calls}"\n')
            tool.chmod(0o755)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "ADTB_HOME": str(self.home),
                    "ADTB_PORT": str(self.port)}

    def run(self, name, *args):
        return subprocess.run([ROOT / f"{name}.sh", *args], env=self.env, text=True, capture_output=True,
                              timeout=60, cwd="/")

    def pid(self, name):
        try:
            return int((self.home / name).read_text())
        except (OSError, ValueError):
            return 0

    supervisor = property(lambda self: self.pid("supervisor.pid"))
    server = property(lambda self: self.pid("server.lock"))

    def answers(self):
        with socket.socket() as s:
            return s.connect_ex(("127.0.0.1", self.port)) == 0


@pytest.fixture
def app(tmp_path):
    scripts = Scripts(tmp_path)
    yield scripts
    scripts.run("stop")


def test_start_status_stop(app):
    assert app.run("status").returncode == 3
    r = app.run("start", "--no-open")
    assert r.returncode == 0, r.stdout + r.stderr
    assert re.search(rf"http://127\.0\.0\.1:{app.port}/\?token=\S{{20,}}", r.stdout)
    assert "termux-open-url" not in app.calls.read_text()
    sup, srv = app.supervisor, app.server
    assert alive(sup) and alive(srv)
    assert (app.home / "supervisor.pid").stat().st_mode & 0o077 == 0

    again = app.run("start")
    assert "Already running" in again.stdout and (app.supervisor, app.server) == (sup, srv)
    assert "termux-open-url http://127.0.0.1" in app.calls.read_text()
    assert app.run("status").returncode == 0

    assert "Stopped" in app.run("stop").stdout
    assert not alive(sup) and not alive(srv) and not app.answers()
    assert "Not running" in app.run("stop").stdout
    assert "kill-server" not in app.calls.read_text() and "disconnect" not in app.calls.read_text()


def test_crash_is_restarted(app):
    app.run("start", "--no-open")
    first = app.server
    os.kill(first, signal.SIGKILL)
    until(lambda: app.server != first and alive(app.server) and app.answers())
    assert "restarting" in (app.home / "console.log").read_text()


def test_killed_supervisor_is_replaced(app):
    app.run("start", "--no-open")
    old, server = app.supervisor, app.server
    os.kill(old, signal.SIGKILL)
    until(lambda: not alive(old))
    assert "no supervisor" in app.run("status").stdout
    assert "Replacing" in app.run("start", "--no-open").stdout
    assert app.supervisor != old and alive(app.supervisor) and not alive(server)


def test_everything_killed_then_started(app):
    """What Android does when it reclaims Termux."""
    app.run("start", "--no-open")
    for pid in (app.supervisor, app.server):
        os.kill(pid, signal.SIGKILL)
    until(lambda: not app.answers())
    assert "ended unexpectedly" in app.run("status").stdout
    assert "Started" in app.run("start", "--no-open").stdout


def test_recycled_pid_is_never_killed(app):
    bystander = subprocess.Popen(["sleep", "60"])
    try:
        app.home.mkdir(parents=True)
        for name in ("supervisor.pid", "server.lock"):
            (app.home / name).write_text(str(bystander.pid))
        assert "Not running" in app.run("stop").stdout
        assert "Started" in app.run("start", "--no-open").stdout
        app.run("stop")
        assert bystander.poll() is None
    finally:
        bystander.kill()
        bystander.wait()


def test_port_in_use(app):
    with socket.socket() as s:
        s.bind(("127.0.0.1", app.port))
        s.listen()
        r = app.run("start", "--no-open")
    assert r.returncode == 1 and str(app.port) in r.stdout and "Traceback" not in r.stdout
    assert not (app.home / "supervisor.pid").exists()


def test_wake_lock_is_released(app):
    app.run("start", "--no-open", "--wake-lock")
    assert "termux-wake-lock" in app.calls.read_text() and "termux-wake-unlock" not in app.calls.read_text()
    app.run("stop")
    assert "termux-wake-unlock" in app.calls.read_text()


def test_gives_up_when_it_always_crashes(app, tmp_path):
    copy = tmp_path / "copy"
    shutil.copytree(ROOT / "scripts", copy / "scripts")
    (copy / "backend").mkdir()
    (copy / "backend" / "server.py").write_text("raise RuntimeError('boom')\n")
    r = subprocess.run([copy / "scripts" / "supervise.sh"], env=app.env, text=True, capture_output=True, timeout=60)
    assert "giving up" in r.stdout and r.stdout.count("restarting") == 4
