"""Regression coverage for stage status independent of the SSE connection."""

from pathlib import Path
import shutil
import subprocess
import unittest


@unittest.skipUnless(shutil.which("node"), "Node is required for UI JavaScript checks")
class ActivityStatusTestCase(unittest.TestCase):
    def test_connection_does_not_make_finished_or_pending_agents_live(self):
        html = (Path(__file__).resolve().parents[1] / "web/index.html").read_text()
        function = html.split("    function activityStatus(", 1)[1].split(
            "    function render(data)", 1)[0]
        script = "function activityStatus(" + function + """
const assert = require('node:assert/strict');
const data = {
  state: {status: 'workers_running'}, plan: {}, final: null,
  workers: [
    {id: 'done', status: 'completed'},
    {id: 'failed', status: 'failed'},
    {id: 'timeout', status: 'timed_out'},
    {id: 'failed_timeout', status: 'failed', error: 'process timed out after 3600s'},
    {id: 'waiting', status: 'pending'},
    {id: 'busy', status: 'running'},
  ],
};
assert.equal(activityStatus(data, 'plan', true), 'Completed');
assert.equal(activityStatus(data, 'resume', true), 'Pending');
assert.equal(activityStatus(data, 'worker:done', true), 'Completed');
assert.equal(activityStatus(data, 'worker:failed', true), 'Failed');
assert.equal(activityStatus(data, 'worker:timeout', true), 'Timed out');
assert.equal(activityStatus(data, 'worker:failed_timeout', true), 'Timed out');
assert.equal(activityStatus(data, 'worker:waiting', true), 'Pending');
assert.equal(activityStatus(data, 'worker:busy', true), 'Live');
assert.equal(activityStatus(data, 'worker:busy', false), 'Reconnecting');
data.state.status = 'cancelled';
assert.equal(activityStatus(data, 'worker:busy', true), 'Stopped');
assert.equal(activityStatus(data, 'resume', true), 'Not run');
assert.equal(activityStatus(data, 'worker:done', false), 'Completed');
data.state.status = 'completed'; data.final = 'Review complete';
assert.equal(activityStatus(data, 'resume', true), 'Completed');
data.state.status = 'planning'; data.plan = null; data.final = null;
assert.equal(activityStatus(data, 'plan', true), 'Live');
data.state.status = 'resuming'; data.plan = {};
assert.equal(activityStatus(data, 'resume', true), 'Live');
"""
        result = subprocess.run(["node", "-e", script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
