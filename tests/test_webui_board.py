import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from handoff_app import handoff, webui


class LaneTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.run = Path(self.temp.name).resolve() / "run"
        self.run.mkdir()

    def tearDown(self):
        self.temp.cleanup()

    def lane(self, **state):
        return webui.lane(self.run, state)

    def test_pending_patch_needs_you_with_gate_notes(self):
        (self.run / "verification.json").write_text(json.dumps({"passed": False}))
        lane, reason = self.lane(status="completed_with_errors",
                                 changes={"state": "pending_apply"},
                                 review={"verdict": "request_changes"})
        self.assertEqual(lane, "needs_you")
        self.assertIn("review requested changes", reason)
        self.assertIn("verification failed", reason)

    def test_failed_isolated_run_needs_discard_until_cleaned(self):
        lane, reason = self.lane(status="failed", isolation={"x": 1}, error="boom\nmore",
                                 changes={})
        self.assertEqual((lane, reason), ("needs_you", "failed: boom"))
        lane, _ = self.lane(status="failed", isolation={"x": 1},
                            changes={"worktrees_removed": True})
        self.assertEqual(lane, "done")

    def test_active_run_with_dead_supervisor_needs_you(self):
        with mock.patch("handoff_app.run_control.supervisor_status", return_value=("dead", {})):
            self.assertEqual(self.lane(status="workers_running")[0], "needs_you")
        with mock.patch("handoff_app.run_control.supervisor_status", return_value=("running", {})):
            self.assertEqual(self.lane(status="workers_running"), ("working", "workers running"))

    def test_applied_and_conflicted(self):
        self.assertEqual(self.lane(status="completed", changes={"state": "applied"}),
                         ("done", "changes applied"))
        self.assertEqual(self.lane(status="completed", changes={"state": "needs_resolution"})[0],
                         "needs_you")

    def test_detail_carries_summary_lane_and_cost(self):
        (self.run / "workers/01").mkdir(parents=True)
        (self.run / "workers/01/result.json").write_text(json.dumps(
            {"id": "01", "status": "completed", "cost_usd": 0.25, "usage": {"total_tokens": 9}}))
        (self.run / "resume.jsonl").write_text(json.dumps(
            {"type": "result", "total_cost_usd": 0.5, "usage": {"input_tokens": 3}}) + "\n")
        handoff.save(self.run / "state.json", {
            "status": "completed", "completed_at": 2, "started_at": 1, "task": "t",
            "workers": [{"id": "01", "status": "completed"}],
            "changes": {"state": "pending_apply"}})
        data = webui.detail(self.run)
        self.assertEqual(data["lane"], "needs_you")
        self.assertEqual(data["summary"]["workers_ok"], 1)
        self.assertEqual(data["workers"][0]["cost_usd"], 0.25)
        self.assertEqual(data["leader_usage"]["resume"]["cost_usd"], 0.5)


@unittest.skipUnless(shutil.which("node"), "Node is required for UI JavaScript checks")
class GatesRenderTests(unittest.TestCase):
    def test_gates_show_measured_results(self):
        html = (Path(__file__).resolve().parents[1] / "web/index.html").read_text()
        start = html.index("    const laneNames=")
        end = html.index("    function renderWelcome(){")
        script = """
const assert = require('node:assert/strict');
class Node { constructor(tag, cls, text){ this.tag=tag; this.className=cls||''; this.textContent=text===undefined?'':String(text); this.children=[]; }
  append(...items){ for(const item of items) if(item) this.children.push(item); }
  get text(){ return [this.textContent, ...this.children.map(child => child.text)].join(' '); } }
const el=(tag,cls,text)=>new Node(tag,cls,text);
const document={createTextNode:text=>new Node('#text','',text)};
const names={claude:'Claude Code'};
const date=()=>'d'; const short=v=>v; const badge=s=>el('span','pill',s);
""" + html[start:end] + """
const data = {summary: {status: 'completed_with_errors',
  verify: {passed: false, commands: [{command: 'npm test', exit_code: 1, passed: false}]},
  review: {verdict: 'request_changes', reviewer: 'claude', required_changes: 2},
  changes: {state: 'pending_apply', shortstat: '3 files changed', conflicts: ['w02']},
  repair: {rounds_used: 1, max_rounds: 2}, patch: '/r/final.patch',
  next: ['handoff apply abc --dry-run']},
  leader_usage: {plan: {cost_usd: 0.5}, resume: {}, repair: {cost_usd: 0.25}}, workers: [{cost_usd: 0.25}]};
const text = renderGates(data).text;
for (const expected of ['Failed', 'npm test → exit 1', 'Changes requested', 'Reviewer: Claude Code',
     '2 required changes', 'pending apply', 'Conflicts: w02', '1 of 2 rounds',
     '/r/final.patch', 'handoff apply abc --dry-run', '$1.00']) assert.ok(text.includes(expected), expected + ' missing from: ' + text);
const empty = renderGates({summary: {status: 'workers_running'}, workers: []}).text;
assert.ok(empty.includes('Pending'));
assert.ok(!empty.includes('Reported cost'));
const reviewing = renderGates({summary: {status: 'resuming'}, workers: []}).text;
assert.ok(!reviewing.includes('No suite run'), 'resuming shows No suite run: ' + reviewing);
const card = boardCard({id: 'x', status: 'completed', task: 'Do it', lane_reason: 'ready to review and apply',
  workers: [{status: 'completed'}, {status: 'failed'}], review_verdict: 'approve', shortstat: '1 file changed'}).text;
for (const expected of ['ready to review and apply', '1/2 workers ok', 'Approved', '1 file changed']) assert.ok(card.includes(expected), expected);
"""
        result = subprocess.run(["node", "-e", script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_board_keeps_dark_theme_and_lane_order(self):
        html = (Path(__file__).resolve().parents[1] / "web/index.html").read_text()
        self.assertIn(':root[data-theme="dark"]', html)
        self.assertLess(html.index("['needs_you','Needs you']"), html.index("['working','Working']"))
        self.assertIn('id="board"', html)


if __name__ == "__main__":
    unittest.main()
