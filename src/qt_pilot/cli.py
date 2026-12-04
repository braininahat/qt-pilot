"""qt-pilot CLI: thin TCP client that talks to the in-app probe."""

from __future__ import annotations

import argparse
import json
import os
import re
import socket
import sys
from typing import Any


DEFAULT_PORT = 9718
DEFAULT_HOST = "127.0.0.1"  # the probe listens on IPv4 loopback only
DEFAULT_TIMEOUT_S = 10.0
DEFAULT_WAIT_TIMEOUT_MS = 5000  # the probe's default for `wait`

EXIT_ERROR = 1        # the probe refused or failed the request
EXIT_NO_PROBE = 2     # nothing listening
EXIT_TIMEOUT = 3      # the probe did not answer in time

_DURATION = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(ms|s)?\s*$")


def parse_duration(value: str, default_unit: str) -> float:
    """Parse '1500ms', '2s', '2.5' (in ``default_unit``) into seconds."""
    match = _DURATION.match(str(value))
    if not match:
        raise ValueError(
            f"invalid duration {value!r}: use a number with an optional "
            f"'ms' or 's' suffix (e.g. 500ms, 2s)")
    number = float(match.group(1))
    unit = match.group(2) or default_unit
    return number / 1000.0 if unit == "ms" else number


def parse_rpc_timeout(value: str) -> float:
    """An RPC timeout in seconds; it must be positive (0 would make the
    socket non-blocking, and connecting would fail as if no probe ran)."""
    seconds = parse_duration(value, "s")
    if seconds <= 0:
        raise ValueError(f"timeout {value!r} must be greater than 0")
    return seconds


def _arg_seconds(value: str) -> float:
    try:
        return parse_rpc_timeout(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _arg_wait_ms(value: str) -> int:
    try:
        return int(round(parse_duration(value, "ms") * 1000))
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _fail(message: str, code: int = EXIT_ERROR) -> None:
    print(f"Error: {message}", file=sys.stderr)
    sys.exit(code)


def _rpc(method: str, params: dict[str, Any] | None = None, port: int = DEFAULT_PORT,
         timeout: float = DEFAULT_TIMEOUT_S) -> Any:
    """Send a JSON-RPC 2.0 request and return the result.

    ``timeout`` (seconds) bounds connecting and waiting for the answer.
    """
    try:
        sock = socket.create_connection((DEFAULT_HOST, port), timeout=timeout)
    except socket.timeout:
        _fail(f"connecting to qt-pilot probe on {DEFAULT_HOST}:{port} timed out "
              f"after {timeout:g}s", EXIT_TIMEOUT)
    except OSError:
        _fail(f"cannot connect to qt-pilot probe on {DEFAULT_HOST}:{port}\n"
              f"Is the app running with QT_PILOT=1?", EXIT_NO_PROBE)

    request = json.dumps({
        "jsonrpc": "2.0",
        "method": method,
        "params": params or {},
        "id": 1,
    })
    buf = b""
    try:
        sock.sendall(request.encode("utf-8") + b"\n")
        while b"\n" not in buf:
            chunk = sock.recv(65536)
            if not chunk:
                break
            buf += chunk
    except socket.timeout:
        _fail(f"the probe did not answer {method!r} within {timeout:g}s "
              f"(raise it with --timeout or QT_PILOT_TIMEOUT). The app may still "
              f"carry the request out.", EXIT_TIMEOUT)
    finally:
        sock.close()

    if not buf.strip():
        _fail("empty response from probe")
    if b"\n" not in buf:
        _fail(f"incomplete response from probe ({len(buf)} bytes, connection closed)")

    resp = json.loads(buf.split(b"\n", 1)[0])
    if "error" in resp:
        _fail(resp["error"].get("message", "unknown error"))

    return resp.get("result")


def _port(args: argparse.Namespace) -> int:
    return args.port or int(os.environ.get("QT_PILOT_PORT", str(DEFAULT_PORT)))


def _timeout(args: argparse.Namespace) -> float:
    sub = getattr(args, "rpc_timeout_sub", None)  # `qt-pilot click --timeout 30 ...`
    if sub is not None:
        return sub
    if args.rpc_timeout is not None:
        return args.rpc_timeout
    env = os.environ.get("QT_PILOT_TIMEOUT")
    if env is None or not env.strip():
        return DEFAULT_TIMEOUT_S
    try:
        return parse_rpc_timeout(env)
    except ValueError as exc:
        _fail(f"QT_PILOT_TIMEOUT: {exc}")
    raise AssertionError("unreachable")


def _call(args: argparse.Namespace, method: str, extra_s: float = 0.0, **params: Any) -> Any:
    return _rpc(method, params, port=_port(args), timeout=_timeout(args) + extra_s)


def _text_target(args: argparse.Namespace, positional: list[str] | None) -> dict[str, Any]:
    """Build ref/text target params, validating the flag combination."""
    if args.text is not None:
        if positional:
            _fail(f"give either a target or --text, not both (got {positional!r})")
        params: dict[str, Any] = {"text": args.text}
        if args.nth is not None:
            params["nth"] = args.nth
        if args.contains:
            params["contains"] = True
        return params
    if args.nth is not None or args.contains:
        _fail("--nth and --contains only apply with --text")
    return {}


def _check_ref(ref: str) -> None:
    if not ref.startswith("@"):
        _fail(f"ref must start with '@' (got {ref!r}). Use '@eN' for snapshot refs, "
              f"'@objectName' for QML-named items, or --text \"Label\".")


def _receiver_text(s: dict | None) -> str:
    """'received by @e12 [MouseArea] "Grace Hopper"' for a click receiver."""
    if s is None:
        return "no item accepts a click there"
    if s.get("popup"):
        return f"received by {s['cls']}"
    parts = ["received by"]
    if s.get("ref"):
        parts.append(s["ref"])
    parts.append(f"[{s['cls']}]")
    if s.get("label"):
        parts.append(f'"{s["label"]}"')
    if s.get("in_popup"):
        parts.append(f"in {s['in_popup']}")
    return " ".join(parts)


def _describe(verb: str, r: dict) -> str:
    """One line saying what was acted on, e.g. for click:
    clicked @e11 [ThemedButton] "Keep Recording" at (1280,731)
    """
    parts = [verb]
    if r.get("ref"):
        parts.append(r["ref"])
    if r.get("cls"):
        parts.append(f"[{r['cls']}]")
    if r.get("label"):
        parts.append(f'"{r["label"]}"')
    match = r.get("match")
    if match:
        parts.append(f"(text match {match['index']} of {match['of']})")
    if "x" in r and "y" in r:
        parts.append(f"at ({r['x']},{r['y']})")
    if r.get("clipped"):
        parts.append("(partially clipped)")
    line = " ".join(parts)
    for s in r.get("scrolled") or []:
        line += f" after scrolling {s['flickable']} {s['axis']} {s['from']:g}->{s['to']:g}"
    if "received_by" in r:
        line += " -> " + _receiver_text(r["received_by"])
    masked = r.get("masked")
    if masked:
        line += f" (masked {masked['echo_mode']} field, now {masked['chars']} chars)"
    if match and match.get("undrawn"):
        print(f"note: {match['undrawn']} non-clickable item(s) hold this text in a "
              f"property they do not draw (e.g. a page title) and were not considered",
              file=sys.stderr)
    if match and match.get("masked"):
        _masked_note(match["masked"])
    return line


def _masked_note(count: int) -> None:
    print(f"note: {count} masked item(s) (password / no-echo fields, and items whose "
          f"text shows such a field's content) were not searched: text matching never "
          f"reads masked content", file=sys.stderr)


# -- Subcommands ----------------------------------------------------------

def cmd_snapshot(args: argparse.Namespace) -> None:
    result = _call(args, "snapshot", interactive_only=args.interactive)
    print(result["tree"])


def cmd_screenshot(args: argparse.Namespace) -> None:
    kwargs: dict[str, Any] = {"annotate": args.annotate}
    if args.path:
        kwargs["path"] = args.path
    result = _call(args, "screenshot", **kwargs)
    print(result["path"])
    if result.get("legend"):
        for line in result["legend"]:
            print(line)


def cmd_click(args: argparse.Namespace) -> None:
    target = args.target
    params = _text_target(args, target)
    if params:
        print(_describe("clicked", _call(args, "click", **params)))
        return
    if len(target) == 1:
        _check_ref(target[0])
        print(_describe("clicked", _call(args, "click", ref=target[0])))
    elif len(target) == 2:
        try:
            x = int(target[0])
            y = int(target[1])
        except ValueError:
            _fail(f"coordinate click takes two integers, got {target!r}")
        print(_describe("clicked", _call(args, "click_coord", x=x, y=y)))
    else:
        _fail(f"click takes 1 ref, 2 coords or --text, got {len(target)} args: {target!r}")


def cmd_scroll_to(args: argparse.Namespace) -> None:
    target = [args.target] if args.target else []
    params = _text_target(args, target)
    if not params:
        if not target:
            _fail("scroll-to needs a target (@eN / @objectName) or --text")
        _check_ref(target[0])
        params = {"ref": target[0]}
    result = _call(args, "scroll_to", **params)
    verb = "scrolled to" if result.get("scrolled") else "already visible:"
    print(_describe(verb, result))


def cmd_fill(args: argparse.Namespace) -> None:
    _check_ref(args.ref)
    result = _call(args, "fill", ref=args.ref, text=args.text)
    line = _describe("filled", result)
    if result.get("verified"):
        line += " (field content verified)"
    print(line)


def cmd_type(args: argparse.Namespace) -> None:
    _check_ref(args.ref)
    print(_describe("typed into", _call(args, "type_text", ref=args.ref, text=args.text)))


def cmd_press(args: argparse.Namespace) -> None:
    kwargs: dict[str, Any] = {"key": args.key}
    if args.ref:
        _check_ref(args.ref)
        kwargs["ref"] = args.ref
    result = _call(args, "press", **kwargs)
    if args.ref:
        print(_describe(f"pressed {args.key} on", result))
    else:
        print(f"pressed {args.key}")


def cmd_scroll(args: argparse.Namespace) -> None:
    _call(args, "scroll", direction=args.direction, amount=args.amount)


def cmd_eval(args: argparse.Namespace) -> None:
    result = _call(args, "eval", expression=args.expression)
    if result.get("error"):
        _fail(result["error"])
    if result.get("undefined"):
        print("undefined")
    elif result.get("result") is not None:
        print(result["result"])


def cmd_get(args: argparse.Namespace) -> None:
    params: dict[str, Any] = {"ref": args.ref, "prop": args.prop}
    if args.show_password:
        params["show_password"] = True
    result = _call(args, "get", **params)
    val = result.get("value")
    print(val if val is not None else "(null)")
    mode = result.get("masked") or result.get("revealed")
    held = result.get("held")
    if held:
        # Not the masked field itself: a value showing such a field's content.
        what = (f"note: {args.prop} of {args.ref} {held} a masked ({mode}) field's "
                f"content: it")
    else:
        what = f"note: {args.ref} is a masked ({mode}) field: its {args.prop}"
    if result.get("masked"):
        print(f"{what} is not printed; pass --show-password to print it", file=sys.stderr)
    elif result.get("revealed"):
        print(f"{what} is printed in the clear because --show-password was given",
              file=sys.stderr)
    elif args.show_password:
        print(f"note: --show-password changed nothing: {args.prop} of {args.ref} is "
              f"not a masked field's content", file=sys.stderr)
    if result.get("stale"):
        print(f"note: {result.get('ref_was', args.ref)} no longer matches its snapshot "
              f"({'; '.join(result['stale'])}); the value is read from the item as it "
              f"is now", file=sys.stderr)


def cmd_get_context(args: argparse.Namespace) -> None:
    result = _call(args, "get_context", path=args.path)
    val = result.get("value")
    print(val if val is not None else "(null)")


def cmd_wait(args: argparse.Namespace) -> None:
    kwargs: dict[str, Any] = {}
    waited_ms = 0
    if args.text is not None:
        if args.target is not None:
            _fail(f"give either a target or --text, not both (got {args.target!r})")
        kwargs["text"] = args.text
        if args.contains:
            kwargs["contains"] = True
    elif args.contains:
        _fail("--contains only applies with --text")
    elif args.target is None:
        _fail("wait needs a ref (@eN / @objectName), milliseconds, or --text")
    elif args.target.startswith("@"):
        kwargs["ref"] = args.target
    else:
        try:
            kwargs["ms"] = int(args.target)
        except ValueError:
            _fail(f"'{args.target}' is not a ref (@eN) or milliseconds")
        if args.gone:
            _fail("--gone needs a ref or --text, not a duration")
        waited_ms = kwargs["ms"]
    if args.gone:
        kwargs["gone"] = True
    if args.timeout is not None:
        kwargs["timeout"] = args.timeout
    if "ms" not in kwargs:
        waited_ms = args.timeout if args.timeout is not None else DEFAULT_WAIT_TIMEOUT_MS
    # The probe answers only once the wait is over: allow for it on top of
    # the normal RPC timeout.
    result = _call(args, "wait", extra_s=waited_ms / 1000.0, **kwargs)
    elapsed = result.get("elapsed_ms")
    line = f"ok ({elapsed}ms)" if elapsed is not None else "ok"
    if args.text is not None:
        if args.gone:
            line += f': no visible item with text "{args.text}"'
        else:
            line += f': {result.get("matches")} visible match(es) for "{args.text}"'
    print(line)
    if result.get("masked"):
        _masked_note(result["masked"])


def cmd_status(args: argparse.Namespace) -> None:
    result = _call(args, "status")
    for key, val in result.items():
        print(f"{key}: {val}")


# -- Main -----------------------------------------------------------------

def _add_text_target_args(p: argparse.ArgumentParser, verb: str) -> None:
    p.add_argument("--text", default=None,
                   help=f"{verb} the visible item with exactly this text "
                        "(errors listing candidates if 0 or several match)")
    p.add_argument("--nth", type=int, default=None,
                   help="with --text: pick the Nth match (1-based, reading order)")
    p.add_argument("--contains", action="store_true",
                   help="with --text: case-insensitive substring match")


class _Parser(argparse.ArgumentParser):
    """argparse exits 2 on a usage error, which is qt-pilot's "cannot
    connect" code; usage errors exit 1 like every other refused request.
    (Subparsers are created with the same class.)"""

    def error(self, message: str):  # type: ignore[override]
        self.print_usage(sys.stderr)
        self.exit(EXIT_ERROR, f"{self.prog}: error: {message}\n")


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="qt-pilot",
        description="CLI automation for PySide6/QML apps",
        epilog="Exit codes: 0 ok, 1 the probe refused/failed the request or a "
               "usage error, 2 cannot connect, 3 timed out.",
    )
    parser.add_argument(
        "--port", "-p", type=int, default=None,
        help=f"probe port (default: {DEFAULT_PORT}, or QT_PILOT_PORT env)",
    )
    parser.add_argument(
        "--timeout", dest="rpc_timeout", type=_arg_seconds, default=None,
        help=f"seconds to wait for the probe to answer (default: "
             f"{DEFAULT_TIMEOUT_S:g}, or QT_PILOT_TIMEOUT env); accepts "
             f"'500ms' / '2s'. `wait` adds its own wait time on top.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # snapshot
    p = sub.add_parser("snapshot", help="QML element tree with @refs")
    p.add_argument("-i", "--interactive", action="store_true",
                   help="interactive (clickable/editable) elements only")
    p.set_defaults(func=cmd_snapshot)

    # screenshot
    p = sub.add_parser("screenshot", help="capture window screenshot")
    p.add_argument("path", nargs="?", default=None, help="output path")
    p.add_argument("--annotate", "-a", action="store_true",
                   help="overlay numbered badges on interactive elements")
    p.set_defaults(func=cmd_screenshot)

    # click
    p = sub.add_parser(
        "click",
        help="click an element by @ref, @objectName, --text, or x y coords",
    )
    p.add_argument(
        "target", nargs="*",
        help="@eN (snapshot ref), @objectName (QML-named item), "
             "or two ints (window x y coords)",
    )
    _add_text_target_args(p, "click")
    p.set_defaults(func=cmd_click)

    # scroll-to
    p = sub.add_parser("scroll-to",
                       help="scroll an element into view without clicking it")
    p.add_argument("target", nargs="?", default=None,
                   help="@eN (snapshot ref) or @objectName")
    _add_text_target_args(p, "scroll to")
    p.set_defaults(func=cmd_scroll_to)

    # fill
    p = sub.add_parser("fill", help="clear field and type text")
    p.add_argument("ref", help="element ref")
    p.add_argument("text", help="text to type")
    p.set_defaults(func=cmd_fill)

    # type
    p = sub.add_parser("type", help="type text without clearing")
    p.add_argument("ref", help="element ref")
    p.add_argument("text", help="text to type")
    p.set_defaults(func=cmd_type)

    # press
    p = sub.add_parser("press", help="press a key")
    p.add_argument("key", help="key name (e.g., Enter, Tab, Ctrl+A)")
    p.add_argument("--ref", default=None, help="target element ref")
    p.set_defaults(func=cmd_press)

    # scroll
    p = sub.add_parser("scroll", help="scroll the window")
    p.add_argument("direction", choices=["up", "down", "left", "right"])
    p.add_argument("amount", type=int, nargs="?", default=300,
                   help="scroll amount in pixels (default: 300)")
    p.set_defaults(func=cmd_scroll)

    # eval
    p = sub.add_parser("eval", help="evaluate QML/JS expression")
    p.add_argument("expression", help="JavaScript expression")
    p.set_defaults(func=cmd_eval)

    # get
    p = sub.add_parser("get", help="read a property from a ref'd element")
    p.add_argument("ref", help="element ref (e.g., @e1)")
    p.add_argument("prop", help="property name")
    p.add_argument("--show-password", action="store_true",
                   help="print a masked field's content (text, displayText, "
                        "selectedText, preeditText of a TextField/TextInput whose "
                        "echoMode is Password, NoEcho or PasswordEchoOnEdit), or a "
                        "property of another item that shows such content (a "
                        "wrapper's text aliasing the field's), in the clear; "
                        "without it, that value is printed masked")
    p.set_defaults(func=cmd_get)

    # get-context
    p = sub.add_parser("get-context", help="read a context property")
    p.add_argument("path", help="dotted path (e.g., Auth.loggedIn)")
    p.set_defaults(func=cmd_get_context)

    # wait
    p = sub.add_parser("wait", help="wait for an element, visible text, or a duration")
    p.add_argument("target", nargs="?", default=None,
                   help="ref (@eN / @objectName) or milliseconds")
    p.add_argument("--text", default=None,
                   help="wait for a visible item with exactly this text")
    p.add_argument("--contains", action="store_true",
                   help="with --text: case-insensitive substring match")
    p.add_argument("--gone", action="store_true",
                   help="wait for the ref / text to disappear instead")
    p.add_argument("--timeout", type=_arg_wait_ms, default=None,
                   help=f"how long to wait; bare numbers are milliseconds, or "
                        f"use '30s' / '500ms' (default: {DEFAULT_WAIT_TIMEOUT_MS}ms)")
    p.set_defaults(func=cmd_wait)

    # status
    p = sub.add_parser("status", help="check probe connection and window info")
    p.set_defaults(func=cmd_status)

    # The RPC timeout may also follow the subcommand (`qt-pilot snapshot
    # --timeout 30`) — except for `wait`, whose --timeout is how long to wait.
    for name, subparser in sub.choices.items():
        if name != "wait":
            subparser.add_argument(
                "--timeout", dest="rpc_timeout_sub", type=_arg_seconds,
                default=argparse.SUPPRESS,
                help="seconds to wait for the probe to answer (same as the "
                     "global --timeout)")
    return parser


def _configure_output() -> None:
    """Write UTF-8 to pipes and files, whatever the locale.

    Labels can hold any Unicode, and messages use a few non-ASCII
    characters. On a pipe Python otherwise uses the locale encoding — the
    ANSI code page on Windows (before Python 3.15) — which the agents and
    scripts reading qt-pilot's output do not expect; they decode UTF-8.
    Consoles are left alone (Windows writes to them through the wide-char
    API), and so is an explicit ``PYTHONIOENCODING``. Characters a stream
    still cannot encode are backslash-escaped, never a crash.
    """
    explicit = bool(os.environ.get("PYTHONIOENCODING"))
    for stream in (sys.stdout, sys.stderr):
        if not hasattr(stream, "reconfigure"):
            continue
        if explicit or stream.isatty():
            stream.reconfigure(errors="backslashreplace")
        else:
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")


def main() -> None:
    _configure_output()
    args = build_parser().parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
