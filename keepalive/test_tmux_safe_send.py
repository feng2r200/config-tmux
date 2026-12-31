"""Unit tests for tmux_safe_send fail-closed guard behavior."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import io
import json
import subprocess
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import tmux_safe_send as tss


def _meta(
    *,
    pane_id: str = "%53",
    label: str = "deploy:2.1",
    cmd: str = "ssh",
    in_mode: str = "0",
    dead: str = "0",
    title: str = "ops@app-test-01",
) -> tss.PaneMeta:
    return tss.PaneMeta(
        pane_id=pane_id,
        label=label,
        current_cmd=cmd,
        in_mode=in_mode,
        dead=dead,
        pane_title=title,
    )


def _cp(stdout: str = "", stderr: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


class EvaluatePaneGuardTests(unittest.TestCase):
    def test_rejects_non_ssh_command(self) -> None:
        decision = tss.evaluate_pane_guard(
            _meta(cmd="zsh", title="demo-app"),
            "~/workspace/demo-app\n❯\n",
        )
        self.assertFalse(decision.ok)
        self.assertEqual(decision.code, tss.EXIT_NOT_SSH)
        self.assertEqual(decision.status, "not_ssh")

    def test_rejects_copy_mode_and_dead_pane(self) -> None:
        in_mode = tss.evaluate_pane_guard(
            _meta(in_mode="1"),
            "ops@app-test-01:~/workspace/demo-app$\n",
        )
        self.assertFalse(in_mode.ok)
        self.assertEqual(in_mode.code, tss.EXIT_PANE_MODE_OR_DEAD)

        dead = tss.evaluate_pane_guard(
            _meta(dead="1"),
            "ops@app-test-01:~/workspace/demo-app$\n",
        )
        self.assertFalse(dead.ok)
        self.assertEqual(dead.code, tss.EXIT_PANE_MODE_OR_DEAD)

    def test_rejects_auth_and_disconnect_markers(self) -> None:
        samples = [
            "Password authentication\n(user@bastion.example.com) Password:",
            "(user@bastion.example.com) Password:\n2nd Password:",
            "目标资产列表\n请选择目标资产：",
            "会话已结束。按下 ENTER 继续连接其他会话，按 'r' 重新连接当前会话，或按 'q' 键退出。",
            "Connection to bastion.example.com closed.",
            "********************************\n* 交互终端 v3.3.14 *\n********************************",
            "~/workspace/demo-app\n❯ ",
        ]
        for text in samples:
            with self.subTest(sample=text):
                decision = tss.evaluate_pane_guard(_meta(), text)
                self.assertFalse(decision.ok)
                self.assertEqual(decision.code, tss.EXIT_AUTH_OR_DISCONNECTED)
                self.assertEqual(decision.status, "auth_or_disconnected")

    def test_allows_idle_remote_prompt_even_with_old_password_in_scrollback(self) -> None:
        screen = (
            "(user@bastion.example.com) Password:\n"
            "2nd Password:******\n"
            "Welcome to Ubuntu 24.04.4 LTS\n"
            "ops@app-test-01:~/workspace/demo-app$\n"
        )
        decision = tss.evaluate_pane_guard(_meta(), screen)
        self.assertTrue(decision.ok)
        self.assertEqual(decision.code, tss.EXIT_OK)
        self.assertEqual(decision.status, "idle_remote")

    def test_busy_pane_rejected_by_default_and_allowed_with_flag(self) -> None:
        screen = "ops@app-test-01:~$ docker build .\n#12 [4/8] RUN go build\n"
        blocked = tss.evaluate_pane_guard(_meta(), screen)
        self.assertFalse(blocked.ok)
        self.assertEqual(blocked.code, tss.EXIT_BUSY)

        allowed = tss.evaluate_pane_guard(_meta(), screen, allow_busy=True)
        self.assertTrue(allowed.ok)
        self.assertEqual(allowed.code, tss.EXIT_OK)
        self.assertEqual(allowed.status, "busy_allowed")

    def test_expect_host_matches_test_and_rejects_prod(self) -> None:
        test_screen = "ops@app-test-01:~/workspace/demo-app$\n"
        ok = tss.evaluate_pane_guard(
            _meta(title="ops@app-test-01"),
            test_screen,
            expect_host="app-test-01",
        )
        self.assertTrue(ok.ok)
        self.assertEqual(ok.code, tss.EXIT_OK)

        prod_screen = "ops@app-prod-01:~/workspace/demo-app$\n"
        mismatch = tss.evaluate_pane_guard(
            _meta(label="deploy:1.1", title="ops@app-prod-01"),
            prod_screen,
            expect_host="app-test-01",
        )
        self.assertFalse(mismatch.ok)
        self.assertEqual(mismatch.code, tss.EXIT_HOST_MISMATCH)


class MainAndLockTests(unittest.TestCase):
    def test_flock_contention_returns_exit_lock_busy(self) -> None:
        pane_id = "%test_lock_contention_99999"
        meta_line = f"{pane_id}\tdeploy:2.1\tssh\t0\t0\tops@app-test-01\n"
        out = io.StringIO()
        err = io.StringIO()
        with tss.acquire_pane_lock(pane_id, 0.5) as first_locked:
            self.assertTrue(first_locked)
            with (
                patch("tmux_safe_send.subprocess.run", return_value=_cp(meta_line)),
                redirect_stdout(out),
                redirect_stderr(err),
            ):
                rc = tss.main(["-t", pane_id, "--check-only", "--lock-timeout", "0.1", "--json"])
        self.assertEqual(rc, tss.EXIT_LOCK_BUSY)
        payload = json.loads(out.getvalue())
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["status"], "lock_busy")
        lock_file = tss._lock_path_for_pane(pane_id)
        if lock_file.exists():
            lock_file.unlink()

    def test_rejects_nul_byte_in_stdin_payload(self) -> None:
        out = io.StringIO()
        with (
            patch("sys.stdin", io.StringIO("echo hi\x00world\n")),
            patch("tmux_safe_send.subprocess.run") as mock_run,
            redirect_stdout(out),
        ):
            rc = tss.main(["-t", "deploy:2.1", "--stdin", "--json"])
        self.assertEqual(rc, tss.EXIT_ERROR)
        mock_run.assert_not_called()
        payload = json.loads(out.getvalue())
        self.assertEqual(payload["status"], "invalid_payload")

    def test_main_sends_literal_and_enter(self) -> None:
        pane_id = "%test_send_99998"
        meta_line = f"{pane_id}\tdeploy:2.1\tssh\t0\t0\tops@app-test-01\n"
        screen = "ops@app-test-01:~/workspace/demo-app$\n"
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            if "display-message" in cmd:
                return _cp(meta_line)
            if "capture-pane" in cmd:
                return _cp(screen)
            return _cp("")

        out = io.StringIO()
        with patch("tmux_safe_send.subprocess.run", side_effect=fake_run), redirect_stdout(out):
            rc = tss.main(
                [
                    "-t",
                    "deploy:2.1",
                    "--expect-host",
                    "app-test-01",
                    "--json",
                    "--",
                    "ls -la",
                ]
            )
        self.assertEqual(rc, tss.EXIT_OK)
        payload = json.loads(out.getvalue())
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["sent"])
        self.assertEqual(calls[-2][-5:], ["send-keys", "-t", pane_id, "-l", "--", "ls -la"][-5:])
        self.assertEqual(calls[-2][1:], ["send-keys", "-t", pane_id, "-l", "--", "ls -la"])
        self.assertEqual(calls[-1][1:], ["send-keys", "-t", pane_id, "Enter"])
        lock_file = tss._lock_path_for_pane(pane_id)
        if lock_file.exists():
            lock_file.unlink()

    def test_main_no_enter_and_check_only(self) -> None:
        pane_id = "%test_noenter_99997"
        meta_line = f"{pane_id}\tdeploy:2.1\tssh\t0\t0\tops@app-test-01\n"
        screen = "ops@app-test-01:~/workspace/demo-app$\n"
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            if "display-message" in cmd:
                return _cp(meta_line)
            if "capture-pane" in cmd:
                return _cp(screen)
            return _cp("")

        out = io.StringIO()
        with patch("tmux_safe_send.subprocess.run", side_effect=fake_run), redirect_stdout(out):
            rc = tss.main(["-t", pane_id, "--no-enter", "--json", "--", "echo ok"])
        self.assertEqual(rc, tss.EXIT_OK)
        self.assertFalse(any(cmd[-1] == "Enter" for cmd in calls))

        calls.clear()
        out_chk = io.StringIO()
        with patch("tmux_safe_send.subprocess.run", side_effect=fake_run), redirect_stdout(out_chk):
            rc_chk = tss.main(["-t", pane_id, "--check-only", "--json"])
        self.assertEqual(rc_chk, tss.EXIT_OK)
        self.assertFalse(any("send-keys" in cmd for cmd in calls))
        self.assertFalse(json.loads(out_chk.getvalue())["sent"])

        lock_file = tss._lock_path_for_pane(pane_id)
        if lock_file.exists():
            lock_file.unlink()


if __name__ == "__main__":
    unittest.main()
