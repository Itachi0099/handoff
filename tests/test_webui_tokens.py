"""Token reporting across leader stages and failed workers."""

import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from handoff_app import webui


class TokenReportingTests(unittest.TestCase):
    def test_usage_distinguishes_zero_from_missing_and_counts_claude_cache(self):
        self.assertIsNone(webui.token_count({}))
        self.assertEqual(webui.token_count({"total_tokens": 0}), 0)
        self.assertEqual(webui.token_count({"input_tokens": 10, "output_tokens": 2,
                                           "cache_read_input_tokens": 30,
                                           "cache_creation_input_tokens": 8}), 50)
        self.assertEqual(webui.token_count({"input_tokens": 10, "output_tokens": 2,
                                           "cached_input_tokens": 5}), 12)

    def test_detail_recovers_both_leader_stages_and_failed_worker_usage(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            (run / "state.json").write_text(json.dumps({"status": "failed", "workers": [
                {"id": "01", "status": "failed"}, {"id": "02", "status": "failed"}]}))
            (run / "plan.jsonl").write_text('invalid line\n' + json.dumps({
                "type": "turn.completed", "usage": {"input_tokens": 100, "output_tokens": 20}})
                + '\n' + json.dumps({"type": "turn.completed", "usage": {"total_tokens": 30}}))
            (run / "resume.jsonl").write_text(json.dumps({"type": "result", "usage": {
                "input_tokens": 40, "output_tokens": 10, "cache_read_input_tokens": 20}}))
            worker = run / "workers" / "01"
            worker.mkdir(parents=True)
            (worker / "result.json").write_text(json.dumps({"status": "failed"}))
            (worker / "events.jsonl").write_text(json.dumps({"event": "result", "result": {
                "status": "error", "usage": {"total_tokens": 9}}}))
            data = webui.detail(run)
            self.assertEqual(data["leader_usage"]["plan"], {"total_tokens": 150, "started": True})
            self.assertEqual(data["leader_usage"]["resume"]["total_tokens"], 70)
            self.assertEqual(data["workers"][0]["token_count"], 9)
            self.assertIsNone(data["workers"][1]["token_count"])
            (run / "resume.jsonl").unlink()
            self.assertEqual(webui.detail(run)["leader_usage"]["resume"],
                             {"total_tokens": None, "started": False})

    def test_tokens_and_cost_include_earlier_reviews_and_repair_agents(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            (run / "state.json").write_text(json.dumps({"status": "completed", "workers": [
                {"id": "01", "status": "completed"}]}))
            result = lambda tokens, cost: json.dumps({"type": "result", "total_cost_usd": cost,
                                                     "usage": {"total_tokens": tokens}}) + "\n"
            (run / "resume.jsonl").write_text(result(70, 0.5))
            (run / "resume-1.jsonl").write_text(result(5, 0.25))      # review before repair 1
            (run / "repairs" / "01").mkdir(parents=True)
            (run / "repairs" / "01" / "events.jsonl").write_text(result(11, 0.125))
            worker = run / "workers" / "01"
            worker.mkdir(parents=True)
            (worker / "result.json").write_text(json.dumps({"status": "completed", "cost_usd": 1.0,
                                                            "usage": {"total_tokens": 9}}))
            (worker / "repair-1.events.jsonl").write_text(result(4, 0.5))  # worker-level repair
            data = webui.detail(run)
            self.assertEqual(data["leader_usage"]["resume"],
                             {"total_tokens": 75, "started": True, "cost_usd": 0.75})
            self.assertEqual(data["leader_usage"]["repair"],
                             {"total_tokens": 11, "started": True, "cost_usd": 0.125})
            self.assertEqual(data["workers"][0]["token_count"], 13)
            self.assertEqual(data["workers"][0]["cost_usd"], 1.5)
            for path in (run / "repairs" / "01" / "events.jsonl", run / "resume-1.jsonl"):
                path.unlink()
            data = webui.detail(run)
            self.assertEqual(data["leader_usage"]["repair"], {"total_tokens": None, "started": False})
            self.assertEqual(data["leader_usage"]["resume"]["total_tokens"], 70)

    def test_detail_reports_zero_planning_tokens_when_plan_is_skipped(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            (run / "state.json").write_text(json.dumps({
                "status": "completed", "plan_skipped": True,
                "workers": [{"id": "01", "status": "completed"}]
            }))
            (run / "plan.jsonl").write_text(json.dumps({
                "stage": "plan",
                "at": 1791345691.0,
                "item": {
                    "type": "agent_message",
                    "text": "Plan loaded from pre-existing document: 1 worker assignment(s) ready. Planning skipped."
                }
            }) + "\n")
            data = webui.detail(run)
            self.assertEqual(data["leader_usage"]["plan"], {"total_tokens": 0, "started": True})
            self.assertEqual(webui.tokens_from_file(run / "plan.jsonl"), 0)

            # Also check when synthetic event has usage metadata
            (run / "plan.jsonl").write_text(json.dumps({
                "stage": "plan",
                "at": 1791345691.0,
                "usage": {"total_tokens": 0},
                "item": {
                    "type": "agent_message",
                    "text": "Plan loaded from pre-existing document: 1 worker assignment(s) ready. Planning skipped."
                }
            }) + "\n")
            self.assertEqual(webui.tokens_from_file(run / "plan.jsonl"), 0)

    @unittest.skipUnless(shutil.which("node"), "Node is required for UI JavaScript checks")
    def test_ui_token_labels(self):
        html = (Path(__file__).resolve().parents[1] / "web/index.html").read_text()
        function = html.split("    function tokenText(", 1)[1].split("    function render(data)", 1)[0]
        script = "function tokenText(" + function + """
const assert = require('node:assert/strict');
assert.equal(tokenText(null), 'Unavailable');
assert.equal(tokenText(undefined), 'Unavailable');
assert.equal(tokenText(null, {active:true}), 'Pending');
assert.equal(tokenText(null, {started:false}), 'Not run');
assert.equal(tokenText(0), '0');
assert.equal(tokenText(122), '122');
assert.equal(tokenText(1500), '1.5k');
"""
        result = subprocess.run(["node", "-e", script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
