"""Offline checks for the dashboard shell and static asset boundary."""

from html.parser import HTMLParser
from http.client import HTTPConnection
from pathlib import Path
import shutil
import subprocess
import threading
import unittest

from handoff_app.webui import DashboardServer, Handler


class Shell(HTMLParser):
    def __init__(self):
        super().__init__()
        self.controls = []
        self.assets = set()
        self.ids = []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if "id" in values:
            self.ids.append(values["id"])
        if tag in ("input", "select"):
            self.controls.append(values)
        if tag == "script" and "src" in values:
            self.assets.add(values["src"])
        if tag == "link" and values.get("rel") == "stylesheet":
            self.assets.add(values["href"])


class MissionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server = DashboardServer(("127.0.0.1", 0), Handler)
        cls.addClassCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        cls.addClassCleanup(thread.join)
        cls.addClassCleanup(server.shutdown)
        cls.address = server.server_address

    def get(self, path, expected=200):
        connection = HTTPConnection(*self.address, timeout=5)
        try:
            connection.request("GET", path)
            response = connection.getresponse()
            self.assertEqual(response.status, expected, path)
            return response.headers.get_content_type(), response.read()
        finally:
            connection.close()

    def setUp(self):
        self.shell = Shell()
        self.shell.feed(self.get("/")[1].decode())

    def test_shell_has_unique_ids_and_named_filters(self):
        self.assertEqual(len(set(self.shell.ids)), len(self.shell.ids))
        self.assertIn("search", self.shell.ids)
        self.assertIn("workspace-filter", self.shell.ids)
        for control in self.shell.controls:
            self.assertTrue(control.get("aria-label") or control.get("aria-labelledby"), control)

    def test_browser_modules_are_packaged_and_served(self):
        root = Path(__file__).resolve().parents[1]
        manifest = (root / "pyproject.toml").read_text()
        for name in ("mission.css", "graph.css", "graph.js", "commands.js"):
            with self.subTest(name=name):
                url = "/assets/" + name
                self.assertIn(url, self.shell.assets)
                self.assertIn('"web' + url + '"', manifest)
                mime, body = self.get(url)
                self.assertEqual(mime, "text/css" if name.endswith(".css") else "text/javascript")
                self.assertTrue(body.strip())
                self.assertEqual(body, (root / "web/assets" / name).read_bytes())

    def test_assets_cannot_expose_repository_files(self):
        for path in ("/assets/../index.html", "/assets/%2e%2e/pyproject.toml"):
            self.get(path, 404)


@unittest.skipUnless(shutil.which("node"), "Node required for browser logic tests")
class RunViewTests(unittest.TestCase):
    def check_script(self, start, end, assertions):
        html = (Path(__file__).resolve().parents[1] / "web/index.html").read_text()
        logic = html[html.index(start):html.index(end, html.index(start))]
        script = "const assert=require('node:assert/strict');\n" + logic + assertions
        result = subprocess.run(["node", "-e", script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_failure_report_is_not_a_completed_review(self):
        self.check_script("function activityStatus(", "function tokenText(", """
const run={state:{status:'failed'}, workers:[], final:'Zero successful workers'};
assert.equal(reviewStatus(run),'not_run');
assert.equal(activityStatus(run,'resume',true),'Not run');
run.leader_usage={resume:{started:true}};
assert.equal(activityStatus(run,'resume',false),'Stopped');
run.summary={review:{verdict:'request_changes'}};
assert.equal(reviewStatus(run),'completed');
run.state.status='resuming';
assert.equal(activityStatus(run,'resume',true),'Live');
""")

    def test_late_diff_cannot_replace_new_selection(self):
        self.check_script("let diffRequest=", "function renderDiffFiles(", """
let selected='A', diffFiles, diffScope, diffLoading, diffError, diffRunId, diffSelectedFile;
const pending=[];
const json=()=>new Promise((resolve,reject)=>pending.push({resolve,reject}));
const parseDiff=value=>value;
function updateDiffPanel(){}
(async()=>{
  const first=loadDiff('A','01'), second=loadDiff('A','02');
  pending[1].resolve({diff:'second'});
  await second;
  pending[0].resolve({diff:'first'});
  await first;
  assert.equal(diffFiles,'second');
  const old=loadDiff('A',null);
  selected='B';
  const current=loadDiff('B',null);
  pending[2].reject(Error('late error'));
  await old;
  assert.equal(diffError,null);
  assert.equal(diffLoading,true);
  pending[3].resolve({diff:'current'});
  await current;
  assert.equal(diffFiles,'current');
  assert.equal(diffLoading,false);
})().catch(error=>{console.error(error);process.exitCode=1;});
""")
