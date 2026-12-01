import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from handoff_app import agent_cli
from handoff_app import handoff
from handoff_app import webui


class HandoffSafetyTests(unittest.TestCase):
    def test_model_cache_refreshes_on_binary_version_change_and_manual_bust(self):
        with tempfile.TemporaryDirectory() as directory:
            cache_dir = Path(directory)
            key = {"executable": "/bin/agy", "version": "1.0"}
            with mock.patch.object(agent_cli, "MODEL_CACHE_DIR", cache_dir), \
                 mock.patch.object(agent_cli, "model_cache_key", side_effect=lambda _: dict(key)), \
                 mock.patch.object(agent_cli, "discover_models", side_effect=[
                     [("old", "Old")], [("new", "New")], [("forced", "Forced")],
                     [("after-clear", "After clear")]]) as discover:
                self.assertEqual(agent_cli.models("agy"), [("old", "Old")])
                self.assertEqual(agent_cli.models("agy"), [("old", "Old")])
                self.assertEqual(discover.call_count, 1)
                key["version"] = "2.0"
                self.assertEqual(agent_cli.models("agy"), [("new", "New")])
                self.assertEqual(agent_cli.models("agy", refresh=True), [("forced", "Forced")])
                agent_cli.clear_model_cache("agy")
                self.assertEqual(agent_cli.models("agy"), [("after-clear", "After clear")])

    def test_model_cache_key_tracks_codex_source_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            source = home / "models_cache.json"
            source.write_text('{"models": []}')
            version = mock.Mock(stdout="codex-cli 1.0\n", stderr="")
            with mock.patch.dict(os.environ, {"CODEX_HOME": str(home)}), \
                 mock.patch.object(agent_cli.shutil, "which", return_value="/bin/codex"), \
                 mock.patch.object(agent_cli.subprocess, "run", return_value=version):
                first = agent_cli.model_cache_key("codex")
                source.write_text('{"models": [{"slug": "new"}]}')
                second = agent_cli.model_cache_key("codex")
            self.assertNotEqual(first, second)

    def test_worker_environment_omits_unrelated_credentials(self):
        source = {
            "PATH": "/usr/bin",
            "OPENROUTER_API_KEY": "openrouter-secret",
            "GOOGLE_API_KEY": "google-secret",
            "GITHUB_TOKEN": "github-secret",
        }
        child = agent_cli.child_environment("agy", source)
        self.assertEqual(child["PATH"], "/usr/bin")
        self.assertEqual(child["GOOGLE_API_KEY"], "google-secret")
        self.assertNotIn("OPENROUTER_API_KEY", child)
        self.assertNotIn("GITHUB_TOKEN", child)

    def test_worker_cross_read_is_detected(self):
        events = [
            {"event": "step_update", "step_update": {
                "state": "ACTIVE", "step_type": "tool", "tool_info": {"parameters": {
                    "AbsolutePath": "/project/.handoff/runs/run/workers/01/result.json"}}}},
            {"type": "item.started", "item": {"type": "command_execution",
                "command": "cat /project/.handoff/runs/run/workers/02/prompt.txt"}},
        ]
        self.assertEqual(handoff.cross_worker_reads(events, "02"), ["01"])

    def test_cross_read_fails_worker_record(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            run = root / ".handoff" / "runs" / "run"
            assignment = {"title": "Check own context", "worker_prompt": "Read only your context.",
                          "success_criterion": "Independent result"}

            def fake_run(_agent, _model, _effort, _workspace, _prompt, _schema, log, **_kwargs):
                log.write_text(json.dumps({"event": "step_update", "step_update": {
                    "state": "ACTIVE", "step_type": "tool", "tool_info": {"parameters": {
                        "AbsolutePath": str(run / "workers" / "01" / "result.json")}}}}) + "\n")
                return None, {"summary": "done"}

            with mock.patch.object(handoff.agent_cli, "run", side_effect=fake_run):
                result = handoff.run_worker(run, assignment, "02", "agy", "model", "medium", root)
            self.assertEqual(result["status"], "failed")
            self.assertIn("01", result["error"])

    def test_child_output_is_redacted_in_private_log(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            script = root / "agent.py"
            script.write_text(
                "import json, os\n"
                "print(json.dumps({'type':'thread.started','thread_id':'test'}))\n"
                "answer = os.getenv('OPENROUTER_API_KEY', 'absent') + '/' + os.getenv('OPENAI_API_KEY', 'absent')\n"
                "print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':answer}}))\n"
            )
            log = root / "events.jsonl"
            source = {"OPENROUTER_API_KEY": "do-not-pass-this-secret",
                      "OPENAI_API_KEY": "redact-this-secret"}
            with mock.patch.dict(os.environ, source), mock.patch.object(
                    agent_cli, "command", return_value=([sys.executable, str(script)], None)):
                _, answer = agent_cli.run("codex", "test", "low", root, "", None, log)
            self.assertEqual(answer, "absent/[REDACTED]")
            self.assertNotIn(source["OPENROUTER_API_KEY"], log.read_text())
            self.assertNotIn(source["OPENAI_API_KEY"], log.read_text())
            self.assertEqual(stat.S_IMODE(log.stat().st_mode), 0o600)
            recorded = [json.loads(line) for line in log.read_text().splitlines()]
            timestamps = [json.loads(line) for line in log.with_suffix(".timestamps.jsonl").read_text().splitlines()]
            self.assertEqual(len(timestamps), len(recorded))
            self.assertTrue(all(isinstance(entry.get("at"), float) for entry in timestamps))

    def test_non_object_json_line_does_not_abort_agent_run(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            script = ("import json; print(123); print('\"text\"'); "
                      "print(json.dumps({'type': 'system', 'session_id': 's'})); "
                      "print(json.dumps({'type': 'result', 'result': 'done', 'session_id': 's'}))")
            with mock.patch.object(agent_cli, "command",
                                   return_value=([sys.executable, "-c", script], None)):
                self.assertEqual(agent_cli.run("claude", "m", None, root, "p", None,
                                               root / "events.jsonl"), ("s", "done"))

    def test_agent_logs_are_private_while_running(self):
        from handoff_app import process_runner
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            modes = []
            process_runner.run([sys.executable, "-c", "print('{}')"], root, None,
                               root / "events.jsonl", root / "events.stderr.txt",
                               lambda _line: modes.extend(
                                   stat.S_IMODE((root / name).stat().st_mode)
                                   for name in ("events.jsonl", "events.stderr.txt")), 10)
            self.assertEqual(modes, [0o600, 0o600])

    def test_verification_environment_omits_credentials(self):
        from handoff_app import verifier
        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-verify-secret",
                                          "HANDOFF_TEST_PLAIN": "kept"}):
            result = verifier.run_verification(
                directory, command=sys.executable + " -c \"import os; print(sorted(os.environ))\"")
            self.assertTrue(result.passed)
            self.assertNotIn("OPENAI_API_KEY", result.stdout)
            self.assertIn("HANDOFF_TEST_PLAIN", result.stdout)

    def test_agent_values_reject_flag_and_config_injection(self):
        for value in ("gpt-6-luna", "claude-opus-5-5[1m]", "models/gemini-3"):
            handoff.validate_agent_value("model", value)
        handoff.validate_agent_value("effort", "xhigh")
        for kind, value in (("model", "--dangerously-bypass"), ("model", "a b"),
                            ("effort", 'high" sandbox_mode="danger'), ("effort", "-x")):
            with self.assertRaises(ValueError):
                handoff.validate_agent_value(kind, value)

    def test_failed_launch_does_not_stay_launching(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            run_id = "00000000-0000-0000-0000-00000000abcd"
            state_path = workspace / ".handoff" / "runs" / run_id / "state.json"
            state_path.parent.mkdir(parents=True)
            state_path.write_text(json.dumps({"status": "launching"}))
            with mock.patch.object(agent_cli, "models", side_effect=OSError("no models")):
                with self.assertRaises(OSError):
                    handoff.start("task", 1, workspace, "codex", "agy", run_id=run_id)
            state = json.loads(state_path.read_text())
            self.assertEqual(state["status"], "failed")
            self.assertIn("no models", state["error"])

    def test_concurrent_apply_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            with handoff.action_lock(run):
                with self.assertRaisesRegex(ValueError, "in progress"):
                    handoff.apply_run(run)
                with self.assertRaisesRegex(ValueError, "in progress"):
                    handoff.discard_run(run)

    def test_activity_keeps_recorded_time_and_legacy_events(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "events.jsonl"
            path.write_text("\n".join((
                json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "new"}, "_handoff_at": 1234.5}),
                json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "old"}}),
            )))
            rows = webui.events_from_file("plan", path)
            self.assertEqual(rows[0]["at"], 1234.5)
            self.assertIsNone(rows[1]["at"])


if __name__ == "__main__":
    unittest.main()
