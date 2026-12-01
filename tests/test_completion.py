import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

from handoff_app import completion, handoff


class CompletionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp.name).resolve()
        self.run = self.workspace / ".handoff/runs/test-run"
        self.run.mkdir(parents=True)
        self.state = {"status": "workers_running", "workspace": str(self.workspace)}
        handoff.save(self.run / "state.json", self.state)

    def tearDown(self):
        self.temp.cleanup()

    def finish(self, status="completed"):
        self.state.update(status=status, completed_at=123)
        handoff.save(self.run / "state.json", self.state)

    def notifier(self, failing=False):
        script = self.workspace / "notifier with spaces.py"
        script.write_text(
            "import json, pathlib, sys\n"
            "event = json.load(sys.stdin)\n"
            "with pathlib.Path('received.jsonl').open('a') as f:\n"
            "    f.write(json.dumps({'event': event, 'argument': sys.argv[1]}) + '\\n')\n"
            + ("sys.exit(7)\n" if failing else ""))
        return [sys.executable, str(script), "literal $(touch unwanted) `echo bad`"]

    def test_wait_returns_only_after_terminal_state_and_retry_clears_marker(self):
        waiting = threading.Event()
        result = []

        def wait():
            waiting.set()
            result.append(completion.wait(self.run, timeout=2, interval=0.01))

        thread = threading.Thread(target=wait)
        thread.start()
        try:
            self.assertTrue(waiting.wait(1))
            self.assertEqual(result, [])
            self.finish()
            thread.join(3)
            self.assertFalse(thread.is_alive())
            self.assertEqual(result[0]["status"], "completed")
            self.assertEqual(json.loads((self.run / "completion.json").read_text()), result[0])
            self.state["status"] = "workers_running"
            handoff.save(self.run / "state.json", self.state, allow_terminal_update=True)
            self.assertFalse((self.run / "completion.json").exists())
        finally:
            thread.join(3)

    def test_timeout_leaves_run_running(self):
        with self.assertRaises(TimeoutError):
            completion.wait(self.run, timeout=0.02, interval=0.01)
        self.assertEqual(json.loads((self.run / "state.json").read_text())["status"],
                         "workers_running")
        self.assertFalse((self.run / "completion.json").exists())

    def test_invalid_timeouts_fail_before_waiting(self):
        for timeout in (0, -1, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                completion.wait(self.run, timeout=timeout)

    def test_cli_terminal_exit_codes_and_json(self):
        for status, code in (("completed", 0), ("failed", 1),
                             ("cancelled", 1), ("completed_with_errors", 1)):
            self.state.update(status=status, completed_at=123)
            handoff.save(self.run / "state.json", self.state, allow_terminal_update=True)
            result = subprocess.run([sys.executable, str(handoff.ROOT / "handoff.py"),
                                     "wait", str(self.run)], capture_output=True, text=True)
            self.assertEqual(result.returncode, code, result.stderr)
            self.assertEqual(json.loads(result.stdout)["status"], status)
            self.assertEqual(result.stderr, "")

    def test_callback_receives_json_and_literal_argv_once(self):
        self.finish()
        event = completion.wait(self.run)
        command = self.notifier()
        threads = [threading.Thread(target=completion.notify,
                                    args=(self.run, event, command)) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(3)
            self.assertFalse(thread.is_alive())
        rows = (self.run / "received.jsonl").read_text().splitlines()
        self.assertEqual(len(rows), 1)
        self.assertEqual(json.loads(rows[0]), {"event": event, "argument": command[-1]})
        self.assertFalse((self.run / "unwanted").exists())
        self.assertEqual(json.loads((self.run / "notification.json").read_text())["status"],
                         "delivered")

    def test_failed_callback_records_failure_without_changing_outcome_or_retrying(self):
        self.finish()
        event = completion.wait(self.run)
        command = self.notifier(failing=True)
        with self.assertRaises(subprocess.CalledProcessError):
            completion.notify(self.run, event, command)
        completion.notify(self.run, event, command)
        self.assertEqual(len((self.run / "received.jsonl").read_text().splitlines()), 1)
        self.assertEqual(json.loads((self.run / "notification.json").read_text())["status"],
                         "failed")
        self.assertEqual(json.loads((self.run / "state.json").read_text())["status"], "completed")

    def test_callback_rejects_shell_strings_and_invalid_arrays(self):
        for value in ('"echo finished"', '[]', '[1]', '[""]', '["x", null]', '{broken'):
            with self.assertRaises(ValueError):
                completion.callback_argv(value)

    def test_cli_keeps_notifier_output_out_of_completion_json(self):
        self.finish()
        command = [sys.executable, "-c", "print('notifier output')"]
        result = subprocess.run([sys.executable, str(handoff.ROOT / "handoff.py"), "wait",
                                 str(self.run), "--on-complete", json.dumps(command)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["status"], "completed")
        self.assertIn("notifier output", result.stderr)

    def test_start_preserves_stdout_and_agent_file_and_launches_detached_notifier(self):
        agent_file = self.workspace / "AGENTS.md"
        agent_file.write_text("Existing project rules\n")
        plan = self.workspace / "plan.json"
        plan.write_text(json.dumps({"workers": [{"title": "test", "worker_prompt": "test",
                                                "success_criterion": "test"}]}))
        stdout, stderr = io.StringIO(), io.StringIO()
        real_popen = subprocess.Popen
        waiters = []

        def popen(argv, **kwargs):
            if "supervise" in argv:
                return mock.Mock(pid=999999)
            proc = real_popen(argv, **kwargs)
            if "wait" in argv:
                self.assertTrue(kwargs["start_new_session"])
                waiters.append(proc)
            return proc

        with mock.patch.object(handoff, "REGISTRY", self.workspace / "registry.jsonl"), \
             mock.patch.object(handoff, "ensure_dashboard"), \
             mock.patch.object(handoff.run_control, "record_owner"), \
             mock.patch.object(handoff.agent_cli, "preflight"), \
             mock.patch.object(handoff.subprocess, "Popen", side_effect=popen), \
             mock.patch("sys.stdout", stdout), mock.patch("sys.stderr", stderr):
            handoff.start("test", 1, self.workspace, leader_model="test", follower_model="test",
                          plan_file=str(plan), on_complete=self.notifier())
        run = Path(stdout.getvalue().strip())
        try:
            self.assertTrue((run / "state.json").exists())
            self.assertIn("Update your project's applicable agent file", stderr.getvalue())
            self.assertIn(completion.WORKFLOW_BLOCK, stderr.getvalue())
            self.assertEqual(agent_file.read_text(), "Existing project rules\n")
            self.assertEqual(len(waiters), 1)
            state = json.loads((run / "state.json").read_text())
            state.update(status="completed", completed_at=123)
            handoff.save(run / "state.json", state)
            self.assertEqual(waiters[0].wait(timeout=12), 0)
            self.assertEqual(json.loads((run / "received.jsonl").read_text())["event"]["run_id"],
                             run.name)
        finally:
            for waiter in waiters:
                if waiter.poll() is None:
                    waiter.terminate()
                waiter.wait(timeout=3)


if __name__ == "__main__":
    unittest.main()
