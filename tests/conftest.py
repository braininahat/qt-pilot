"""Shared fixtures for qt-pilot tests.

End-to-end tests drive ``tests/test_app.qml`` (via ``run_test_app.py``) in a
separate process on Qt's offscreen platform, through the real CLI and the
real JSON-RPC server. The app and the CLI both run from the ``src`` tree next
to this directory, so the suite always exercises the code it ships with.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

TESTS_DIR = Path(__file__).resolve().parent
SRC_DIR = TESTS_DIR.parent / "src"
APP_STARTUP_S = 30.0


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        [str(SRC_DIR)] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else []))
    env.pop("QT_PILOT_TIMEOUT", None)
    # Exercise the CLI's own choice of output encoding, not the developer's.
    env.pop("PYTHONIOENCODING", None)
    if extra:
        env.update(extra)
    return env


def raw_rpc(port: int, payload: bytes, timeout: float = 10.0) -> dict:
    """Send raw bytes to the probe and return the first JSON response line."""
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as sock:
        sock.sendall(payload)
        buf = b""
        while b"\n" not in buf:
            chunk = sock.recv(65536)
            if not chunk:
                break
            buf += chunk
    return json.loads(buf.split(b"\n", 1)[0])


@dataclass
class App:
    """Handle on the running test app."""

    port: int
    proc: subprocess.Popen
    log_path: Path

    def rpc(self, method: str, **params: Any) -> dict:
        """Full JSON-RPC response (``result`` or ``error``)."""
        req = {"jsonrpc": "2.0", "method": method, "params": params, "id": 7}
        return raw_rpc(self.port, json.dumps(req).encode() + b"\n")

    def eval(self, expression: str) -> Any:
        resp = self.rpc("eval", expression=expression)
        assert "error" not in resp, resp
        assert "error" not in resp["result"], resp
        return resp["result"]["result"]

    def cli(self, *args: str, env: dict[str, str] | None = None,
            timeout: float = 60.0) -> subprocess.CompletedProcess:
        cmd = [sys.executable, "-m", "qt_pilot.cli", "--port", str(self.port), *args]
        return subprocess.run(cmd, capture_output=True, text=True,
                              encoding="utf-8", env=_env(env), timeout=timeout)

    def log(self) -> str:
        return self.log_path.read_text(encoding="utf-8", errors="replace")


@pytest.fixture(scope="session")
def app(tmp_path_factory: pytest.TempPathFactory) -> App:
    port = _free_port()
    log_path = tmp_path_factory.mktemp("app") / "app.log"
    env = _env({
        "QT_QPA_PLATFORM": "offscreen",
        "QT_QUICK_BACKEND": "software",
        "QT_QUICK_CONTROLS_STYLE": "Basic",
        "QT_PILOT": "1",
        "QT_PILOT_PORT": str(port),
    })
    with open(log_path, "wb") as log_file:
        proc = subprocess.Popen(
            [sys.executable, str(TESTS_DIR / "run_test_app.py")],
            stdout=log_file, stderr=subprocess.STDOUT, env=env)
    handle = App(port=port, proc=proc, log_path=log_path)
    deadline = time.monotonic() + APP_STARTUP_S
    while True:
        if proc.poll() is not None:
            pytest.fail(f"test app exited with {proc.returncode}:\n{handle.log()}")
        try:
            if "result" in handle.rpc("status"):
                break
        except OSError:
            pass
        if time.monotonic() > deadline:
            proc.kill()
            pytest.fail(f"test app did not start within {APP_STARTUP_S}s:\n{handle.log()}")
        time.sleep(0.1)
    yield handle
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)
