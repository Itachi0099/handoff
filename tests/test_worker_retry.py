"""Tests for retrying failed workers, preserving attempt history, and re-triggering review."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from handoff_app import worker_retry

# The review must return review.schema.json; agent_cli.run refuses anything else.
APPROVE = {"verdict": "approve", "summary": "All workers completed successfully",
           "findings": [], "required_changes": [], "changed_files": []}


class WorkerRetryTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.temp_path = Path(self.temp_dir.name)
        self.run_dir = self.temp_path / "runs" / "test-run"
        self.run_dir.mkdir(parents=True)

        self.initial_state = {
            "status": "completed_with_errors",
            "task": "Build feature",
            "workspace": str(self.temp_path),
            "leader": "codex",
            "follower": "agy",
            "coordinator_model": "gpt-6.1-sol",
            "follower_model": "gemini-3.8-flash-low",
            "worker_model": "gemini-3.8-flash-low",
            "started_at": 1000.0,
            "workers": [
                {"id": "01", "status": "completed", "title": "Worker 1"},
                {"id": "02", "status": "failed", "title": "Worker 2", "error": "ImportError: no module named foo"}
            ]
        }
        (self.run_dir / "state.json").write_text(json.dumps(self.initial_state))

        self.plan_data = {
            "workers": [
                {"title": "Worker 1", "worker_prompt": "Do task 1", "success_criterion": "C1"},
                {"title": "Worker 2", "worker_prompt": "Do task 2", "success_criterion": "C2"},
            ]
        }
        (self.run_dir / "plan.json").write_text(json.dumps(self.plan_data))

        self.aggregate_data = {
            "task": "Build feature",
            "workers": [
                {"id": "01", "status": "completed", "result": {"summary": "Done 1"}},
                {"id": "02", "status": "failed", "error": "ImportError: no module named foo"}
            ]
        }
        (self.run_dir / "aggregate.json").write_text(json.dumps(self.aggregate_data))

        worker_dir = self.run_dir / "workers" / "02"
        worker_dir.mkdir(parents=True)
        (worker_dir / "result.json").write_text(json.dumps({"status": "failed", "error": "ImportError: no module named foo"}))
        (worker_dir / "events.jsonl").write_text(json.dumps({"event": "step_update"}) + "\n")

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_cannot_retry_completed_worker(self):
        with self.assertRaises(ValueError) as ctx:
            worker_retry.retry_worker(self.run_dir, "01")
        self.assertIn("only failed workers can be retried", str(ctx.exception))

    def test_cannot_retry_nonexistent_worker(self):
        with self.assertRaises(ValueError) as ctx:
            worker_retry.retry_worker(self.run_dir, "09")
        self.assertIn("not found", str(ctx.exception))

    @mock.patch("handoff_app.agent_cli.run")
    @mock.patch("handoff_app.handoff.run_worker")
    def test_retry_worker_with_context_preserves_attempt_and_reruns_review(self, mock_run_worker, mock_agent_run):
        mock_run_worker.return_value = {
            "id": "02",
            "status": "completed",
            "title": "Worker 2",
            "finished_at": 1050.0,
            "result": {"summary": "Fixed import and completed task 2"}
        }
        mock_agent_run.return_value = ("thread-review", APPROVE)

        res = worker_retry.retry_worker(self.run_dir, "02", with_context=True)
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "completed")

        # Verify state.json
        state = json.loads((self.run_dir / "state.json").read_text())
        self.assertEqual(state["status"], "completed")
        worker_02 = next(w for w in state["workers"] if w["id"] == "02")
        self.assertEqual(worker_02["status"], "completed")

        # Check that previous failed attempt was preserved!
        self.assertEqual(len(worker_02.get("attempts", [])), 1)
        prev = worker_02["attempts"][0]
        self.assertEqual(prev["attempt"], 1)
        self.assertEqual(prev["status"], "failed")
        self.assertIn("ImportError", prev["error"])

        # Check archived artifacts
        archive_dir = self.run_dir / "workers" / "02" / "attempt_1"
        self.assertTrue((archive_dir / "result.json").is_file())
        self.assertTrue((archive_dir / "events.jsonl").is_file())

        # Verify worker prompt was augmented with context
        call_args = mock_run_worker.call_args[0]
        assignment = call_args[1]
        self.assertIn("RETRY ATTEMPT 2 CONTEXT", assignment["worker_prompt"])
        self.assertIn("ImportError: no module named foo", assignment["worker_prompt"])
        # Worker-written error text is fenced as untrusted data.
        prompt = assignment["worker_prompt"]
        self.assertIn("<<<BEGIN UNTRUSTED", prompt)
        inside = prompt.split("<<<BEGIN UNTRUSTED", 1)[1].split("<<<END UNTRUSTED", 1)[0]
        self.assertIn("ImportError: no module named foo", inside)

        # Verify review was re-run and final.txt was saved
        self.assertTrue(mock_agent_run.called)
        self.assertTrue((self.run_dir / "final.txt").is_file())

    @mock.patch("handoff_app.agent_cli.run")
    @mock.patch("handoff_app.handoff.run_worker")
    def test_retry_worker_without_context(self, mock_run_worker, mock_agent_run):
        mock_run_worker.return_value = {
            "id": "02",
            "status": "completed",
            "title": "Worker 2",
            "finished_at": 1050.0,
            "result": {"summary": "Completed cleanly"}
        }
        mock_agent_run.return_value = ("thread-review", APPROVE)

        res = worker_retry.retry_worker(self.run_dir, "02", with_context=False)
        self.assertTrue(res["ok"])

        # Verify worker prompt was NOT augmented with failure context
        call_args = mock_run_worker.call_args[0]
        assignment = call_args[1]
        self.assertNotIn("RETRY ATTEMPT 2 CONTEXT", assignment["worker_prompt"])
        self.assertEqual(assignment["worker_prompt"], "Do task 2")

        # Check that previous failed attempt was still preserved in history
        state = json.loads((self.run_dir / "state.json").read_text())
        worker_02 = next(w for w in state["workers"] if w["id"] == "02")
        self.assertEqual(len(worker_02.get("attempts", [])), 1)

    @mock.patch("handoff_app.agent_cli.run")
    @mock.patch("handoff_app.handoff.run_worker")
    def test_retry_timed_out_worker(self, mock_run_worker, mock_agent_run):
        # Update worker_02 in state to timed_out
        state = json.loads((self.run_dir / "state.json").read_text())
        for w in state["workers"]:
            if w["id"] == "02":
                w["status"] = "timed_out"
                w["error"] = "process timed out after 3600s"
        (self.run_dir / "state.json").write_text(json.dumps(state))

        mock_run_worker.return_value = {
            "id": "02",
            "status": "completed",
            "title": "Worker 2",
            "finished_at": 1050.0,
            "result": {"summary": "Finished on retry"}
        }
        mock_agent_run.return_value = ("thread-review", APPROVE)

        res = worker_retry.retry_worker(self.run_dir, "02", with_context=True)
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "completed")

    def test_get_worker_session_id(self):
        worker_dir = self.run_dir / "workers" / "02"
        # 1. From result.json
        (worker_dir / "result.json").write_text(json.dumps({"conversation_id": "conv-123"}))
        self.assertEqual(worker_retry.get_worker_session_id(worker_dir), "conv-123")

        # 2. From target dict
        self.assertEqual(worker_retry.get_worker_session_id(worker_dir, {"conversation_id": "target-conv-456"}),
                         "target-conv-456")

        # 3. From events.jsonl
        (worker_dir / "result.json").unlink()
        (worker_dir / "events.jsonl").write_text(json.dumps({"type": "thread.started", "thread_id": "thread-789"}) + "\n")
        self.assertEqual(worker_retry.get_worker_session_id(worker_dir), "thread-789")

    @mock.patch("handoff_app.agent_cli.run")
    @mock.patch("handoff_app.handoff.run_worker")
    def test_resume_worker_passes_session_id_and_resume_flag(self, mock_run_worker, mock_agent_run):
        worker_dir = self.run_dir / "workers" / "02"
        (worker_dir / "result.json").write_text(json.dumps({
            "status": "timed_out",
            "conversation_id": "conv-resume-101",
            "error": "timed out after 3600s"
        }))
        state = json.loads((self.run_dir / "state.json").read_text())
        for w in state["workers"]:
            if w["id"] == "02":
                w["status"] = "timed_out"
                w["conversation_id"] = "conv-resume-101"
        (self.run_dir / "state.json").write_text(json.dumps(state))

        mock_run_worker.return_value = {
            "id": "02",
            "status": "completed",
            "title": "Worker 2",
            "conversation_id": "conv-resume-101",
            "finished_at": 1050.0,
            "result": {"summary": "Completed after resuming"}
        }
        mock_agent_run.return_value = ("thread-review", APPROVE)

        res = worker_retry.resume_worker(self.run_dir, "02")
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "completed")

        # Verify run_worker received session_id and resume=True
        call_kwargs = mock_run_worker.call_args[1]
        self.assertEqual(call_kwargs.get("session_id"), "conv-resume-101")
        self.assertTrue(call_kwargs.get("resume"))

    @mock.patch("handoff_app.agent_cli.run")
    @mock.patch("handoff_app.handoff.run_worker")
    def test_resume_run_resumes_incomplete_workers(self, mock_run_worker, mock_agent_run):
        # Set worker_02 to failed with conversation_id
        worker_dir = self.run_dir / "workers" / "02"
        (worker_dir / "result.json").write_text(json.dumps({
            "status": "failed",
            "conversation_id": "conv-run-resume-202",
            "error": "Worker failed"
        }))

        mock_run_worker.return_value = {
            "id": "02",
            "status": "completed",
            "title": "Worker 2",
            "conversation_id": "conv-run-resume-202",
            "finished_at": 1060.0,
            "result": {"summary": "Completed"}
        }
        mock_agent_run.return_value = ("thread-review", APPROVE)

        res = worker_retry.resume_run(self.run_dir)
        self.assertTrue(res["ok"])
        self.assertEqual(res["resumed_workers"], ["02"])
        self.assertEqual(res["status"], "completed")

        state = json.loads((self.run_dir / "state.json").read_text())
        self.assertEqual(state["status"], "completed")
        self.assertTrue((self.run_dir / "final.txt").is_file())


if __name__ == "__main__":
    unittest.main()
