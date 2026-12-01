"""Tests for webui action endpoints, diff viewing, and Host/Origin enforcement."""

import json
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from urllib import error, request
from unittest import mock

from handoff_app import webui


class WebUIActionsTestCase(unittest.TestCase):
    def test_runs_group_linked_worktrees_under_repository(self):
        repo = self.temp_path / "project"
        tree = self.temp_path / "separate-worktree"
        repo.mkdir()
        def git(*args):
            subprocess.run(["git", "-C", str(repo), *args], check=True,
                           capture_output=True, text=True)
        git("init", "-q")
        git("-c", "user.name=Test", "-c", "user.email=test@example.com",
            "commit", "--allow-empty", "-qm", "Initial")
        git("worktree", "add", "-qb", "feature/nested-ui", str(tree))
        (tree / "subdirectory").mkdir()
        self.make_run("main-run", state={"workspace": str(repo)})
        self.make_run("tree-run", state={"workspace": str(tree / "subdirectory")})
        status, _, body = self.make_request("GET", "/api/runs")
        self.assertEqual(status, 200)
        rows = {row["id"]: row for row in json.loads(body)}
        self.assertEqual(rows["main-run"]["project"], str(repo.resolve()))
        self.assertIsNone(rows["main-run"]["worktree"])
        self.assertEqual(rows["tree-run"]["project"], str(repo.resolve()))
        self.assertEqual(rows["tree-run"]["worktree"], str(tree.resolve()))
        self.assertEqual(rows["tree-run"]["branch"], "feature/nested-ui")
        git("-C", str(tree), "checkout", "--detach", "-q")
        self.assertEqual(webui.workspace_info(str(tree))["branch"], "Detached HEAD")

    def test_workspace_info_falls_back_for_non_git_and_missing_paths(self):
        for workspace in (str(self.temp_path), str(self.temp_path / "removed"), ""):
            with self.subTest(workspace=workspace):
                self.assertEqual(webui.workspace_info(workspace),
                                 {"project": workspace, "worktree": None, "branch": None})

    def test_health_does_not_scan_runs_and_enforces_host(self):
        with mock.patch.object(webui, "run_paths", side_effect=AssertionError("health scanned runs")):
            status, _, body = self.make_request("GET", "/api/health")
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body), {"status": "ok", "service": "handoff"})
            status, _, _ = self.make_request("GET", "/api/health", headers={"Host": "hostile.example"})
            self.assertEqual(status, 403)

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.temp_path = Path(self.temp_dir.name)
        self.registry_file = self.temp_path / "runs.jsonl"
        self.original_registry = webui.REGISTRY
        webui.REGISTRY = self.registry_file

        self.opener = request.build_opener(request.ProxyHandler({}))
        self.server = webui.DashboardServer(("127.0.0.1", 0), webui.Handler)
        self.port = self.server.server_address[1]
        self.server_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.server_thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.server_thread.join(timeout=2)
        webui.REGISTRY = self.original_registry
        self.temp_dir.cleanup()

    def make_run(self, run_id, state=None, final_patch=None, worker_patches=None):
        run_dir = self.temp_path / "runs" / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        state_data = {
            "status": "completed",
            "task": "Test task",
            "workspace": str(self.temp_path),
            "started_at": 1000.0,
            "isolation": {"run_id": run_id, "workspace": str(self.temp_path), "repo": str(self.temp_path),
                          "top": str(self.temp_path), "subdir": "", "sha": "123", "root": str(self.temp_path)},
            "changes": {
                "state": "pending_apply",
                "patch": str(run_dir / "final.patch"),
            },
            "workers": [
                {"id": "01", "status": "completed", "title": "Worker 1"},
                {"id": "02", "status": "completed", "title": "Worker 2"},
            ]
        }
        if state:
            state_data.update(state)
        (run_dir / "state.json").write_text(json.dumps(state_data))

        if final_patch is not None:
            (run_dir / "final.patch").write_text(final_patch)

        if worker_patches:
            for w_id, w_patch in worker_patches.items():
                w_dir = run_dir / "workers" / w_id
                w_dir.mkdir(parents=True, exist_ok=True)
                (w_dir / "diff.patch").write_text(w_patch)

        with self.registry_file.open("a") as f:
            f.write(json.dumps({"run": str(run_dir), "workspace": str(self.temp_path), "started_at": 1000.0}) + "\n")

        return run_dir

    def make_request(self, method, path, headers=None, body=None):
        url = f"http://127.0.0.1:{self.port}{path}"
        default_headers = {
            "Host": f"127.0.0.1:{self.port}",
            "Origin": f"http://127.0.0.1:{self.port}",
            "Content-Type": "application/json",
        }
        if headers:
            for k, v in headers.items():
                if v is None:
                    default_headers.pop(k, None)
                else:
                    default_headers[k] = v

        req = request.Request(url, data=body, headers=default_headers, method=method)
        try:
            with self.opener.open(req) as response:
                content = response.read()
                return response.status, response.headers, content
        except error.HTTPError as exc:
            content = exc.read()
            return exc.code, exc.headers, content

    def post_json(self, path, payload, headers=None):
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        return self.make_request("POST", path, headers=headers, body=body)

    # 1. Security Header Enforcement tests
    def test_host_header_enforcement(self):
        run = self.make_run("run-sec-1", final_patch="diff")
        # Attacker host header
        status, _, body = self.post_json(
            f"/api/runs/{run.name}/apply",
            {"dry_run": True},
            headers={"Host": "evil.attacker.com"}
        )
        self.assertEqual(status, 403)
        self.assertIn("Localhost requests only", json.loads(body)["error"])

    def test_get_rejects_rebinding_host(self):
        run = self.make_run("run-sec-get", final_patch="secret diff")
        for path in ("/api/runs", f"/api/runs/{run.name}", f"/api/runs/{run.name}/diff",
                     "/api/options"):
            status, _, body = self.make_request("GET", path, headers={"Host": "evil.attacker.com:8765"})
            self.assertEqual(status, 403, path)
            self.assertNotIn(b"secret diff", body)
        status, _, _ = self.make_request("GET", "/api/runs")
        self.assertEqual(status, 200)

    def test_origin_header_enforcement(self):
        run = self.make_run("run-sec-2", final_patch="diff")
        # Cross origin
        status, _, body = self.post_json(
            f"/api/runs/{run.name}/apply",
            {"dry_run": True},
            headers={"Origin": "http://evil.attacker.com"}
        )
        self.assertEqual(status, 403)
        self.assertIn("Cross-origin requests are blocked", json.loads(body)["error"])

    def test_content_type_enforcement(self):
        run = self.make_run("run-sec-3", final_patch="diff")
        # Non-JSON content type
        status, _, body = self.post_json(
            f"/api/runs/{run.name}/discard",
            {},
            headers={"Content-Type": "text/plain"}
        )
        self.assertEqual(status, 415)
        self.assertIn("Expected application/json", json.loads(body)["error"])

    def test_body_size_limits(self):
        run = self.make_run("run-sec-4", final_patch="diff")
        # Too large > 65536 bytes
        large_payload = {"dry_run": True, "junk": "x" * 70000}
        status, _, body = self.post_json(f"/api/runs/{run.name}/apply", large_payload)
        self.assertEqual(status, 400)
        self.assertIn("Request must be 1–65536 bytes", json.loads(body)["error"])

        # Empty body (0 bytes)
        status, _, body = self.make_request("POST", f"/api/runs/{run.name}/discard", body=b"")
        self.assertEqual(status, 400)
        self.assertIn("Request must be 1–65536 bytes", json.loads(body)["error"])

    def test_invalid_json_body(self):
        run = self.make_run("run-sec-5", final_patch="diff")
        status, _, body = self.make_request(
            "POST",
            f"/api/runs/{run.name}/apply",
            body=b"{not valid json}"
        )
        self.assertEqual(status, 400)

        # JSON array instead of object
        status, _, body = self.make_request(
            "POST",
            f"/api/runs/{run.name}/apply",
            body=b"[1, 2, 3]"
        )
        self.assertEqual(status, 400)
        self.assertIn("Expected a JSON object", json.loads(body)["error"])

    # 2. Route and run-ID lookup
    def test_exact_route_and_run_not_found(self):
        # Unknown run ID
        for action in ("apply", "discard", "cancel"):
            status, _, body = self.post_json(f"/api/runs/nonexistent-id/{action}", {})
            self.assertEqual(status, 404)
            self.assertEqual(json.loads(body), {"error": "Run not found"})

        # Unknown action route
        run = self.make_run("run-route-1")
        status, _, body = self.post_json(f"/api/runs/{run.name}/unknown_action", {})
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(body), {"error": "Not found"})

    # 3. Payload validation
    def test_apply_payload_validation(self):
        run = self.make_run("run-val-apply")
        # Unexpected fields
        status, _, body = self.post_json(f"/api/runs/{run.name}/apply", {"dry_run": True, "extra": 123})
        self.assertEqual(status, 400)
        self.assertIn("Unexpected field(s)", json.loads(body)["error"])

        # dry_run not bool
        status, _, body = self.post_json(f"/api/runs/{run.name}/apply", {"dry_run": "true"})
        self.assertEqual(status, 400)
        self.assertIn("dry_run must be a boolean", json.loads(body)["error"])

        # keep not bool
        status, _, body = self.post_json(f"/api/runs/{run.name}/apply", {"keep": 1})
        self.assertEqual(status, 400)
        self.assertIn("keep must be a boolean", json.loads(body)["error"])

    def test_discard_payload_validation(self):
        run = self.make_run("run-val-discard")
        # Discard accepts no parameters
        status, _, body = self.post_json(f"/api/runs/{run.name}/discard", {"foo": "bar"})
        self.assertEqual(status, 400)
        self.assertIn("discard takes no parameters", json.loads(body)["error"])

    def test_cancel_payload_validation(self):
        run = self.make_run("run-val-cancel")
        # Unexpected fields
        status, _, body = self.post_json(f"/api/runs/{run.name}/cancel", {"extra": 1})
        self.assertEqual(status, 400)
        self.assertIn("Unexpected field(s)", json.loads(body)["error"])

        # force not bool
        status, _, body = self.post_json(f"/api/runs/{run.name}/cancel", {"force": "yes"})
        self.assertEqual(status, 400)
        self.assertIn("force must be a boolean", json.loads(body)["error"])

    # 4. Action execution tests
    def test_apply_dry_run_clean(self):
        run = self.make_run("run-apply-dry-clean", final_patch="--- a/f\n+++ b/f\n@@ -1 +1 @@\n-1\n+2\n")

        original_apply = webui.handoff.apply_run
        def fake_apply(target_run, dry_run=False, keep=False):
            self.assertTrue(dry_run)
            self.assertFalse(keep)
            print(json.dumps({"applied": False, "clean": True, "method": "clean"}))
        webui.handoff.apply_run = fake_apply
        try:
            status, _, body = self.post_json(f"/api/runs/{run.name}/apply", {"dry_run": True})
            self.assertEqual(status, 200)
            data = json.loads(body)
            self.assertTrue(data["ok"])
            self.assertTrue(data["dry_run"])
            self.assertFalse(data["applied"])
            self.assertTrue(data["clean"])
            self.assertEqual(data["conflicts"], [])
        finally:
            webui.handoff.apply_run = original_apply

    def test_apply_dry_run_with_conflicts(self):
        run = self.make_run("run-apply-dry-conflicts", final_patch="patch content")

        original_apply = webui.handoff.apply_run
        def fake_apply(target_run, dry_run=False, keep=False):
            self.assertTrue(dry_run)
            print(json.dumps({"applied": False, "clean": False, "error": "patch failed: a.txt", "conflicts": ["a.txt"]}))
        webui.handoff.apply_run = fake_apply
        try:
            status, _, body = self.post_json(f"/api/runs/{run.name}/apply", {"dry_run": True})
            self.assertEqual(status, 200)
            data = json.loads(body)
            self.assertTrue(data["ok"])
            self.assertTrue(data["dry_run"])
            self.assertFalse(data["clean"])
            self.assertEqual(data["conflicts"], ["a.txt"])
        finally:
            webui.handoff.apply_run = original_apply

    def test_apply_real_success(self):
        run = self.make_run("run-apply-real", final_patch="patch content")

        original_apply = webui.handoff.apply_run
        def fake_apply(target_run, dry_run=False, keep=False):
            self.assertFalse(dry_run)
            # simulate updating state.json as real apply_run does
            st_path = target_run / "state.json"
            st = json.loads(st_path.read_text())
            st["changes"]["state"] = "applied"
            st["changes"]["apply_result"] = {"applied": True, "clean": True, "method": "clean"}
            st_path.write_text(json.dumps(st))
            print(json.dumps({"applied": True, "clean": True, "method": "clean"}))
        webui.handoff.apply_run = fake_apply
        try:
            status, _, body = self.post_json(f"/api/runs/{run.name}/apply", {"dry_run": False, "keep": True})
            self.assertEqual(status, 200)
            data = json.loads(body)
            self.assertTrue(data["ok"])
            self.assertFalse(data["dry_run"])
            self.assertTrue(data["applied"])
            self.assertTrue(data["clean"])
            self.assertEqual(data["state"], "applied")
        finally:
            webui.handoff.apply_run = original_apply

    def test_apply_state_conflict_error(self):
        # Active run cannot be applied
        run = self.make_run("run-apply-active", state={"status": "workers_running"})
        status, _, body = self.post_json(f"/api/runs/{run.name}/apply", {"dry_run": False})
        self.assertEqual(status, 409)
        self.assertIn("run is still workers_running", json.loads(body)["error"])

    def test_discard_success(self):
        run = self.make_run("run-discard-ok")

        original_discard = webui.handoff.discard_run
        def fake_discard(target_run):
            st_path = target_run / "state.json"
            st = json.loads(st_path.read_text())
            st["changes"]["state"] = "discarded"
            st_path.write_text(json.dumps(st))
            print("Discarded worktrees")
        webui.handoff.discard_run = fake_discard
        try:
            status, _, body = self.post_json(f"/api/runs/{run.name}/discard", {})
            self.assertEqual(status, 200)
            data = json.loads(body)
            self.assertTrue(data["ok"])
            self.assertEqual(data["status"], "discarded")
        finally:
            webui.handoff.discard_run = original_discard

    def test_discard_active_run_conflict(self):
        run = self.make_run("run-discard-active", state={"status": "planning"})
        status, _, body = self.post_json(f"/api/runs/{run.name}/discard", {})
        self.assertEqual(status, 409)
        self.assertIn("run is still planning", json.loads(body)["error"])

    def test_cancel_success(self):
        run = self.make_run("run-cancel-active", state={"status": "planning"})

        original_cancel = webui.handoff.cancel_run
        def fake_cancel(target_run, force=False):
            st_path = target_run / "state.json"
            st = json.loads(st_path.read_text())
            st["status"] = "cancelled"
            st_path.write_text(json.dumps(st))
        webui.handoff.cancel_run = fake_cancel
        try:
            status, _, body = self.post_json(f"/api/runs/{run.name}/cancel", {"force": False})
            self.assertEqual(status, 200)
            data = json.loads(body)
            self.assertTrue(data["ok"])
            self.assertEqual(data["status"], "cancelled")
        finally:
            webui.handoff.cancel_run = original_cancel

    def test_cancel_finished_run_conflict(self):
        run = self.make_run("run-cancel-finished", state={"status": "completed"})
        status, _, body = self.post_json(f"/api/runs/{run.name}/cancel", {})
        self.assertEqual(status, 409)
        self.assertIn("run is already completed", json.loads(body)["error"])

    # 5. Diff endpoint tests
    def test_diff_combined_success(self):
        diff_text = "diff --git a/a.txt b/a.txt\n--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-old\n+new\n"
        run = self.make_run("run-diff-1", final_patch=diff_text)
        status, headers, body = self.make_request("GET", f"/api/runs/{run.name}/diff")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["diff"], diff_text)
        self.assertIsNone(data["worker"])
        self.assertEqual(data["filename"], "final.patch")

    def test_diff_accept_text_plain(self):
        diff_text = "diff --git a/plain.txt b/plain.txt\n+hello\n"
        run = self.make_run("run-diff-plain", final_patch=diff_text)
        status, headers, body = self.make_request(
            "GET",
            f"/api/runs/{run.name}/diff",
            headers={"Accept": "text/plain"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Content-Type"), "text/plain; charset=utf-8")
        self.assertEqual(body.decode("utf-8"), diff_text)

    def test_diff_worker_selector(self):
        w1_diff = "diff --git a/w1.txt b/w1.txt\n+worker 1\n"
        w2_diff = "diff --git a/w2.txt b/w2.txt\n+worker 2\n"
        run = self.make_run("run-diff-workers", final_patch="final", worker_patches={"01": w1_diff, "02": w2_diff})

        # Query param selector: ?worker=01
        status, _, body = self.make_request("GET", f"/api/runs/{run.name}/diff?worker=01")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["diff"], w1_diff)
        self.assertEqual(data["worker"], "01")

        # Path selector: /api/runs/{id}/diff/02
        status, _, body = self.make_request("GET", f"/api/runs/{run.name}/diff/02")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["diff"], w2_diff)
        self.assertEqual(data["worker"], "02")

    def test_diff_invalid_worker_selector(self):
        run = self.make_run("run-diff-invalid-w", final_patch="final")
        for bad_worker in ("1", "123", "ab", "0a", "-1"):
            status, _, body = self.make_request("GET", f"/api/runs/{run.name}/diff?worker={bad_worker}")
            self.assertEqual(status, 400)
            self.assertIn("Worker ID must be two digits", json.loads(body)["error"])

    def test_diff_path_traversal(self):
        run = self.make_run("run-diff-traversal", final_patch="final")
        for traversal in ("..", "../etc", "/etc/passwd"):
            status, _, body = self.make_request("GET", f"/api/runs/{run.name}/diff?worker={traversal}")
            self.assertEqual(status, 400)

    def test_diff_missing_patch(self):
        # Run without final.patch
        run = self.make_run("run-diff-missing")
        status, _, body = self.make_request("GET", f"/api/runs/{run.name}/diff")
        self.assertEqual(status, 404)
        self.assertIn("Patch not found", json.loads(body)["error"])

        # Missing worker patch
        status, _, body = self.make_request("GET", f"/api/runs/{run.name}/diff?worker=01")
        self.assertEqual(status, 404)
        self.assertIn("Patch not found", json.loads(body)["error"])

    def test_diff_run_not_found(self):
        status, _, body = self.make_request("GET", "/api/runs/nonexistent-run/diff")
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(body), {"error": "Run not found"})

    def test_index_serves_dark_mode_theme_support(self):
        status, headers, body = self.make_request("GET", "/")
        self.assertEqual(status, 200)
        html = body.decode("utf-8")
        self.assertIn('data-theme', html)
        self.assertIn('theme-toggle-group', html)
        self.assertIn('data-set-theme="light"', html)
        self.assertIn('data-set-theme="dark"', html)
        self.assertIn('data-set-theme="system"', html)
        self.assertIn(':root[data-theme="dark"]', html)
        self.assertIn('prefers-color-scheme: dark', html)

    @mock.patch("handoff_app.worker_retry.retry_worker")
    def test_retry_worker_endpoint_success(self, mock_retry):
        run = self.make_run("run-retry-success", state={
            "status": "completed_with_errors",
            "workers": [
                {"id": "01", "status": "completed"},
                {"id": "02", "status": "failed", "error": "test failure"}
            ]
        })
        status, _, body = self.post_json(f"/api/runs/{run.name}/workers/02/retry", {"with_context": True})
        self.assertEqual(status, 202)
        resp = json.loads(body)
        self.assertTrue(resp["ok"])
        self.assertEqual(resp["worker_id"], "02")
        self.assertTrue(resp["with_context"])

    def test_retry_worker_endpoint_validations(self):
        run = self.make_run("run-retry-val", state={
            "status": "completed_with_errors",
            "workers": [
                {"id": "01", "status": "completed"},
                {"id": "02", "status": "failed", "error": "test failure"}
            ]
        })
        # Invalid worker id
        status, _, body = self.post_json(f"/api/runs/{run.name}/workers/bad/retry", {})
        self.assertEqual(status, 400)
        self.assertIn("two digits", json.loads(body)["error"])

        # Worker not found
        status, _, body = self.post_json(f"/api/runs/{run.name}/workers/09/retry", {})
        self.assertEqual(status, 404)

        # Worker not failed
        status, _, body = self.post_json(f"/api/runs/{run.name}/workers/01/retry", {})
        self.assertEqual(status, 400)
        self.assertIn("only failed workers can be retried", json.loads(body)["error"])

        # Extra keys
        status, _, body = self.post_json(f"/api/runs/{run.name}/workers/02/retry", {"unknown": 123})
        self.assertEqual(status, 400)
        self.assertIn("Unexpected field", json.loads(body)["error"])

    @mock.patch("subprocess.Popen")
    @mock.patch("shutil.which", return_value="/usr/local/bin/agent")
    @mock.patch("handoff_app.agent_cli.efforts", return_value=["low", "medium"])
    @mock.patch("handoff_app.agent_cli.models", return_value=[("m1", "m1")])
    def test_create_run_with_skip_planning(self, mock_models, mock_efforts, mock_which, mock_popen):
        plan_doc = {
            "workers": [
                {"title": "Task 1", "worker_prompt": "Do 1", "success_criterion": "Done 1"},
                {"title": "Task 2", "worker_prompt": "Do 2", "success_criterion": "Done 2"}
            ]
        }
        body = {
            "task": "Test skip planning",
            "workspace": str(self.temp_path),
            "workers": 2,
            "leader": "codex",
            "follower": "agy",
            "leader_model": "m1",
            "follower_model": "m1",
            "skip_planning": True,
            "plan_document": json.dumps(plan_doc)
        }
        status, _, res_body = self.post_json("/api/runs", body)
        self.assertEqual(status, 202)
        resp = json.loads(res_body)
        self.assertIn("id", resp)
        # Check command sent to popen
        cmd = mock_popen.call_args[0][0]
        self.assertIn("--plan-file", cmd)

    def test_create_run_with_invalid_plan_document(self):
        body = {
            "task": "Test invalid plan doc",
            "workspace": str(self.temp_path),
            "workers": 2,
            "leader": "codex",
            "follower": "agy",
            "leader_model": "m1",
            "follower_model": "m1",
            "skip_planning": True,
            "plan_document": "   "
        }
        status, _, res_body = self.post_json("/api/runs", body)
        self.assertEqual(status, 400)
        self.assertIn("Provide a plan document", json.loads(res_body)["error"])


if __name__ == "__main__":
    unittest.main()
