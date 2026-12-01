"""Unit tests for handoff_app/journal.py and lifecycle hooks.

Covers:
- Step and status validation
- Event order and durable append-only storage
- Latest status retrieval (get_step_status)
- Interrupted runs and resume analysis (can_resume_from)
- Safe concurrent worker writers
- Lifecycle hooks in handoff.py (start, run_worker, _supervise, apply_run, cancel_run)
"""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

from handoff_app import handoff, isolation, journal, process_runner, run_control


class TestJournalBasics(unittest.TestCase):
    """Tests for basic step recording and validation."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.run_dir = self.tmp / "run-01"
        self.run_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_record_step_valid(self):
        event = journal.record_step(self.run_dir, "PLAN", "STARTED")
        self.assertEqual(event["step"], "PLAN")
        self.assertEqual(event["status"], "STARTED")
        self.assertIn("timestamp", event)
        self.assertIsInstance(event["timestamp"], float)

        journal_file = self.run_dir / "journal.jsonl"
        self.assertTrue(journal_file.is_file())
        lines = journal_file.read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(len(lines), 1)
        data = json.loads(lines[0])
        self.assertEqual(data["step"], "PLAN")
        self.assertEqual(data["status"], "STARTED")

    def test_record_step_case_insensitive(self):
        event = journal.record_step(self.run_dir, "plan", "started")
        self.assertEqual(event["step"], "PLAN")
        self.assertEqual(event["status"], "STARTED")

    def test_record_step_invalid_step(self):
        with self.assertRaises(ValueError) as ctx:
            journal.record_step(self.run_dir, "NON_EXISTENT_STEP", "STARTED")
        self.assertIn("Invalid step", str(ctx.exception))

    def test_record_step_invalid_status(self):
        with self.assertRaises(ValueError) as ctx:
            journal.record_step(self.run_dir, "PLAN", "UNKNOWN_STATUS")
        self.assertIn("Invalid status", str(ctx.exception))

    def test_record_step_invalid_metadata(self):
        with self.assertRaises(ValueError) as ctx:
            journal.record_step(self.run_dir, "PLAN", "STARTED", metadata="not-a-dict")
        self.assertIn("metadata must be a dictionary", str(ctx.exception))

    def test_record_step_with_worker_identity(self):
        event = journal.record_step(
            self.run_dir, "WORKER_EXEC", "STARTED", worker_id="02", metadata={"title": "Task 2"}
        )
        self.assertEqual(event["step"], "WORKER_EXEC")
        self.assertEqual(event["status"], "STARTED")
        self.assertEqual(event["worker_id"], "02")
        self.assertEqual(event.get("title"), "Task 2")

        events = journal.read_journal(self.run_dir)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["worker_id"], "02")

    def test_read_journal_ignores_malformed_lines(self):
        journal_file = self.run_dir / "journal.jsonl"
        journal_file.write_text(
            '{"timestamp": 1.0, "step": "PLAN", "status": "STARTED"}\n'
            '{"corrupted line\n'
            '{"timestamp": 2.0, "step": "PLAN", "status": "COMPLETED"}\n',
            encoding="utf-8",
        )
        events = journal.read_journal(self.run_dir)
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0]["status"], "STARTED")
        self.assertEqual(events[1]["status"], "COMPLETED")


class TestEventOrderAndStatus(unittest.TestCase):
    """Tests for sequential ordering and get_step_status."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.run_dir = self.tmp / "run-02"
        self.run_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_event_ordering(self):
        steps = [
            ("PLAN", "STARTED", None),
            ("PLAN", "COMPLETED", None),
            ("PREPARE", "STARTED", None),
            ("PREPARE", "COMPLETED", None),
            ("WORKER_EXEC", "STARTED", "01"),
            ("WORKER_EXEC", "COMPLETED", "01"),
            ("MERGE", "STARTED", None),
            ("MERGE", "COMPLETED", None),
            ("VERIFY", "STARTED", None),
            ("VERIFY", "COMPLETED", None),
            ("REVIEW", "STARTED", None),
            ("REVIEW", "COMPLETED", None),
            ("APPLY", "STARTED", None),
            ("APPLY", "COMPLETED", None),
        ]
        for step, status, wid in steps:
            journal.record_step(self.run_dir, step, status, worker_id=wid)

        events = journal.read_journal(self.run_dir)
        self.assertEqual(len(events), len(steps))
        for i, (expected_step, expected_status, expected_wid) in enumerate(steps):
            self.assertEqual(events[i]["step"], expected_step)
            self.assertEqual(events[i]["status"], expected_status)
            if expected_wid:
                self.assertEqual(events[i].get("worker_id"), expected_wid)

    def test_get_step_status_latest(self):
        journal.record_step(self.run_dir, "PLAN", "STARTED")
        self.assertEqual(journal.get_step_status(self.run_dir, "PLAN"), "STARTED")

        journal.record_step(self.run_dir, "PLAN", "COMPLETED")
        self.assertEqual(journal.get_step_status(self.run_dir, "PLAN"), "COMPLETED")

    def test_get_step_status_worker_entity(self):
        journal.record_step(self.run_dir, "WORKER_EXEC", "STARTED", worker_id="01")
        journal.record_step(self.run_dir, "WORKER_EXEC", "STARTED", worker_id="02")
        journal.record_step(self.run_dir, "WORKER_EXEC", "COMPLETED", worker_id="01")
        journal.record_step(self.run_dir, "WORKER_EXEC", "FAILED", worker_id="02")

        self.assertEqual(journal.get_step_status(self.run_dir, "WORKER_EXEC", entity_id="01"), "COMPLETED")
        self.assertEqual(journal.get_step_status(self.run_dir, "WORKER_EXEC", entity_id="02"), "FAILED")
        self.assertIsNone(journal.get_step_status(self.run_dir, "WORKER_EXEC", entity_id="03"))
        self.assertIsNone(journal.get_step_status(self.run_dir, "REVIEW"))


class TestInterruptedRunsAndResumability(unittest.TestCase):
    """Tests for detecting interrupted runs and resume planning."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.run_dir = self.tmp / "run-03"
        self.run_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_interrupted_prepare_step(self):
        journal.record_step(self.run_dir, "PLAN", "STARTED")
        journal.record_step(self.run_dir, "PLAN", "COMPLETED")
        journal.record_step(self.run_dir, "PREPARE", "STARTED")
        # Interrupted: process died before PREPARE completed

        res = journal.can_resume_from(self.run_dir)
        self.assertTrue(res["can_resume"])
        self.assertTrue(res["interrupted"])
        self.assertEqual(res["step"], "PREPARE")
        self.assertEqual(len(res["interrupted_steps"]), 1)
        self.assertEqual(res["interrupted_steps"][0]["step"], "PREPARE")

    def test_interrupted_worker_execution(self):
        journal.record_step(self.run_dir, "PLAN", "STARTED")
        journal.record_step(self.run_dir, "PLAN", "COMPLETED")
        journal.record_step(self.run_dir, "PREPARE", "STARTED")
        journal.record_step(self.run_dir, "PREPARE", "COMPLETED")
        journal.record_step(self.run_dir, "WORKER_EXEC", "STARTED", worker_id="01")
        journal.record_step(self.run_dir, "WORKER_EXEC", "COMPLETED", worker_id="01")
        journal.record_step(self.run_dir, "WORKER_EXEC", "STARTED", worker_id="02")
        # Worker 02 was interrupted midway

        res = journal.can_resume_from(self.run_dir)
        self.assertTrue(res["can_resume"])
        self.assertTrue(res["interrupted"])
        self.assertEqual(res["step"], "WORKER_EXEC")
        self.assertIn("02", res["retryable_workers"])
        self.assertIn("01", res["completed_workers"])

    def test_failed_worker_resumability(self):
        journal.record_step(self.run_dir, "PLAN", "COMPLETED")
        journal.record_step(self.run_dir, "PREPARE", "COMPLETED")
        journal.record_step(self.run_dir, "WORKER_EXEC", "STARTED", worker_id="01")
        journal.record_step(self.run_dir, "WORKER_EXEC", "COMPLETED", worker_id="01")
        journal.record_step(self.run_dir, "WORKER_EXEC", "STARTED", worker_id="02")
        journal.record_step(self.run_dir, "WORKER_EXEC", "FAILED", worker_id="02")
        journal.record_step(self.run_dir, "WORKER_EXEC", "STARTED", worker_id="03")
        journal.record_step(self.run_dir, "WORKER_EXEC", "COMPLETED", worker_id="03")

        (self.run_dir / "state.json").write_text(
            json.dumps({"status": "completed_with_errors", "workers": [
                {"id": "01", "status": "completed"},
                {"id": "02", "status": "failed"},
                {"id": "03", "status": "completed"},
            ]})
        )

        res = journal.can_resume_from(self.run_dir)
        self.assertTrue(res["can_resume"])
        self.assertFalse(res["interrupted"])
        self.assertEqual(res["step"], "WORKER_EXEC")
        self.assertEqual(res["retryable_workers"], ["02"])
        self.assertEqual(res["completed_workers"], ["01", "03"])

    def test_clean_completed_run_not_resumable(self):
        for s in ("PLAN", "PREPARE", "MERGE", "VERIFY", "REVIEW"):
            journal.record_step(self.run_dir, s, "STARTED")
            journal.record_step(self.run_dir, s, "COMPLETED")
        journal.record_step(self.run_dir, "WORKER_EXEC", "STARTED", worker_id="01")
        journal.record_step(self.run_dir, "WORKER_EXEC", "COMPLETED", worker_id="01")

        (self.run_dir / "state.json").write_text(
            json.dumps({"status": "completed", "workers": [{"id": "01", "status": "completed"}]})
        )

        res = journal.can_resume_from(self.run_dir)
        self.assertFalse(res["can_resume"])
        self.assertIn("completed successfully", res["reason"])

    def test_discarded_run_not_resumable(self):
        journal.record_step(self.run_dir, "PLAN", "COMPLETED")
        (self.run_dir / "state.json").write_text(
            json.dumps({"status": "completed", "changes": {"state": "discarded"}})
        )

        res = journal.can_resume_from(self.run_dir)
        self.assertFalse(res["can_resume"])
        self.assertIn("discarded", res["reason"])

    def test_applied_run_not_resumable(self):
        journal.record_step(self.run_dir, "APPLY", "STARTED")
        journal.record_step(self.run_dir, "APPLY", "COMPLETED")
        (self.run_dir / "state.json").write_text(
            json.dumps({"status": "completed", "changes": {"state": "applied"}})
        )

        res = journal.can_resume_from(self.run_dir)
        self.assertFalse(res["can_resume"])
        self.assertIn("already been applied", res["reason"])


class TestConcurrentWriters(unittest.TestCase):
    """Tests for safe concurrent appends across worker threads."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.run_dir = self.tmp / "run-concurrent"
        self.run_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_concurrent_worker_records(self):
        num_workers = 8
        events_per_worker = 10
        total_expected = num_workers * events_per_worker

        def worker_task(worker_idx):
            wid = f"{worker_idx:02d}"
            for i in range(events_per_worker):
                status = "STARTED" if i % 2 == 0 else "COMPLETED"
                journal.record_step(
                    self.run_dir,
                    "WORKER_EXEC",
                    status,
                    worker_id=wid,
                    metadata={"iteration": i, "wid": wid},
                )

        with ThreadPoolExecutor(max_workers=num_workers) as pool:
            futures = [pool.submit(worker_task, idx) for idx in range(1, num_workers + 1)]
            for f in futures:
                f.result()

        events = journal.read_journal(self.run_dir)
        self.assertEqual(len(events), total_expected)

        # Check raw file lines count
        journal_file = self.run_dir / "journal.jsonl"
        lines = [line.strip() for line in journal_file.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(len(lines), total_expected)

        # Check each worker has exactly events_per_worker events
        for idx in range(1, num_workers + 1):
            wid = f"{idx:02d}"
            worker_events = [e for e in events if e.get("worker_id") == wid]
            self.assertEqual(len(worker_events), events_per_worker)


class TestLifecycleHooks(unittest.TestCase):
    """Tests lifecycle boundary recordings in handoff.py."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.workspace = self.tmp / "proj"
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.run_dir = self.workspace / ".handoff" / "runs" / "test-run-id"
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.orig_registry = handoff.REGISTRY
        handoff.REGISTRY = self.tmp / "runs.jsonl"

    def tearDown(self):
        handoff.REGISTRY = self.orig_registry
        shutil.rmtree(self.tmp, ignore_errors=True)

    @patch("handoff_app.handoff.agent_cli.run")
    @patch("handoff_app.handoff.agent_cli.models", return_value=[("mock-model", "desc")])
    @patch("handoff_app.handoff.ensure_dashboard")
    def test_start_planning_success_hook(self, mock_dash, mock_models, mock_run):
        mock_plan = {
            "research": [{"source": "README.md", "finding": "Found context"}],
            "workers": [
                {"title": "W1", "worker_prompt": "Prompt 1", "success_criterion": "Done 1"},
                {"title": "W2", "worker_prompt": "Prompt 2", "success_criterion": "Done 2"},
            ],
        }
        def fake_agent_run(agent, model, effort, workspace, prompt, schema, log, **kwargs):
            Path(log).write_text(json.dumps({"item": {"type": "command_execution"}}) + "\n")
            return ("thread-1", mock_plan)
        mock_run.side_effect = fake_agent_run
        orig_popen = handoff.subprocess.Popen
        def fake_popen(*a, **k):
            if a and any("supervise" in str(x) for x in a[0]):
                proc = MagicMock()
                proc.pid = 12345
                return proc
            return orig_popen(*a, **k)

        handoff.subprocess.Popen = fake_popen
        try:
            run_path = handoff.start(
                "test task",
                count=2,
                workspace=self.workspace,
                leader="codex",
                follower="agy",
                leader_model="m1",
                follower_model="m2",
                run_id="00000000-0000-0000-0000-000000000001",
            )
        finally:
            handoff.subprocess.Popen = orig_popen

        events = journal.read_journal(self.workspace / ".handoff" / "runs" / "00000000-0000-0000-0000-000000000001")
        self.assertGreaterEqual(len(events), 2)
        self.assertEqual(events[0]["step"], "PLAN")
        self.assertEqual(events[0]["status"], "STARTED")
        self.assertEqual(events[1]["step"], "PLAN")
        self.assertEqual(events[1]["status"], "COMPLETED")

    @patch("handoff_app.handoff.agent_cli.run")
    @patch("handoff_app.handoff.agent_cli.models", return_value=[("mock-model", "desc")])
    @patch("handoff_app.handoff.ensure_dashboard")
    def test_start_planning_failure_hook(self, mock_dash, mock_models, mock_run):
        mock_run.side_effect = RuntimeError("Planning agent crashed")

        with self.assertRaises(RuntimeError):
            handoff.start(
                "failing task",
                count=2,
                workspace=self.workspace,
                leader="codex",
                follower="agy",
                leader_model="m1",
                follower_model="m2",
                run_id="00000000-0000-0000-0000-000000000002",
            )

        events = journal.read_journal(self.workspace / ".handoff" / "runs" / "00000000-0000-0000-0000-000000000002")
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0]["step"], "PLAN")
        self.assertEqual(events[0]["status"], "STARTED")
        self.assertEqual(events[1]["step"], "PLAN")
        self.assertEqual(events[1]["status"], "FAILED")

    @patch("handoff_app.handoff.agent_cli.run")
    def test_run_worker_lifecycle_success_hook(self, mock_run):
        mock_run.return_value = (None, {"summary": "Worker finished successfully"})
        assignment = {"title": "Task 01", "worker_prompt": "Do task", "success_criterion": "Done"}

        record = handoff.run_worker(
            self.run_dir,
            assignment=assignment,
            worker_id="01",
            agent="agy",
            model="test-model",
            effort=None,
            workspace=self.workspace,
        )

        self.assertEqual(record["status"], "completed")
        events = journal.read_journal(self.run_dir)
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0]["step"], "WORKER_EXEC")
        self.assertEqual(events[0]["status"], "STARTED")
        self.assertEqual(events[0]["worker_id"], "01")
        self.assertEqual(events[1]["step"], "WORKER_EXEC")
        self.assertEqual(events[1]["status"], "COMPLETED")
        self.assertEqual(events[1]["worker_id"], "01")

    @patch("handoff_app.handoff.agent_cli.run")
    def test_run_worker_lifecycle_failure_hook(self, mock_run):
        mock_run.side_effect = RuntimeError("Worker process timed out")
        assignment = {"title": "Task 02", "worker_prompt": "Do task 2", "success_criterion": "Done"}

        record = handoff.run_worker(
            self.run_dir,
            assignment=assignment,
            worker_id="02",
            agent="agy",
            model="test-model",
            effort=None,
            workspace=self.workspace,
        )

        self.assertEqual(record["status"], "failed")
        events = journal.read_journal(self.run_dir)
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0]["step"], "WORKER_EXEC")
        self.assertEqual(events[0]["status"], "STARTED")
        self.assertEqual(events[0]["worker_id"], "02")
        self.assertEqual(events[1]["step"], "WORKER_EXEC")
        self.assertEqual(events[1]["status"], "FAILED")
        self.assertEqual(events[1]["worker_id"], "02")

    @patch("handoff_app.handoff.load_finished")
    @patch("handoff_app.handoff.isolation.apply_patch")
    def test_apply_run_lifecycle_hooks(self, mock_apply, mock_load):
        patch_file = self.run_dir / "final.patch"
        patch_file.write_text("patch content\n")
        state = {"changes": {"state": "pending_apply", "patch": str(patch_file)}}
        base = MagicMock()
        mock_load.return_value = (self.run_dir / "state.json", state, base)

        # Dry run test: does not commit or record APPLY COMPLETED
        mock_apply.return_value = {"applied": True, "clean": True}
        handoff.apply_run(self.run_dir, dry_run=True)
        events = journal.read_journal(self.run_dir)
        self.assertEqual(len(events), 0)

        # Actual run test
        handoff.apply_run(self.run_dir, dry_run=False)
        events = journal.read_journal(self.run_dir)
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0]["step"], "APPLY")
        self.assertEqual(events[0]["status"], "STARTED")
        self.assertEqual(events[1]["step"], "APPLY")
        self.assertEqual(events[1]["status"], "COMPLETED")

    @patch("handoff_app.handoff.run_control.supervisor_status")
    @patch("handoff_app.handoff.run_control.kill_orphans", return_value=[])
    def test_cancel_run_records_failed_for_running_workers(self, mock_kill, mock_status):
        mock_status.return_value = ("stale", {"pid": 99999})
        (self.run_dir / "state.json").write_text(
            json.dumps({
                "status": "workers_running",
                "workers": [
                    {"id": "01", "status": "completed"},
                    {"id": "02", "status": "running"},
                ],
            })
        )
        # Worker 02 was recorded as STARTED
        journal.record_step(self.run_dir, "WORKER_EXEC", "STARTED", worker_id="02")

        handoff.cancel_run(self.run_dir, force=True)

        events = journal.read_journal(self.run_dir)
        # Worker 02 should have a FAILED entry recorded
        w02_events = [e for e in events if e.get("worker_id") == "02"]
        self.assertEqual(len(w02_events), 2)
        self.assertEqual(w02_events[-1]["status"], "FAILED")
        self.assertEqual(journal.get_step_status(self.run_dir, "WORKER_EXEC", entity_id="02"), "FAILED")

    @patch("handoff_app.handoff.prepare_isolation")
    @patch("handoff_app.handoff.run_worker")
    @patch("handoff_app.handoff.integrate_changes")
    @patch("handoff_app.handoff.verifier.run_verification")
    @patch("handoff_app.handoff.agent_cli.run")
    def test_supervise_lifecycle_hooks(self, mock_cli_run, mock_verifier, mock_integrate, mock_worker, mock_prepare):
        base = MagicMock()
        base.sha = "abc1234"
        cwds = {"01": self.workspace, "02": self.workspace}
        mock_prepare.return_value = (base, cwds)
        mock_worker.side_effect = [
            {"id": "01", "status": "completed", "commit": "c1", "files_changed": ["a.txt"]},
            {"id": "02", "status": "completed", "commit": "c2", "files_changed": ["b.txt"]},
        ]
        mock_integrate.return_value = {"cwd": str(self.workspace), "head": "h1", "merged": ["w01", "w02"], "conflicts": []}
        mock_verifier.return_value = MagicMock(passed=True, command="test", exit_code=0, to_dict=lambda: {"passed": True})
        mock_cli_run.return_value = (None, {"verdict": "approve", "summary": "Summary review", "findings": [], "required_changes": [], "changed_files": []})

        plan = {"workers": [
            {"id": "01", "title": "t1", "worker_prompt": "p1", "success_criterion": "c1"},
            {"id": "02", "title": "t2", "worker_prompt": "p2", "success_criterion": "c2"},
        ]}
        (self.run_dir / "plan.json").write_text(json.dumps(plan))
        state = {
            "task": "test supervise",
            "workspace": str(self.workspace),
            "follower": "agy",
            "worker_model": "m",
            "coordinator_model": "m",
            "workers": [{"id": "01", "status": "pending"}, {"id": "02", "status": "pending"}],
        }
        (self.run_dir / "state.json").write_text(json.dumps(state))

        handoff._supervise(self.run_dir, state)

        events = journal.read_journal(self.run_dir)
        steps_recorded = [e["step"] for e in events]
        self.assertIn("PREPARE", steps_recorded)
        self.assertIn("MERGE", steps_recorded)
        self.assertIn("VERIFY", steps_recorded)
        self.assertIn("REVIEW", steps_recorded)

        self.assertEqual(journal.get_step_status(self.run_dir, "PREPARE"), "COMPLETED")
        self.assertEqual(journal.get_step_status(self.run_dir, "MERGE"), "COMPLETED")
        self.assertEqual(journal.get_step_status(self.run_dir, "VERIFY"), "COMPLETED")
        self.assertEqual(journal.get_step_status(self.run_dir, "REVIEW"), "COMPLETED")

    @patch("handoff_app.handoff.prepare_isolation")
    def test_supervise_failure_hook(self, mock_prepare):
        mock_prepare.side_effect = RuntimeError("Failed to prepare isolation")

        plan = {"workers": [{"id": "01", "title": "t1", "worker_prompt": "p1", "success_criterion": "c1"}]}
        (self.run_dir / "plan.json").write_text(json.dumps(plan))
        state = {
            "task": "test failure",
            "workspace": str(self.workspace),
            "follower": "agy",
            "worker_model": "m",
            "coordinator_model": "m",
            "workers": [{"id": "01", "status": "pending"}],
        }
        (self.run_dir / "state.json").write_text(json.dumps(state))

        with self.assertRaises(RuntimeError):
            handoff._supervise(self.run_dir, state)

        events = journal.read_journal(self.run_dir)
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0]["step"], "PREPARE")
        self.assertEqual(events[0]["status"], "STARTED")
        self.assertEqual(events[1]["step"], "PREPARE")
        self.assertEqual(events[1]["status"], "FAILED")


if __name__ == "__main__":
    unittest.main()
