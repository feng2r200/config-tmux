#!/usr/bin/env python3
"""Fail-closed tmux send-keys guard for remote SSH panes."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import fcntl
import json
import os
import re
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import tmux_keepalive_daemon as ka

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_NOT_SSH = 2
EXIT_AUTH_OR_DISCONNECTED = 3
EXIT_BUSY = 4
EXIT_HOST_MISMATCH = 5
EXIT_LOCK_BUSY = 6
EXIT_PANE_MODE_OR_DEAD = 7

AUTH_OR_DISCONN_RE: re.Pattern[str] = re.compile(
    ka.DISCONN_RE.pattern
    + r"|交互终端|目标资产列表|Enter passphrase|Verification code:|Are you sure you want to continue connecting",
    re.MULTILINE,
)
LOCK_POLL_INTERVAL_SEC = 0.1
META_FORMAT = (
    "#{pane_id}\t"
    "#{session_name}:#{window_index}.#{pane_index}\t"
    "#{pane_current_command}\t"
    "#{pane_in_mode}\t"
    "#{pane_dead}\t"
    "#{pane_title}"
)


@dataclass(frozen=True)
class PaneMeta:
    """Metadata fetched from tmux display-message for a single pane."""

    pane_id: str
    label: str
    current_cmd: str
    in_mode: str
    dead: str
    pane_title: str


@dataclass(frozen=True)
class GuardDecision:
    """Result of evaluating fail-closed guards against a pane snapshot."""

    ok: bool
    code: int
    status: str
    last_line: str
    detail: str


def _sanitize_pane_id(pane_id: str) -> str:
    """Convert a tmux pane ID like '%53' into a safe filename token."""
    cleaned = pane_id.strip()
    if cleaned.startswith("%"):
        cleaned = "p" + cleaned[1:]
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", cleaned)
    return safe or "unknown"


def _lock_path_for_pane(pane_id: str) -> Path:
    """Return the per-pane advisory lock file path under /tmp."""
    return Path(f"/tmp/tmux-safe-send-{_sanitize_pane_id(pane_id)}.lock")


@contextmanager
def acquire_pane_lock(pane_id: str, timeout_sec: float) -> Iterator[bool]:
    """Try to acquire an exclusive advisory lock for pane_id within timeout_sec.

    Yields True if locked, or False if the timeout elapsed without acquiring.
    """
    lock_path = _lock_path_for_pane(pane_id)
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    acquired = False
    deadline = time.monotonic() + max(0.0, timeout_sec)
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except BlockingIOError:
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    break
                time.sleep(min(LOCK_POLL_INTERVAL_SEC, remaining))
        yield acquired
    finally:
        if acquired:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        os.close(fd)


def query_pane_meta(target: str) -> tuple[PaneMeta | None, str]:
    """Query immutable pane_id and live state metadata via tmux display-message."""
    tmux_bin = ka.resolve_tmux_bin()
    try:
        res = subprocess.run(
            [tmux_bin, "display-message", "-p", "-t", target, META_FORMAT],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        return None, f"display-message exec error: {exc}"

    if res.returncode != 0:
        detail = res.stderr.strip() or f"display-message rc={res.returncode}"
        return None, detail

    parts = res.stdout.rstrip("\r\n").split("\t", 5)
    if len(parts) != 6 or not parts[0].strip():
        return None, f"unexpected display-message output: {res.stdout!r}"

    pane_id, label, current_cmd, in_mode, dead, pane_title = (
        parts[0].strip(),
        parts[1].strip(),
        parts[2].strip(),
        parts[3].strip(),
        parts[4].strip(),
        parts[5].strip(),
    )
    return (
        PaneMeta(
            pane_id=pane_id,
            label=label,
            current_cmd=current_cmd,
            in_mode=in_mode,
            dead=dead,
            pane_title=pane_title,
        ),
        "",
    )


def capture_pane_tail(pane_id: str, capture_lines: int) -> tuple[str, str]:
    """Capture recent lines from pane_id via tmux capture-pane."""
    tmux_bin = ka.resolve_tmux_bin()
    lines = max(6, capture_lines)
    try:
        res = subprocess.run(
            [tmux_bin, "capture-pane", "-p", "-t", pane_id, "-S", f"-{lines}"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        return "", f"capture-pane exec error: {exc}"

    if res.returncode != 0:
        detail = res.stderr.strip() or f"capture-pane rc={res.returncode}"
        return "", detail
    return res.stdout, ""


def evaluate_pane_guard(
    meta: PaneMeta,
    capture_stdout: str,
    *,
    expect_host: str = "",
    allow_busy: bool = False,
) -> GuardDecision:
    """Evaluate all fail-closed safety guards on a pane snapshot."""
    lines = [line.rstrip() for line in capture_stdout.splitlines() if line.strip()]
    last = lines[-1] if lines else ""
    tail = "\n".join(lines[-6:]) if lines else ""

    if meta.in_mode != "0" or meta.dead != "0":
        return GuardDecision(
            ok=False,
            code=EXIT_PANE_MODE_OR_DEAD,
            status="pane_mode_or_dead",
            last_line=last,
            detail=f"in_mode={meta.in_mode} dead={meta.dead}",
        )

    if meta.current_cmd != "ssh":
        return GuardDecision(
            ok=False,
            code=EXIT_NOT_SSH,
            status="not_ssh",
            last_line=last,
            detail=f"cmd={meta.current_cmd}",
        )

    if ka.REMOTE_PROMPT_RE.search(last):
        state = "idle_remote"
        detail = "remote_prompt"
    elif AUTH_OR_DISCONN_RE.search(tail):
        return GuardDecision(
            ok=False,
            code=EXIT_AUTH_OR_DISCONNECTED,
            status="auth_or_disconnected",
            last_line=last,
            detail="auth_or_disconnect_marker",
        )
    else:
        if not allow_busy:
            return GuardDecision(
                ok=False,
                code=EXIT_BUSY,
                status="busy",
                last_line=last,
                detail="active_output_or_input",
            )
        state = "busy_allowed"
        detail = "allow_busy"

    if expect_host and expect_host not in last and expect_host not in meta.pane_title:
        return GuardDecision(
            ok=False,
            code=EXIT_HOST_MISMATCH,
            status="host_mismatch",
            last_line=last,
            detail=f"expected={expect_host!r} not in prompt or title={meta.pane_title!r}",
        )

    return GuardDecision(
        ok=True,
        code=EXIT_OK,
        status=state,
        last_line=last,
        detail=detail,
    )


def send_literal_command(
    pane_id: str,
    payload: str,
    *,
    send_enter: bool = True,
) -> tuple[bool, str]:
    """Send payload literally (-l) to immutable pane_id, optionally followed by Enter."""
    tmux_bin = ka.resolve_tmux_bin()
    try:
        res = subprocess.run(
            [tmux_bin, "send-keys", "-t", pane_id, "-l", "--", payload],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        return False, f"send-keys exec error: {exc}"
    if res.returncode != 0:
        return False, res.stderr.strip() or f"send-keys rc={res.returncode}"

    if send_enter:
        try:
            enter_res = subprocess.run(
                [tmux_bin, "send-keys", "-t", pane_id, "Enter"],
                capture_output=True,
                text=True,
                check=False,
            )
        except OSError as exc:
            return False, f"send-keys Enter exec error: {exc}"
        if enter_res.returncode != 0:
            return False, (
                enter_res.stderr.strip()
                or f"send-keys Enter rc={enter_res.returncode}"
            )
    return True, ""


def _strip_single_trailing_newline(text: str) -> str:
    if text.endswith("\r\n"):
        return text[:-2]
    if text.endswith("\n"):
        return text[:-1]
    return text


def _emit(
    *,
    as_json: bool,
    ok: bool,
    code: int,
    status: str,
    target: str,
    pane_id: str = "",
    label: str = "",
    cmd: str = "",
    pane_title: str = "",
    last_line: str = "",
    detail: str = "",
    sent: bool = False,
) -> None:
    if as_json:
        print(
            json.dumps(
                {
                    "ok": ok,
                    "code": code,
                    "status": status,
                    "target": target,
                    "pane_id": pane_id,
                    "label": label,
                    "cmd": cmd,
                    "pane_title": pane_title,
                    "last_line": last_line,
                    "detail": detail,
                    "sent": sent,
                },
                ensure_ascii=False,
            )
        )
        return

    where = f"{label} ({pane_id})" if label and pane_id else (pane_id or target)
    prefix = "OK" if ok else "BLOCKED"
    extra = f" sent={str(sent).lower()}" if ok else ""
    msg = f"{prefix} [{code}] {where} status={status}{extra}"
    if detail:
        msg += f" detail={detail}"
    stream = sys.stdout if ok else sys.stderr
    print(msg, file=stream)


def build_arg_parser() -> argparse.ArgumentParser:
    epilog = (
        "Exit codes:\n"
        f"  {EXIT_OK}  OK (check passed / command sent)\n"
        f"  {EXIT_ERROR}  CLI usage, invalid payload, pane lookup, or tmux error\n"
        f"  {EXIT_NOT_SSH}  pane_current_command is not ssh\n"
        f"  {EXIT_AUTH_OR_DISCONNECTED}  auth prompt, bastion menu, disconnect marker, or local prompt detected\n"
        f"  {EXIT_BUSY}  remote pane is busy (pass --allow-busy to override)\n"
        f"  {EXIT_HOST_MISMATCH}  --expect-host did not match remote prompt or pane_title\n"
        f"  {EXIT_LOCK_BUSY}  per-pane flock acquisition timed out\n"
        f"  {EXIT_PANE_MODE_OR_DEAD}  pane is in copy/view mode or dead\n"
    )
    parser = argparse.ArgumentParser(
        prog="tmux-safe-send",
        description="Send literal commands to a remote SSH tmux pane only after fail-closed state guards pass.",
        epilog=epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "-t",
        "--target",
        required=True,
        help="tmux pane target (for example, deploy:2.1 or %%53).",
    )
    parser.add_argument(
        "--stdin",
        action="store_true",
        help="Read command payload from stdin (strips one trailing newline).",
    )
    parser.add_argument(
        "--no-enter",
        action="store_true",
        help="Send literal payload without trailing Enter.",
    )
    parser.add_argument(
        "--expect-host",
        default="",
        help="Require this substring to appear in the remote prompt or pane_title.",
    )
    parser.add_argument(
        "--allow-busy",
        action="store_true",
        help="Allow sending while ssh is running and not at an auth/disconnect marker, even if busy.",
    )
    parser.add_argument(
        "--lock-timeout",
        type=float,
        default=5.0,
        help="Seconds to wait for the per-pane advisory flock (default: 5.0).",
    )
    parser.add_argument(
        "--capture-lines",
        type=int,
        default=30,
        help="Number of recent scrollback lines to inspect (default: 30, min: 6).",
    )
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="Run all guards and report status without sending any keys.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output single-line JSON result.",
    )
    parser.add_argument(
        "command",
        nargs="*",
        help="Command text to send literally (use `--` before commands starting with `-`).",
    )
    return parser


def _resolve_payload(args: argparse.Namespace) -> tuple[str | None, str]:
    if args.check_only:
        if args.stdin or args.command:
            return None, "--check-only cannot be combined with command or --stdin"
        return "", ""

    if args.stdin and args.command:
        return None, "cannot specify both positional command and --stdin"
    if not args.stdin and not args.command:
        return None, "missing command payload (pass positional command, --stdin, or --check-only)"

    if args.stdin:
        payload = _strip_single_trailing_newline(sys.stdin.read())
    else:
        payload = " ".join(args.command)

    if not payload:
        return None, "command payload must not be empty"
    if "\x00" in payload:
        return None, "command payload must not contain NUL bytes"
    return payload, ""


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    as_json = bool(args.json)
    target = str(args.target)

    payload, payload_err = _resolve_payload(args)
    if payload is None:
        _emit(
            as_json=as_json,
            ok=False,
            code=EXIT_ERROR,
            status="invalid_payload",
            target=target,
            detail=payload_err,
        )
        return EXIT_ERROR

    initial_meta, meta_err = query_pane_meta(target)
    if initial_meta is None:
        _emit(
            as_json=as_json,
            ok=False,
            code=EXIT_ERROR,
            status="pane_lookup_failed",
            target=target,
            detail=meta_err,
        )
        return EXIT_ERROR

    pane_id = initial_meta.pane_id
    lock_timeout = max(0.0, float(args.lock_timeout))
    with acquire_pane_lock(pane_id, lock_timeout) as locked:
        if not locked:
            _emit(
                as_json=as_json,
                ok=False,
                code=EXIT_LOCK_BUSY,
                status="lock_busy",
                target=target,
                pane_id=pane_id,
                label=initial_meta.label,
                cmd=initial_meta.current_cmd,
                pane_title=initial_meta.pane_title,
                detail=f"timeout={lock_timeout}s",
            )
            return EXIT_LOCK_BUSY

        # Re-read metadata and capture tail atomically while holding the per-pane lock.
        meta, meta_err = query_pane_meta(pane_id)
        if meta is None:
            _emit(
                as_json=as_json,
                ok=False,
                code=EXIT_ERROR,
                status="pane_lookup_failed",
                target=target,
                pane_id=pane_id,
                detail=meta_err,
            )
            return EXIT_ERROR

        capture_stdout, cap_err = capture_pane_tail(
            pane_id=meta.pane_id,
            capture_lines=int(args.capture_lines),
        )
        if cap_err:
            _emit(
                as_json=as_json,
                ok=False,
                code=EXIT_ERROR,
                status="capture_failed",
                target=target,
                pane_id=meta.pane_id,
                label=meta.label,
                cmd=meta.current_cmd,
                pane_title=meta.pane_title,
                detail=cap_err,
            )
            return EXIT_ERROR

        decision = evaluate_pane_guard(
            meta=meta,
            capture_stdout=capture_stdout,
            expect_host=str(args.expect_host),
            allow_busy=bool(args.allow_busy),
        )
        if not decision.ok:
            _emit(
                as_json=as_json,
                ok=False,
                code=decision.code,
                status=decision.status,
                target=target,
                pane_id=meta.pane_id,
                label=meta.label,
                cmd=meta.current_cmd,
                pane_title=meta.pane_title,
                last_line=decision.last_line,
                detail=decision.detail,
            )
            return decision.code

        if args.check_only:
            _emit(
                as_json=as_json,
                ok=True,
                code=EXIT_OK,
                status=decision.status,
                target=target,
                pane_id=meta.pane_id,
                label=meta.label,
                cmd=meta.current_cmd,
                pane_title=meta.pane_title,
                last_line=decision.last_line,
                detail=decision.detail,
                sent=False,
            )
            return EXIT_OK

        ok, send_err = send_literal_command(
            pane_id=meta.pane_id,
            payload=payload,
            send_enter=not bool(args.no_enter),
        )
        if not ok:
            _emit(
                as_json=as_json,
                ok=False,
                code=EXIT_ERROR,
                status="send_failed",
                target=target,
                pane_id=meta.pane_id,
                label=meta.label,
                cmd=meta.current_cmd,
                pane_title=meta.pane_title,
                last_line=decision.last_line,
                detail=send_err,
            )
            return EXIT_ERROR

        _emit(
            as_json=as_json,
            ok=True,
            code=EXIT_OK,
            status=decision.status,
            target=target,
            pane_id=meta.pane_id,
            label=meta.label,
            cmd=meta.current_cmd,
            pane_title=meta.pane_title,
            last_line=decision.last_line,
            detail=decision.detail,
            sent=True,
        )
        return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
