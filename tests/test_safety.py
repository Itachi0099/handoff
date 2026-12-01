"""Path scope, changed-file limit and the Antigravity permission switch."""
import contextlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from handoff_app import agent_cli, handoff, isolation, webui


class ScopeRuleTests(unittest.TestCase):
    def test_settings_validate_patterns_and_limit(self):
        self.assertIsNone(handoff.scope_settings())
        self.assertEqual(handoff.scope_settings(["src/*"], None, 3),
                         {"allow_paths": ["src/*"], "deny_paths": [], "max_changed_files": 3})
        for args in ((["/etc/*"],), (["../x"],), ([""],), (None, None, 0), (None, None, True)):
            with self.assertRaises(ValueError):
                handoff.scope_settings(*args)

    def test_violations(self):
        state = {"scope": {"allow_paths": ["src/*", "tests/*"], "deny_paths": [".env*"],
                           "max_changed_files": 2}}
        self.assertEqual(handoff.scope_violations(state, ["src/a/b.py"]), [])  # * crosses /
        found = handoff.scope_violations(state, ["src/a.py", ".env.local", "docs/x.md"])
        self.assertIn("denied path changed: .env.local", found)
        self.assertIn("outside allowed paths: docs/x.md", found)
        self.assertIn("3 files changed, limit is 2", found)
        self.assertEqual(handoff.scope_violations({}, ["anything"]), [])

    def test_pattern_without_slash_matches_the_basename_at_any_depth(self):
        state = {"scope": {"deny_paths": [".env*"]}}
        self.assertEqual(handoff.scope_violations(state, ["config/.env", "a/b/.env.local", "x.py"]),
                         ["denied path changed: a/b/.env.local", "denied path changed: config/.env"])
        state = {"scope": {"allow_paths": ["*.md"]}}
        self.assertEqual(handoff.scope_violations(state, ["docs/deep/x.md"]), [])
        state = {"scope": {"deny_paths": ["secrets"]}}  # a directory name at any depth
        self.assertEqual(handoff.scope_violations(state, ["lib/secrets/key", "secretsx/a"]),
                         ["denied path changed: lib/secrets/key"])

    def test_pattern_with_slash_is_anchored_at_the_workspace(self):
        state = {"scope": {"allow_paths": ["src/*"]}}
        self.assertEqual(handoff.scope_violations(state, ["lib/src/a.py"]),
                         ["outside allowed paths: lib/src/a.py"])

    def test_leading_dot_slash_and_trailing_slash(self):
        self.assertEqual(handoff.scope_settings(["./src/*"], ["secrets/"])["allow_paths"],
                         ["src/*"])
        state = {"scope": handoff.scope_settings(["./src/*"], ["secrets/"])}
        self.assertEqual(handoff.scope_violations(state, ["src/a.py"]), [])
        self.assertEqual(handoff.scope_violations(state, ["src/secrets/k"]), [])
        self.assertEqual(handoff.scope_violations({"scope": {"deny_paths": ["secrets/"]}},
                                                  ["secrets/k"]),
                         ["denied path changed: secrets/k"])
        old_state = {"scope": {"allow_paths": ["./src/*"]}}  # saved before normalisation
        self.assertEqual(handoff.scope_violations(old_state, ["src/a.py"]), [])
        for bad in (["./"], ["."]):
            with self.assertRaises(ValueError):
                handoff.scope_settings(bad)


class AgyPermissionTests(unittest.TestCase):
    def argv(self, role, options=None, agent="agy"):
        return agent_cli.command(agent, "m", None, Path("."), "p", None, role=role,
                                 options=options)[0]

    def test_default_keeps_skip_permissions_for_every_role(self):
        for role in ("leader", "follower", "review"):
            self.assertIn("--dangerously-skip-permissions", self.argv(role))

    def test_safe_mode_drops_flag_and_passes_settings(self):
        for role in ("leader", "follower", "review"):
            argv = self.argv(role, {"agy_safe": True, "agy_settings": "/tmp/rules.json"})
            self.assertNotIn("--dangerously-skip-permissions", argv)
            self.assertEqual(argv[argv.index("--settings") + 1], "/tmp/rules.json")
            self.assertIn("--sandbox", argv)
        self.assertEqual(self.argv("follower", {"agy_safe": True}, agent="codex"),
                         self.argv("follower", None, agent="codex"))


class ScopeHarness(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.tmp = Path(self.temp.name).resolve()
        self.ws = self.tmp / "proj"
        self.ws.mkdir()
        git = lambda *a: subprocess.run(["git", *a], cwd=self.ws, check=True, capture_output=True)
        git("init", "-q")
        (self.ws / "README").write_text("r\n")
        git("add", "-A")
        git("-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false",
            "commit", "-qm", "init")
        self.patches = [mock.patch.object(isolation, "STATE_ROOT", self.tmp / "state"),
                        mock.patch.object(handoff, "REGISTRY", self.tmp / "runs.jsonl"),
                        mock.patch.object(handoff, "ensure_dashboard"),
                        mock.patch.object(handoff.agent_cli, "preflight")]
        for patch in self.patches:
            patch.start()
        self.reviews = []
        self.options_seen = []
        self.resolver_roles = []

    def tearDown(self):
        for patch in reversed(self.patches):
            patch.stop()
        self.temp.cleanup()

    def start(self, workers, workspace=None, **options):
        plan = self.tmp / "plan.json"
        plan.write_text(json.dumps({"workers": [
            {"title": f"t{i}", "worker_prompt": f"write {name}", "success_criterion": "c"}
            for i, name in enumerate(workers, 1)]}))
        real = subprocess.Popen

        def popen(argv, **kwargs):
            return mock.Mock(pid=999999) if "supervise" in argv else real(argv, **kwargs)

        with mock.patch.object(handoff.subprocess, "Popen", side_effect=popen), \
             mock.patch.object(handoff.run_control, "record_owner"), \
             contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            handoff.start("task", len(workers), workspace or self.ws, "codex", "agy", "m", "m",
                          plan_file=str(plan), **options)
        return next(((workspace or self.ws) / ".handoff/runs").iterdir())

    def fake(self, agent, model, effort, workspace, prompt, schema, log, role="leader",
             options=None, **_):
        self.options_seen.append((role, options))
        log.write_text("")
        if "resolving a Git three-way merge conflict" in prompt:
            self.resolver_roles.append(role)
            return None, {"resolved_files": [{"path": "a.txt", "content": "merged\n"}]}
        if role == "follower":
            name = "extra.txt" if "reviewer requires" in prompt else prompt.split("write ", 1)[1].split()[0]
            # Content differs per worktree, so two workers writing one file conflict.
            (Path(workspace) / name).write_text(f"x from {Path(workspace).name}\n")
            return None, {"summary": "done"}
        verdict = self.reviews.pop(0) if self.reviews else "approve"
        return None, {"verdict": verdict, "summary": verdict, "findings": [],
                      "required_changes": ["add extra.txt"] if verdict != "approve" else [],
                      "changed_files": []}

    def supervise(self, run):
        with mock.patch.object(handoff.agent_cli, "run", side_effect=self.fake):
            handoff.supervise(run)
        return json.loads((run / "state.json").read_text())


class IntegrationScopeTests(ScopeHarness):
    def test_worker_outside_scope_is_excluded_before_merge(self):
        run = self.start(["a.txt", "secret.env"], deny_paths=["*.env"])
        state = self.supervise(run)
        self.assertEqual(state["status"], "completed_with_errors")
        self.assertEqual(state["changes"]["scope_excluded_workers"], ["02"])
        self.assertEqual([w["status"] for w in state["workers"]], ["completed", "failed"])
        self.assertIn("denied path changed: secret.env", state["workers"][1]["error"])
        patch = (run / "final.patch").read_text()
        self.assertIn("a.txt", patch)
        self.assertNotIn("secret.env", patch)
        summary = json.loads((run / "completion.json").read_text())["summary"]
        self.assertEqual(summary["changes"]["scope_excluded_workers"], ["02"])

    def test_every_worker_outside_scope_fails_the_run_without_verify_or_review(self):
        run = self.start(["a.txt", "b.txt"], deny_paths=["*.txt"], verify_cmd="true",
                         repair_rounds=1)
        state = self.supervise(run)
        self.assertEqual(state["status"], "failed")
        self.assertIn("No worker survived integration", state["error"])
        self.assertEqual([role for role, _ in self.options_seen], ["follower", "follower"])
        self.assertFalse((run / "verification.json").exists())
        self.assertNotIn("review", state)
        self.assertNotIn("repair", state)
        steps = {entry["step"] for entry in handoff.journal.read_journal(run)}
        self.assertFalse(steps & {"VERIFY", "REVIEW", "REPAIR"})
        self.assertEqual((run / "final.txt").read_text().strip(), state["error"].strip())

    def test_repair_outside_scope_is_discarded(self):
        self.reviews = ["request_changes", "approve"]
        run = self.start(["a.txt"], allow_paths=["a.txt"], repair_rounds=1)
        state = self.supervise(run)
        self.assertIn("outside scope", state["repair"]["last_error"])
        self.assertNotIn("extra.txt", (run / "final.patch").read_text())
        integration = isolation.Base.from_dict(state["isolation"]).worktree("integration")
        self.assertFalse((integration / "extra.txt").exists())

    def test_agy_options_reach_every_agent_call(self):
        settings = self.tmp / "rules.json"
        settings.write_text("{}")
        # Two workers write a.txt differently, so integration calls the conflict resolver.
        run = self.start(["a.txt", "a.txt"], agy_safe=True, agy_settings=str(settings))
        state = self.supervise(run)
        self.assertEqual(state["changes"]["merged_with_resolution"], ["w02"])
        expected = {"agy_safe": True, "agy_settings": str(settings)}
        self.assertEqual(len(self.resolver_roles), 1)
        self.assertNotEqual(self.resolver_roles[0], "follower")  # resolver is read-only
        self.assertEqual(len(self.options_seen), 4)  # 2 workers, resolver, review
        self.assertEqual([options for _, options in self.options_seen], [expected] * 4)

    def test_launch_refuses_scope_in_place_and_missing_settings(self):
        with self.assertRaisesRegex(ValueError, "worktree isolation"), \
             contextlib.redirect_stderr(io.StringIO()):
            handoff.start("t", 1, self.ws, "codex", "agy", "m", "m", in_place=True,
                          deny_paths=[".env"])
        with self.assertRaisesRegex(ValueError, "agy-settings"), \
             contextlib.redirect_stderr(io.StringIO()):
            handoff.start("t", 1, self.ws, "codex", "agy", "m", "m",
                          agy_settings=str(self.tmp / "missing.json"))


class SubfolderScopeTests(ScopeHarness):
    """The selected workspace is a subfolder of the repository: path limits are relative to
    the workspace, and a change outside it is a violation."""

    def setUp(self):
        super().setUp()
        self.app = self.ws / "app"
        for name in ("src", "secrets"):
            (self.app / name).mkdir(parents=True)
            (self.app / name / ".keep").write_text("")
        subprocess.run(["git", "add", "-A"], cwd=self.ws, check=True)
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c",
                        "commit.gpgsign=false", "commit", "-qm", "app"], cwd=self.ws, check=True)

    def test_allow_path_is_relative_to_the_workspace(self):
        run = self.start(["src/a.txt"], workspace=self.app, allow_paths=["src/*"])
        state = self.supervise(run)
        self.assertEqual(state["workers"][0]["status"], "completed", state.get("error"))
        self.assertNotIn("scope_excluded_workers", state["changes"])

    def test_deny_path_is_relative_to_the_workspace(self):
        run = self.start(["src/a.txt", "secrets/key"], workspace=self.app,
                         deny_paths=["secrets/*"])
        state = self.supervise(run)
        self.assertEqual(state["changes"].get("scope_excluded_workers"), ["02"])
        self.assertIn("denied path changed: secrets/key", state["workers"][1]["error"])

    def test_change_outside_the_workspace_is_a_violation(self):
        run = self.start(["src/a.txt", "../outside.txt"], workspace=self.app,
                         allow_paths=["src/*", "*.txt"])
        state = self.supervise(run)
        self.assertEqual(state["changes"].get("scope_excluded_workers"), ["02"])
        self.assertIn("outside the workspace: outside.txt", state["workers"][1]["error"])

    def test_violations_take_the_repository_subfolder(self):
        state = {"scope": {"allow_paths": ["src/*"], "deny_paths": ["secrets/*"]}}
        self.assertEqual(handoff.scope_violations(state, ["app/src/a.py"], "app"), [])
        self.assertEqual(handoff.scope_violations(state, ["app/secrets/key", "README"], "app"),
                         ["outside the workspace: README", "denied path changed: secrets/key"])


class FormOptionTests(unittest.TestCase):
    def test_gate_arguments_build_flags(self):
        args = webui.gate_arguments({"verify_cmds": ["-weird", "pytest"], "reviewer": "claude",
                                     "reviewer_model": "opus", "repair_rounds": 2,
                                     "deny_paths": [".env*"], "max_changed_files": 5,
                                     "agy_safe": True, "notify": True})
        self.assertEqual(args, ["--verify-cmd=-weird", "--verify-cmd=pytest", "--reviewer", "claude",
                                "--reviewer-model", "opus", "--repair-rounds", "2",
                                "--deny-path=.env*", "--max-changed-files", "5", "--agy-safe",
                                "--notify"])
        self.assertEqual(webui.gate_arguments({}), [])

    def test_gate_arguments_reject_bad_values(self):
        for body in ({"repair_rounds": 9}, {"repair_rounds": "1"}, {"reviewer": "x"},
                     {"verify_cmds": "pytest"}, {"allow_paths": ["/abs"]},
                     {"max_changed_files": 0}, {"agy_safe": "yes"},
                     {"reviewer": "claude", "reviewer_model": "-bad"}):
            with self.assertRaises(ValueError, msg=body):
                webui.gate_arguments(body)


if __name__ == "__main__":
    unittest.main()
