import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from handoff_app import handoff


class CLIStatusTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp_dir.name).resolve()
        # Create a mock .handoff structure with two runs
        self.run1 = self.workspace / ".handoff" / "runs" / "11111111-1111-1111-1111-111111111111"
        self.run2 = self.workspace / ".handoff" / "runs" / "22222222-2222-2222-2222-222222222222"
        self.run1.mkdir(parents=True)
        self.run2.mkdir(parents=True)

        self.state1 = {
            "status": "completed",
            "task": "First older task",
            "started_at": 1000.0,
            "workspace": str(self.workspace)
        }
        self.state2 = {
            "status": "completed",
            "task": "Second newer task",
            "started_at": 2000.0,
            "workspace": str(self.workspace)
        }
        (self.run1 / "state.json").write_text(json.dumps(self.state1) + "\n")
        (self.run2 / "state.json").write_text(json.dumps(self.state2) + "\n")

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_find_workspace_root_from_subdir(self):
        sub = self.workspace / "sub" / "folder"
        sub.mkdir(parents=True)
        self.assertEqual(handoff.find_workspace_root(sub), self.workspace)

    def test_find_runs_order(self):
        runs = handoff.find_runs(self.workspace)
        self.assertEqual(len(runs), 2)
        # run2 is newer (started_at=2000 vs 1000)
        self.assertEqual(runs[0], self.run2)
        self.assertEqual(runs[1], self.run1)

    def test_resolve_run_default_latest(self):
        latest = handoff.resolve_run(None, workspace=self.workspace)
        self.assertEqual(latest, self.run2)

    def test_resolve_run_by_exact_id(self):
        resolved = handoff.resolve_run("11111111-1111-1111-1111-111111111111", workspace=self.workspace)
        self.assertEqual(resolved, self.run1)

    def test_resolve_run_by_prefix(self):
        resolved = handoff.resolve_run("11111111", workspace=self.workspace)
        self.assertEqual(resolved, self.run1)

    def test_resolve_run_by_path(self):
        resolved = handoff.resolve_run(str(self.run1), workspace=self.workspace)
        self.assertEqual(resolved, self.run1)

    def test_resolve_run_not_found(self):
        with self.assertRaises(ValueError) as ctx:
            handoff.resolve_run("99999999", workspace=self.workspace)
        self.assertIn("run not found", str(ctx.exception))

    def test_resolve_run_ambiguous_prefix(self):
        dup = self.workspace / ".handoff" / "runs" / "11111111-aaaa-bbbb-cccc-dddddddddddd"
        dup.mkdir(parents=True)
        (dup / "state.json").write_text(json.dumps(self.state1) + "\n")
        with self.assertRaises(ValueError) as ctx:
            handoff.resolve_run("11111111", workspace=self.workspace)
        self.assertIn("ambiguous run identifier", str(ctx.exception))

    def test_show_status_output(self):
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            handoff.show_status(self.run2)
        parsed = json.loads(out.getvalue())
        self.assertEqual(parsed["status"], "completed")
        self.assertEqual(parsed["task"], "Second newer task")

    def test_list_runs_output(self):
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            handoff.list_runs(self.workspace)
        output = out.getvalue()
        self.assertIn("22222222-2222-2222-2222-222222222222", output)
        self.assertIn("11111111-1111-1111-1111-111111111111", output)
        self.assertIn("Second newer task", output)
        self.assertIn("First older task", output)

    def test_main_status_defaults_to_latest(self):
        out = io.StringIO()
        err = io.StringIO()
        with mock.patch("sys.stdout", out), \
             mock.patch("sys.stderr", err), \
             mock.patch.object(sys, "argv", ["handoff", "status", "--workspace", str(self.workspace)]):
            handoff.main()
        parsed = json.loads(out.getvalue())
        self.assertEqual(parsed["task"], "Second newer task")

    def test_help_section_includes_all_commands(self):
        out = io.StringIO()
        with mock.patch("sys.stdout", out), \
             self.assertRaises(SystemExit) as cm:
            with mock.patch.object(sys, "argv", ["handoff", "--help"]):
                handoff.main()
        self.assertEqual(cm.exception.code, 0)
        help_text = out.getvalue()
        # Verify that start, supervise, and status are in the subparser listing with help
        for cmd in ("start", "supervise", "status", "cancel", "apply", "discard", "diff", "models", "cache", "ui"):
            self.assertIn(cmd, help_text)
        self.assertIn("start a coordinated run with parallel workers", help_text)
        self.assertIn("supervise an ongoing run", help_text)
        self.assertIn("show run status or list recent runs in workspace", help_text)
        self.assertIn("examples:", help_text)
        self.assertIn("handoff start", help_text)
        self.assertIn("handoff status", help_text)

    def test_subcommand_help_includes_examples(self):
        out = io.StringIO()
        with mock.patch("sys.stdout", out), \
             self.assertRaises(SystemExit) as cm:
            with mock.patch.object(sys, "argv", ["handoff", "status", "--help"]):
                handoff.main()
        self.assertEqual(cm.exception.code, 0)
        help_text = out.getvalue()
        self.assertIn("examples:", help_text)
        self.assertIn("handoff status --list", help_text)

    def test_start_help_includes_w_flag_and_model_example(self):
        out = io.StringIO()
        with mock.patch("sys.stdout", out), \
             self.assertRaises(SystemExit) as cm:
            with mock.patch.object(sys, "argv", ["handoff", "start", "--help"]):
                handoff.main()
        self.assertEqual(cm.exception.code, 0)
        help_text = out.getvalue()
        self.assertIn("-w {1,2,3,4}", help_text)
        self.assertIn("gpt-6.1-sol", help_text)
        self.assertIn("gemini-3.8-flash-low", help_text)
