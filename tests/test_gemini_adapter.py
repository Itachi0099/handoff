"""Gemini CLI adapter: argv per role, stdin prompt, environment, preflight, events, results.
No test runs the real gemini binary; a fake one on PATH stands in for it."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from handoff_app import agent_cli, handoff, interactive, isolation, webui

WORKER_SCHEMA = handoff.ROOT / "schemas" / "worker.schema.json"
WORKER_RESULT = {"summary": "done", "findings": [], "files_examined": ["a.txt"],
                 "recommended_changes": ["a.txt: edited"], "unresolved_questions": []}

# The fake binary records its argv, the names of the GOOGLE_*/GEMINI_* variables it got, and
# its stdin, then replays a stream-json transcript shaped like gemini 0.71's (init, user echo,
# assistant deltas, a tool call, a final assistant answer, a result with stats).
FAKE_GEMINI = r'''
import json, os, sys
record = os.environ["FAKE_GEMINI_RECORD"]
if sys.argv[1:] == ["--version"]:
    print("0.71.1"); sys.exit(0)
if sys.argv[1:4] == ["models", "-o", "json"]:
    print(json.dumps([{"id": "auto", "displayName": "Auto"},
                      {"modelId": "gemini-2.5-pro", "id": "gemini-2.5-pro",
                       "displayName": "gemini-2.5-pro"}]))
    sys.exit(0)
stdin = sys.stdin.read()
names = sorted(k for k in os.environ if k.startswith(("GOOGLE_", "GEMINI_")))
with open(record, "a") as out:
    out.write(json.dumps({"argv": sys.argv[1:], "env": names, "stdin": stdin,
                          "home": os.environ.get("HOME")}) + "\n")
answer = os.environ.get("FAKE_GEMINI_ANSWER", "")
session = "11111111-2222-3333-4444-555555555555"
if "--resume" in sys.argv:
    session = sys.argv[sys.argv.index("--resume") + 1]
def emit(event):
    print(json.dumps(event), flush=True)
emit({"type": "init", "timestamp": "t", "session_id": session, "model": "m"})
emit({"type": "message", "timestamp": "t", "role": "user", "content": stdin})
emit({"type": "message", "timestamp": "t", "role": "assistant",
      "content": "I will read a.txt first. {\"summary\": \"draft\"}", "delta": True})
emit({"type": "tool_use", "timestamp": "t", "tool_name": "read_file", "tool_id": "1",
      "parameters": {"file_path": "a.txt"}})
emit({"type": "tool_result", "timestamp": "t", "tool_id": "1", "status": "success"})
half = len(answer) // 2
emit({"type": "message", "timestamp": "t", "role": "assistant", "content": answer[:half],
      "delta": True})
emit({"type": "message", "timestamp": "t", "role": "assistant", "content": answer[half:],
      "delta": True})
if os.environ.get("FAKE_GEMINI_FAIL"):
    emit({"type": "result", "timestamp": "t", "status": "error",
          "error": {"type": "Error", "message": "quota exhausted"},
          "stats": {"total_tokens": 0}})
    sys.exit(1)
emit({"type": "result", "timestamp": "t", "status": "success",
      "stats": {"total_tokens": 18, "input_tokens": 11, "output_tokens": 7, "cached": 0,
                "input": 11, "duration_ms": 5, "tool_calls": 1, "models": {}}})
'''


class FakeGemini:
    """A fake `gemini` first on PATH, with a private HOME and cache directory."""

    def __init__(self, answer=""):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        (self.root / "bin").mkdir()
        (self.root / "home").mkdir()
        (self.root / "work").mkdir()
        binary = self.root / "bin" / "gemini"
        binary.write_text("#!" + sys.executable + "\n" + FAKE_GEMINI)
        binary.chmod(0o755)
        self.record = self.root / "record.jsonl"
        self.env = {"PATH": str(self.root / "bin") + os.pathsep + os.environ.get("PATH", ""),
                    "HOME": str(self.root / "home"),
                    "FAKE_GEMINI_RECORD": str(self.record), "FAKE_GEMINI_ANSWER": answer}
        self.patches = [mock.patch.dict(os.environ, self.env, clear=True),
                        mock.patch.object(agent_cli, "MODEL_CACHE_DIR", self.root / "cache")]

    def __enter__(self):
        for patch in self.patches:
            patch.start()
        return self

    def __exit__(self, *exc):
        for patch in reversed(self.patches):
            patch.stop()
        self.temp.cleanup()

    def calls(self):
        return [json.loads(line) for line in self.record.read_text().splitlines()]


class GeminiArgvTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.patch = mock.patch.object(agent_cli, "MODEL_CACHE_DIR", Path(self.temp.name))
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.temp.cleanup()

    def argv(self, role, options=None, **kwargs):
        return agent_cli.command("gemini", "gemini-2.5-pro", None, Path("."), "TASK_TEXT_93",
                                 None, role=role, options=options, **kwargs)

    def test_plan_and_review_are_read_only_and_worker_edits(self):
        policy = str(Path(self.temp.name) / "gemini-read-only.toml")
        for role in ("leader", "review"):
            argv, _ = self.argv(role)
            self.assertEqual(argv, ["gemini", "-p", "", "-m", "gemini-2.5-pro", "-o", "stream-json",
                                    "--skip-trust", "--approval-mode", "plan", "--policy", policy])
        text = Path(policy).read_text()
        for tool in ("exit_plan_mode", "write_file", "replace", "run_shell_command"):
            self.assertIn(f'"{tool}"', text)
        self.assertIn('decision = "deny"', text)
        argv, _ = self.argv("follower")
        self.assertEqual(argv, ["gemini", "-p", "", "-m", "gemini-2.5-pro", "-o", "stream-json",
                                "--skip-trust", "--approval-mode", "yolo"])

    def test_safe_mode_policy_sandbox_dirs_and_resume(self):
        argv, _ = self.argv("follower", {"gemini_safe": True, "gemini_policy": "/tmp/rules.toml",
                                         "gemini_sandbox": True},
                            session_id="sess-9", add_dirs=[Path("/tmp/extra")])
        self.assertEqual(argv[argv.index("--approval-mode") + 1], "auto_edit")
        self.assertNotIn("yolo", argv)
        self.assertEqual(argv[argv.index("--policy") + 1], "/tmp/rules.toml")
        self.assertIn("--sandbox", argv)
        self.assertEqual(argv[argv.index("--include-directories") + 1], "/tmp/extra")
        self.assertEqual(argv[argv.index("--resume") + 1], "sess-9")
        leader, _ = self.argv("leader", {"gemini_policy": "/tmp/rules.toml"})
        self.assertEqual(leader.count("--policy"), 2)  # handoff's read-only rules stay
        self.assertEqual(leader[leader.index("--approval-mode") + 1], "plan")

    def test_prompt_goes_to_stdin_never_argv_and_gemini_worktree_is_unused(self):
        for role in ("leader", "follower", "review"):
            argv, stdin = self.argv(role, {"gemini_safe": True})
            self.assertFalse(any("TASK_TEXT_93" in arg for arg in argv))
            self.assertEqual(stdin, "TASK_TEXT_93")
            self.assertEqual(argv[argv.index("-p") + 1], "")
            self.assertNotIn("-w", argv)
            self.assertNotIn("--worktree", argv)
            self.assertNotIn("-y", argv)

    def test_schema_is_appended_to_the_stdin_prompt(self):
        argv, stdin = agent_cli.command("gemini", "m", None, Path("."), "TASK", WORKER_SCHEMA,
                                        role="follower")
        self.assertTrue(stdin.startswith("TASK\n\nFinal answer format"))
        self.assertIn('"recommended_changes"', stdin)
        self.assertFalse(any("recommended_changes" in arg for arg in argv))

    def test_effort_is_not_passed(self):
        argv, _ = agent_cli.command("gemini", "m", "high", Path("."), "p", None, role="follower")
        self.assertNotIn("high", argv)
        self.assertEqual(agent_cli.efforts("gemini", "m"), [])


class GeminiEnvironmentTests(unittest.TestCase):
    SOURCE = {"PATH": "/usr/bin", "HOME": "/Users/me", "GOOGLE_CLOUD_PROJECT": "p1",
              "GOOGLE_CLOUD_LOCATION": "us-central1", "GOOGLE_GENAI_USE_VERTEXAI": "true",
              "GOOGLE_APPLICATION_CREDENTIALS": "/keys/sa.json", "GOOGLE_API_KEY": "g-key-1234",
              "GOOGLE_CLOUD_ACCESS_TOKEN": "ya29-token", "GITHUB_TOKEN": "gh-secret-1",
              "OPENAI_API_KEY": "sk-openai-1"}

    def test_vertex_variables_reach_gemini_and_other_credentials_do_not(self):
        child = agent_cli.agent_environment("gemini", None, self.SOURCE)
        for name in ("HOME", "GOOGLE_CLOUD_PROJECT", "GOOGLE_CLOUD_LOCATION",
                     "GOOGLE_GENAI_USE_VERTEXAI", "GOOGLE_APPLICATION_CREDENTIALS",
                     "GOOGLE_API_KEY", "GOOGLE_CLOUD_ACCESS_TOKEN"):
            self.assertEqual(child[name], self.SOURCE[name], name)
        self.assertNotIn("GITHUB_TOKEN", child)
        self.assertNotIn("OPENAI_API_KEY", child)

    def test_gemini_credentials_do_not_reach_other_agents(self):
        for agent in ("codex", "claude"):
            child = agent_cli.agent_environment(agent, None, self.SOURCE)
            self.assertNotIn("GOOGLE_APPLICATION_CREDENTIALS", child)
            self.assertNotIn("GOOGLE_CLOUD_ACCESS_TOKEN", child)
            self.assertNotIn("GOOGLE_API_KEY", child)
        self.assertNotIn("GOOGLE_APPLICATION_CREDENTIALS",
                         agent_cli.agent_environment("agy", None, self.SOURCE))
        self.assertNotIn("GOOGLE_API_KEY", agent_cli.child_environment(None, self.SOURCE))

    def test_project_and_location_options_apply_to_gemini_only(self):
        options = {"gemini_project": "proj-b", "gemini_location": "europe-west4"}
        child = agent_cli.agent_environment("gemini", options, self.SOURCE)
        self.assertEqual((child["GOOGLE_CLOUD_PROJECT"], child["GOOGLE_CLOUD_LOCATION"]),
                         ("proj-b", "europe-west4"))
        other = agent_cli.agent_environment("codex", options, self.SOURCE)
        self.assertEqual(other["GOOGLE_CLOUD_PROJECT"], "p1")

    def test_passthrough_env_still_works(self):
        source = dict(self.SOURCE, HANDOFF_PASSTHROUGH_ENV="GITHUB_TOKEN")
        self.assertEqual(agent_cli.agent_environment("gemini", None, source)["GITHUB_TOKEN"],
                         "gh-secret-1")


class GeminiPreflightTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.home = self.root / "home"
        (self.home / ".gemini").mkdir(parents=True)
        self.ws = self.root / "work" / "proj"
        self.ws.mkdir(parents=True)

    def tearDown(self):
        self.temp.cleanup()

    def settings(self, auth):
        (self.home / ".gemini" / "settings.json").write_text(
            json.dumps({"security": {"auth": {"selectedType": auth}}}))

    def check(self, env=None, options=None):
        return agent_cli.preflight_gemini_auth(self.ws, options,
                                               dict({"HOME": str(self.home)}, **(env or {})))

    def test_vertex_without_project_and_location_fails_naming_variables(self):
        self.settings("vertex-ai")
        with self.assertRaises(ValueError) as caught:
            self.check()
        message = str(caught.exception)
        for name in ("GOOGLE_CLOUD_PROJECT", "GOOGLE_CLOUD_LOCATION", "--gemini-project",
                     "--gemini-location", "GOOGLE_API_KEY"):
            self.assertIn(name, message)

    def test_message_names_only_what_is_missing_and_never_values(self):
        self.settings("vertex-ai")
        with self.assertRaises(ValueError) as caught:
            self.check({"GOOGLE_CLOUD_PROJECT": "secret-project-id-77"})
        message = str(caught.exception)
        self.assertIn("GOOGLE_CLOUD_LOCATION is not set", message)
        self.assertNotIn("secret-project-id-77", message)

    def test_vertex_passes_from_env_options_env_file_or_express_key(self):
        self.settings("vertex-ai")
        self.assertEqual(self.check({"GOOGLE_CLOUD_PROJECT": "p", "GOOGLE_CLOUD_LOCATION": "l"}),
                         "vertex-ai")
        self.assertEqual(self.check(options={"gemini_project": "p", "gemini_location": "l"}),
                         "vertex-ai")
        self.assertEqual(self.check({"GOOGLE_API_KEY": "express-key"}), "vertex-ai")
        (self.home / ".gemini" / ".env").write_text(
            "# comment\nexport GOOGLE_CLOUD_PROJECT=\"p\"\nGOOGLE_CLOUD_LOCATION=us-central1\n")
        self.assertEqual(self.check(), "vertex-ai")

    def test_first_env_file_wins_like_gemini(self):
        self.settings("vertex-ai")
        (self.home / ".gemini" / ".env").write_text("GOOGLE_CLOUD_PROJECT=p\nGOOGLE_CLOUD_LOCATION=l\n")
        (self.ws / ".env").write_text("DATABASE_URL=x\n")  # project .env shadows ~/.gemini/.env
        with self.assertRaisesRegex(ValueError, "GOOGLE_CLOUD_PROJECT and GOOGLE_CLOUD_LOCATION"):
            self.check()
        (self.ws / ".gemini").mkdir()
        (self.ws / ".gemini" / ".env").write_text("GOOGLE_CLOUD_PROJECT=p\nGOOGLE_CLOUD_LOCATION=l\n")
        self.assertEqual(self.check(), "vertex-ai")

    def test_auth_type_from_workspace_settings_or_env_and_missing_auth(self):
        with self.assertRaisesRegex(ValueError, "no auth method"):
            self.check()
        with self.assertRaisesRegex(ValueError, "GOOGLE_CLOUD_PROJECT"):
            self.check({"GOOGLE_GENAI_USE_VERTEXAI": "true"})
        self.assertEqual(self.check({"GEMINI_API_KEY": "k"}), "gemini-api-key")
        self.settings("vertex-ai")
        (self.ws / ".gemini").mkdir()
        (self.ws / ".gemini" / "settings.json").write_text(
            json.dumps({"security": {"auth": {"selectedType": "oauth-personal"}}}))
        self.assertEqual(self.check(), "oauth-personal")

    def test_help_check_requires_headless_flags(self):
        good = "--prompt --approval-mode --output-format stream-json --skip-trust --policy --resume"
        with mock.patch.object(agent_cli.subprocess, "run",
                               return_value=subprocess.CompletedProcess([], 0, good, "")):
            agent_cli.preflight("gemini")
        with mock.patch.object(agent_cli.subprocess, "run",
                               return_value=subprocess.CompletedProcess([], 0, "--prompt", "")):
            with self.assertRaisesRegex(ValueError, "Unsupported Gemini CLI: missing --approval-mode"):
                agent_cli.preflight("gemini")


class GeminiResultTests(unittest.TestCase):
    def test_structured_result_after_prose_or_in_a_fence(self):
        text = "Done. Here is the result:\n" + json.dumps(WORKER_RESULT)
        self.assertEqual(agent_cli.gemini_structured(text, text, WORKER_SCHEMA), WORKER_RESULT)
        fenced = "Summary below.\n```json\n" + json.dumps(WORKER_RESULT, indent=2) + "\n```\n"
        self.assertEqual(agent_cli.gemini_structured(fenced, fenced, WORKER_SCHEMA), WORKER_RESULT)

    def test_last_segment_falls_back_to_full_text(self):
        full = json.dumps(WORKER_RESULT) + "\nAll checks pass."
        self.assertEqual(agent_cli.gemini_structured("All checks pass.", full, WORKER_SCHEMA),
                         WORKER_RESULT)

    def test_schema_mismatch_and_missing_json_are_errors(self):
        bad = json.dumps(dict(WORKER_RESULT, findings="none", extra=1))
        with self.assertRaisesRegex(RuntimeError, r"does not match the schema: .*findings is not array"):
            agent_cli.gemini_structured(bad, bad, WORKER_SCHEMA)
        with self.assertRaisesRegex(RuntimeError, "no structured result"):
            agent_cli.gemini_structured("no json here", "", WORKER_SCHEMA)
        review = handoff.ROOT / "schemas" / "review.schema.json"
        verdict = json.dumps({"verdict": "maybe", "summary": "", "findings": [],
                              "required_changes": [], "changed_files": []})
        with self.assertRaisesRegex(RuntimeError, "verdict is not one of"):
            agent_cli.gemini_structured(verdict, verdict, review)

    def test_extract_reads_session_and_reports_error_result(self):
        events = [{"type": "init", "session_id": "s-1"},
                  {"type": "result", "status": "success", "response": json.dumps(WORKER_RESULT)}]
        self.assertEqual(agent_cli.extract("gemini", events, WORKER_SCHEMA),
                         ("s-1", WORKER_RESULT))
        self.assertEqual(agent_cli.extract("gemini", [events[0], dict(events[1], response="ok")],
                                           None), ("s-1", "ok"))
        with self.assertRaisesRegex(RuntimeError, "Gemini result: quota exhausted"):
            agent_cli.extract("gemini", [events[0], {"type": "result", "status": "error",
                                                     "error": {"message": "quota exhausted"}}],
                              None)

    def test_model_list_parse(self):
        text = json.dumps([{"modelId": "auto", "id": "auto", "displayName": "Auto"},
                           {"id": "gemini-2.5-pro", "name": "gemini-2.5-pro"}, "junk", {}])
        self.assertEqual(agent_cli.parse_gemini_models(text),
                         [("auto", "Auto"), ("gemini-2.5-pro", "gemini-2.5-pro")])
        with self.assertRaises(ValueError):
            agent_cli.parse_gemini_models("{}")

    def test_dashboard_reads_tokens_from_stats(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "events.jsonl"
            path.write_text(json.dumps({"type": "init", "session_id": "s"}) + "\n" + json.dumps(
                {"type": "result", "status": "success", "stats": {"total_tokens": 18}}) + "\n")
            self.assertEqual(webui.tokens_from_file(path), 18)


class FakeBinaryTests(unittest.TestCase):
    def test_run_delivers_prompt_on_stdin_and_parses_stream(self):
        with FakeGemini(answer=json.dumps(WORKER_RESULT)) as fake, \
             mock.patch.dict(os.environ, {"GOOGLE_CLOUD_PROJECT": "p", "GITHUB_TOKEN": "gh-xyz-123",
                                          "GOOGLE_APPLICATION_CREDENTIALS": "/k.json"}):
            metadata = {}
            session, result = agent_cli.run(
                "gemini", "gemini-2.5-pro", None, fake.root / "work", "PROMPT_SENTINEL_51",
                WORKER_SCHEMA, fake.root / "work" / "events.jsonl", role="follower",
                metadata=metadata, timeout=60,
                options={"gemini_location": "us-east5", "gemini_safe": True})
            self.assertEqual(result, WORKER_RESULT)
            self.assertEqual(session, "11111111-2222-3333-4444-555555555555")
            self.assertEqual(metadata["usage"]["total_tokens"], 18)
            self.assertEqual(metadata["conversation_id"], session)
            call, = fake.calls()
            self.assertFalse(any("PROMPT_SENTINEL_51" in arg for arg in call["argv"]))
            self.assertTrue(call["stdin"].startswith("PROMPT_SENTINEL_51\n\nFinal answer format"))
            self.assertEqual(call["argv"][call["argv"].index("--approval-mode") + 1], "auto_edit")
            self.assertEqual(call["home"], str(fake.root / "home"))
            self.assertIn("GOOGLE_CLOUD_PROJECT", call["env"])
            self.assertIn("GOOGLE_CLOUD_LOCATION", call["env"])
            self.assertIn("GOOGLE_APPLICATION_CREDENTIALS", call["env"])
            self.assertNotIn("GITHUB_TOKEN", call["env"])
            self.assertEqual(webui.tokens_from_file(fake.root / "work" / "events.jsonl"), 18)

    def test_leader_requires_and_returns_session_then_resume_reuses_it(self):
        plan = {"research": [{"source": "a.txt", "finding": "f"}],
                "workers": [{"title": "t", "worker_prompt": "w", "success_criterion": "c"}]}
        with FakeGemini(answer="Plan ready:\n" + json.dumps(plan)) as fake:
            session, result = agent_cli.run(
                "gemini", "m", None, fake.root / "work", "plan it",
                handoff.ROOT / "schemas" / "handoff.schema.json", fake.root / "work" / "plan.jsonl",
                timeout=60)
            self.assertEqual(result, plan)
            first = fake.calls()[0]["argv"]
            self.assertEqual(first[first.index("--approval-mode") + 1], "plan")
            resumed, _ = agent_cli.run(
                "gemini", "m", None, fake.root / "work", "go on",
                handoff.ROOT / "schemas" / "handoff.schema.json", fake.root / "work" / "r.jsonl",
                session_id=session, timeout=60)
            self.assertEqual(resumed, session)
            second = fake.calls()[1]["argv"]
            self.assertEqual(second[second.index("--resume") + 1], session)

    def test_failed_result_raises_with_cli_message(self):
        with FakeGemini() as fake, mock.patch.dict(os.environ, {"FAKE_GEMINI_FAIL": "1"}):
            with self.assertRaisesRegex(RuntimeError, "gemini exited 1"):
                agent_cli.run("gemini", "m", None, fake.root / "work", "x", None,
                              fake.root / "work" / "e.jsonl", role="follower", timeout=60)

    def test_models_listing_is_cached_per_binary_version(self):
        with FakeGemini() as fake:
            self.assertEqual(agent_cli.models("gemini"),
                             [("auto", "Auto"), ("gemini-2.5-pro", "gemini-2.5-pro")])
            cache = json.loads((fake.root / "cache" / "gemini-models.json").read_text())
            self.assertEqual(cache["key"]["version"], "0.71.1")
            (fake.root / "bin" / "gemini").write_text("#!/bin/sh\nexit 3\n")
            with mock.patch.object(agent_cli, "model_cache_key", return_value=cache["key"]):
                self.assertEqual(agent_cli.models("gemini")[0], ("auto", "Auto"))

    def test_resume_session_found_by_worker_retry(self):
        from handoff_app import worker_retry
        with tempfile.TemporaryDirectory() as directory:
            worker = Path(directory)
            (worker / "events.jsonl").write_text(
                json.dumps({"type": "init", "session_id": "gem-sess"}) + "\n")
            self.assertEqual(worker_retry.get_worker_session_id(worker), "gem-sess")


class GeminiLaunchTests(unittest.TestCase):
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
        self.calls = []

    def tearDown(self):
        for patch in reversed(self.patches):
            patch.stop()
        self.temp.cleanup()

    def start(self, workers, leader="claude", **options):
        plan = self.tmp / "plan.json"
        plan.write_text(json.dumps({"workers": [
            {"title": f"t{i}", "worker_prompt": f"write {name}", "success_criterion": "c"}
            for i, name in enumerate(workers, 1)]}))
        real = subprocess.Popen

        def popen(argv, **kwargs):
            return mock.Mock(pid=999999) if "supervise" in argv else real(argv, **kwargs)

        with mock.patch.object(handoff.subprocess, "Popen", side_effect=popen), \
             mock.patch.object(handoff.run_control, "record_owner"), \
             mock.patch.object(handoff.agent_cli, "preflight_gemini_auth") as auth, \
             contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            handoff.start("task", len(workers), self.ws, leader, "gemini", "m", "m",
                          plan_file=str(plan), **options)
        self.auth = auth
        return next((self.ws / ".handoff/runs").iterdir())

    def fake(self, agent, model, effort, workspace, prompt, schema, log, role="leader",
             options=None, **_):
        self.calls.append((agent, role, options))
        log.write_text("")
        if "resolving a Git three-way merge conflict" in prompt:
            return None, {"resolved_files": [{"path": "a.txt", "content": "merged\n"}]}
        if role == "follower":
            name = prompt.split("write ", 1)[1].split()[0]
            (Path(workspace) / name).write_text(f"x from {Path(workspace).name}\n")
            return None, dict(WORKER_RESULT)
        return None, {"verdict": "approve", "summary": "ok", "findings": [],
                      "required_changes": [], "changed_files": []}

    def supervise(self, run):
        with mock.patch.object(handoff.agent_cli, "run", side_effect=self.fake):
            handoff.supervise(run)
        return json.loads((run / "state.json").read_text())

    def test_scope_limits_exclude_gemini_workers_like_any_other(self):
        run = self.start(["a.txt", "b.env", "c.txt"], deny_paths=["*.env"])
        state = self.supervise(run)
        self.assertEqual(state["changes"]["scope_excluded_workers"], ["02"])
        self.assertIn("denied path changed: b.env", state["workers"][1]["error"])
        self.assertNotIn("b.env", (run / "final.patch").read_text())
        self.assertEqual([agent for agent, role, _ in self.calls if role == "follower"],
                         ["gemini"] * 3)

    def test_max_changed_files_applies_to_gemini_workers(self):
        run = self.start(["a.txt"], max_changed_files=1)
        state = self.supervise(run)
        self.assertEqual(state["workers"][0]["status"], "completed")
        self.assertIn("a.txt", (run / "final.patch").read_text())

    def test_gemini_options_reach_every_agent_call_and_preflight(self):
        policy = self.tmp / "rules.toml"
        policy.write_text("")
        # Two workers write a.txt differently; the leader (gemini here) resolves the conflict.
        run = self.start(["a.txt", "a.txt"], leader="gemini", gemini_safe=True,
                         gemini_policy=str(policy), gemini_project="proj-1",
                         gemini_location="us-central1")
        self.auth.assert_called_once_with(self.ws, {"gemini_project": "proj-1",
                                                    "gemini_location": "us-central1"})
        state = self.supervise(run)
        self.assertEqual(state["changes"]["merged_with_resolution"], ["w02"])
        expected = {"gemini_safe": True, "gemini_policy": str(policy),
                    "gemini_project": "proj-1", "gemini_location": "us-central1"}
        self.assertEqual(len(self.calls), 4)  # 2 workers, resolver, review
        self.assertEqual([options for _, _, options in self.calls], [expected] * 4)
        resolver = self.calls[2]
        self.assertEqual(resolver[0], "gemini")
        self.assertNotEqual(resolver[1], "follower")

    def test_project_env_is_not_copied_into_worktrees_of_a_gemini_run(self):
        (self.ws / ".git" / "info" / "exclude").write_text(".env\n")  # as in a real project
        (self.ws / ".env").write_text("DATABASE_PASSWORD=hunter22\n"
                                      "GOOGLE_CLOUD_PROJECT=proj-env\n"
                                      "GOOGLE_CLOUD_LOCATION=europe-west4\n")
        seen = {}

        def fake(agent, model, effort, workspace, prompt, schema, log, role="leader",
                 options=None, **_):
            if role == "follower":
                seen["env_in_worktree"] = (Path(workspace) / ".env").exists()
            return self.fake(agent, model, effort, workspace, prompt, schema, log, role=role,
                             options=options)

        env = {k: v for k, v in os.environ.items()
               if k not in ("GOOGLE_CLOUD_PROJECT", "GOOGLE_CLOUD_LOCATION")}
        with mock.patch.dict(os.environ, env, clear=True):
            run = self.start(["a.txt"])
        with mock.patch.object(handoff.agent_cli, "run", side_effect=fake):
            handoff.supervise(run)
        self.assertFalse(seen["env_in_worktree"])
        state = json.loads((run / "state.json").read_text())
        # Vertex project and location (not credentials) still reach gemini, as options.
        self.assertEqual((state["gemini_project"], state["gemini_location"]),
                         ("proj-env", "europe-west4"))
        self.assertEqual(self.calls[0][2]["gemini_project"], "proj-env")

    def test_copy_env_opts_back_in(self):
        (self.ws / ".env").write_text("A=1\n")
        run = self.start(["a.txt"], copy_env=True)
        state = json.loads((run / "state.json").read_text())
        self.assertEqual(handoff.worktree_copy_paths(state, self.ws), [".env"])
        self.assertEqual(handoff.worktree_copy_paths({"follower": "gemini"}, self.ws), [])
        self.assertEqual(handoff.worktree_copy_paths({"follower": "agy", "leader": "codex"},
                                                     self.ws), [".env"])
        self.assertEqual(handoff.worktree_copy_paths({"follower": "agy", "reviewer": "gemini"},
                                                     self.ws), [])

    def test_api_key_only_in_project_env_is_refused_without_copy_env(self):
        (self.ws / ".env").write_text("GOOGLE_API_KEY=abcdefgh12345\n")
        with mock.patch.dict(os.environ, {"PATH": os.environ.get("PATH", ""),
                                          "HOME": str(self.tmp)}, clear=True), \
             self.assertRaisesRegex(ValueError, "--copy-env"):
            self.start(["a.txt"])

    def test_launch_validation(self):
        cases = [({"follower_effort": "high"}, "no reasoning-effort option"),
                 ({"gemini_project": "-bad"}, "Invalid --gemini-project"),
                 ({"gemini_location": "US Central"}, "Invalid --gemini-location"),
                 ({"gemini_policy": str(self.tmp / "missing.toml")}, "gemini-policy file not found")]
        for kwargs, message in cases:
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(ValueError, message), \
                 contextlib.redirect_stderr(io.StringIO()):
                handoff.start("t", 1, self.ws, "codex", "gemini", "m", "m", **kwargs)

    def test_missing_vertex_settings_fail_before_planning(self):
        home = self.tmp / "home"
        (home / ".gemini").mkdir(parents=True)
        (home / ".gemini" / "settings.json").write_text(
            json.dumps({"security": {"auth": {"selectedType": "vertex-ai"}}}))
        env = {"HOME": str(home), "PATH": os.environ.get("PATH", "")}
        with mock.patch.dict(os.environ, env, clear=True), \
             mock.patch.object(handoff.agent_cli, "run") as run, \
             self.assertRaisesRegex(ValueError, "GOOGLE_CLOUD_PROJECT and GOOGLE_CLOUD_LOCATION"), \
             contextlib.redirect_stderr(io.StringIO()):
            handoff.start("t", 1, self.ws, "gemini", "codex", "m", "m")
        run.assert_not_called()


class GeminiListingTests(unittest.TestCase):
    def test_every_agent_has_a_wizard_name_and_dashboard_icon(self):
        html = (handoff.ROOT / "web" / "index.html").read_text()
        for agent in agent_cli.AGENTS:
            self.assertIn(agent, interactive.NAMES)
            self.assertIn(f"{agent}:", html.split("const names=", 1)[1].split(";", 1)[0])
        self.assertTrue((handoff.ROOT / "web" / "assets" / "agent-gemini.svg").is_file())

    def test_cli_and_form_accept_gemini(self):
        self.assertIn("gemini", agent_cli.AGENTS)
        self.assertEqual(webui.gate_arguments({"reviewer": "gemini", "reviewer_model": "m",
                                               "gemini_safe": True}),
                         ["--reviewer", "gemini", "--reviewer-model", "m", "--gemini-safe"])
        with self.assertRaises(ValueError):
            webui.gate_arguments({"gemini_safe": "yes"})


if __name__ == "__main__":
    unittest.main()
