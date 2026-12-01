import contextlib
import io
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from handoff_app import interactive


class InteractiveTests(unittest.TestCase):
    def test_each_choice_is_visible_before_next_prompt(self):
        output = io.StringIO()
        choices = ["codex", "lead-model", "high", "agy", "worker-model", "low", 2]
        previous = [None, "Lead agent: Codex", "Lead model: lead-model",
                    "Lead effort: high", "Worker agent: Antigravity",
                    "Worker model: worker-model", "Worker effort: low"]

        class FakePicker:
            def __init__(self):
                self.index = 0

            def choose(self, title, options, default=None):
                if previous[self.index]:
                    self_test.assertIn(previous[self.index], output.getvalue())
                value = choices[self.index]
                self.index += 1
                return value

            def text(self, title, default=""):
                self_test.assertIn("Parallel workers: 2", output.getvalue())
                return "Ship the feature"

            def record(self, label, value):
                print(f"  ✓ {label}: {value}")

            def confirm(self, title):
                self_test.assertIn("Task: Ship the feature", output.getvalue())
                return True

        self_test = self
        with contextlib.redirect_stdout(output), \
             mock.patch.object(interactive, "Picker", FakePicker), \
             mock.patch.object(interactive.shutil, "which", side_effect=lambda agent: "/bin/" + agent), \
             mock.patch.object(interactive.agent_cli, "models", side_effect=lambda agent: [("lead-model", "Lead")]
                               if agent == "codex" else [("worker-model", "Worker")]), \
             mock.patch.object(interactive.agent_cli, "efforts", return_value=["low", "high"]):
            result = interactive.setup(Path("/workspace"))
        self.assertEqual(result[:2], ("Ship the feature", 2))

    def test_gum_prompt_header_contains_previous_choices(self):
        with mock.patch.object(interactive.shutil, "which", return_value="/bin/gum"), \
             mock.patch.object(interactive.subprocess, "run") as run, \
             contextlib.redirect_stdout(io.StringIO()):
            picker = interactive.Picker()
            picker.record("Lead agent", "Codex")
            picker.record("Lead model", "gpt-6.1-sol")
            run.return_value.returncode = 0
            run.return_value.stdout = "high\n"
            self.assertEqual(picker.choose("Lead effort", [("high", "high")]), "high")
            args = run.call_args.args[0]
            header = args[args.index("--header") + 1]
            self.assertIn("✓ Lead agent: Codex", header)
            self.assertIn("✓ Lead model: gpt-6.1-sol", header)
            self.assertTrue(header.startswith("Lead effort\n"))


if __name__ == "__main__":
    unittest.main()
