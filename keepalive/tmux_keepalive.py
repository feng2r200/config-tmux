#!/usr/bin/env python3
"""Standalone CLI controller for the tmux SSH keepalive daemon."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import fcntl
import json
import os
import re
import shlex
import signal
import subprocess
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

import tmux_keepalive_daemon as ka

DAEMON_SCRIPT_PATH: Path = _SCRIPT_DIR / "tmux_keepalive_daemon.py"
MAX_LOG_BYTES: int = ka.MAX_LOG_BYTES
START_TIMEOUT_SEC: float = 3.0
STOP_TIMEOUT_SEC: float = 5.0
FORCE_KILL_TIMEOUT_SEC: float = 2.0
UI_WAIT_TIMEOUT_SEC: float = 3.0
POLL_STEP_SEC: float = 0.05

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_PAUSED = 2
EXIT_STOPPED = 3

KNOWN_SUBCOMMANDS: frozenset[str] = frozenset(
    {
        "toggle",
        "on",
        "start",
        "off",
        "stop",
        "restart",
        "pause",
        "resume",
        "status",
        "is-active",
        "logs",
    }
)
GLOBAL_VALUE_FLAGS: frozenset[str] = frozenset({"--control", "--state-dir"})
PYTHON_EXE_RE: re.Pattern[str] = re.compile(r"python(?:\d+(?:\.\d+)*)?")

DEFAULT_CONTROL_DATA: dict[str, object] = {
    "paused": False,
    "paused_sessions": [],
    "paused_windows": [],
    "paused_panes": [],
    "sessions": ["deploy"],
    "windows": [],
    "panes": [],
    "check_interval_sec": 30,
    "idle_threshold_sec": 180,
    "interval_sec": 180,
    "pane_intervals": {},
    "pane_idle_thresholds": {},
}


def _default_control_config() -> ka.ControlConfig:
    return ka.ControlConfig(
        paused=False,
        paused_sessions=(),
        paused_windows=(),
        paused_panes=(),
        sessions=("deploy",),
        windows=(),
        panes=(),
        check_interval_sec=30,
        idle_threshold_sec=180,
        interval_sec=180,
        pane_intervals=(),
        pane_idle_thresholds=(),
    )


def _is_default_control(control_path: Path) -> bool:
    return ka._control_key(control_path) == ""


def _control_lock_path(control_path: Path, state_dir: Path | None) -> Path:
    base_dir = ka.resolve_state_dir(state_dir)
    key = ka._control_key(control_path)
    filename = f"control-{key}.lock" if key else "control.lock"
    return base_dir / filename


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def probe_lock_owner(lock_path: Path) -> tuple[int | None, dict[str, object]]:
    """Return `(pid, metadata)` if a live daemon currently holds lock_path."""
    if not lock_path.exists():
        return None, {}
    try:
        fd = os.open(str(lock_path), os.O_RDWR)
    except OSError:
        return None, {}

    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            try:
                os.lseek(fd, 0, os.SEEK_SET)
                raw = os.read(fd, 65536).decode("utf-8")
                parsed: object = json.loads(raw)
                meta = parsed if isinstance(parsed, dict) else {}
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                meta = {}
            raw_pid = meta.get("pid")
            if isinstance(raw_pid, int) and not isinstance(raw_pid, bool) and _pid_alive(raw_pid):
                return raw_pid, meta
            return None, meta
        else:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
            return None, {}
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _parse_daemon_control_from_cmdline(cmdline: str) -> Path | None:
    """Extract resolved `--control` path from a daemon `ps` command line.

    Matches only direct `tmux_keepalive_daemon.py` executions (either as argv[0]
    or invoked as the script argument of a `python*` interpreter) without `--once`.
    """
    try:
        tokens = shlex.split(cmdline)
    except ValueError:
        tokens = cmdline.split()
    if not tokens:
        return None

    exe_name = Path(tokens[0]).name
    if exe_name == "tmux_keepalive_daemon.py":
        script_idx = 0
    elif PYTHON_EXE_RE.fullmatch(exe_name.lower()):
        idx = 1
        while idx < len(tokens):
            tok = tokens[idx]
            if tok == "--":
                idx += 1
                break
            if tok.startswith(("-c", "-m")):
                return None
            if tok in ("-W", "-X"):
                idx += 2
                continue
            if tok.startswith(("-W", "-X")):
                idx += 1
                continue
            if tok.startswith("-") and tok != "-":
                idx += 1
                continue
            break
        if idx >= len(tokens) or Path(tokens[idx]).name != "tmux_keepalive_daemon.py":
            return None
        script_idx = idx
    else:
        return None

    script_args = tokens[script_idx + 1 :]
    if "--once" in script_args:
        return None

    control_val: str | None = None
    idx = 0
    while idx < len(script_args):
        tok = script_args[idx]
        if tok == "--control" and idx + 1 < len(script_args):
            control_val = script_args[idx + 1]
            idx += 2
            continue
        if tok.startswith("--control="):
            control_val = tok.split("=", 1)[1]
        idx += 1

    if control_val is None:
        return ka.DEFAULT_CONTROL_PATH.resolve(strict=False)
    return Path(control_val).expanduser().resolve(strict=False)


def _scan_ps_daemon_pids(control_path: Path) -> list[int]:
    """Scan `ps` for running daemon processes targeting control_path."""
    target_resolved = control_path.expanduser().resolve(strict=False)
    my_pid = os.getpid()
    try:
        res = subprocess.run(
            ["ps", "-eo", "pid=,command="],
            capture_output=True,
            text=True,
            check=False,
            timeout=5.0,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if res.returncode != 0:
        return []

    matched: list[int] = []
    for line in res.stdout.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        parts = stripped.split(None, 1)
        if len(parts) != 2:
            continue
        try:
            pid = int(parts[0])
        except ValueError:
            continue
        if pid == my_pid or pid <= 0:
            continue
        cmd_control = _parse_daemon_control_from_cmdline(parts[1])
        if cmd_control is not None and cmd_control == target_resolved:
            matched.append(pid)
    return matched


def find_matching_daemon_pids(
    control_path: Path, lock_path: Path
) -> tuple[list[int], dict[str, object]]:
    """Return deduplicated PIDs (lock owner first) and lock metadata."""
    owner_pid, meta = probe_lock_owner(lock_path)
    pids: list[int] = []
    seen: set[int] = set()

    if owner_pid is not None and _pid_alive(owner_pid):
        pids.append(owner_pid)
        seen.add(owner_pid)

    for pid in _scan_ps_daemon_pids(control_path):
        if pid not in seen and _pid_alive(pid):
            pids.append(pid)
            seen.add(pid)

    return pids, meta


def classify_target_spec(spec: str) -> tuple[str, str]:
    """Classify a target string into `(pause_list_key, normalized_target)`."""
    cleaned = spec.strip()
    if not cleaned or any(ch.isspace() for ch in cleaned):
        raise ValueError(f"invalid target spec: {spec!r}")

    if cleaned.startswith("%"):
        if len(cleaned) > 1 and cleaned[1:].isdigit():
            return "paused_panes", cleaned
        raise ValueError(f"invalid pane id: {spec!r}")

    if ":" in cleaned:
        sess_part, rest = cleaned.split(":", 1)
        if not sess_part or sess_part == "*" or ":" in rest:
            raise ValueError(f"invalid target spec: {spec!r}")
        if rest in ("", "*", "*.*"):
            norm_sess = ka._normalize_session_spec(cleaned)
            if not norm_sess:
                raise ValueError(f"invalid session target: {spec!r}")
            return "paused_sessions", norm_sess
        if "." in rest:
            win_part, pane_part = rest.split(".", 1)
            if (
                not win_part
                or win_part == "*"
                or not pane_part
                or "." in pane_part
            ):
                raise ValueError(f"invalid pane target: {spec!r}")
            if pane_part == "*":
                norm_win = ka._normalize_window_spec(cleaned)
                return "paused_windows", norm_win
            return "paused_panes", cleaned
        norm_win = ka._normalize_window_spec(cleaned)
        return "paused_windows", norm_win

    norm_sess = ka._normalize_session_spec(cleaned)
    if not norm_sess or norm_sess == "*":
        raise ValueError(f"invalid session target: {spec!r}")
    return "paused_sessions", norm_sess


@contextmanager
def _control_file_lock(
    control_path: Path, state_dir: Path | None
) -> Iterator[None]:
    lock_path = _control_lock_path(control_path, state_dir)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(lock_path.parent, 0o700)
    except OSError:
        pass
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass


def read_control_dict(control_path: Path) -> dict[str, object]:
    """Read raw control JSON dict, returning defaults if missing."""
    if not control_path.exists():
        return json.loads(json.dumps(DEFAULT_CONTROL_DATA))
    raw = control_path.read_text(encoding="utf-8")
    data: object = json.loads(raw)
    if not isinstance(data, dict):
        raise TypeError(f"control file root is not a JSON object: {control_path}")
    return data


def update_control_json(
    control_path: Path,
    state_dir: Path | None,
    mutator: Callable[[dict[str, object]], None],
) -> dict[str, object]:
    """Atomically read, mutate, and replace control JSON under an advisory lock."""
    control_path.parent.mkdir(parents=True, exist_ok=True)
    with _control_file_lock(control_path, state_dir):
        data = read_control_dict(control_path)
        mutator(data)
        tmp_path = control_path.with_name(
            f".{control_path.name}.tmp.{os.getpid()}"
        )
        payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        try:
            with open(tmp_path, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, control_path)
        except BaseException:
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass
            raise
        return data


def _normalize_str_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    result: list[str] = []
    seen: set[str] = set()
    for item in value:
        if isinstance(item, str) and item.strip():
            s = item.strip()
            if s not in seen:
                result.append(s)
                seen.add(s)
    return result


def _mutate_target_lists(
    data: dict[str, object],
    targets: list[str],
    mode: str,
) -> list[dict[str, str]]:
    """Apply `pause`, `resume`, or `toggle` across target pause lists."""
    changes: list[dict[str, str]] = []
    for raw_spec in targets:
        key, norm_val = classify_target_spec(raw_spec)
        items = _normalize_str_list(data.get(key))
        existed = norm_val in items
        if mode == "pause":
            if not existed:
                items.append(norm_val)
            action = "paused" if not existed else "already_paused"
        elif mode == "resume":
            if existed:
                items = [x for x in items if x != norm_val]
            action = "resumed" if existed else "already_resumed"
        else:
            if existed:
                items = [x for x in items if x != norm_val]
                action = "resumed"
            else:
                items.append(norm_val)
                action = "paused"
        data[key] = items
        changes.append({"target": norm_val, "field": key, "action": action})
    return changes


def _prune_log_if_needed(
    log_path: Path, max_bytes: int = MAX_LOG_BYTES
) -> None:
    """Remove oversized daemon logs and any legacy rotated backup files."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(log_path.parent, 0o700)
    except OSError:
        pass
    legacy_rotated = log_path.with_name(f"{log_path.name}.1")
    try:
        if legacy_rotated.exists():
            legacy_rotated.unlink()
    except OSError:
        pass
    try:
        if log_path.exists() and log_path.stat().st_size >= max_bytes:
            log_path.unlink()
    except OSError:
        pass


def _build_daemon_env() -> dict[str, str]:
    env = dict(os.environ)
    path_parts = [p for p in env.get("PATH", "").split(os.pathsep) if p]
    for extra in ("/opt/homebrew/bin", "/usr/local/bin"):
        if extra not in path_parts:
            path_parts.insert(0, extra)
    env["PATH"] = os.pathsep.join(path_parts)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _tail_lines(path: Path, count: int) -> list[str]:
    if not path.exists() or count <= 0:
        return []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return lines[-count:]


def _query_tmux_keepalive_state() -> str | None:
    tmux_bin = ka.resolve_tmux_bin()
    try:
        res = subprocess.run(
            [tmux_bin, "show-option", "-gqv", "@keepalive_state"],
            capture_output=True,
            text=True,
            check=False,
            timeout=2.0,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if res.returncode != 0:
        return None
    val = res.stdout.strip()
    return val or None


def _clear_tmux_keepalive_state() -> None:
    tmux_bin = ka.resolve_tmux_bin()
    try:
        subprocess.run(
            [tmux_bin, "set-option", "-gu", "@keepalive_state"],
            capture_output=True,
            text=True,
            check=False,
            timeout=2.0,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def _wait_for_tmux_ui_state(expected: str, timeout_sec: float) -> bool:
    deadline = time.monotonic() + max(0.0, timeout_sec)
    while time.monotonic() < deadline:
        if _query_tmux_keepalive_state() == expected:
            return True
        time.sleep(POLL_STEP_SEC)
    return _query_tmux_keepalive_state() == expected


def start_daemon(
    control_path: Path,
    state_dir: Path | None,
    lock_path: Path,
    log_path: Path,
) -> tuple[bool, int | None, str]:
    """Start detached daemon process and wait for lock acquisition."""
    _prune_log_if_needed(log_path)
    cmd = [
        sys.executable,
        "-u",
        str(DAEMON_SCRIPT_PATH),
        "--control",
        str(control_path.expanduser().resolve(strict=False)),
    ]
    if state_dir is not None:
        cmd.extend(["--state-dir", str(state_dir.expanduser().resolve(strict=False))])

    with open(log_path, "ab") as log_fh:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=log_fh,
            stderr=subprocess.STDOUT,
            env=_build_daemon_env(),
            start_new_session=True,
            close_fds=True,
        )

    deadline = time.monotonic() + START_TIMEOUT_SEC
    while time.monotonic() < deadline:
        exit_code = proc.poll()
        if exit_code is not None:
            owner_pid, _ = probe_lock_owner(lock_path)
            if exit_code == 2 and owner_pid is not None:
                return True, owner_pid, "already_running"
            tail = "\n".join(_tail_lines(log_path, 10))
            detail = f"daemon exited early with code {exit_code}"
            if tail:
                detail = f"{detail}\n{tail}"
            return False, None, detail

        owner_pid, _ = probe_lock_owner(lock_path)
        if owner_pid == proc.pid:
            return True, proc.pid, "started"
        time.sleep(POLL_STEP_SEC)

    if proc.poll() is None:
        return True, proc.pid, "started"
    tail = "\n".join(_tail_lines(log_path, 10))
    return False, None, tail or "daemon failed to acquire lock in time"


def stop_daemons(
    control_path: Path,
    lock_path: Path,
    *,
    force: bool = False,
) -> tuple[list[int], list[int]]:
    """Stop all running daemons targeting control_path."""
    pids, _ = find_matching_daemon_pids(control_path, lock_path)
    if not pids:
        return [], []

    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass

    deadline = time.monotonic() + STOP_TIMEOUT_SEC
    alive = list(pids)
    while alive and time.monotonic() < deadline:
        alive = [pid for pid in alive if _pid_alive(pid)]
        if alive:
            time.sleep(POLL_STEP_SEC)

    if alive and force:
        for pid in alive:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        kill_deadline = time.monotonic() + FORCE_KILL_TIMEOUT_SEC
        while alive and time.monotonic() < kill_deadline:
            alive = [pid for pid in alive if _pid_alive(pid)]
            if alive:
                time.sleep(POLL_STEP_SEC)
        if not alive and _is_default_control(control_path):
            _clear_tmux_keepalive_state()

    stopped = [pid for pid in pids if pid not in alive]
    return stopped, alive


def build_status_payload(
    control_path: Path,
    state_dir: Path | None,
) -> dict[str, object]:
    """Build structured status snapshot for `status` and `is-active`."""
    resolved_ctrl = control_path.expanduser().resolve(strict=False)
    lock_path = ka.lock_path_for_control(resolved_ctrl, state_dir=state_dir)
    log_path = ka.log_path_for_control(resolved_ctrl, state_dir=state_dir)
    pids, meta = find_matching_daemon_pids(resolved_ctrl, lock_path)
    running = bool(pids)

    cfg = ka.load_control_config(resolved_ctrl, _default_control_config())
    if not running:
        state = "stopped"
    elif cfg.paused:
        state = "paused"
    else:
        state = "active"

    matched_panes: list[dict[str, object]] = []
    all_panes, list_err = ka.list_all_panes()
    if not list_err:
        selected, _, _, _ = ka.select_target_panes(
            all_panes=all_panes,
            sessions=cfg.sessions,
            windows=cfg.windows,
            explicit_panes=cfg.panes,
        )
        for p in selected:
            matched_panes.append(
                {
                    "label": p.label,
                    "pane_id": p.pane_id,
                    "session": p.session,
                    "window": p.window,
                    "cmd": p.current_cmd,
                    "paused": cfg.is_pane_paused(
                        p.label, p.window, p.pane_id, session=p.session
                    ),
                }
            )

    tmux_state = (
        _query_tmux_keepalive_state()
        if _is_default_control(resolved_ctrl)
        else None
    )
    started_at = meta.get("started_at") if isinstance(meta.get("started_at"), str) else None

    return {
        "state": state,
        "running": running,
        "pids": pids,
        "started_at": started_at,
        "control_path": str(resolved_ctrl),
        "lock_path": str(lock_path),
        "log_path": str(log_path),
        "tmux_keepalive_state": tmux_state,
        "targets": {
            "sessions": list(cfg.sessions),
            "windows": list(cfg.windows),
            "panes": list(cfg.panes),
        },
        "paused": cfg.paused,
        "paused_sessions": list(cfg.paused_sessions),
        "paused_windows": list(cfg.paused_windows),
        "paused_panes": list(cfg.paused_panes),
        "check_interval_sec": cfg.check_interval_sec,
        "idle_threshold_sec": cfg.idle_threshold_sec,
        "interval_sec": cfg.interval_sec,
        "matched_panes": matched_panes,
        "tmux_error": list_err or None,
    }


def _emit(payload: dict[str, object], as_json: bool, message: str) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(message)


def _format_status(payload: dict[str, object]) -> str:
    state = str(payload["state"]).upper()
    pids = payload["pids"]
    pid_text = ",".join(str(p) for p in pids) if isinstance(pids, list) and pids else "-"
    targets = payload["targets"]
    target_parts: list[str] = []
    if isinstance(targets, dict):
        for key in ("sessions", "windows", "panes"):
            vals = targets.get(key)
            if isinstance(vals, list) and vals:
                target_parts.append(f"{key}={','.join(str(v) for v in vals)}")
    target_str = " ".join(target_parts) or "none"

    lines = [
        f"state: {state} (pids={pid_text})",
        f"targets: {target_str}",
        (
            f"intervals: check={payload['check_interval_sec']}s "
            f"idle={payload['idle_threshold_sec']}s send={payload['interval_sec']}s"
        ),
    ]
    if payload.get("started_at"):
        lines.append(f"started_at: {payload['started_at']}")
    if payload.get("tmux_keepalive_state") is not None:
        lines.append(f"tmux @keepalive_state: {payload['tmux_keepalive_state']}")

    pause_parts: list[str] = []
    if payload.get("paused"):
        pause_parts.append("global=true")
    for key in ("paused_sessions", "paused_windows", "paused_panes"):
        vals = payload.get(key)
        if isinstance(vals, list) and vals:
            pause_parts.append(f"{key}={','.join(str(v) for v in vals)}")
    if pause_parts:
        lines.append(f"paused: {' '.join(pause_parts)}")

    matched = payload.get("matched_panes")
    if isinstance(matched, list) and matched:
        pane_items: list[str] = []
        for item in matched:
            if isinstance(item, dict):
                flag = " [paused]" if item.get("paused") else ""
                pane_items.append(
                    f"{item.get('label')} ({item.get('pane_id')}, cmd={item.get('cmd')}){flag}"
                )
        lines.append(f"matched panes ({len(pane_items)}): " + ", ".join(pane_items))
    elif payload.get("tmux_error"):
        lines.append(f"matched panes: unavailable ({payload['tmux_error']})")
    else:
        lines.append("matched panes (0): none")

    lines.append(f"control: {payload['control_path']}")
    lines.append(f"log: {payload['log_path']}")
    return "\n".join(lines)


def _cmd_on(
    control_path: Path, state_dir: Path | None, as_json: bool
) -> int:
    resolved_ctrl = control_path.expanduser().resolve(strict=False)
    lock_path = ka.lock_path_for_control(resolved_ctrl, state_dir=state_dir)
    log_path = ka.log_path_for_control(resolved_ctrl, state_dir=state_dir)

    cfg = ka.load_control_config(resolved_ctrl, _default_control_config())
    unpaused = False
    if cfg.paused or not resolved_ctrl.exists():
        def _unpause(data: dict[str, object]) -> None:
            data["paused"] = False

        update_control_json(resolved_ctrl, state_dir, _unpause)
        unpaused = cfg.paused

    pids, _ = find_matching_daemon_pids(resolved_ctrl, lock_path)
    if pids:
        if unpaused and _is_default_control(resolved_ctrl):
            _wait_for_tmux_ui_state("active", UI_WAIT_TIMEOUT_SEC)
        action = "resumed" if unpaused else "already_active"
        msg = (
            f"keepalive ACTIVE (pid={pids[0]}, {action})"
        )
        _emit(
            {
                "ok": True,
                "action": action,
                "state": "active",
                "pids": pids,
                "log_path": str(log_path),
            },
            as_json,
            msg,
        )
        return EXIT_OK

    ok, pid, detail = start_daemon(resolved_ctrl, state_dir, lock_path, log_path)
    if not ok:
        payload = {"ok": False, "action": "start_failed", "state": "stopped", "error": detail}
        _emit(payload, as_json, f"ERROR: failed to start keepalive daemon: {detail}")
        return EXIT_ERROR

    if _is_default_control(resolved_ctrl):
        _wait_for_tmux_ui_state("active", UI_WAIT_TIMEOUT_SEC)

    _emit(
        {
            "ok": True,
            "action": detail,
            "state": "active",
            "pids": [pid] if pid is not None else [],
            "log_path": str(log_path),
        },
        as_json,
        f"keepalive ACTIVE (pid={pid}, {detail}, log={log_path})",
    )
    return EXIT_OK


def _cmd_off(
    control_path: Path, state_dir: Path | None, as_json: bool, force: bool
) -> int:
    resolved_ctrl = control_path.expanduser().resolve(strict=False)
    lock_path = ka.lock_path_for_control(resolved_ctrl, state_dir=state_dir)
    stopped, remaining = stop_daemons(resolved_ctrl, lock_path, force=force)
    if remaining:
        _emit(
            {
                "ok": False,
                "action": "stop_failed",
                "state": "active",
                "stopped_pids": stopped,
                "remaining_pids": remaining,
            },
            as_json,
            f"ERROR: failed to stop keepalive daemon pid(s): {remaining} (try --force)",
        )
        return EXIT_ERROR

    if not stopped:
        _emit(
            {"ok": True, "action": "already_stopped", "state": "stopped", "stopped_pids": []},
            as_json,
            "keepalive STOPPED (already stopped)",
        )
        return EXIT_OK

    _emit(
        {"ok": True, "action": "stopped", "state": "stopped", "stopped_pids": stopped},
        as_json,
        f"keepalive STOPPED (stopped pid={','.join(str(p) for p in stopped)})",
    )
    return EXIT_OK


def _cmd_restart(
    control_path: Path,
    state_dir: Path | None,
    as_json: bool,
    keep_paused: bool,
    force: bool,
) -> int:
    resolved_ctrl = control_path.expanduser().resolve(strict=False)
    lock_path = ka.lock_path_for_control(resolved_ctrl, state_dir=state_dir)
    log_path = ka.log_path_for_control(resolved_ctrl, state_dir=state_dir)

    stopped, remaining = stop_daemons(resolved_ctrl, lock_path, force=force)
    if remaining:
        _emit(
            {
                "ok": False,
                "action": "restart_failed",
                "remaining_pids": remaining,
            },
            as_json,
            f"ERROR: failed to stop existing daemon pid(s): {remaining}",
        )
        return EXIT_ERROR

    if not keep_paused:
        def _unpause(data: dict[str, object]) -> None:
            data["paused"] = False

        update_control_json(resolved_ctrl, state_dir, _unpause)

    ok, pid, detail = start_daemon(resolved_ctrl, state_dir, lock_path, log_path)
    if not ok:
        _emit(
            {"ok": False, "action": "restart_failed", "error": detail},
            as_json,
            f"ERROR: failed to start keepalive daemon: {detail}",
        )
        return EXIT_ERROR

    cfg = ka.load_control_config(resolved_ctrl, _default_control_config())
    final_state = "paused" if cfg.paused else "active"
    if _is_default_control(resolved_ctrl):
        _wait_for_tmux_ui_state(final_state, UI_WAIT_TIMEOUT_SEC)

    _emit(
        {
            "ok": True,
            "action": "restarted",
            "state": final_state,
            "stopped_pids": stopped,
            "pids": [pid] if pid is not None else [],
            "log_path": str(log_path),
        },
        as_json,
        f"keepalive {final_state.upper()} (restarted, pid={pid}, log={log_path})",
    )
    return EXIT_OK


def _cmd_toggle(
    control_path: Path,
    state_dir: Path | None,
    targets: list[str],
    as_json: bool,
    force: bool,
) -> int:
    resolved_ctrl = control_path.expanduser().resolve(strict=False)
    lock_path = ka.lock_path_for_control(resolved_ctrl, state_dir=state_dir)

    if targets:
        try:
            changes_box: list[dict[str, str]] = []

            def _apply(data: dict[str, object]) -> None:
                changes_box.extend(_mutate_target_lists(data, targets, "toggle"))

            update_control_json(resolved_ctrl, state_dir, _apply)
        except ValueError as exc:
            _emit(
                {"ok": False, "error": str(exc)},
                as_json,
                f"ERROR: {exc}",
            )
            return EXIT_ERROR

        pids, _ = find_matching_daemon_pids(resolved_ctrl, lock_path)
        if not pids:
            print("WARN: daemon is currently stopped; change saved to control file", file=sys.stderr)
        msg_parts = [f"{c['target']}->{c['action']} ({c['field']})" for c in changes_box]
        _emit(
            {
                "ok": True,
                "action": "toggled_targets",
                "running": bool(pids),
                "changes": changes_box,
            },
            as_json,
            "keepalive updated: " + ", ".join(msg_parts),
        )
        return EXIT_OK

    pids, _ = find_matching_daemon_pids(resolved_ctrl, lock_path)
    cfg = ka.load_control_config(resolved_ctrl, _default_control_config())
    if not pids:
        return _cmd_on(resolved_ctrl, state_dir, as_json)
    if cfg.paused:
        return _cmd_on(resolved_ctrl, state_dir, as_json)
    return _cmd_off(resolved_ctrl, state_dir, as_json, force=force)


def _cmd_pause(
    control_path: Path,
    state_dir: Path | None,
    targets: list[str],
    as_json: bool,
) -> int:
    resolved_ctrl = control_path.expanduser().resolve(strict=False)
    lock_path = ka.lock_path_for_control(resolved_ctrl, state_dir=state_dir)

    if targets:
        try:
            changes_box: list[dict[str, str]] = []

            def _apply(data: dict[str, object]) -> None:
                changes_box.extend(_mutate_target_lists(data, targets, "pause"))

            update_control_json(resolved_ctrl, state_dir, _apply)
        except ValueError as exc:
            _emit({"ok": False, "error": str(exc)}, as_json, f"ERROR: {exc}")
            return EXIT_ERROR

        pids, _ = find_matching_daemon_pids(resolved_ctrl, lock_path)
        if not pids:
            print("WARN: daemon is currently stopped; pause saved to control file", file=sys.stderr)
        msg_parts = [f"{c['target']}->{c['action']} ({c['field']})" for c in changes_box]
        _emit(
            {"ok": True, "action": "paused_targets", "running": bool(pids), "changes": changes_box},
            as_json,
            "keepalive paused: " + ", ".join(msg_parts),
        )
        return EXIT_OK

    def _pause_all(data: dict[str, object]) -> None:
        data["paused"] = True

    update_control_json(resolved_ctrl, state_dir, _pause_all)
    pids, _ = find_matching_daemon_pids(resolved_ctrl, lock_path)
    if not pids:
        print("WARN: daemon is currently stopped; paused=true saved to control file", file=sys.stderr)
    elif _is_default_control(resolved_ctrl):
        _wait_for_tmux_ui_state("paused", UI_WAIT_TIMEOUT_SEC)
    state = "paused" if pids else "stopped"
    _emit(
        {"ok": True, "action": "paused", "state": state, "running": bool(pids), "pids": pids},
        as_json,
        f"keepalive PAUSED ({'all panes' if pids else 'saved; daemon stopped'})",
    )
    return EXIT_OK


def _cmd_resume(
    control_path: Path,
    state_dir: Path | None,
    targets: list[str],
    clear_all: bool,
    as_json: bool,
) -> int:
    resolved_ctrl = control_path.expanduser().resolve(strict=False)
    lock_path = ka.lock_path_for_control(resolved_ctrl, state_dir=state_dir)

    if targets:
        try:
            changes_box: list[dict[str, str]] = []

            def _apply(data: dict[str, object]) -> None:
                changes_box.extend(_mutate_target_lists(data, targets, "resume"))

            update_control_json(resolved_ctrl, state_dir, _apply)
        except ValueError as exc:
            _emit({"ok": False, "error": str(exc)}, as_json, f"ERROR: {exc}")
            return EXIT_ERROR

        pids, _ = find_matching_daemon_pids(resolved_ctrl, lock_path)
        if not pids:
            print("WARN: daemon is currently stopped; resume saved to control file", file=sys.stderr)
        msg_parts = [f"{c['target']}->{c['action']} ({c['field']})" for c in changes_box]
        _emit(
            {"ok": True, "action": "resumed_targets", "running": bool(pids), "changes": changes_box},
            as_json,
            "keepalive resumed: " + ", ".join(msg_parts),
        )
        return EXIT_OK

    def _resume_all(data: dict[str, object]) -> None:
        data["paused"] = False
        if clear_all:
            data["paused_sessions"] = []
            data["paused_windows"] = []
            data["paused_panes"] = []

    update_control_json(resolved_ctrl, state_dir, _resume_all)
    pids, _ = find_matching_daemon_pids(resolved_ctrl, lock_path)
    if not pids:
        print("WARN: daemon is currently stopped; paused=false saved to control file", file=sys.stderr)
    elif _is_default_control(resolved_ctrl):
        _wait_for_tmux_ui_state("active", UI_WAIT_TIMEOUT_SEC)
    state = "active" if pids else "stopped"
    suffix = " (cleared target pause lists)" if clear_all else ""
    _emit(
        {"ok": True, "action": "resumed", "state": state, "running": bool(pids), "pids": pids},
        as_json,
        f"keepalive {'RESUMED' if pids else 'STOPPED (paused=false saved)'}{suffix}",
    )
    return EXIT_OK


def _cmd_logs(
    control_path: Path,
    state_dir: Path | None,
    lines: int,
    follow: bool,
) -> int:
    resolved_ctrl = control_path.expanduser().resolve(strict=False)
    log_path = ka.log_path_for_control(resolved_ctrl, state_dir=state_dir)
    if not log_path.exists():
        print(f"log file not found: {log_path}", file=sys.stderr)
        return EXIT_ERROR
    if follow:
        os.execvp("tail", ["tail", "-n", str(max(0, lines)), "-F", str(log_path)])
    for line in _tail_lines(log_path, lines):
        print(line)
    return EXIT_OK


def _inject_default_subcommand(argv: list[str]) -> list[str]:
    if not argv:
        return ["toggle"]
    idx = 0
    while idx < len(argv):
        tok = argv[idx]
        if tok in ("-h", "--help"):
            return argv
        if tok in GLOBAL_VALUE_FLAGS:
            idx += 2
            continue
        if tok.startswith(("--control=", "--state-dir=")):
            idx += 1
            continue
        if tok in KNOWN_SUBCOMMANDS:
            return argv
        break
    return ["toggle", *argv]


def build_arg_parser() -> argparse.ArgumentParser:
    """Build CLI argument parser with global flags accepted anywhere."""
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--control",
        type=Path,
        default=argparse.SUPPRESS,
        help="Path to tmux_keepalive_control.json (default: sibling of daemon script)",
    )
    common.add_argument(
        "--state-dir",
        type=Path,
        default=argparse.SUPPRESS,
        help="Directory for daemon lock/log state (default: XDG_STATE_HOME/tmux/keepalive)",
    )

    parser = argparse.ArgumentParser(
        prog="tmux-keepalive",
        description="Toggle and manage the tmux SSH keepalive daemon (default: toggle).",
        parents=[common],
    )
    sub = parser.add_subparsers(dest="command")

    p_toggle = sub.add_parser(
        "toggle",
        help="Toggle daemon (or pause/resume specific targets).",
        parents=[common],
    )
    p_toggle.add_argument("targets", nargs="*", help="Optional session/window/pane targets")
    p_toggle.add_argument("--json", action="store_true", help="Output JSON")
    p_toggle.add_argument("--force", action="store_true", help="Force SIGKILL if SIGTERM hangs")

    for name in ("on", "start"):
        p_on = sub.add_parser(
            name,
            help="Ensure keepalive is active (unpause and start daemon).",
            parents=[common],
        )
        p_on.add_argument("--json", action="store_true", help="Output JSON")

    for name in ("off", "stop"):
        p_off = sub.add_parser(
            name,
            help="Stop running keepalive daemon.",
            parents=[common],
        )
        p_off.add_argument("--json", action="store_true", help="Output JSON")
        p_off.add_argument("--force", action="store_true", help="Force SIGKILL if SIGTERM hangs")

    p_restart = sub.add_parser(
        "restart",
        help="Restart keepalive daemon.",
        parents=[common],
    )
    p_restart.add_argument("--json", action="store_true", help="Output JSON")
    p_restart.add_argument("--keep-paused", action="store_true", help="Keep paused flag as-is")
    p_restart.add_argument("--force", action="store_true", help="Force SIGKILL if SIGTERM hangs")

    p_pause = sub.add_parser(
        "pause",
        help="Pause globally or for specific targets.",
        parents=[common],
    )
    p_pause.add_argument("targets", nargs="*", help="Optional session/window/pane targets")
    p_pause.add_argument("--json", action="store_true", help="Output JSON")

    p_resume = sub.add_parser(
        "resume",
        help="Resume globally or for specific targets.",
        parents=[common],
    )
    p_resume.add_argument("targets", nargs="*", help="Optional session/window/pane targets")
    p_resume.add_argument("--all", action="store_true", help="Also clear target pause lists")
    p_resume.add_argument("--json", action="store_true", help="Output JSON")

    p_status = sub.add_parser(
        "status",
        help="Show daemon status and matched tmux panes.",
        parents=[common],
    )
    p_status.add_argument("--json", action="store_true", help="Output JSON")

    p_active = sub.add_parser(
        "is-active",
        help="Exit 0 if active, 2 if paused, 3 if stopped.",
        parents=[common],
    )
    p_active.add_argument("-q", "--quiet", action="store_true", help="Suppress output")

    p_logs = sub.add_parser(
        "logs",
        help="Show daemon log output.",
        parents=[common],
    )
    p_logs.add_argument("-n", "--lines", type=int, default=40, help="Number of lines (default: 40)")
    p_logs.add_argument("-f", "--follow", action="store_true", help="Follow log output")

    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    effective_argv = _inject_default_subcommand(raw_argv)
    parser = build_arg_parser()
    args = parser.parse_args(effective_argv)

    control_path: Path = getattr(args, "control", ka.DEFAULT_CONTROL_PATH)
    state_dir: Path | None = getattr(args, "state_dir", None)
    command: str = args.command or "toggle"

    if command == "toggle":
        return _cmd_toggle(
            control_path, state_dir, list(args.targets), bool(args.json), bool(args.force)
        )
    if command in ("on", "start"):
        return _cmd_on(control_path, state_dir, bool(args.json))
    if command in ("off", "stop"):
        return _cmd_off(control_path, state_dir, bool(args.json), bool(args.force))
    if command == "restart":
        return _cmd_restart(
            control_path,
            state_dir,
            bool(args.json),
            bool(args.keep_paused),
            bool(args.force),
        )
    if command == "pause":
        return _cmd_pause(control_path, state_dir, list(args.targets), bool(args.json))
    if command == "resume":
        return _cmd_resume(
            control_path,
            state_dir,
            list(args.targets),
            bool(args.all),
            bool(args.json),
        )
    if command == "status":
        payload = build_status_payload(control_path, state_dir)
        _emit(payload, bool(args.json), _format_status(payload))
        return EXIT_OK
    if command == "is-active":
        payload = build_status_payload(control_path, state_dir)
        state = str(payload["state"])
        if not args.quiet:
            print(state)
        if state == "active":
            return EXIT_OK
        if state == "paused":
            return EXIT_PAUSED
        return EXIT_STOPPED
    if command == "logs":
        return _cmd_logs(control_path, state_dir, int(args.lines), bool(args.follow))

    parser.error(f"unknown command: {command}")
    return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
