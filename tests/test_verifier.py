import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from handoff_app import handoff
from handoff_app import verifier
from handoff_app.verifier import VerificationResult, detect_verification_command, run_verification


class TestVerifier(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp_dir.name)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_run_verification_success(self):
        result = run_verification(self.workspace, command="echo 'tests passed'")
        self.assertIsNotNone(result)
        self.assertTrue(result.passed)
        self.assertEqual(result.exit_code, 0)
        self.assertIn("tests passed", result.stdout)
        self.assertEqual(result.stderr, "")
        self.assertGreater(result.duration_seconds, 0.0)
        self.assertIsNone(result.error_message)

    def test_run_verification_failure_captures_stdout_stderr(self):
        result = run_verification(
            self.workspace,
            command="python3 -c \"import sys; sys.stdout.write('out text\\n'); sys.stderr.write('err text\\n'); sys.exit(2)\""
        )
        self.assertIsNotNone(result)
        self.assertFalse(result.passed)
        self.assertEqual(result.exit_code, 2)
        self.assertIn("out text", result.stdout)
        self.assertIn("err text", result.stderr)
        self.assertIn("exit code 2", result.error_message)

    def test_run_verification_launch_error(self):
        result = run_verification(self.workspace, command="nonexistent_binary_for_testing_12345 --arg")
        self.assertIsNotNone(result)
        self.assertFalse(result.passed)
        self.assertEqual(result.exit_code, 127)
        self.assertIn("Failed to execute command", result.error_message)

    def test_run_verification_timeout(self):
        result = run_verification(self.workspace, command="python3 -c \"import time; time.sleep(10)\"", timeout=1)
        self.assertIsNotNone(result)
        self.assertFalse(result.passed)
        self.assertEqual(result.exit_code, -1)
        self.assertIn("timed out after 1 seconds", result.error_message)

    def test_run_verification_cooperative_cancellation(self):
        cancel_file = self.workspace / "cancel.signal"
        cancel_file.touch()
        result = run_verification(self.workspace, command="echo 'should not run'", cancel_path=cancel_file)
        self.assertIsNotNone(result)
        self.assertFalse(result.passed)
        self.assertEqual(result.exit_code, 130)
        self.assertIn("cancelled before launch", result.error_message)

    def test_run_verification_large_output_does_not_deadlock(self):
        result = run_verification(
            self.workspace,
            command="python3 -c \"import sys; sys.stdout.write('A' * (1024 * 1024))\"",
            timeout=10,
        )
        self.assertIsNotNone(result)
        self.assertTrue(result.passed)
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(len(result.stdout), 1024 * 1024)

    def test_structured_logger_low_cardinality(self):
        records = []
        class TestHandler(logging.Handler):
            def emit(self, record):
                records.append(record)

        handler = TestHandler()
        old_level = verifier.logger.level
        verifier.logger.setLevel(logging.INFO)
        verifier.logger.addHandler(handler)
        try:
            verifier.log.info({"command": "cmd1", "exit_code": 0}, "Verification finished")
            verifier.log.info({"command": "cmd2", "exit_code": 1}, "Verification finished")
            self.assertEqual(len(records), 2)
            self.assertEqual(records[0].getMessage(), "Verification finished")
            self.assertEqual(records[1].getMessage(), "Verification finished")
            self.assertEqual(records[0].command, "cmd1")
            self.assertEqual(records[1].command, "cmd2")
        finally:
            verifier.logger.removeHandler(handler)
            verifier.logger.setLevel(old_level)

    def test_detect_package_json_with_test_script(self):
        pkg = self.workspace / "package.json"
        pkg.write_text(json.dumps({"scripts": {"test": "jest"}}))
        cmd = detect_verification_command(self.workspace)
        self.assertEqual(cmd, "npm run test")

    def test_detect_package_json_without_test_script(self):
        pkg = self.workspace / "package.json"
        pkg.write_text(json.dumps({"scripts": {"build": "tsc"}}))
        cmd = detect_verification_command(self.workspace)
        self.assertIsNone(cmd)

    def test_detect_package_json_malformed(self):
        pkg = self.workspace / "package.json"
        pkg.write_text("{malformed json")
        cmd = detect_verification_command(self.workspace)
        self.assertIsNone(cmd)

    def test_detect_pytest_ini(self):
        ini = self.workspace / "pytest.ini"
        ini.write_text("[pytest]\n")
        cmd = detect_verification_command(self.workspace)
        self.assertEqual(cmd, "pytest")

    def test_detect_pyproject_toml_with_pytest(self):
        toml = self.workspace / "pyproject.toml"
        toml.write_text("[tool.pytest.ini_options]\nminversion = '6.0'\n")
        cmd = detect_verification_command(self.workspace)
        self.assertEqual(cmd, "pytest")

    def test_detect_setup_cfg_with_pytest(self):
        cfg = self.workspace / "setup.cfg"
        cfg.write_text("[tool:pytest]\n")
        cmd = detect_verification_command(self.workspace)
        self.assertEqual(cmd, "pytest")

    def test_detect_python_unittest_tests_dir(self):
        tests_dir = self.workspace / "tests"
        tests_dir.mkdir()
        cmd = detect_verification_command(self.workspace)
        self.assertEqual(cmd, "python3 -m unittest discover tests")

    def test_detect_python_uses_existing_test_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "pyproject.toml").write_text("[project]\nname = 'x'\n")
            self.assertIsNone(verifier.detect_verification_command(tmp))
            Path(tmp, "test").mkdir()
            self.assertEqual(verifier.detect_verification_command(tmp),
                             "python3 -m unittest discover test")

    def test_detect_cargo_toml(self):
        cargo = self.workspace / "Cargo.toml"
        cargo.write_text("[package]\nname = 'test'\n")
        cmd = detect_verification_command(self.workspace)
        self.assertEqual(cmd, "cargo test")

    def test_detect_no_suite_returns_none(self):
        cmd = detect_verification_command(self.workspace)
        self.assertIsNone(cmd)
        res = run_verification(self.workspace)
        self.assertIsNone(res)

    def test_explicit_command_overrides_detection(self):
        pkg = self.workspace / "package.json"
        pkg.write_text(json.dumps({"scripts": {"test": "jest"}}))
        res = run_verification(self.workspace, command="echo 'override'")
        self.assertIsNotNone(res)
        self.assertEqual(res.command, "echo 'override'")
        self.assertTrue(res.passed)

    def test_serialization_and_deserialization(self):
        res = VerificationResult(
            passed=True,
            command="echo hi",
            exit_code=0,
            duration_seconds=0.123,
            stdout="hi\n",
            stderr="",
            error_message=None,
        )
        d = res.to_dict()
        res2 = VerificationResult.from_dict(d)
        self.assertEqual(res, res2)


class TestHandoffVerificationLifecycle(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.run_dir = self.root / ".handoff" / "runs" / "test_run"
        self.run_dir.mkdir(parents=True)
        self.worker_ws = self.root / "worker_ws"
        self.worker_ws.mkdir()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_worker_verification_success_records_result(self):
        assignment = {"title": "Task 1", "worker_prompt": "Do task", "success_criterion": "Done"}
        mock_result = {"summary": "all done", "findings": [], "files_examined": [],
                       "recommended_changes": [], "unresolved_questions": []}

        with mock.patch.object(handoff.agent_cli, "run", return_value=(None, mock_result)), \
             mock.patch.object(verifier, "run_verification", return_value=VerificationResult(
                 passed=True, command="test_cmd", exit_code=0, duration_seconds=0.1, stdout="ok", stderr=""
             )):
            rec = handoff.run_worker(self.run_dir, assignment, "01", "agy", "model", "low",
                                     self.worker_ws, verify_cmd="test_cmd")

        self.assertEqual(rec["status"], "completed")
        self.assertIn("verification_result", rec)
        self.assertTrue(rec["verification_result"]["passed"])
        saved_rec = json.loads((self.run_dir / "workers" / "01" / "result.json").read_text())
        self.assertEqual(saved_rec["status"], "completed")
        self.assertIn("verification_result", saved_rec)

    def test_worker_verification_failure_marks_failed(self):
        assignment = {"title": "Task 1", "worker_prompt": "Do task", "success_criterion": "Done"}
        mock_result = {"summary": "all done", "findings": [], "files_examined": [],
                       "recommended_changes": [], "unresolved_questions": []}

        with mock.patch.object(handoff.agent_cli, "run", return_value=(None, mock_result)), \
             mock.patch.object(verifier, "run_verification", return_value=VerificationResult(
                 passed=False, command="test_cmd", exit_code=1, duration_seconds=0.1,
                 stdout="", stderr="AssertionError", error_message="Command failed with exit code 1"
             )):
            rec = handoff.run_worker(self.run_dir, assignment, "01", "agy", "model", "low",
                                     self.worker_ws, verify_cmd="test_cmd")

        self.assertEqual(rec["status"], "failed")
        self.assertIn("verification failed", rec["error"])
        self.assertIn("verification_result", rec)
        self.assertFalse(rec["verification_result"]["passed"])
        saved_rec = json.loads((self.run_dir / "workers" / "01" / "result.json").read_text())
        self.assertEqual(saved_rec["status"], "failed")
        self.assertFalse(saved_rec["verification_result"]["passed"])

    def test_worker_cross_read_failure_preserved_over_verification(self):
        assignment = {"title": "Task 1", "worker_prompt": "Do task", "success_criterion": "Done"}
        mock_result = {"summary": "all done", "findings": [], "files_examined": [],
                       "recommended_changes": [], "unresolved_questions": []}

        def fake_agent_run(*args, **kwargs):
            events_file = self.run_dir / "workers" / "02" / "events.jsonl"
            events_file.parent.mkdir(parents=True, exist_ok=True)
            events_file.write_text(json.dumps({
                "type": "item.started",
                "item": {"type": "command_execution", "command": "cat .handoff/runs/r/workers/01/result.json"}
            }) + "\n")
            return None, mock_result

        with mock.patch.object(handoff.agent_cli, "run", side_effect=fake_agent_run), \
             mock.patch.object(verifier, "run_verification") as mock_v:
            rec = handoff.run_worker(self.run_dir, assignment, "02", "agy", "model", "low",
                                     self.worker_ws, verify_cmd="test_cmd")

        self.assertEqual(rec["status"], "failed")
        self.assertIn("Worker inspected another worker's run artifacts: 01", rec["error"])
        # Verification shouldn't even be run if status became failed
        mock_v.assert_not_called()

    def test_supervise_integration_verification_failure_prevents_completed(self):
        state_file = self.run_dir / "state.json"
        plan_file = self.run_dir / "plan.json"
        state = {
            "status": "delegated",
            "task": "Test task",
            "workspace": str(self.worker_ws),
            "leader": "codex",
            "coordinator_model": "test_model",
            "leader_effort": "low",
            "follower": "agy",
            "worker_model": "test_model",
            "follower_effort": "low",
            "isolation_mode": "in-place",
            "workers": [{"id": "01", "title": "w1", "status": "pending"}],
            "verify_cmd": "broken_command"
        }
        plan = {
            "workers": [{"title": "w1", "worker_prompt": "do w1", "success_criterion": "ok"}]
        }
        state_file.write_text(json.dumps(state))
        plan_file.write_text(json.dumps(plan))

        review_prompt_seen = []
        def fake_lead_review(agent, model, effort, workspace, prompt, schema, log, **kwargs):
            review_prompt_seen.append(prompt)
            return None, {"verdict": "approve", "summary": "Review done", "findings": [], "required_changes": [], "changed_files": []}

        with mock.patch.object(handoff, "run_worker", return_value={
            "id": "01", "title": "w1", "status": "completed", "commit": None
        }), mock.patch.object(verifier, "run_verification", return_value=VerificationResult(
            passed=False, command="broken_command", exit_code=1, duration_seconds=0.5,
            stdout="fail stdout", stderr="fail stderr", error_message="Failed exit 1"
        )), mock.patch.object(handoff.agent_cli, "run", side_effect=fake_lead_review), \
           mock.patch.object(handoff.run_control, "RunOwner"):
            handoff.supervise(self.run_dir)

        updated_state = json.loads(state_file.read_text())
        self.assertEqual(updated_state["status"], "completed_with_errors")
        self.assertTrue((self.run_dir / "verification.json").is_file())
        v_saved = json.loads((self.run_dir / "verification.json").read_text())
        self.assertFalse(v_saved["passed"])
        self.assertEqual(v_saved["command"], "broken_command")

        aggregate = json.loads((self.run_dir / "aggregate.json").read_text())
        self.assertIn("verification", aggregate)
        self.assertFalse(aggregate["verification"]["passed"])

        self.assertTrue(len(review_prompt_seen) > 0)
        self.assertIn("Integration verification (broken_command): FAILED", review_prompt_seen[0])
        self.assertIn("fail stderr", review_prompt_seen[0])

    def test_worker_verification_failure_excludes_from_integration(self):
        w1_result = {
            "id": "01", "name": "w01", "status": "failed",
            "commit": "sha1", "files_changed": ["a.txt"],
            "verification_result": {"passed": False, "command": "cmd", "exit_code": 1}
        }
        w2_result = {
            "id": "02", "name": "w02", "status": "completed",
            "commit": "sha2", "files_changed": ["b.txt"],
            "verification_result": {"passed": True, "command": "cmd", "exit_code": 0}
        }
        mock_base = mock.MagicMock()
        mock_base.sha = "rootsha"
        state = {"changes": {}}
        aggregate = {"workers": [w1_result, w2_result]}
        with mock.patch("handoff_app.isolation.integrate", return_value={"head": "headsha", "merged": ["w02"], "conflicts": {}, "workspace_drift": []}), \
             mock.patch("handoff_app.isolation.export_patch", return_value={"patch": str(self.run_dir / "final.patch"), "shortstat": "1 file", "bytes": 100}), \
             mock.patch("handoff_app.isolation.drift", return_value=[]):
            integration = handoff.integrate_changes(self.run_dir, state, mock_base, aggregate)
            self.assertIn("w02", integration["merged"])
            self.assertNotIn("w01", integration["merged"])
            self.assertEqual(integration["excluded_failed_workers"], ["01"])


if __name__ == "__main__":
    unittest.main()
