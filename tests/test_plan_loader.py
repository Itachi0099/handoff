"""Tests for plan loader (skipping long planning with pre-existing documents)."""

import json
from pathlib import Path
import tempfile
import unittest

from handoff_app import plan_loader


class PlanLoaderTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp_dir.name)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_load_json_plan_with_research(self):
        plan_data = {
            "research": [
                {"source": "docs/architecture.md", "finding": "Backend uses FastAPI"}
            ],
            "workers": [
                {
                    "title": "Build Auth",
                    "worker_prompt": "Implement JWT auth endpoints",
                    "success_criterion": "pytest tests/test_auth.py passes"
                },
                {
                    "title": "Build UI",
                    "worker_prompt": "Implement login screen",
                    "success_criterion": "bun test passes"
                }
            ]
        }
        plan_file = self.workspace / "plan.json"
        plan_file.write_text(json.dumps(plan_data))

        loaded = plan_loader.load_plan(plan_file, workspace=self.workspace)
        self.assertEqual(len(loaded["workers"]), 2)
        self.assertEqual(loaded["workers"][0]["title"], "Build Auth")
        self.assertEqual(loaded["workers"][1]["title"], "Build UI")
        self.assertEqual(loaded["research"][0]["source"], "docs/architecture.md")

    def test_load_json_plan_without_research_auto_generates_research(self):
        plan_data = {
            "workers": [
                {
                    "title": "Worker 1",
                    "worker_prompt": "Fix bug",
                    "success_criterion": "tests pass"
                }
            ]
        }
        loaded = plan_loader.load_plan(json.dumps(plan_data), workspace=self.workspace)
        self.assertEqual(len(loaded["workers"]), 1)
        self.assertTrue(len(loaded["research"]) >= 1)
        self.assertIn("Plan loaded", loaded["research"][0]["finding"])

    def test_load_markdown_plan_with_worker_headings(self):
        md_content = """# Feature Implementation Plan

## Worker 1: Database Migration
Create tables for users and sessions.
Run migration scripts.
### Success Criterion: Migration script runs without errors

## Worker 2: API Endpoints
Implement CRUD routes in routes/users.py.
Criterion: pytest tests/test_routes.py passes
"""
        plan_file = self.workspace / "tasks.md"
        plan_file.write_text(md_content)

        loaded = plan_loader.load_plan("tasks.md", workspace=self.workspace)
        self.assertEqual(len(loaded["workers"]), 2)
        self.assertIn("Database Migration", loaded["workers"][0]["title"])
        self.assertIn("Migration script runs without errors", loaded["workers"][0]["success_criterion"])
        self.assertIn("API Endpoints", loaded["workers"][1]["title"])
        self.assertIn("pytest tests/test_routes.py passes", loaded["workers"][1]["success_criterion"])

    def test_load_markdown_single_task(self):
        md_content = "Refactor the authentication logic in auth.py to support OAuth2."
        loaded = plan_loader.load_plan(md_content, workspace=self.workspace)
        self.assertEqual(len(loaded["workers"]), 1)
        self.assertIn("OAuth2", loaded["workers"][0]["worker_prompt"])

    def test_clamps_worker_count_to_max_four(self):
        plan_data = {
            "workers": [
                {"title": f"W{i}", "worker_prompt": f"Task {i}", "success_criterion": "Done"}
                for i in range(1, 7)
            ]
        }
        loaded = plan_loader.load_plan(json.dumps(plan_data))
        self.assertEqual(len(loaded["workers"]), 4)

    def test_invalid_plan_raises(self):
        with self.assertRaises(ValueError):
            plan_loader.load_plan({"workers": []})
        with self.assertRaises(ValueError):
            plan_loader.load_plan({"workers": [{"title": "no prompt"}]})


if __name__ == "__main__":
    unittest.main()
