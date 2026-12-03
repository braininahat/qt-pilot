"""CLI argument handling that needs no running app."""

from __future__ import annotations

import socket
import subprocess
import sys

import pytest

from conftest import _env
from qt_pilot.cli import build_parser, parse_duration


@pytest.mark.parametrize("value,unit,seconds", [
    ("2", "s", 2.0),
    ("2.5", "s", 2.5),
    ("500ms", "s", 0.5),
    ("3s", "ms", 3.0),
    ("1500", "ms", 1.5),
    (" 250 ms ", "s", 0.25),
])
def test_parse_duration(value, unit, seconds):
    assert parse_duration(value, unit) == pytest.approx(seconds)


@pytest.mark.parametrize("value", ["", "soon", "-1", "1m", "2 seconds"])
def test_parse_duration_rejects(value):
    with pytest.raises(ValueError):
        parse_duration(value, "s")


def test_wait_timeout_bare_number_stays_milliseconds():
    args = build_parser().parse_args(["wait", "--text", "x", "--timeout", "1500"])
    assert args.timeout == 1500
    args = build_parser().parse_args(["wait", "--text", "x", "--timeout", "30s"])
    assert args.timeout == 30000


def test_global_timeout_is_seconds_and_distinct_from_wait_timeout():
    args = build_parser().parse_args(["--timeout", "20", "wait", "--timeout", "100", "@e1"])
    assert args.rpc_timeout == 20.0
    assert args.timeout == 100


def _cli(*args: str) -> subprocess.CompletedProcess:
    # A port nothing listens on: these must fail before or at connecting.
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    return subprocess.run([sys.executable, "-m", "qt_pilot.cli", "--port", str(port), *args],
                          capture_output=True, text=True, env=_env())


def test_no_probe_exit_code():
    proc = _cli("status")
    assert proc.returncode == 2
    assert "cannot connect" in proc.stderr


@pytest.mark.parametrize("args,message", [
    (("click", "e1"), "must start with '@'"),
    (("click", "@e1", "--text", "x"), "not both"),
    (("click", "--nth", "2", "@e1"), "only apply with --text"),
    (("scroll-to",), "needs a target"),
    (("wait",), "wait needs"),
    (("wait", "100", "--gone"), "--gone needs"),
    (("click", "1", "2", "3"), "click takes"),
])
def test_usage_errors_fail_before_connecting(args, message):
    proc = _cli(*args)
    assert proc.returncode == 1, proc.stderr
    assert message in proc.stderr
