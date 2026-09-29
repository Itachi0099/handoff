import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import agent_cli
import handoff


class HandoffSafetyTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
