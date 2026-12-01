"""Tests for handoff_app.conflict_resolver and isolation.integrate resolver extension."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from handoff_app import conflict_resolver as cr
from handoff_app import isolation as iso


def sh(cwd, *cmd):
    env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}
    return subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, text=True, env=env).stdout


def make_repo(d: Path) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    sh(d, "git", "init", "-q")
    sh(d, "git", "config", "user.email", "t@t")
    sh(d, "git", "config", "user.name", "t")
    sh(d, "git", "config", "commit.gpgsign", "false")
    (d / "a.txt").write_text("a1\na2\na3\n")
    (d / "b.txt").write_text("b1\nb2\n")
    (d / ".gitignore").write_text(".env\n")
    sh(d, "git", "add", "-A")
    sh(d, "git", "commit", "-qm", "init")
    return d


def fresh(tmp: Path, name: str):
    return iso.prepare_base(tmp / "ws", tmp / "wt" / name, name)


class ConflictResolverUnitTests(unittest.TestCase):
    """Unit tests for validation, parsing, and context helpers."""

    def test_validate_confined_path(self):
        with tempfile.TemporaryDirectory() as td:
            wt = Path(td)
            safe = cr.validate_confined_path(wt, "foo/bar.txt")
            self.assertEqual(safe, (wt / "foo/bar.txt").resolve())

            with self.assertRaises(cr.UnsafePathError):
                cr.validate_confined_path(wt, "../outside.txt")

            with self.assertRaises(cr.UnsafePathError):
                cr.validate_confined_path(wt, "/etc/passwd")

            with self.assertRaises(cr.UnsafePathError):
                cr.validate_confined_path(wt, "")

    def test_is_binary_bytes(self):
        self.assertFalse(cr.is_binary_bytes(b"hello world\n"))
        self.assertTrue(cr.is_binary_bytes(b"hello\x00world"))

    def test_has_conflict_markers(self):
        self.assertFalse(cr.has_conflict_markers("line 1\nline 2\n"))
        self.assertTrue(cr.has_conflict_markers("line 1\n<<<<<<< HEAD\nline 2\n"))
        self.assertTrue(cr.has_conflict_markers("line 1\n=======\nline 2\n"))
        self.assertTrue(cr.has_conflict_markers("line 1\n>>>>>>> branch\nline 2\n"))
        self.assertTrue(cr.has_conflict_markers("line 1\n||||||| base\nline 2\n"))

    def test_parse_agent_response_formats(self):
        # List format
        res1 = cr.parse_agent_response(
            {"resolved_files": [{"path": "a.txt", "content": "hello"}]},
            ["a.txt"],
        )
        self.assertEqual(res1, {"a.txt": "hello"})

        # Dict format
        res2 = cr.parse_agent_response(
            {"files": {"a.txt": "hello from dict"}},
            ["a.txt"],
        )
        self.assertEqual(res2, {"a.txt": "hello from dict"})

        # Direct map format
        res3 = cr.parse_agent_response({"a.txt": "direct"}, ["a.txt"])
        self.assertEqual(res3, {"a.txt": "direct"})

        # JSON string
        res4 = cr.parse_agent_response(
            json.dumps({"resolved_files": [{"path": "a.txt", "content": "json str"}]}),
            ["a.txt"],
        )
        self.assertEqual(res4, {"a.txt": "json str"})

        # Markdown fenced code block for single file
        res5 = cr.parse_agent_response(
            "```python\ndef foo():\n    return 42\n```",
            ["foo.py"],
        )
        self.assertEqual(res5, {"foo.py": "def foo():\n    return 42"})


class ConflictResolverIntegrationTests(unittest.TestCase):
    """Temporary-Git-repository tests for resolution and fallback."""

    def test_successful_resolution_and_merge_commit(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            ws = make_repo(tmp / "ws")
            base = fresh(tmp, "r_succ")

            c1, _ = iso.add_worktree(base, "w1")
            c2, _ = iso.add_worktree(base, "w2")

            (c1 / "a.txt").write_text("a1\nONE\na3\n")
            (c2 / "a.txt").write_text("a1\nTWO\na3\n")

            r1 = iso.commit_worker(base, "w1")
            r2 = iso.commit_worker(base, "w2")

            resolved_text = "a1\nONE AND TWO RESOLVED\na3\n"

            def fake_agent_run(agent, model, effort, workspace, prompt, schema, log, **kwargs):
                self.assertIn("a.txt", prompt)
                self.assertIn("Stage 1: Base", prompt)
                self.assertIn("Stage 2: Ours", prompt)
                self.assertIn("Stage 3: Theirs", prompt)
                self.assertIn("<<<<<<<", prompt)
                return "sess-cr", {"resolved_files": [{"path": "a.txt", "content": resolved_text}]}

            with mock.patch("handoff_app.agent_cli.run", side_effect=fake_agent_run):
                integ = iso.integrate(
                    base,
                    [r1, r2],
                    resolver_agent="codex",
                    resolver_model="gpt-5",
                    resolver_effort="high",
                )

            self.assertEqual(integ["merged"], ["w1"])
            self.assertEqual(integ["merged_with_resolution"], ["w2"])
            self.assertEqual(integ["conflicts"], {})

            # Integration worktree content is resolved
            wt_path = Path(integ["path"])
            self.assertEqual((wt_path / "a.txt").read_text(), resolved_text)

            # HEAD commit must be a merge commit with 2 parents
            parents = iso.git(wt_path, "rev-parse", "HEAD^@").split()
            self.assertEqual(len(parents), 2)
            self.assertEqual(parents[1], r2["commit"])

            # Export and apply patch to user workspace
            p = iso.export_patch(base, integ["head"], tmp / "final.patch")
            res = iso.apply_patch(base, p["patch"])
            self.assertTrue(res["applied"])
            self.assertTrue(res["clean"])
            self.assertEqual((ws / "a.txt").read_text(), resolved_text)
            iso.cleanup(base)

    def test_abort_fallback_when_no_resolver_configured(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            make_repo(tmp / "ws")
            base = fresh(tmp, "r_no_res")

            c1, _ = iso.add_worktree(base, "w1")
            c2, _ = iso.add_worktree(base, "w2")
            (c1 / "a.txt").write_text("a1\nONE\na3\n")
            (c2 / "a.txt").write_text("a1\nTWO\na3\n")

            r = [iso.commit_worker(base, "w1"), iso.commit_worker(base, "w2")]
            integ = iso.integrate(base, r)  # No resolver configured

            self.assertEqual(integ["merged"], ["w1"])
            self.assertEqual(integ["merged_with_resolution"], [])
            self.assertEqual(integ["conflicts"]["w2"]["files"], ["a.txt"])
            iso.cleanup(base)

    def test_abort_fallback_on_agent_cli_error(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            make_repo(tmp / "ws")
            base = fresh(tmp, "r_agent_err")

            c1, _ = iso.add_worktree(base, "w1")
            c2, _ = iso.add_worktree(base, "w2")
            (c1 / "a.txt").write_text("a1\nONE\na3\n")
            (c2 / "a.txt").write_text("a1\nTWO\na3\n")

            r = [iso.commit_worker(base, "w1"), iso.commit_worker(base, "w2")]

            def failing_agent(*args, **kwargs):
                raise RuntimeError("LLM process failed or timed out")

            with mock.patch("handoff_app.agent_cli.run", side_effect=failing_agent):
                integ = iso.integrate(base, r, resolver_agent="codex")

            self.assertEqual(integ["merged"], ["w1"])
            self.assertEqual(integ["merged_with_resolution"], [])
            self.assertIn("w2", integ["conflicts"])
            self.assertEqual(integ["conflicts"]["w2"]["files"], ["a.txt"])
            self.assertIn("LLM process failed", integ["conflicts"]["w2"]["error"])

            # Verify integration worktree is clean
            wt = Path(integ["path"])
            status = iso.git(wt, "status", "--porcelain")
            self.assertEqual(status, "")
            iso.cleanup(base)

    def test_abort_fallback_on_conflict_markers_in_output(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            make_repo(tmp / "ws")
            base = fresh(tmp, "r_markers")

            c1, _ = iso.add_worktree(base, "w1")
            c2, _ = iso.add_worktree(base, "w2")
            (c1 / "a.txt").write_text("a1\nONE\na3\n")
            (c2 / "a.txt").write_text("a1\nTWO\na3\n")

            r = [iso.commit_worker(base, "w1"), iso.commit_worker(base, "w2")]

            bad_content = "a1\n<<<<<<< HEAD\nONE\n=======\nTWO\n>>>>>>> w2\na3\n"
            with mock.patch("handoff_app.agent_cli.run", return_value=("sess", {"resolved_files": [{"path": "a.txt", "content": bad_content}]})):
                integ = iso.integrate(base, r, resolver_agent="codex")

            self.assertEqual(integ["merged"], ["w1"])
            self.assertEqual(integ["merged_with_resolution"], [])
            self.assertIn("w2", integ["conflicts"])
            self.assertIn("contains merge conflict markers", integ["conflicts"]["w2"]["error"])
            iso.cleanup(base)

    def test_abort_fallback_on_partial_resolution(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            make_repo(tmp / "ws")
            base = fresh(tmp, "r_partial")

            c1, _ = iso.add_worktree(base, "w1")
            c2, _ = iso.add_worktree(base, "w2")
            # Both touch a.txt and b.txt
            (c1 / "a.txt").write_text("a1\nONE\na3\n")
            (c1 / "b.txt").write_text("b1 ONE\nb2\n")
            (c2 / "a.txt").write_text("a1\nTWO\na3\n")
            (c2 / "b.txt").write_text("b1 TWO\nb2\n")

            r = [iso.commit_worker(base, "w1"), iso.commit_worker(base, "w2")]

            # Agent only resolves a.txt, forgetting b.txt
            with mock.patch("handoff_app.agent_cli.run", return_value=("sess", {"resolved_files": [{"path": "a.txt", "content": "a1\nRESOLVED\na3\n"}]})):
                integ = iso.integrate(base, r, resolver_agent="codex")

            self.assertEqual(integ["merged"], ["w1"])
            self.assertEqual(integ["merged_with_resolution"], [])
            self.assertIn("w2", integ["conflicts"])
            self.assertIn("Partial conflict resolution", integ["conflicts"]["w2"]["error"])
            iso.cleanup(base)

    def test_abort_fallback_on_unsafe_path(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            make_repo(tmp / "ws")
            base = fresh(tmp, "r_unsafe")

            c1, _ = iso.add_worktree(base, "w1")
            c2, _ = iso.add_worktree(base, "w2")
            (c1 / "a.txt").write_text("a1\nONE\na3\n")
            (c2 / "a.txt").write_text("a1\nTWO\na3\n")

            r = [iso.commit_worker(base, "w1"), iso.commit_worker(base, "w2")]

            with mock.patch("handoff_app.agent_cli.run", return_value=("sess", {"resolved_files": [{"path": "../outside.txt", "content": "bad"}]})):
                integ = iso.integrate(base, r, resolver_agent="codex")

            self.assertEqual(integ["merged"], ["w1"])
            self.assertEqual(integ["merged_with_resolution"], [])
            self.assertIn("w2", integ["conflicts"])
            self.assertTrue("Unsafe" in integ["conflicts"]["w2"]["error"] or "unexpected" in integ["conflicts"]["w2"]["error"])
            iso.cleanup(base)

    def test_abort_fallback_on_binary_conflict(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            ws = make_repo(tmp / "ws")
            (ws / "bin.dat").write_bytes(b"INIT\x00BIN")
            sh(ws, "git", "add", "bin.dat")
            sh(ws, "git", "commit", "-qm", "add binary")
            base = fresh(tmp, "r_bin")

            c1, _ = iso.add_worktree(base, "w1")
            c2, _ = iso.add_worktree(base, "w2")
            (c1 / "bin.dat").write_bytes(b"ONE\x00BIN")
            (c2 / "bin.dat").write_bytes(b"TWO\x00BIN")

            r = [iso.commit_worker(base, "w1"), iso.commit_worker(base, "w2")]

            called = False
            def agent_spy(*args, **kwargs):
                nonlocal called
                called = True
                return "s", {}

            with mock.patch("handoff_app.agent_cli.run", side_effect=agent_spy):
                integ = iso.integrate(base, r, resolver_agent="codex")

            self.assertFalse(called, "Agent should not be invoked for binary conflicts")
            self.assertEqual(integ["merged"], ["w1"])
            self.assertEqual(integ["merged_with_resolution"], [])
            self.assertIn("w2", integ["conflicts"])
            self.assertIn("Binary conflict", integ["conflicts"]["w2"]["error"])
            iso.cleanup(base)

    def test_subsequent_workers_merge_after_resolution(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            make_repo(tmp / "ws")
            base = fresh(tmp, "r_subseq")

            c1, _ = iso.add_worktree(base, "w1")
            c2, _ = iso.add_worktree(base, "w2")
            c3, _ = iso.add_worktree(base, "w3")

            (c1 / "a.txt").write_text("a1\nONE\na3\n")
            (c2 / "a.txt").write_text("a1\nTWO\na3\n")
            (c3 / "c.txt").write_text("from w3\n")

            r = [iso.commit_worker(base, "w1"), iso.commit_worker(base, "w2"), iso.commit_worker(base, "w3")]

            with mock.patch("handoff_app.agent_cli.run", return_value=("sess", {"resolved_files": [{"path": "a.txt", "content": "a1\nONE AND TWO\na3\n"}]})):
                integ = iso.integrate(base, r, resolver_agent="codex")

            self.assertEqual(integ["merged"], ["w1", "w3"])
            self.assertEqual(integ["merged_with_resolution"], ["w2"])
            self.assertEqual(integ["conflicts"], {})

            wt = Path(integ["path"])
            self.assertTrue((wt / "c.txt").exists())
            self.assertEqual((wt / "a.txt").read_text(), "a1\nONE AND TWO\na3\n")
            iso.cleanup(base)


if __name__ == "__main__":
    unittest.main()
