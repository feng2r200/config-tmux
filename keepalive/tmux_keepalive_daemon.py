#!/usr/bin/env python3
"""Unified tmux SSH keepalive daemon using C-e and activity-aware idle gating."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from types import FrameType
from typing import Literal

REMOTE_PROMPT_RE: re.Pattern[str] = re.compile(
    r"^(?:\([^()\n]+\)\s*)?"
    r"(?:"
    r"[A-Za-z_][A-Za-z0-9._-]*@[A-Za-z0-9._-]+:[^\s$#\n][^$#\n]*[$#]"
    r"|"
    r"\[[A-Za-z_][A-Za-z0-9._-]*@[A-Za-z0-9._-]+\s+[^\]$#\n]+\][$#]"
    r")\s*$"
)
DISCONN_RE: re.Pattern[str] = re.compile(
    r"(Connection to .* closed|closed by remote host|Waiting input timeout|Password:|2nd Password:|请选择目标资产|^❯\s*$)",
    re.MULTILINE,
)
POLL_STEP_SEC: float = 2.0
TMUX_FALLBACK_PATHS: tuple[str, ...] = (
    "/opt/homebrew/bin/tmux",
    "/usr/local/bin/tmux",
)
DEFAULT_CONTROL_PATH: Path = Path(__file__).resolve().with_name(
    "tmux_keepalive_control.json"
)

PaneStatus = Literal["idle_remote", "busy", "disconnected", "error"]
PaneAction = Literal[
    "send",
    "paused",
    "disconnected",
    "busy",
    "error",
    "active_changed",
    "idle_waiting",
    "cooldown",
]


@dataclass(frozen=True)
class TargetPane:
    """Live tmux pane discovered via list-panes."""

    pane_id: str
    label: str
    session: str
    window: str
    current_cmd: str


@dataclass(frozen=True)
class ControlConfig:
    """Hot-reloaded keepalive control configuration."""

    paused: bool
    paused_sessions: tuple[str, ...]
    paused_windows: tuple[str, ...]
    paused_panes: tuple[str, ...]
    sessions: tuple[str, ...]
    windows: tuple[str, ...]
    panes: tuple[str, ...]
    check_interval_sec: int
    idle_threshold_sec: int
    interval_sec: int
    pane_intervals: tuple[tuple[str, int], ...]
    pane_idle_thresholds: tuple[tuple[str, int], ...]

    def interval_for(
        self,
        pane_label: str,
        window: str = "",
        pane_id: str = "",
        session: str = "",
    ) -> int:
        """Return configured send interval in seconds for the given pane."""
        lookup = dict(self.pane_intervals)
        for key in (pane_label, pane_id, window, session):
            if key and key in lookup:
                return lookup[key]
        return self.interval_sec

    def idle_threshold_for(
        self,
        pane_label: str,
        window: str = "",
        pane_id: str = "",
        session: str = "",
    ) -> int:
        """Return configured idle threshold in seconds for the given pane."""
        lookup = dict(self.pane_idle_thresholds)
        for key in (pane_label, pane_id, window, session):
            if key and key in lookup:
                return lookup[key]
        return self.idle_threshold_sec

    def is_pane_paused(
        self,
        pane_label: str,
        window: str,
        pane_id: str,
        session: str = "",
    ) -> bool:
        """Return True if the pane, its window, or its session is paused."""
        return (
            (bool(session) and session in self.paused_sessions)
            or (bool(session) and session in self.paused_windows)
            or (bool(session) and session in self.paused_panes)
            or window in self.paused_windows
            or window in self.paused_panes
            or pane_label in self.paused_panes
            or pane_id in self.paused_panes
        )


@dataclass(frozen=True)
class PaneInspection:
    """Result of inspecting a single tmux pane."""

    status: PaneStatus
    current_cmd: str
    last_line: str
    detail: str
    screen_hash: str


@dataclass
class PaneRuntimeState:
    """Mutable per-pane runtime state for activity tracking and cooldowns."""

    last_screen_hash: str = ""
    last_activity_mono: float = 0.0
    last_send_mono: float = 0.0
    last_logged_action: str = ""
    last_label: str = ""


@dataclass
class LoopState:
    """Mutable daemon loop state keyed by immutable tmux pane_id."""

    pane_states: dict[str, PaneRuntimeState] = field(default_factory=dict)
    missing_sessions: set[str] = field(default_factory=set)
    missing_windows: set[str] = field(default_factory=set)
    missing_panes: set[str] = field(default_factory=set)
    last_list_error: str = ""
    last_global_ui_state: str | None = None
    pane_ui_states: dict[str, str] = field(default_factory=dict)


UI_OPTION_TIMEOUT_SEC: float = 2.0


def format_ts() -> str:
    """Return local HH:MM:SS timestamp string."""
    return time.strftime("%H:%M:%S")


def resolve_tmux_bin() -> str:
    """Resolve the tmux executable path with Homebrew fallbacks."""
    found = shutil.which("tmux")
    if found:
        return found
    for candidate in TMUX_FALLBACK_PATHS:
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return "tmux"


def _normalize_session_spec(spec: str) -> str:
    """Normalize session target string (for example, `deploy:*.*` -> `deploy`)."""
    cleaned = spec.strip()
    for suffix in (":*.*", ":*", ":"):
        if cleaned.endswith(suffix):
            cleaned = cleaned[: -len(suffix)].strip()
            break
    return cleaned


def _normalize_window_spec(spec: str) -> str:
    """Normalize window target string (for example, `deploy:1.*` -> `deploy:1`)."""
    cleaned = spec.strip()
    if cleaned.endswith(".*"):
        cleaned = cleaned[:-2].strip()
    return cleaned


def _normalize_override_key(spec: str) -> str:
    """Normalize session, window, or pane override key."""
    cleaned = spec.strip()
    if cleaned.endswith((":*.*", ":*", ":")):
        return _normalize_session_spec(cleaned)
    return _normalize_window_spec(cleaned)


def _parse_bool(value: object, default: bool) -> bool:
    """Narrow an object to bool or return default."""
    return value if isinstance(value, bool) else default


def _parse_int(value: object, default: int) -> int:
    """Narrow an object to int (excluding bool) or return default."""
    if isinstance(value, bool):
        return default
    return value if isinstance(value, int) else default


def _parse_str_tuple(value: object, default: tuple[str, ...]) -> tuple[str, ...]:
    """Narrow a JSON list object to a tuple of non-empty strings."""
    if not isinstance(value, list):
        return default
    items: list[str] = []
    for item in value:
        if isinstance(item, str) and item.strip():
            items.append(item.strip())
    return tuple(items)


def _parse_session_tuple(
    value: object, default: tuple[str, ...]
) -> tuple[str, ...]:
    """Narrow a JSON list object to normalized, deduplicated session specs."""
    if not isinstance(value, list):
        return default
    seen: set[str] = set()
    items: list[str] = []
    for item in value:
        if isinstance(item, str):
            norm = _normalize_session_spec(item)
            if norm and norm not in seen:
                seen.add(norm)
                items.append(norm)
    return tuple(items)


def _parse_window_tuple(
    value: object, default: tuple[str, ...]
) -> tuple[str, ...]:
    """Narrow a JSON list object to normalized, deduplicated window specs."""
    if not isinstance(value, list):
        return default
    seen: set[str] = set()
    items: list[str] = []
    for item in value:
        if isinstance(item, str):
            norm = _normalize_window_spec(item)
            if norm and norm not in seen:
                seen.add(norm)
                items.append(norm)
    return tuple(items)


def _parse_pane_ints(
    value: object,
    default: tuple[tuple[str, int], ...],
    min_value: int,
) -> tuple[tuple[str, int], ...]:
    """Narrow a JSON object into sorted `(target, int)` pairs clamped by min_value."""
    if not isinstance(value, dict):
        return default
    pairs: list[tuple[str, int]] = []
    for key, raw_val in value.items():
        if (
            isinstance(key, str)
            and key.strip()
            and not isinstance(raw_val, bool)
            and isinstance(raw_val, int)
        ):
            norm_key = _normalize_override_key(key)
            pairs.append((norm_key, max(min_value, raw_val)))
    pairs.sort(key=lambda item: item[0])
    return tuple(pairs)


def load_control_config(path: Path, fallback: ControlConfig) -> ControlConfig:
    """Load and validate control JSON, returning fallback on transient errors.

    Args:
        path: Path to the JSON control file.
        fallback: Previously valid config returned if reading or parsing fails.

    Returns:
        Validated ControlConfig instance.
    """
    try:
        raw_text = path.read_text(encoding="utf-8")
        raw_obj: object = json.loads(raw_text)
    except (OSError, json.JSONDecodeError) as exc:
        print(
            f"[{format_ts()}] WARN: failed to reload control {path}: {exc}",
            flush=True,
        )
        return fallback

    if not isinstance(raw_obj, dict):
        print(
            f"[{format_ts()}] WARN: control {path} root is not a JSON object",
            flush=True,
        )
        return fallback

    paused = _parse_bool(raw_obj.get("paused"), fallback.paused)
    paused_sessions = _parse_session_tuple(
        raw_obj.get("paused_sessions"), fallback.paused_sessions
    )
    paused_windows = _parse_window_tuple(
        raw_obj.get("paused_windows"), fallback.paused_windows
    )
    paused_panes = _parse_str_tuple(
        raw_obj.get("paused_panes"), fallback.paused_panes
    )

    has_sessions_key = "sessions" in raw_obj
    has_windows_key = "windows" in raw_obj
    has_panes_key = "panes" in raw_obj
    parsed_sessions = (
        _parse_session_tuple(raw_obj.get("sessions"), fallback.sessions)
        if has_sessions_key
        else ()
    )
    parsed_windows = (
        _parse_window_tuple(raw_obj.get("windows"), fallback.windows)
        if has_windows_key
        else ()
    )
    parsed_panes = (
        _parse_str_tuple(raw_obj.get("panes"), fallback.panes)
        if has_panes_key
        else ()
    )

    any_explicit_nonempty = bool(
        (has_sessions_key and parsed_sessions)
        or (has_windows_key and parsed_windows)
        or (has_panes_key and parsed_panes)
    )

    if has_sessions_key:
        sessions = parsed_sessions
    else:
        sessions = () if any_explicit_nonempty else fallback.sessions

    if has_windows_key:
        windows = parsed_windows
    else:
        windows = () if any_explicit_nonempty else fallback.windows

    if has_panes_key:
        panes = parsed_panes
    else:
        panes = () if any_explicit_nonempty else fallback.panes

    if not sessions and not windows and not panes:
        sessions = fallback.sessions
        windows = fallback.windows
        panes = fallback.panes

    check_interval_sec = max(
        5, _parse_int(raw_obj.get("check_interval_sec"), fallback.check_interval_sec)
    )
    idle_threshold_sec = max(
        0, _parse_int(raw_obj.get("idle_threshold_sec"), fallback.idle_threshold_sec)
    )
    interval_sec = max(
        5, _parse_int(raw_obj.get("interval_sec"), fallback.interval_sec)
    )
    pane_intervals = _parse_pane_ints(
        raw_obj.get("pane_intervals"), fallback.pane_intervals, min_value=5
    )
    pane_idle_thresholds = _parse_pane_ints(
        raw_obj.get("pane_idle_thresholds"),
        fallback.pane_idle_thresholds,
        min_value=0,
    )

    return ControlConfig(
        paused=paused,
        paused_sessions=paused_sessions,
        paused_windows=paused_windows,
        paused_panes=paused_panes,
        sessions=sessions,
        windows=windows,
        panes=panes,
        check_interval_sec=check_interval_sec,
        idle_threshold_sec=idle_threshold_sec,
        interval_sec=interval_sec,
        pane_intervals=pane_intervals,
        pane_idle_thresholds=pane_idle_thresholds,
    )


def compute_screen_hash(capture_stdout: str) -> str:
    """Return a short deterministic SHA-256 digest of captured pane text."""
    return hashlib.sha256(capture_stdout.encode("utf-8")).hexdigest()[:12]


def list_all_panes() -> tuple[list[TargetPane], str]:
    """List all live tmux panes across all sessions in one command.

    Returns:
        Tuple `(panes, error_detail)`. `error_detail` is empty on success.
    """
    tmux_bin = resolve_tmux_bin()
    fmt = (
        "#{session_name}\t"
        "#{session_name}:#{window_index}\t"
        "#{session_name}:#{window_index}.#{pane_index}\t"
        "#{pane_id}\t"
        "#{pane_current_command}"
    )
    try:
        res = subprocess.run(
            [tmux_bin, "list-panes", "-a", "-F", fmt],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        return [], f"list-panes exec error: {exc}"

    if res.returncode != 0:
        return [], res.stderr.strip() or f"list-panes rc={res.returncode}"

    panes: list[TargetPane] = []
    for raw_line in res.stdout.splitlines():
        parts = raw_line.split("\t")
        if len(parts) != 5:
            continue
        session, window, label, pane_id, current_cmd = (p.strip() for p in parts)
        if not pane_id or not session or not window or not label:
            continue
        panes.append(
            TargetPane(
                pane_id=pane_id,
                label=label,
                session=session,
                window=window,
                current_cmd=current_cmd,
            )
        )
    return panes, ""


def select_target_panes(
    all_panes: list[TargetPane],
    sessions: tuple[str, ...],
    windows: tuple[str, ...],
    explicit_panes: tuple[str, ...],
) -> tuple[list[TargetPane], list[str], list[str], list[str]]:
    """Select target panes matching configured sessions, windows, or explicit panes.

    Session and window matching are strictly exact, never prefix.
    Results are deduplicated by `pane_id` while preserving tmux ordering.

    Returns:
        Tuple `(selected, missing_sessions, missing_windows, missing_explicit_panes)`.
    """
    norm_sessions = [
        _normalize_session_spec(s) for s in sessions if _normalize_session_spec(s)
    ]
    norm_windows = [
        _normalize_window_spec(w) for w in windows if _normalize_window_spec(w)
    ]
    session_set = set(norm_sessions)
    window_set = set(norm_windows)
    explicit_set = set(explicit_panes)

    selected: list[TargetPane] = []
    seen_ids: set[str] = set()
    matched_sessions: set[str] = set()
    matched_windows: set[str] = set()
    matched_explicit: set[str] = set()

    for pane in all_panes:
        in_session = pane.session in session_set
        if in_session:
            matched_sessions.add(pane.session)

        in_window = pane.window in window_set
        if in_window:
            matched_windows.add(pane.window)

        hit_label = pane.label in explicit_set
        hit_id = pane.pane_id in explicit_set
        if hit_label:
            matched_explicit.add(pane.label)
        if hit_id:
            matched_explicit.add(pane.pane_id)

        if (
            in_session or in_window or hit_label or hit_id
        ) and pane.pane_id not in seen_ids:
            seen_ids.add(pane.pane_id)
            selected.append(pane)

    missing_sessions = [s for s in norm_sessions if s not in matched_sessions]
    missing_windows = [w for w in norm_windows if w not in matched_windows]
    missing_explicit = [p for p in explicit_panes if p not in matched_explicit]
    return selected, missing_sessions, missing_windows, missing_explicit


def classify_pane(
    current_cmd: str, capture_stdout: str, require_ssh_cmd: bool = True
) -> PaneInspection:
    """Classify a tmux pane state from its foreground command and captured tail.

    Args:
        current_cmd: Value of tmux `#{pane_current_command}`.
        capture_stdout: Captured lines from `tmux capture-pane -p`.
        require_ssh_cmd: Whether `current_cmd` must equal `"ssh"` to be remote idle.

    Returns:
        PaneInspection describing the inferred state and screen hash.
    """
    cmd_clean = current_cmd.strip()
    screen_hash = compute_screen_hash(capture_stdout)
    lines = [line.rstrip() for line in capture_stdout.splitlines() if line.strip()]
    tail = "\n".join(lines[-6:]) if lines else ""
    last = lines[-1] if lines else ""

    if require_ssh_cmd and cmd_clean != "ssh":
        return PaneInspection(
            status="disconnected",
            current_cmd=cmd_clean,
            last_line=last,
            detail=f"cmd={cmd_clean}",
            screen_hash=screen_hash,
        )

    if REMOTE_PROMPT_RE.search(last):
        return PaneInspection(
            status="idle_remote",
            current_cmd=cmd_clean,
            last_line=last,
            detail="remote_prompt",
            screen_hash=screen_hash,
        )

    if DISCONN_RE.search(tail):
        return PaneInspection(
            status="disconnected",
            current_cmd=cmd_clean,
            last_line=last,
            detail="disconnect_marker",
            screen_hash=screen_hash,
        )

    return PaneInspection(
        status="busy",
        current_cmd=cmd_clean,
        last_line=last,
        detail="active_output_or_input",
        screen_hash=screen_hash,
    )


def inspect_pane_by_target(
    pane_target: str,
    current_cmd: str | None = None,
    require_ssh_cmd: bool = True,
) -> PaneInspection:
    """Inspect a live tmux pane via tmux capture-pane (and optional display-message).

    Args:
        pane_target: Immutable tmux pane ID (for example, `%0`) or pane target.
        current_cmd: Pre-fetched `#{pane_current_command}` when already available.
        require_ssh_cmd: Whether `pane_current_command` must equal `"ssh"`.

    Returns:
        PaneInspection with status `"error"` if tmux fails.
    """
    tmux_bin = resolve_tmux_bin()
    resolved_cmd = current_cmd
    if resolved_cmd is None:
        try:
            cmd_res = subprocess.run(
                [
                    tmux_bin,
                    "display-message",
                    "-p",
                    "-t",
                    pane_target,
                    "#{pane_current_command}",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
        except OSError as exc:
            return PaneInspection(
                status="error",
                current_cmd="",
                last_line="",
                detail=f"display-message exec error: {exc}",
                screen_hash="",
            )
        if cmd_res.returncode != 0:
            return PaneInspection(
                status="error",
                current_cmd="",
                last_line="",
                detail=cmd_res.stderr.strip()
                or f"display-message rc={cmd_res.returncode}",
                screen_hash="",
            )
        resolved_cmd = cmd_res.stdout

    try:
        cap_res = subprocess.run(
            [tmux_bin, "capture-pane", "-p", "-t", pane_target, "-S", "-30"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        return PaneInspection(
            status="error",
            current_cmd=resolved_cmd.strip(),
            last_line="",
            detail=f"capture-pane exec error: {exc}",
            screen_hash="",
        )
    if cap_res.returncode != 0:
        return PaneInspection(
            status="error",
            current_cmd=resolved_cmd.strip(),
            last_line="",
            detail=cap_res.stderr.strip()
            or f"capture-pane rc={cap_res.returncode}",
            screen_hash="",
        )

    return classify_pane(
        current_cmd=resolved_cmd,
        capture_stdout=cap_res.stdout,
        require_ssh_cmd=require_ssh_cmd,
    )


def inspect_pane(
    target: TargetPane, require_ssh_cmd: bool = True
) -> PaneInspection:
    """Inspect a discovered TargetPane using its immutable pane_id."""
    return inspect_pane_by_target(
        pane_target=target.pane_id,
        current_cmd=target.current_cmd,
        require_ssh_cmd=require_ssh_cmd,
    )


def send_keepalive(pane_target: str) -> tuple[bool, str]:
    """Send silent C-e (0x05) keepalive key to an idle tmux pane.

    Args:
        pane_target: Immutable tmux pane ID (for example, `%0`) or pane target.

    Returns:
        Tuple `(success, error_detail)`.
    """
    tmux_bin = resolve_tmux_bin()
    try:
        res = subprocess.run(
            [tmux_bin, "send-keys", "-t", pane_target, "C-e"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        return False, f"send-keys exec error: {exc}"
    if res.returncode != 0:
        return False, res.stderr.strip() or f"send-keys rc={res.returncode}"
    return True, ""


def decide_pane_action(
    insp: PaneInspection,
    state: PaneRuntimeState,
    now_mono: float,
    send_interval_sec: int,
    idle_threshold_sec: int,
    paused: bool,
) -> tuple[PaneAction, float]:
    """Decide what action to take for one pane while updating runtime state.

    Args:
        insp: Latest pane inspection result.
        state: Mutable runtime state for this pane (updated in place).
        now_mono: Current monotonic timestamp in seconds.
        send_interval_sec: Minimum interval between keepalive sends.
        idle_threshold_sec: Required screen-unchanged idle duration before sending.
        paused: Whether this pane is currently paused.

    Returns:
        Tuple `(action, idle_sec)`.
    """
    if paused:
        return "paused", 0.0
    if insp.status == "error":
        return "error", 0.0
    if insp.status == "disconnected":
        state.last_screen_hash = insp.screen_hash
        state.last_activity_mono = now_mono
        return "disconnected", 0.0
    if insp.status == "busy":
        state.last_screen_hash = insp.screen_hash
        state.last_activity_mono = now_mono
        return "busy", 0.0

    if state.last_screen_hash == "":
        state.last_screen_hash = insp.screen_hash
        state.last_activity_mono = now_mono
        if idle_threshold_sec > 0:
            return "idle_waiting", 0.0
    elif insp.screen_hash != state.last_screen_hash:
        state.last_screen_hash = insp.screen_hash
        state.last_activity_mono = now_mono
        if idle_threshold_sec > 0:
            return "active_changed", 0.0

    idle_sec = max(0.0, now_mono - state.last_activity_mono)
    if idle_threshold_sec > 0 and idle_sec < float(idle_threshold_sec):
        return "idle_waiting", idle_sec

    since_send = (
        (now_mono - state.last_send_mono)
        if state.last_send_mono > 0.0
        else float("inf")
    )
    if since_send < float(send_interval_sec):
        return "cooldown", idle_sec

    return "send", idle_sec


def _set_tmux_option(tmux_bin: str, option_args: list[str]) -> bool:
    """Run `tmux set-option` with a short timeout without disrupting keepalive."""
    try:
        res = subprocess.run(
            [tmux_bin, "set-option", *option_args],
            capture_output=True,
            text=True,
            check=False,
            timeout=UI_OPTION_TIMEOUT_SEC,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        print(
            f"[{format_ts()}] WARN: tmux set-option {' '.join(option_args)} error: {exc}",
            flush=True,
        )
        return False
    if res.returncode != 0:
        detail = res.stderr.strip() or f"rc={res.returncode}"
        print(
            f"[{format_ts()}] WARN: tmux set-option {' '.join(option_args)} failed: {detail}",
            flush=True,
        )
        return False
    return True


def _unset_tmux_option(tmux_bin: str, option_args: list[str]) -> bool:
    """Run `tmux set-option` unset args with a short timeout without disrupting keepalive."""
    return _set_tmux_option(tmux_bin, option_args)


def _sync_global_ui_state(
    tmux_bin: str, state: LoopState, ui_state: str
) -> None:
    """Push global `@keepalive_state` only when it changes."""
    if state.last_global_ui_state == ui_state:
        return
    if _set_tmux_option(tmux_bin, ["-g", "@keepalive_state", ui_state]):
        state.last_global_ui_state = ui_state


def _sync_pane_ui_state(
    tmux_bin: str, state: LoopState, pane_id: str, ui_state: str | None
) -> None:
    """Push or clear per-pane `@keepalive_pane` only when it changes."""
    if state.pane_ui_states.get(pane_id) == ui_state:
        return
    if ui_state is None:
        if _unset_tmux_option(tmux_bin, ["-pu", "-t", pane_id, "@keepalive_pane"]):
            state.pane_ui_states.pop(pane_id, None)
    else:
        if _set_tmux_option(
            tmux_bin, ["-p", "-t", pane_id, "@keepalive_pane", ui_state]
        ):
            state.pane_ui_states[pane_id] = ui_state


def _clear_all_ui_states(tmux_bin: str, state: LoopState) -> None:
    """Best-effort cleanup of global and tracked per-pane keepalive UI options."""
    _unset_tmux_option(tmux_bin, ["-gu", "@keepalive_state"])
    for pane_id in list(state.pane_ui_states):
        _unset_tmux_option(tmux_bin, ["-pu", "-t", pane_id, "@keepalive_pane"])
    state.last_global_ui_state = None
    state.pane_ui_states.clear()


def _execute_tick(
    cfg: ControlConfig,
    loop_state: LoopState,
    require_ssh_cmd: bool,
    log_paused_tick: bool,
    now_mono: float,
    update_ui: bool = True,
) -> None:
    """Execute one keepalive check cycle across dynamically discovered panes."""
    tmux_bin = resolve_tmux_bin() if update_ui else ""
    if cfg.paused:
        if update_ui:
            _sync_global_ui_state(tmux_bin, loop_state, "paused")
            for pane_id in list(loop_state.pane_ui_states):
                _sync_pane_ui_state(tmux_bin, loop_state, pane_id, None)
        if log_paused_tick:
            print(f"[{format_ts()}] PAUSED (skipping keepalive)", flush=True)
        return

    if update_ui:
        _sync_global_ui_state(tmux_bin, loop_state, "active")

    all_panes, list_err = list_all_panes()
    if list_err:
        if loop_state.last_list_error != list_err:
            print(
                f"[{format_ts()}] ERROR: failed to list tmux panes: {list_err}",
                flush=True,
            )
            loop_state.last_list_error = list_err
        return
    loop_state.last_list_error = ""

    selected, missing_sessions, missing_windows, missing_explicit = (
        select_target_panes(
            all_panes=all_panes,
            sessions=cfg.sessions,
            windows=cfg.windows,
            explicit_panes=cfg.panes,
        )
    )

    missing_sess_set = set(missing_sessions)
    for sess in missing_sessions:
        if sess not in loop_state.missing_sessions:
            print(
                f"[{format_ts()}] {sess}: no panes found (session absent)",
                flush=True,
            )
    loop_state.missing_sessions = missing_sess_set

    missing_win_set = set(missing_windows)
    for win in missing_windows:
        if win not in loop_state.missing_windows:
            print(
                f"[{format_ts()}] {win}: no panes found (window absent)",
                flush=True,
            )
    loop_state.missing_windows = missing_win_set

    missing_pane_set = set(missing_explicit)
    for pane_spec in missing_explicit:
        if pane_spec not in loop_state.missing_panes:
            print(
                f"[{format_ts()}] {pane_spec}: explicit pane not found",
                flush=True,
            )
    loop_state.missing_panes = missing_pane_set

    existing_ids = {pane.pane_id for pane in all_panes}
    active_ids = {target.pane_id for target in selected}
    for removed_id in list(loop_state.pane_states.keys()):
        if removed_id not in active_ids:
            removed_state = loop_state.pane_states.pop(removed_id)
            removed_label = removed_state.last_label or removed_id
            print(
                f"[{format_ts()}] {removed_label} ({removed_id}): pane removed",
                flush=True,
            )

    for removed_id in list(loop_state.pane_ui_states.keys()):
        if removed_id not in active_ids:
            if update_ui and removed_id in existing_ids:
                _sync_pane_ui_state(tmux_bin, loop_state, removed_id, None)
            else:
                loop_state.pane_ui_states.pop(removed_id, None)

    for target in selected:
        state = loop_state.pane_states.setdefault(
            target.pane_id, PaneRuntimeState()
        )
        state.last_label = target.label
        tag = f"{target.label} ({target.pane_id})"

        if cfg.is_pane_paused(
            target.label,
            target.window,
            target.pane_id,
            session=target.session,
        ):
            if update_ui:
                _sync_pane_ui_state(
                    tmux_bin, loop_state, target.pane_id, "paused"
                )
            if state.last_logged_action != "paused":
                print(f"[{format_ts()}] {tag}: paused/skipped", flush=True)
                state.last_logged_action = "paused"
            continue

        insp = inspect_pane(target, require_ssh_cmd=require_ssh_cmd)
        send_interval = cfg.interval_for(
            target.label,
            window=target.window,
            pane_id=target.pane_id,
            session=target.session,
        )
        idle_threshold = cfg.idle_threshold_for(
            target.label,
            window=target.window,
            pane_id=target.pane_id,
            session=target.session,
        )
        action, idle_sec = decide_pane_action(
            insp=insp,
            state=state,
            now_mono=now_mono,
            send_interval_sec=send_interval,
            idle_threshold_sec=idle_threshold,
            paused=False,
        )

        if action == "send":
            if update_ui:
                _sync_pane_ui_state(tmux_bin, loop_state, target.pane_id, None)
            ok, err = send_keepalive(target.pane_id)
            if ok:
                state.last_send_mono = now_mono
                print(
                    f"[{format_ts()}] {tag}: keepalive sent "
                    f"(C-e, idle={int(idle_sec)}s, hash={insp.screen_hash})",
                    flush=True,
                )
                state.last_logged_action = "send"
            else:
                print(
                    f"[{format_ts()}] {tag}: send-keys failed (C-e): {err}",
                    flush=True,
                )
                state.last_logged_action = "error"
        elif action == "disconnected":
            if update_ui:
                _sync_pane_ui_state(
                    tmux_bin, loop_state, target.pane_id, "disc"
                )
            disc_key = f"disconnected:{insp.detail}"
            if state.last_logged_action != disc_key:
                print(
                    f"[{format_ts()}] {tag}: DISCONNECTED ({insp.detail}) "
                    f"last={insp.last_line!r}",
                    flush=True,
                )
                state.last_logged_action = disc_key
        elif action == "busy":
            if update_ui:
                _sync_pane_ui_state(tmux_bin, loop_state, target.pane_id, None)
            if state.last_logged_action != "busy":
                print(
                    f"[{format_ts()}] {tag}: busy/skipped last={insp.last_line[:80]!r}",
                    flush=True,
                )
                state.last_logged_action = "busy"
        elif action == "active_changed":
            if update_ui:
                _sync_pane_ui_state(tmux_bin, loop_state, target.pane_id, None)
            print(
                f"[{format_ts()}] {tag}: activity detected -> idle timer reset "
                f"(hash={insp.screen_hash}, threshold={idle_threshold}s)",
                flush=True,
            )
            state.last_logged_action = "active_changed"
        elif action == "idle_waiting":
            if update_ui:
                _sync_pane_ui_state(tmux_bin, loop_state, target.pane_id, None)
            if state.last_logged_action != "idle_waiting":
                print(
                    f"[{format_ts()}] {tag}: idle_waiting "
                    f"({int(idle_sec)}s/{idle_threshold}s, hash={insp.screen_hash})",
                    flush=True,
                )
                state.last_logged_action = "idle_waiting"
        elif action == "cooldown":
            if update_ui:
                _sync_pane_ui_state(tmux_bin, loop_state, target.pane_id, None)
            state.last_logged_action = "cooldown"
        else:
            print(
                f"[{format_ts()}] {tag}: capture failed: {insp.detail}",
                flush=True,
            )
            state.last_logged_action = "error"


def run_daemon(
    control_path: Path,
    once: bool = False,
    require_ssh_cmd: bool = True,
) -> int:
    """Run the keepalive control loop until interrupted or after one tick.

    Args:
        control_path: Path to `tmux_keepalive_control.json`.
        once: If True, execute a single tick and return immediately.
        require_ssh_cmd: Whether `pane_current_command` must equal `"ssh"`.

    Returns:
        Process exit code (`0` on clean exit).
    """
    stop_event = threading.Event()

    def _handle_signal(signum: int, _frame: FrameType | None) -> None:
        print(
            f"[{format_ts()}] received signal {signum}, shutting down cleanly",
            flush=True,
        )
        stop_event.set()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    default_cfg = ControlConfig(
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

    cfg = load_control_config(control_path, default_cfg)
    loop_state = LoopState()
    print(
        f"[{format_ts()}] keepalive daemon started (pid={os.getpid()}, "
        f"sessions={list(cfg.sessions)}, windows={list(cfg.windows)}, "
        f"panes={list(cfg.panes)}, control={control_path})",
        flush=True,
    )

    if once:
        _execute_tick(
            cfg=cfg,
            loop_state=loop_state,
            require_ssh_cmd=require_ssh_cmd,
            log_paused_tick=True,
            now_mono=time.monotonic(),
            update_ui=False,
        )
        return 0

    prev_cfg: ControlConfig | None = None
    paused_notice_logged = False
    next_check_at = 0.0
    tmux_bin = resolve_tmux_bin()

    try:
        while not stop_event.is_set():
            cfg = load_control_config(control_path, cfg)

            if prev_cfg is not None:
                if cfg.paused != prev_cfg.paused:
                    if cfg.paused:
                        print(f"[{format_ts()}] PAUSED (all panes)", flush=True)
                        paused_notice_logged = False
                    else:
                        print(f"[{format_ts()}] RESUMED", flush=True)
                        paused_notice_logged = False
                        next_check_at = 0.0

                if cfg.paused_sessions != prev_cfg.paused_sessions:
                    print(
                        f"[{format_ts()}] updated paused_sessions={list(cfg.paused_sessions)}",
                        flush=True,
                    )
                    next_check_at = 0.0

                if cfg.paused_windows != prev_cfg.paused_windows:
                    print(
                        f"[{format_ts()}] updated paused_windows={list(cfg.paused_windows)}",
                        flush=True,
                    )
                    next_check_at = 0.0

                if cfg.paused_panes != prev_cfg.paused_panes:
                    print(
                        f"[{format_ts()}] updated paused_panes={list(cfg.paused_panes)}",
                        flush=True,
                    )
                    next_check_at = 0.0

                if (
                    cfg.sessions != prev_cfg.sessions
                    or cfg.windows != prev_cfg.windows
                    or cfg.panes != prev_cfg.panes
                    or cfg.check_interval_sec != prev_cfg.check_interval_sec
                    or cfg.idle_threshold_sec != prev_cfg.idle_threshold_sec
                    or cfg.interval_sec != prev_cfg.interval_sec
                    or cfg.pane_intervals != prev_cfg.pane_intervals
                    or cfg.pane_idle_thresholds != prev_cfg.pane_idle_thresholds
                ):
                    print(
                        f"[{format_ts()}] reloaded policy: sessions={list(cfg.sessions)} "
                        f"windows={list(cfg.windows)} "
                        f"panes={list(cfg.panes)} "
                        f"check={cfg.check_interval_sec}s "
                        f"idle_threshold={cfg.idle_threshold_sec}s/{dict(cfg.pane_idle_thresholds)} "
                        f"interval={cfg.interval_sec}s/{dict(cfg.pane_intervals)}",
                        flush=True,
                    )
                    next_check_at = 0.0

            prev_cfg = cfg

            now_mono = time.monotonic()
            if now_mono >= next_check_at:
                next_check_at = now_mono + float(max(5, cfg.check_interval_sec))
                _execute_tick(
                    cfg=cfg,
                    loop_state=loop_state,
                    require_ssh_cmd=require_ssh_cmd,
                    log_paused_tick=not paused_notice_logged,
                    now_mono=now_mono,
                    update_ui=True,
                )
                if cfg.paused:
                    paused_notice_logged = True

            stop_event.wait(POLL_STEP_SEC)
    finally:
        _clear_all_ui_states(tmux_bin, loop_state)

    print(f"[{format_ts()}] keepalive daemon exited", flush=True)
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser for the keepalive daemon."""
    parser = argparse.ArgumentParser(
        description="Unified tmux SSH keepalive daemon (C-e + activity-aware)."
    )
    parser.add_argument(
        "--control",
        default=DEFAULT_CONTROL_PATH,
        type=Path,
        help="Path to tmux_keepalive_control.json (default: sibling of this script)",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Execute one inspection/keepalive tick and exit.",
    )
    parser.add_argument(
        "--no-require-ssh",
        action="store_true",
        help="Allow non-ssh pane_current_command (for local test verification only).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    control_path: Path = args.control
    once: bool = bool(args.once)
    require_ssh_cmd: bool = not bool(args.no_require_ssh)
    return run_daemon(
        control_path=control_path,
        once=once,
        require_ssh_cmd=require_ssh_cmd,
    )


if __name__ == "__main__":
    sys.exit(main())
