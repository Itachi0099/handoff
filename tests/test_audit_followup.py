import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from handoff_app import agent_cli, handoff, process_runner, verifier, webui


class AuditFollowupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_late_supervisor_preserves_force_cancelled_state(self):
        path = self.root / "state.json"
        original = {"status": "delegated", "workspace": str(self.root), "workers": []}
        handoff.save(path, original)
        (self.root / "plan.json").write_text('{"workers": []}')
        with mock.patch.object(handoff.run_control, "supervisor_status", return_value=("stale", {})), \
             mock.patch.object(handoff.run_control, "kill_orphans", return_value=[]):
            handoff.cancel_run(self.root, force=True)
        terminal = json.loads(path.read_text())
        handoff._supervise(self.root, original)
        self.assertEqual(json.loads(path.read_text()), terminal)
        handoff.save(path, {"status": "completed", "final": "late review"})
        self.assertEqual(json.loads(path.read_text()), terminal)

    def test_state_lock_serializes_another_process(self):
        path = self.root / "state.json"
        handoff.save(path, {"status": "delegated"})
        script = ("from pathlib import Path; from handoff_app import handoff; "
                  "handoff.save(Path(__import__('sys').argv[1]), {'status': 'preparing'})")
        with handoff.run_control._owner_lock(path):
            proc = subprocess.Popen([sys.executable, "-c", script, str(path)], stderr=subprocess.DEVNULL)
            with self.assertRaises(subprocess.TimeoutExpired):
                proc.wait(timeout=0.3)
            handoff.run_control._save_unlocked(path, {"status": "failed"})
        try:
            self.assertNotEqual(proc.wait(timeout=5), 0)
            self.assertEqual(json.loads(path.read_text()), {"status": "failed"})
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()

    def test_prompts_are_absent_from_argv(self):
        prompt = "private task " * 200000
        for agent in agent_cli.AGENTS:
            with self.subTest(agent=agent):
                argv, stdin = agent_cli.command(agent, "model", None, self.root, prompt, None)
                self.assertFalse(any("private task" in arg for arg in argv))
                if agent == "agy":
                    message = json.loads(stdin)
                    self.assertEqual(message["message"]["content"], prompt)
                    self.assertEqual(message["event"], "user")
                else:
                    self.assertEqual(stdin, prompt)

    def test_large_stdin_and_output_make_progress(self):
        prompt = "p" * 2_000_000
        script = "import sys; sys.stdout.write('o' * 2000000 + '\\n'); sys.stdout.flush(); print(len(sys.stdin.read()))"
        lines = []
        rc = process_runner.run([sys.executable, "-c", script], self.root, prompt,
                                self.root / "out", self.root / "err", lines.append, 5)
        self.assertEqual(rc, 0)
        self.assertEqual(lines[-1], str(len(prompt)))

    def test_large_stdin_timeout_and_cancellation(self):
        for cancel in (False, True):
            with self.subTest(cancel=cancel):
                marker = self.root / "cancel.requested"
                if cancel:
                    marker.touch()
                started = time.monotonic()
                expected = process_runner.CancelledError if cancel else TimeoutError
                with self.assertRaises(expected):
                    process_runner.run([sys.executable, "-c", "import time; time.sleep(30)"],
                                       self.root, "p" * 2_000_000, self.root / "out", self.root / "err",
                                       lambda line: None, 0.2, marker if cancel else None)
                self.assertLess(time.monotonic() - started, 5)

    def test_child_closing_stdin_is_not_a_runner_error(self):
        rc = process_runner.run([sys.executable, "-c", "print('done')"], self.root,
                                "p" * 2_000_000, self.root / "out", self.root / "err",
                                lambda line: None, 5)
        self.assertEqual(rc, 0)

    def test_discovery_cache_expires_and_registry_changes_invalidate(self):
        registry = self.root / "runs.jsonl"
        with mock.patch.object(webui, "REGISTRY", registry), \
             mock.patch.object(webui, "_run_paths_cache", None), \
             mock.patch.object(webui, "_scan_run_paths", return_value={"one": self.root}) as scan, \
             mock.patch.object(webui.time, "monotonic", return_value=100) as clock:
            first = webui.run_paths()
            first.clear()
            self.assertEqual(webui.run_paths(), {"one": self.root})
            self.assertEqual(scan.call_count, 1)
            clock.return_value = 103
            webui.run_paths()
            self.assertEqual(scan.call_count, 2)
            registry.write_text('{}\n')
            webui.run_paths()
            self.assertEqual(scan.call_count, 3)

    def test_liveness_calls_health_endpoint(self):
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = b'{"status":"ok","service":"handoff"}'
        with mock.patch.object(handoff, "urlopen", return_value=response) as open_url:
            self.assertTrue(handoff.dashboard_running())
            open_url.assert_called_once_with(handoff.DASHBOARD_URL + "/api/health", timeout=0.4)

    def test_javascript_manager_detection(self):
        package = self.root / "package.json"
        package.write_text('{"scripts":{"test":"node --test"}}')
        for lock, manager in (("bun.lockb", "bun"), ("bun.lock", "bun"),
                              ("pnpm-lock.yaml", "pnpm"), ("package-lock.json", "npm"),
                              ("yarn.lock", "yarn")):
            with self.subTest(lock=lock):
                (self.root / lock).touch()
                self.assertEqual(verifier.detect_verification_command(self.root), f"{manager} run test")
                (self.root / lock).unlink()
        (self.root / "bun.lock").touch()
        package.write_text('{"packageManager":"pnpm@9.0.0","scripts":{"test":"node --test"}}')
        self.assertEqual(verifier.detect_verification_command(self.root), "pnpm run test")
        package.write_text('{}')
        self.assertEqual(verifier.detect_verification_command(self.root), "bun test")
        (self.root / "bun.lock").unlink()
        self.assertIsNone(verifier.detect_verification_command(self.root))
        package.write_text(json.dumps({"scripts": {"test": 'echo "Error: no test specified" && exit 1'}}))
        self.assertIsNone(verifier.detect_verification_command(self.root))
