import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from handoff_app import agent_cli, handoff


class AgyAdapterTests(unittest.TestCase):
    def test_stream_input_uses_documented_event_and_no_print_flag(self):
        prompt = 'Keep Unicode: नमस्ते\n"quoted"'
        argv, stdin = agent_cli.command("agy", "model", "low", Path("."), prompt, None,
                                        role="follower")
        self.assertNotIn("-p", argv)
        self.assertNotIn("--print", argv)
        self.assertEqual(json.loads(stdin), {"event": "user", "message": {"content": prompt}})
        self.assertEqual(len(stdin.splitlines()), 1)

    def test_preflight_rejects_cli_without_stream_input(self):
        with mock.patch.object(agent_cli.subprocess, "run", return_value=
                               subprocess.CompletedProcess([], 0, "--print --output-format", "")):
            with self.assertRaisesRegex(ValueError, "Unsupported Antigravity CLI"):
                agent_cli.preflight("agy")

    def test_failed_cli_reports_redacted_stderr(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            def fail(*args, **kwargs):
                args[4].write_text("protocol rejected test-secret-value")
                return 2

            with mock.patch.dict(os.environ, {"GOOGLE_API_KEY": "test-secret-value"}), \
                 mock.patch.object(agent_cli.process_runner, "run", side_effect=fail):
                with self.assertRaisesRegex(RuntimeError, "protocol rejected \\[REDACTED\\]"):
                    agent_cli.run("agy", "model", None, root, "task", None,
                                  root / "events.jsonl", role="follower")

    def test_zero_successful_workers_skips_verification_and_review(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            state = {"status": "delegated", "workspace": directory, "task": "task",
                     "worker_model": "model", "isolation_mode": "in-place",
                     "workers": [{"id": "01", "status": "pending"}]}
            handoff.save(run / "state.json", state)
            handoff.save(run / "plan.json", {"workers": [{"title": "task"}]})
            with mock.patch.object(handoff, "run_worker", return_value={
                    "id": "01", "status": "failed", "error": "missing event"}), \
                 mock.patch.object(handoff.agent_cli, "run") as review, \
                 mock.patch.object(handoff.verifier, "run_verification") as verify:
                handoff._supervise(run, state)
            saved = json.loads((run / "state.json").read_text())
            self.assertEqual(saved["status"], "failed")
            self.assertIn("Zero successful workers", saved["error"])
            self.assertIn("missing event", saved["error"])
            self.assertEqual(saved["changes"]["state"], "none")
            review.assert_not_called()
            verify.assert_not_called()

    @unittest.skipUnless(os.environ.get("HANDOFF_TEST_AGY_LIVE") == "1",
                         "Set HANDOFF_TEST_AGY_LIVE=1 to run the installed CLI")
    def test_real_cli_delivers_prompt_and_structured_result(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            agent_cli.preflight("agy")
            _, result = agent_cli.run(
                "agy", os.environ.get("HANDOFF_TEST_AGY_MODEL", "gemini-3.8-flash-low"),
                "low", root,
                "Do not use tools. Return summary exactly HANDOFF_STDIN_7d941. "
                "Return all four array fields empty.",
                handoff.ROOT / "schemas" / "worker.schema.json", root / "events.jsonl",
                role="follower", timeout=90)
            self.assertEqual(result, {"summary": "HANDOFF_STDIN_7d941", "findings": [],
                                      "files_examined": [], "recommended_changes": [],
                                      "unresolved_questions": []})
