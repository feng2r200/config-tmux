"""Unit tests for tmux_keepalive_daemon UI state syncing and cleanup."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import io
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import tmux_keepalive_daemon as tkd


def _cp(
    stdout: str = "", stderr: str = "", returncode: int = 0
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=[], returncode=returncode, stdout=stdout, stderr=stderr
    )


def _cfg(
    *,
    paused: bool = False,
    paused_sessions: tuple[str, ...] = (),
    paused_windows: tuple[str, ...] = (),
    paused_panes: tuple[str, ...] = (),
    sessions: tuple[str, ...] = ("deploy",),
    windows: tuple[str, ...] = (),
    panes: tuple[str, ...] = (),
    check_interval_sec: int = 30,
    idle_threshold_sec: int = 0,
    interval_sec: int = 60,
) -> tkd.ControlConfig:
    return tkd.ControlConfig(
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
        pane_intervals=(),
        pane_idle_thresholds=(),
    )


def _pane(
    pane_id: str = "%1",
    label: str = "deploy:1.0",
    session: str = "deploy",
    window: str = "deploy:1",
    current_cmd: str = "ssh",
) -> tkd.TargetPane:
    return tkd.TargetPane(
        pane_id=pane_id,
        label=label,
        session=session,
        window=window,
        current_cmd=current_cmd,
    )


def _insp(
    status: tkd.PaneStatus,
    *,
    detail: str = "remote_prompt",
    screen_hash: str = "abc123def456",
    last_line: str = "user@host:~$",
) -> tkd.PaneInspection:
    return tkd.PaneInspection(
        status=status,
        current_cmd="ssh" if status != "disconnected" else "zsh",
        last_line=last_line,
        detail=detail,
        screen_hash=screen_hash,
    )


class UiOptionHelperTests(unittest.TestCase):
    def test_global_ui_state_set_deduplicated_and_updated(self) -> None:
        state = tkd.LoopState()
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            return _cp()

        with patch("tmux_keepalive_daemon.subprocess.run", side_effect=fake_run):
            tkd._sync_global_ui_state("tmux", state, "active")
            tkd._sync_global_ui_state("tmux", state, "active")
            tkd._sync_global_ui_state("tmux", state, "paused")
            tkd._sync_global_ui_state("tmux", state, "paused")
            tkd._sync_global_ui_state("tmux", state, "active")

        self.assertEqual(
            calls,
            [
                ["tmux", "set-option", "-g", "@keepalive_state", "active"],
                ["tmux", "set-option", "-g", "@keepalive_state", "paused"],
                ["tmux", "set-option", "-g", "@keepalive_state", "active"],
            ],
        )
        self.assertEqual(state.last_global_ui_state, "active")

    def test_pane_ui_state_set_deduplicated_transition_and_unset(self) -> None:
        state = tkd.LoopState()
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            return _cp()

        with patch("tmux_keepalive_daemon.subprocess.run", side_effect=fake_run):
            # Clearing an unset pane should be a no-op.
            tkd._sync_pane_ui_state("tmux", state, "%10", None)
            # Set paused, deduplicate, transition to disc, deduplicate, recover to None, deduplicate.
            tkd._sync_pane_ui_state("tmux", state, "%10", "paused")
            tkd._sync_pane_ui_state("tmux", state, "%10", "paused")
            tkd._sync_pane_ui_state("tmux", state, "%10", "disc")
            tkd._sync_pane_ui_state("tmux", state, "%10", "disc")
            tkd._sync_pane_ui_state("tmux", state, "%10", None)
            tkd._sync_pane_ui_state("tmux", state, "%10", None)

        self.assertEqual(
            calls,
            [
                ["tmux", "set-option", "-p", "-t", "%10", "@keepalive_pane", "paused"],
                ["tmux", "set-option", "-p", "-t", "%10", "@keepalive_pane", "disc"],
                ["tmux", "set-option", "-pu", "-t", "%10", "@keepalive_pane"],
            ],
        )
        self.assertEqual(state.pane_ui_states, {})

    def test_clear_all_ui_states_unsets_global_and_all_tracked_panes(self) -> None:
        state = tkd.LoopState(
            last_global_ui_state="active",
            last_global_ui_health="disc",
            last_global_ui_detail="1↓",
            pane_ui_states={"%1": "paused", "%2": "disc"},
        )
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            return _cp()

        with patch("tmux_keepalive_daemon.subprocess.run", side_effect=fake_run):
            tkd._clear_all_ui_states("tmux", state)

        self.assertEqual(
            calls,
            [
                ["tmux", "set-option", "-gu", "@keepalive_state"],
                ["tmux", "set-option", "-gu", "@keepalive_health"],
                ["tmux", "set-option", "-gu", "@keepalive_detail"],
                ["tmux", "set-option", "-pu", "-t", "%1", "@keepalive_pane"],
                ["tmux", "set-option", "-pu", "-t", "%2", "@keepalive_pane"],
            ],
        )
        self.assertIsNone(state.last_global_ui_state)
        self.assertIsNone(state.last_global_ui_health)
        self.assertIsNone(state.last_global_ui_detail)
        self.assertEqual(state.pane_ui_states, {})

    def test_global_health_ui_syncs_detail_before_health_dedups_and_handles_errors(
        self,
    ) -> None:
        state = tkd.LoopState()
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            return _cp()

        with patch("tmux_keepalive_daemon.subprocess.run", side_effect=fake_run):
            # Initial unset is a no-op.
            tkd._sync_global_health_ui("tmux", state, None, None)
            # Setting disc + 1↓ pushes detail before health.
            tkd._sync_global_health_ui("tmux", state, "disc", "1↓")
            # Repeat is deduplicated.
            tkd._sync_global_health_ui("tmux", state, "disc", "1↓")
            # Recovering to active unsets detail and updates health.
            tkd._sync_global_health_ui("tmux", state, "active", None)
            # Clearing hides both.
            tkd._sync_global_health_ui("tmux", state, None, None)

        self.assertEqual(
            calls,
            [
                ["tmux", "set-option", "-g", "@keepalive_detail", "1↓"],
                ["tmux", "set-option", "-g", "@keepalive_health", "disc"],
                ["tmux", "set-option", "-gu", "@keepalive_detail"],
                ["tmux", "set-option", "-g", "@keepalive_health", "active"],
                ["tmux", "set-option", "-gu", "@keepalive_health"],
            ],
        )
        self.assertIsNone(state.last_global_ui_health)
        self.assertIsNone(state.last_global_ui_detail)

        # Error must not corrupt tracked state.
        state.last_global_ui_health = "active"
        state.last_global_ui_detail = None
        out = io.StringIO()
        with (
            patch(
                "tmux_keepalive_daemon.subprocess.run",
                side_effect=OSError("tmux unavailable"),
            ),
            redirect_stdout(out),
        ):
            tkd._sync_global_health_ui("tmux", state, "disc", "2↓")
        self.assertEqual(state.last_global_ui_health, "active")
        self.assertIsNone(state.last_global_ui_detail)
        self.assertIn("WARN:", out.getvalue())

    def test_option_errors_are_non_fatal_and_do_not_corrupt_state(self) -> None:
        state = tkd.LoopState()
        out = io.StringIO()

        with (
            patch(
                "tmux_keepalive_daemon.subprocess.run",
                side_effect=OSError("tmux missing"),
            ),
            redirect_stdout(out),
        ):
            tkd._sync_global_ui_state("tmux", state, "active")
            tkd._sync_pane_ui_state("tmux", state, "%5", "disc")

        self.assertIsNone(state.last_global_ui_state)
        self.assertEqual(state.pane_ui_states, {})
        self.assertIn("WARN:", out.getvalue())

        state.last_global_ui_state = "active"
        state.pane_ui_states["%5"] = "disc"
        out_timeout = io.StringIO()

        with (
            patch(
                "tmux_keepalive_daemon.subprocess.run",
                side_effect=subprocess.TimeoutExpired(cmd=["tmux"], timeout=2.0),
            ),
            redirect_stdout(out_timeout),
        ):
            tkd._sync_global_ui_state("tmux", state, "paused")
            tkd._sync_pane_ui_state("tmux", state, "%5", None)

        self.assertEqual(state.last_global_ui_state, "active")
        self.assertEqual(state.pane_ui_states, {"%5": "disc"})
        self.assertIn("WARN:", out_timeout.getvalue())

        out_rc = io.StringIO()
        with (
            patch(
                "tmux_keepalive_daemon.subprocess.run",
                return_value=_cp(stderr="no server running", returncode=1),
            ),
            redirect_stdout(out_rc),
        ):
            ok = tkd._set_tmux_option("tmux", ["-g", "@keepalive_state", "paused"])
        self.assertFalse(ok)
        self.assertIn("no server running", out_rc.getvalue())

    def test_timeout_passed_to_subprocess_run(self) -> None:
        with patch(
            "tmux_keepalive_daemon.subprocess.run", return_value=_cp()
        ) as mock_run:
            self.assertTrue(
                tkd._set_tmux_option("tmux", ["-g", "@keepalive_state", "active"])
            )
            self.assertTrue(
                tkd._unset_tmux_option("tmux", ["-gu", "@keepalive_state"])
            )

        self.assertEqual(mock_run.call_count, 2)
        for call in mock_run.call_args_list:
            self.assertEqual(call.kwargs.get("timeout"), 2.0)


class ExecuteTickAndDaemonUiStateTests(unittest.TestCase):
    def test_execute_tick_syncs_global_and_pane_states_and_recovers(self) -> None:
        loop_state = tkd.LoopState()
        p_paused = _pane(pane_id="%1", label="deploy:1.0")
        p_disc = _pane(pane_id="%2", label="deploy:1.1", current_cmd="zsh")
        p_ok = _pane(pane_id="%3", label="deploy:1.2")

        insp_map = {
            "%2": _insp("disconnected", detail="cmd=zsh", screen_hash="h2"),
            "%3": _insp("idle_remote", detail="remote_prompt", screen_hash="h3"),
        }

        option_calls: list[list[str]] = []

        def fake_set(tmux_bin: str, args: list[str]) -> bool:
            option_calls.append([tmux_bin, *args])
            return True

        out = io.StringIO()
        cfg1 = _cfg(paused_panes=("%1",))
        with (
            patch("tmux_keepalive_daemon.resolve_tmux_bin", return_value="tmux"),
            patch("tmux_keepalive_daemon.list_all_panes", return_value=([p_paused, p_disc, p_ok], "")),
            patch(
                "tmux_keepalive_daemon.inspect_pane",
                side_effect=lambda t, require_ssh_cmd=True: insp_map[t.pane_id],
            ),
            patch("tmux_keepalive_daemon.send_keepalive", return_value=(True, "")),
            patch("tmux_keepalive_daemon._set_tmux_option", side_effect=fake_set),
            redirect_stdout(out),
        ):
            tkd._execute_tick(
                cfg=cfg1,
                loop_state=loop_state,
                require_ssh_cmd=True,
                log_paused_tick=True,
                now_mono=100.0,
                update_ui=True,
            )

        self.assertEqual(
            option_calls,
            [
                ["tmux", "-g", "@keepalive_state", "active"],
                ["tmux", "-p", "-t", "%1", "@keepalive_pane", "paused"],
                ["tmux", "-p", "-t", "%2", "@keepalive_pane", "disc"],
                ["tmux", "-g", "@keepalive_detail", "1↓"],
                ["tmux", "-g", "@keepalive_health", "disc"],
            ],
        )
        self.assertEqual(loop_state.last_global_ui_state, "active")
        self.assertEqual(loop_state.last_global_ui_health, "disc")
        self.assertEqual(loop_state.last_global_ui_detail, "1↓")
        self.assertEqual(loop_state.pane_ui_states, {"%1": "paused", "%2": "disc"})

        # Second tick: %1 unpaused & healthy, %2 removed, %3 busy.
        option_calls.clear()
        insp_map2 = {
            "%1": _insp("idle_remote", detail="remote_prompt", screen_hash="h1"),
            "%3": _insp("busy", detail="active_output_or_input", screen_hash="h3b"),
        }
        cfg2 = _cfg(paused_panes=())
        with (
            patch("tmux_keepalive_daemon.resolve_tmux_bin", return_value="tmux"),
            patch(
                "tmux_keepalive_daemon._read_tmux_global_ui_snapshot",
                return_value=None,
            ),
            patch("tmux_keepalive_daemon.list_all_panes", return_value=([p_paused, p_ok], "")),
            patch(
                "tmux_keepalive_daemon.inspect_pane",
                side_effect=lambda t, require_ssh_cmd=True: insp_map2[t.pane_id],
            ),
            patch("tmux_keepalive_daemon.send_keepalive", return_value=(True, "")),
            patch("tmux_keepalive_daemon._set_tmux_option", side_effect=fake_set),
            redirect_stdout(out),
        ):
            tkd._execute_tick(
                cfg=cfg2,
                loop_state=loop_state,
                require_ssh_cmd=True,
                log_paused_tick=True,
                now_mono=200.0,
                update_ui=True,
            )

        # %1 should be unset; %2 was removed so popped without tmux call; global stayed active (deduped); health recovered to active.
        self.assertEqual(
            option_calls,
            [
                ["tmux", "-pu", "-t", "%1", "@keepalive_pane"],
                ["tmux", "-gu", "@keepalive_detail"],
                ["tmux", "-g", "@keepalive_health", "active"],
            ],
        )
        self.assertEqual(loop_state.pane_ui_states, {})
        self.assertEqual(loop_state.last_global_ui_health, "active")
        self.assertIsNone(loop_state.last_global_ui_detail)

    def test_deselected_live_pane_unsets_badge_and_retries_while_destroyed_pane_skips_tmux(
        self,
    ) -> None:
        loop_state = tkd.LoopState(last_global_ui_state="active")
        p_live_deselected = _pane(
            pane_id="%10", label="other:1.0", session="other", window="other:1", current_cmd="zsh"
        )
        p_destroyed = _pane(pane_id="%11", label="deploy:1.1", current_cmd="zsh")
        p_selected = _pane(pane_id="%12", label="deploy:1.2")

        loop_state.pane_states = {
            "%10": tkd.PaneRuntimeState(last_label="deploy:1.0"),
            "%11": tkd.PaneRuntimeState(last_label="deploy:1.1"),
        }
        loop_state.pane_ui_states = {"%10": "disc", "%11": "paused"}

        option_calls: list[list[str]] = []
        fail_once = True

        def fake_set(tmux_bin: str, args: list[str]) -> bool:
            nonlocal fail_once
            option_calls.append([tmux_bin, *args])
            if fail_once and "-pu" in args and "%10" in args:
                fail_once = False
                return False
            return True

        out = io.StringIO()
        cfg = _cfg(sessions=("deploy",))
        with (
            patch("tmux_keepalive_daemon.resolve_tmux_bin", return_value="tmux"),
            patch(
                "tmux_keepalive_daemon._read_tmux_global_ui_snapshot",
                return_value=None,
            ),
            patch(
                "tmux_keepalive_daemon.list_all_panes",
                return_value=([p_live_deselected, p_selected], ""),
            ),
            patch(
                "tmux_keepalive_daemon.inspect_pane",
                return_value=_insp("busy", detail="active_output_or_input", screen_hash="h12"),
            ),
            patch("tmux_keepalive_daemon._set_tmux_option", side_effect=fake_set),
            redirect_stdout(out),
        ):
            # Tick 1: %11 destroyed -> dropped without tmux call; %10 live -> unset attempted & fails -> stays tracked.
            tkd._execute_tick(
                cfg=cfg,
                loop_state=loop_state,
                require_ssh_cmd=True,
                log_paused_tick=True,
                now_mono=10.0,
                update_ui=True,
            )

        self.assertEqual(
            option_calls,
            [
                ["tmux", "-pu", "-t", "%10", "@keepalive_pane"],
                ["tmux", "-g", "@keepalive_health", "active"],
            ],
        )
        self.assertEqual(loop_state.pane_ui_states, {"%10": "disc"})
        self.assertNotIn("%10", loop_state.pane_states)
        self.assertNotIn("%11", loop_state.pane_states)

        option_calls.clear()
        with (
            patch("tmux_keepalive_daemon.resolve_tmux_bin", return_value="tmux"),
            patch(
                "tmux_keepalive_daemon._read_tmux_global_ui_snapshot",
                return_value=None,
            ),
            patch(
                "tmux_keepalive_daemon.list_all_panes",
                return_value=([p_live_deselected, p_selected], ""),
            ),
            patch(
                "tmux_keepalive_daemon.inspect_pane",
                return_value=_insp("busy", detail="active_output_or_input", screen_hash="h12"),
            ),
            patch("tmux_keepalive_daemon._set_tmux_option", side_effect=fake_set),
            redirect_stdout(out),
        ):
            # Tick 2: %10 unset retried -> succeeds and cleared.
            tkd._execute_tick(
                cfg=cfg,
                loop_state=loop_state,
                require_ssh_cmd=True,
                log_paused_tick=True,
                now_mono=40.0,
                update_ui=True,
            )

        self.assertEqual(
            option_calls,
            [["tmux", "-pu", "-t", "%10", "@keepalive_pane"]],
        )
        self.assertEqual(loop_state.pane_ui_states, {})
        # Sanity check that destroyed fixture pane wasn't present in existing_ids.
        self.assertNotEqual(p_destroyed.pane_id, p_live_deselected.pane_id)

    def test_execute_tick_global_pause_sets_paused_and_clears_pane_badges(self) -> None:
        loop_state = tkd.LoopState(
            last_global_ui_state="active",
            last_global_ui_health="disc",
            last_global_ui_detail="1↓",
            pane_ui_states={"%2": "disc"},
        )
        option_calls: list[list[str]] = []

        def fake_set(tmux_bin: str, args: list[str]) -> bool:
            option_calls.append([tmux_bin, *args])
            return True

        out = io.StringIO()
        with (
            patch("tmux_keepalive_daemon.resolve_tmux_bin", return_value="tmux"),
            patch(
                "tmux_keepalive_daemon._read_tmux_global_ui_snapshot",
                return_value=None,
            ),
            patch("tmux_keepalive_daemon._set_tmux_option", side_effect=fake_set),
            patch("tmux_keepalive_daemon.list_all_panes", return_value=([_pane("%2")], "")),
            redirect_stdout(out),
        ):
            tkd._execute_tick(
                cfg=_cfg(paused=True),
                loop_state=loop_state,
                require_ssh_cmd=True,
                log_paused_tick=True,
                now_mono=10.0,
                update_ui=True,
            )

        self.assertEqual(
            option_calls,
            [
                ["tmux", "-g", "@keepalive_state", "paused"],
                ["tmux", "-pu", "-t", "%2", "@keepalive_pane"],
                ["tmux", "-gu", "@keepalive_detail"],
                ["tmux", "-g", "@keepalive_health", "paused"],
            ],
        )
        self.assertEqual(loop_state.last_global_ui_state, "paused")
        self.assertEqual(loop_state.last_global_ui_health, "paused")
        self.assertIsNone(loop_state.last_global_ui_detail)
        self.assertEqual(loop_state.pane_ui_states, {})

        # When deploy is absent during global pause, hide @keepalive_health.
        option_calls.clear()
        with (
            patch("tmux_keepalive_daemon.resolve_tmux_bin", return_value="tmux"),
            patch(
                "tmux_keepalive_daemon._read_tmux_global_ui_snapshot",
                return_value=None,
            ),
            patch("tmux_keepalive_daemon._set_tmux_option", side_effect=fake_set),
            patch("tmux_keepalive_daemon.list_all_panes", return_value=([], "")),
            redirect_stdout(out),
        ):
            tkd._execute_tick(
                cfg=_cfg(paused=True),
                loop_state=loop_state,
                require_ssh_cmd=True,
                log_paused_tick=True,
                now_mono=20.0,
                update_ui=True,
            )

        self.assertEqual(option_calls, [["tmux", "-gu", "@keepalive_health"]])
        self.assertIsNone(loop_state.last_global_ui_health)
        self.assertIsNone(loop_state.last_global_ui_detail)

    def test_execute_tick_health_rollup_scenarios(self) -> None:
        # 1. deploy absent while active -> health unset
        state = tkd.LoopState(last_global_ui_state="active", last_global_ui_health="active")
        out = io.StringIO()
        with (
            patch("tmux_keepalive_daemon.resolve_tmux_bin", return_value="tmux"),
            patch(
                "tmux_keepalive_daemon._read_tmux_global_ui_snapshot",
                return_value=None,
            ),
            patch("tmux_keepalive_daemon.list_all_panes", return_value=([], "")),
            patch("tmux_keepalive_daemon._set_tmux_option", return_value=True),
            redirect_stdout(out),
        ):
            tkd._execute_tick(_cfg(), state, True, True, 10.0, update_ui=True)
        self.assertIsNone(state.last_global_ui_health)
        self.assertIsNone(state.last_global_ui_detail)

        # 2. partial pause (no disc) -> ("partial_paused", "1p")
        p1, p2 = _pane("%1", "deploy:1.0"), _pane("%2", "deploy:1.1")
        with (
            patch("tmux_keepalive_daemon.resolve_tmux_bin", return_value="tmux"),
            patch(
                "tmux_keepalive_daemon._read_tmux_global_ui_snapshot",
                return_value=None,
            ),
            patch("tmux_keepalive_daemon.list_all_panes", return_value=([p1, p2], "")),
            patch(
                "tmux_keepalive_daemon.inspect_pane",
                return_value=_insp("idle_remote", screen_hash="h_ok"),
            ),
            patch("tmux_keepalive_daemon._set_tmux_option", return_value=True),
            redirect_stdout(out),
        ):
            tkd._execute_tick(_cfg(paused_panes=("%1",)), state, True, True, 20.0, update_ui=True)
        self.assertEqual((state.last_global_ui_health, state.last_global_ui_detail), ("partial_paused", "1p"))

        # 3. 0 ssh panes (not all paused) -> ("no_ssh", "0")
        z1, z2 = _pane("%1", "deploy:1.0", current_cmd="zsh"), _pane("%2", "deploy:1.1", current_cmd="zsh")
        with (
            patch("tmux_keepalive_daemon.resolve_tmux_bin", return_value="tmux"),
            patch(
                "tmux_keepalive_daemon._read_tmux_global_ui_snapshot",
                return_value=None,
            ),
            patch("tmux_keepalive_daemon.list_all_panes", return_value=([z1, z2], "")),
            patch(
                "tmux_keepalive_daemon.inspect_pane",
                return_value=_insp("disconnected", detail="cmd=zsh", screen_hash="hz"),
            ),
            patch("tmux_keepalive_daemon._set_tmux_option", return_value=True),
            redirect_stdout(out),
        ):
            tkd._execute_tick(_cfg(), state, True, True, 30.0, update_ui=True)
        self.assertEqual((state.last_global_ui_health, state.last_global_ui_detail), ("no_ssh", "0"))

        # 4. 0 ssh panes but ALL explicitly paused -> ("partial_paused", "2p")
        with (
            patch("tmux_keepalive_daemon.resolve_tmux_bin", return_value="tmux"),
            patch(
                "tmux_keepalive_daemon._read_tmux_global_ui_snapshot",
                return_value=None,
            ),
            patch("tmux_keepalive_daemon.list_all_panes", return_value=([z1, z2], "")),
            patch("tmux_keepalive_daemon._set_tmux_option", return_value=True),
            redirect_stdout(out),
        ):
            tkd._execute_tick(
                _cfg(paused_panes=("%1", "%2")), state, True, True, 40.0, update_ui=True
            )
        self.assertEqual((state.last_global_ui_health, state.last_global_ui_detail), ("partial_paused", "2p"))

        # 5. all ssh healthy -> ("active", None)
        with (
            patch("tmux_keepalive_daemon.resolve_tmux_bin", return_value="tmux"),
            patch(
                "tmux_keepalive_daemon._read_tmux_global_ui_snapshot",
                return_value=None,
            ),
            patch("tmux_keepalive_daemon.list_all_panes", return_value=([p1, p2], "")),
            patch(
                "tmux_keepalive_daemon.inspect_pane",
                return_value=_insp("idle_remote", screen_hash="h_ok"),
            ),
            patch("tmux_keepalive_daemon._set_tmux_option", return_value=True),
            redirect_stdout(out),
        ):
            tkd._execute_tick(_cfg(), state, True, True, 50.0, update_ui=True)
        self.assertEqual((state.last_global_ui_health, state.last_global_ui_detail), ("active", None))

    def test_update_ui_false_and_once_do_not_touch_tmux_options(self) -> None:
        loop_state = tkd.LoopState()
        out = io.StringIO()
        with (
            patch("tmux_keepalive_daemon.list_all_panes", return_value=([_pane("%9")], "")),
            patch(
                "tmux_keepalive_daemon.inspect_pane",
                return_value=_insp("disconnected", detail="cmd=zsh"),
            ),
            patch("tmux_keepalive_daemon._set_tmux_option") as mock_set,
            patch("tmux_keepalive_daemon._unset_tmux_option") as mock_unset,
            redirect_stdout(out),
        ):
            tkd._execute_tick(
                cfg=_cfg(),
                loop_state=loop_state,
                require_ssh_cmd=True,
                log_paused_tick=True,
                now_mono=10.0,
                update_ui=False,
            )

        mock_set.assert_not_called()
        mock_unset.assert_not_called()
        self.assertIsNone(loop_state.last_global_ui_state)
        self.assertEqual(loop_state.pane_ui_states, {})

        out_once = io.StringIO()
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("tmux_keepalive_daemon.load_control_config", return_value=_cfg()),
            patch("tmux_keepalive_daemon.list_all_panes", return_value=([], "")),
            patch("tmux_keepalive_daemon._set_tmux_option") as mock_set2,
            patch("tmux_keepalive_daemon._unset_tmux_option") as mock_unset2,
            patch("tmux_keepalive_daemon.signal.signal"),
            redirect_stdout(out_once),
        ):
            rc = tkd.run_daemon(
                Path("/nonexistent/control.json"),
                once=True,
                state_dir=Path(tmp),
            )

        self.assertEqual(rc, 0)
        mock_set2.assert_not_called()
        mock_unset2.assert_not_called()

    def test_run_daemon_clears_ui_states_on_shutdown(self) -> None:
        out = io.StringIO()
        option_calls: list[list[str]] = []

        def fake_set(tmux_bin: str, args: list[str]) -> bool:
            option_calls.append([tmux_bin, *args])
            return True

        captured_handlers: dict[int, object] = {}

        def fake_signal(sig: int, handler: object) -> None:
            captured_handlers[sig] = handler

        class _StopAfterOneTickEvent:
            def __init__(self) -> None:
                self._stopped = False

            def is_set(self) -> bool:
                return self._stopped

            def set(self) -> None:
                self._stopped = True

            def wait(self, _timeout: float) -> bool:
                self._stopped = True
                return True

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("tmux_keepalive_daemon.threading.Event", _StopAfterOneTickEvent),
            patch("tmux_keepalive_daemon.signal.signal", side_effect=fake_signal),
            patch("tmux_keepalive_daemon.resolve_tmux_bin", return_value="tmux"),
            patch("tmux_keepalive_daemon.load_control_config", return_value=_cfg()),
            patch(
                "tmux_keepalive_daemon.list_all_panes",
                return_value=([_pane("%7", current_cmd="zsh")], ""),
            ),
            patch(
                "tmux_keepalive_daemon.inspect_pane",
                return_value=_insp("disconnected", detail="cmd=zsh"),
            ),
            patch("tmux_keepalive_daemon._set_tmux_option", side_effect=fake_set),
            patch(
                "tmux_keepalive_daemon._read_tmux_global_ui_snapshot",
                return_value=None,
            ),
            redirect_stdout(out),
        ):
            rc = tkd.run_daemon(
                Path("/nonexistent/control.json"),
                once=False,
                state_dir=Path(tmp),
                sync_ui=True,
            )

        self.assertEqual(rc, 0)
        self.assertEqual(
            option_calls,
            [
                ["tmux", "-g", "@keepalive_state", "active"],
                ["tmux", "-p", "-t", "%7", "@keepalive_pane", "disc"],
                ["tmux", "-g", "@keepalive_detail", "0"],
                ["tmux", "-g", "@keepalive_health", "no_ssh"],
                ["tmux", "-gu", "@keepalive_state"],
                ["tmux", "-gu", "@keepalive_health"],
                ["tmux", "-gu", "@keepalive_detail"],
                ["tmux", "-pu", "-t", "%7", "@keepalive_pane"],
            ],
        )

    def test_non_default_control_path_skips_ui_sync_and_cleanup(self) -> None:
        class _StopAfterOneTickEvent:
            def __init__(self) -> None:
                self._stopped = False

            def is_set(self) -> bool:
                return self._stopped

            def set(self) -> None:
                self._stopped = True

            def wait(self, _timeout: float) -> bool:
                self._stopped = True
                return True

        out = io.StringIO()
        with (
            patch("tmux_keepalive_daemon.threading.Event", _StopAfterOneTickEvent),
            patch("tmux_keepalive_daemon.signal.signal"),
            patch("tmux_keepalive_daemon.resolve_tmux_bin", return_value="tmux"),
            patch("tmux_keepalive_daemon.load_control_config", return_value=_cfg()),
            patch("tmux_keepalive_daemon.list_all_panes", return_value=([_pane("%7")], "")),
            patch(
                "tmux_keepalive_daemon.inspect_pane",
                return_value=_insp("disconnected", detail="cmd=zsh"),
            ),
            patch("tmux_keepalive_daemon._set_tmux_option") as mock_set,
            patch("tmux_keepalive_daemon._unset_tmux_option") as mock_unset,
            patch("tmux_keepalive_daemon._read_tmux_global_ui_snapshot") as mock_read,
            redirect_stdout(out),
        ):
            rc = tkd.run_daemon(
                Path("/tmp/custom_control_should_not_touch_ui.json"),
                once=False,
                use_lock=False,
            )

        self.assertEqual(rc, 0)
        mock_set.assert_not_called()
        mock_unset.assert_not_called()
        mock_read.assert_not_called()

    def test_read_tmux_global_ui_snapshot_parses_quoted_and_handles_errors(
        self,
    ) -> None:
        sample = (
            "@other_opt foo\n"
            "@keepalive_state active\n"
            "@keepalive_health disc\n"
            '@keepalive_detail "1↓"'
        )
        with patch(
            "tmux_keepalive_daemon.subprocess.run", return_value=_cp(stdout=sample)
        ):
            self.assertEqual(
                tkd._read_tmux_global_ui_snapshot("tmux"),
                ("active", "disc", "1↓"),
            )

        with patch(
            "tmux_keepalive_daemon.subprocess.run",
            return_value=_cp(stdout="@other_opt bar\n"),
        ):
            self.assertEqual(
                tkd._read_tmux_global_ui_snapshot("tmux"),
                (None, None, None),
            )

        with patch(
            "tmux_keepalive_daemon.subprocess.run",
            return_value=_cp(stderr="no server", returncode=1),
        ):
            self.assertIsNone(tkd._read_tmux_global_ui_snapshot("tmux"))

        with patch(
            "tmux_keepalive_daemon.subprocess.run",
            side_effect=OSError("tmux missing"),
        ):
            self.assertIsNone(tkd._read_tmux_global_ui_snapshot("tmux"))

    def test_execute_tick_self_heals_when_live_tmux_options_were_wiped(self) -> None:
        # 1. Full external wipe while active (including tracked pane badge).
        state = tkd.LoopState(
            last_global_ui_state="active",
            last_global_ui_health="disc",
            last_global_ui_detail="1↓",
            pane_ui_states={"%2": "disc"},
        )
        p_ok = _pane("%1", "deploy:1.0")
        p_disc = _pane("%2", "deploy:1.1", current_cmd="zsh")
        insp_map = {
            "%1": _insp("idle_remote", screen_hash="h1"),
            "%2": _insp("disconnected", detail="cmd=zsh", screen_hash="h2"),
        }
        option_calls: list[list[str]] = []

        def fake_set(tmux_bin: str, args: list[str]) -> bool:
            option_calls.append([tmux_bin, *args])
            return True

        out = io.StringIO()
        with (
            patch("tmux_keepalive_daemon.resolve_tmux_bin", return_value="tmux"),
            patch(
                "tmux_keepalive_daemon._read_tmux_global_ui_snapshot",
                return_value=(None, None, None),
            ),
            patch(
                "tmux_keepalive_daemon.list_all_panes",
                return_value=([p_ok, p_disc], ""),
            ),
            patch(
                "tmux_keepalive_daemon.inspect_pane",
                side_effect=lambda t, require_ssh_cmd=True: insp_map[t.pane_id],
            ),
            patch("tmux_keepalive_daemon._set_tmux_option", side_effect=fake_set),
            redirect_stdout(out),
        ):
            tkd._execute_tick(_cfg(), state, True, True, 10.0, update_ui=True)

        self.assertEqual(
            option_calls,
            [
                ["tmux", "-g", "@keepalive_state", "active"],
                ["tmux", "-p", "-t", "%2", "@keepalive_pane", "disc"],
                ["tmux", "-g", "@keepalive_detail", "1↓"],
                ["tmux", "-g", "@keepalive_health", "disc"],
            ],
        )

        # 2. Partial drift (only @keepalive_health wiped).
        option_calls.clear()
        with (
            patch("tmux_keepalive_daemon.resolve_tmux_bin", return_value="tmux"),
            patch(
                "tmux_keepalive_daemon._read_tmux_global_ui_snapshot",
                return_value=("active", None, "1↓"),
            ),
            patch(
                "tmux_keepalive_daemon.list_all_panes",
                return_value=([p_ok, p_disc], ""),
            ),
            patch(
                "tmux_keepalive_daemon.inspect_pane",
                side_effect=lambda t, require_ssh_cmd=True: insp_map[t.pane_id],
            ),
            patch("tmux_keepalive_daemon._set_tmux_option", side_effect=fake_set),
            redirect_stdout(out),
        ):
            tkd._execute_tick(_cfg(), state, True, True, 40.0, update_ui=True)

        self.assertEqual(option_calls, [["tmux", "-g", "@keepalive_health", "disc"]])

        # 3. Full external wipe while globally paused.
        state_paused = tkd.LoopState(
            last_global_ui_state="paused",
            last_global_ui_health="paused",
        )
        option_calls.clear()
        with (
            patch("tmux_keepalive_daemon.resolve_tmux_bin", return_value="tmux"),
            patch(
                "tmux_keepalive_daemon._read_tmux_global_ui_snapshot",
                return_value=(None, None, None),
            ),
            patch("tmux_keepalive_daemon.list_all_panes", return_value=([p_ok], "")),
            patch("tmux_keepalive_daemon._set_tmux_option", side_effect=fake_set),
            redirect_stdout(out),
        ):
            tkd._execute_tick(
                _cfg(paused=True), state_paused, True, True, 50.0, update_ui=True
            )

        self.assertEqual(
            option_calls,
            [
                ["tmux", "-g", "@keepalive_state", "paused"],
                ["tmux", "-g", "@keepalive_health", "paused"],
            ],
        )

    def test_bastion_session_ended_banner_triggers_disconnected_rollup(self) -> None:
        banner = "会话已结束。按下 ENTER 继续连接其他会话，按 'r' 重新连接当前会话，或按 'q' 键退出。\n"
        insp_ended = tkd.classify_pane("ssh", banner, require_ssh_cmd=True)
        self.assertEqual(insp_ended.status, "disconnected")
        self.assertEqual(insp_ended.detail, "disconnect_marker")

        state = tkd.LoopState()
        p_ok = _pane("%1", "deploy:1.0")
        p_ended = _pane("%2", "deploy:1.1", current_cmd="ssh")
        insp_map = {
            "%1": _insp("idle_remote", screen_hash="h1"),
            "%2": insp_ended,
        }
        out = io.StringIO()
        with (
            patch("tmux_keepalive_daemon.resolve_tmux_bin", return_value="tmux"),
            patch(
                "tmux_keepalive_daemon._read_tmux_global_ui_snapshot",
                return_value=None,
            ),
            patch(
                "tmux_keepalive_daemon.list_all_panes",
                return_value=([p_ok, p_ended], ""),
            ),
            patch(
                "tmux_keepalive_daemon.inspect_pane",
                side_effect=lambda t, require_ssh_cmd=True: insp_map[t.pane_id],
            ),
            patch("tmux_keepalive_daemon._set_tmux_option", return_value=True),
            redirect_stdout(out),
        ):
            tkd._execute_tick(_cfg(), state, True, True, 10.0, update_ui=True)

        self.assertEqual(
            (state.last_global_ui_health, state.last_global_ui_detail),
            ("disc", "1↓"),
        )


if __name__ == "__main__":
    unittest.main()
