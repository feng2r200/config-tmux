"""Unit and isolated end-to-end tests for tmux_keepalive CLI and daemon locking."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import io
import json
import os
import subprocess
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import tmux_keepalive as cli
import tmux_keepalive_daemon as ka


class TargetClassificationTests(unittest.TestCase):
    def test_valid_targets(self) -> None:
        self.assertEqual(cli.classify_target_spec("deploy"), ("paused_sessions", "deploy"))
        self.assertEqual(cli.classify_target_spec("deploy:*.*"), ("paused_sessions", "deploy"))
        self.assertEqual(cli.classify_target_spec("deploy:*"), ("paused_sessions", "deploy"))
        self.assertEqual(cli.classify_target_spec("deploy:"), ("paused_sessions", "deploy"))
        self.assertEqual(cli.classify_target_spec("deploy:1"), ("paused_windows", "deploy:1"))
        self.assertEqual(cli.classify_target_spec("deploy:1.*"), ("paused_windows", "deploy:1"))
        self.assertEqual(cli.classify_target_spec("deploy:1.2"), ("paused_panes", "deploy:1.2"))
        self.assertEqual(cli.classify_target_spec("%49"), ("paused_panes", "%49"))

    def test_invalid_targets(self) -> None:
        for bad in ("", "   ", "%", "%abc", "*", ":1", "deploy:1.", "deploy:*.1", "deploy:1:2", "a b"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                cli.classify_target_spec(bad)


class AtomicControlUpdateTests(unittest.TestCase):
    def test_pause_resume_toggle_target_lists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctrl = root / "control.json"
            state_dir = root / "state"
            ctrl.write_text(json.dumps(cli.DEFAULT_CONTROL_DATA), encoding="utf-8")

            cli.update_control_json(
                ctrl, state_dir, lambda d: cli._mutate_target_lists(d, ["deploy:1", "deploy:1"], "pause")
            )
            data = json.loads(ctrl.read_text(encoding="utf-8"))
            self.assertEqual(data["paused_windows"], ["deploy:1"])

            cli.update_control_json(
                ctrl, state_dir, lambda d: cli._mutate_target_lists(d, ["deploy:1.2", "%49"], "toggle")
            )
            data = json.loads(ctrl.read_text(encoding="utf-8"))
            self.assertEqual(data["paused_panes"], ["deploy:1.2", "%49"])

            cli.update_control_json(
                ctrl, state_dir, lambda d: cli._mutate_target_lists(d, ["deploy:1", "%49"], "toggle")
            )
            data = json.loads(ctrl.read_text(encoding="utf-8"))
            self.assertEqual(data["paused_windows"], [])
            self.assertEqual(data["paused_panes"], ["deploy:1.2"])

            cli.update_control_json(
                ctrl, state_dir, lambda d: cli._mutate_target_lists(d, ["deploy:1.2"], "resume")
            )
            data = json.loads(ctrl.read_text(encoding="utf-8"))
            self.assertEqual(data["paused_panes"], [])

    def test_global_flag_parsing_before_and_after_subcommand(self) -> None:
        argv1 = cli._inject_default_subcommand(["--control", "/tmp/a.json", "--json"])
        self.assertEqual(argv1[0], "toggle")
        args1 = cli.build_arg_parser().parse_args(argv1)
        self.assertEqual(args1.control, Path("/tmp/a.json"))
        self.assertTrue(args1.json)

        argv2 = cli._inject_default_subcommand(["status", "--control", "/tmp/b.json", "--json"])
        args2 = cli.build_arg_parser().parse_args(argv2)
        self.assertEqual(args2.command, "status")
        self.assertEqual(args2.control, Path("/tmp/b.json"))
        self.assertTrue(args2.json)


class LegacyPsParsingTests(unittest.TestCase):
    def test_parse_daemon_cmdline_precision(self) -> None:
        default_ctrl = ka.DEFAULT_CONTROL_PATH.resolve(strict=False)
        self.assertEqual(
            cli._parse_daemon_control_from_cmdline(
                "python3 -u /some/dir/tmux_keepalive_daemon.py"
            ),
            default_ctrl,
        )
        self.assertEqual(
            cli._parse_daemon_control_from_cmdline(
                f"/opt/homebrew/Cellar/python@3.15/3.15.0/Frameworks/Python.framework/Versions/3.15/Resources/Python.app/Contents/MacOS/Python -u /some/dir/tmux_keepalive_daemon.py --control {default_ctrl}"
            ),
            default_ctrl,
        )
        self.assertEqual(
            cli._parse_daemon_control_from_cmdline(
                "python3.12 -B -W ignore /some/dir/tmux_keepalive_daemon.py --control=/tmp/other.json"
            ),
            Path("/tmp/other.json").resolve(strict=False),
        )
        self.assertEqual(
            cli._parse_daemon_control_from_cmdline(
                f"/some/dir/tmux_keepalive_daemon.py --control {default_ctrl}"
            ),
            default_ctrl,
        )
        self.assertEqual(
            cli._parse_daemon_control_from_cmdline(
                "python3 -u -- /some/dir/tmux_keepalive_daemon.py"
            ),
            default_ctrl,
        )

        # Negative cases: shells, linters, editors, python -m/-c, --once, non-python tools
        negatives = (
            'zsh -c "ruff check /some/dir/tmux_keepalive_daemon.py && tmux-keepalive status"',
            "ruff check /some/dir/tmux_keepalive_daemon.py",
            "nvim /some/dir/tmux_keepalive_daemon.py",
            "python3 -m py_compile /some/dir/tmux_keepalive_daemon.py",
            "python3 -c \"print('tmux_keepalive_daemon.py')\"",
            "python3 -u /some/dir/tmux_keepalive_daemon.py --once",
            "python3-config --cflags /some/dir/tmux_keepalive_daemon.py",
            "python3 -u /some/dir/other.py",
            "python3 -u /some/dir/other.py --control /some/dir/tmux_keepalive_daemon.py",
        )
        for cmdline in negatives:
            with self.subTest(cmdline=cmdline):
                self.assertIsNone(cli._parse_daemon_control_from_cmdline(cmdline))


class DaemonLockAndPauseSyncTests(unittest.TestCase):
    def test_second_daemon_rejected_without_clearing_ui(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctrl = root / "control.json"
            state_dir = root / "state"
            lock_path = ka.lock_path_for_control(ctrl, state_dir=state_dir)

            fd, owner = ka.acquire_daemon_lock(lock_path, ctrl)
            self.assertIsNotNone(fd)
            self.assertEqual(owner, {})
            try:
                out = io.StringIO()
                with (
                    patch("tmux_keepalive_daemon._clear_all_ui_states") as mock_clear,
                    redirect_stdout(out),
                ):
                    rc = ka.run_daemon(ctrl, once=False, state_dir=state_dir, use_lock=True)
                self.assertEqual(rc, 2)
                self.assertIn("already running", out.getvalue())
                mock_clear.assert_not_called()
            finally:
                ka.release_daemon_lock(fd)

    def test_pause_transition_syncs_ui_immediately(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctrl = root / "control.json"
            state_dir = root / "state"
            base = dict(cli.DEFAULT_CONTROL_DATA)
            base["check_interval_sec"] = 300
            ctrl.write_text(json.dumps(base), encoding="utf-8")

            calls: list[list[str]] = []
            tick_count = 0

            class _TwoTickEvent:
                def is_set(self) -> bool:
                    return tick_count >= 2

                def set(self) -> None:
                    nonlocal tick_count
                    tick_count = 2

                def wait(self, _timeout: float) -> bool:
                    nonlocal tick_count
                    tick_count += 1
                    if tick_count == 1:
                        paused_data = dict(base)
                        paused_data["paused"] = True
                        ctrl.write_text(json.dumps(paused_data), encoding="utf-8")
                    return False

            def fake_set(_tmux_bin: str, args: list[str]) -> bool:
                calls.append(args)
                return True

            with (
                patch("tmux_keepalive_daemon.threading.Event", _TwoTickEvent),
                patch("tmux_keepalive_daemon.signal.signal"),
                patch("tmux_keepalive_daemon.resolve_tmux_bin", return_value="tmux"),
                patch("tmux_keepalive_daemon.list_all_panes", return_value=([], "")),
                patch(
                    "tmux_keepalive_daemon._read_tmux_global_ui_snapshot",
                    return_value=None,
                ),
                patch("tmux_keepalive_daemon._set_tmux_option", side_effect=fake_set),
                redirect_stdout(io.StringIO()),
            ):
                rc = ka.run_daemon(
                    ctrl, once=False, state_dir=state_dir, use_lock=True, sync_ui=True
                )

            self.assertEqual(rc, 0)
            self.assertIn(["-g", "@keepalive_state", "active"], calls)
            self.assertIn(["-g", "@keepalive_state", "paused"], calls)


class LogPruningTests(unittest.TestCase):
    def test_prune_log_removes_oversized_and_legacy_backup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "daemon.log"
            legacy_path = Path(tmp) / "daemon.log.1"
            log_path.write_bytes(b"x" * 128)
            legacy_path.write_bytes(b"old")

            # Below limit: keeps log_path, still cleans up legacy rotated backup
            cli._prune_log_if_needed(log_path, max_bytes=256)
            self.assertTrue(log_path.exists())
            self.assertFalse(legacy_path.exists())

            # At/above limit: removes oversized log_path without creating backup
            cli._prune_log_if_needed(log_path, max_bytes=128)
            self.assertFalse(log_path.exists())
            self.assertFalse(legacy_path.exists())

    def test_truncate_stdout_if_oversized(self) -> None:
        # Non-file stdout (StringIO) must be a no-op
        with redirect_stdout(io.StringIO()):
            self.assertFalse(ka.truncate_stdout_if_oversized(max_bytes=10))

        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "daemon.log"
            log_path.write_bytes(b"a" * 200)
            with open(log_path, "a", encoding="utf-8") as fh, redirect_stdout(fh):
                self.assertFalse(ka.truncate_stdout_if_oversized(max_bytes=512))
                self.assertTrue(ka.truncate_stdout_if_oversized(max_bytes=100))
            content = log_path.read_text(encoding="utf-8")
            self.assertIn("log cleared (exceeded 100 bytes)", content)
            self.assertLess(len(content), 100)


class EndToEndCliLifecycleTests(unittest.TestCase):
    def _run_cli(
        self, *args: str, env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-u", str(Path(_SCRIPT_DIR) / "tmux_keepalive.py"), *args],
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )

    def _wait_for_log(self, log_path: Path, needle: str, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if log_path.exists() and needle in log_path.read_text(encoding="utf-8", errors="replace"):
                return True
            time.sleep(0.1)
        return False

    def test_full_isolated_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctrl = root / "isolated_control.json"
            state_dir = root / "state"
            tmux_tmpdir = root / "tmux_tmp"
            tmux_tmpdir.mkdir(mode=0o700, exist_ok=True)
            iso_env = os.environ.copy()
            iso_env.pop("TMUX", None)
            iso_env.pop("TMUX_PANE", None)
            iso_env["TMUX_TMPDIR"] = str(tmux_tmpdir)
            iso_cfg = {
                "paused": False,
                "paused_sessions": [],
                "paused_windows": [],
                "paused_panes": [],
                "sessions": ["__nonexistent_ka_test_session__"],
                "windows": [],
                "panes": [],
                "check_interval_sec": 5,
                "idle_threshold_sec": 180,
                "interval_sec": 180,
                "pane_intervals": {},
                "pane_idle_thresholds": {},
            }
            ctrl.write_text(json.dumps(iso_cfg), encoding="utf-8")
            base_args = ("--control", str(ctrl), "--state-dir", str(state_dir))
            log_path = ka.log_path_for_control(ctrl, state_dir=state_dir)
            lock_path = ka.lock_path_for_control(ctrl, state_dir=state_dir)

            try:
                # Initially stopped
                res = self._run_cli("is-active", *base_args, "-q", env=iso_env)
                self.assertEqual(res.returncode, 3)

                # toggle (stopped -> active)
                res = self._run_cli("toggle", *base_args, "--json", env=iso_env)
                self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
                started = json.loads(res.stdout)
                self.assertEqual(started["state"], "active")
                self.assertEqual(len(started["pids"]), 1)
                pid1 = started["pids"][0]

                # on while active (idempotent, same PID)
                res = self._run_cli("on", *base_args, "--json", env=iso_env)
                self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
                on_data = json.loads(res.stdout)
                self.assertEqual(on_data["action"], "already_active")
                self.assertEqual(on_data["pids"], [pid1])

                # Direct second daemon spawn must fail with exit 2
                dup = subprocess.run(
                    [
                        sys.executable,
                        "-u",
                        str(Path(_SCRIPT_DIR) / "tmux_keepalive_daemon.py"),
                        "--control",
                        str(ctrl),
                        "--state-dir",
                        str(state_dir),
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=5.0,
                    env=iso_env,
                )
                self.assertEqual(dup.returncode, 2, dup.stdout + dup.stderr)

                # pause
                res = self._run_cli("pause", *base_args, "--json", env=iso_env)
                self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
                self.assertEqual(
                    self._run_cli("is-active", *base_args, "-q", env=iso_env).returncode, 2
                )
                self.assertTrue(self._wait_for_log(log_path, "PAUSED (all panes)"))

                # toggle while paused -> resumes
                res = self._run_cli("toggle", *base_args, "--json", env=iso_env)
                self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
                resumed = json.loads(res.stdout)
                self.assertEqual(resumed["state"], "active")
                self.assertEqual(resumed["action"], "resumed")
                self.assertEqual(
                    self._run_cli("is-active", *base_args, "-q", env=iso_env).returncode, 0
                )
                self.assertTrue(self._wait_for_log(log_path, "RESUMED"))

                # toggle target window twice
                res = self._run_cli("toggle", "deploy:1", *base_args, "--json", env=iso_env)
                self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
                self.assertEqual(json.loads(ctrl.read_text(encoding="utf-8"))["paused_windows"], ["deploy:1"])
                res = self._run_cli("toggle", "deploy:1", *base_args, "--json", env=iso_env)
                self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
                self.assertEqual(json.loads(ctrl.read_text(encoding="utf-8"))["paused_windows"], [])

                # status --json structure
                res = self._run_cli("status", *base_args, "--json", env=iso_env)
                self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
                st = json.loads(res.stdout)
                self.assertEqual(st["state"], "active")
                self.assertTrue(st["running"])
                self.assertEqual(st["pids"], [pid1])
                self.assertIn("matched_panes", st)

                # toggle while active -> stops cleanly
                res = self._run_cli("toggle", *base_args, "--json", env=iso_env)
                self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
                stopped = json.loads(res.stdout)
                self.assertEqual(stopped["state"], "stopped")
                self.assertEqual(stopped["stopped_pids"], [pid1])
                self.assertEqual(
                    self._run_cli("is-active", *base_args, "-q", env=iso_env).returncode, 3
                )
                owner_pid, _ = cli.probe_lock_owner(lock_path)
                self.assertIsNone(owner_pid)

                # off while stopped -> idempotent exit 0
                res = self._run_cli("off", *base_args, "--json", env=iso_env)
                self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
                self.assertEqual(json.loads(res.stdout)["action"], "already_stopped")
            finally:
                cli.stop_daemons(ctrl, lock_path, force=True)


if __name__ == "__main__":
    unittest.main()
