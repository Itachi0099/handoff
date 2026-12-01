# Parallel Workstreams Specification: Handoff Productization

> **Target Audience**: Parallel worker agents (Codex, Antigravity, Claude Code, or nodeterm agents) dispatched to implement productization features concurrently.
> **Execution Rule**: Each workstream is isolated by module boundaries to minimize merge conflicts. Follow SOLID principles, DRY, KISS, and Clean Code. Do not bloat existing files; place logic in dedicated modules. Use `bun` and `bunx` where JS/TS tooling is needed. Every workstream must provide a dedicated unit test suite in `tests/`.

---

## Architecture Context & Global Rules

- **Language / Runtime**: Python 3.10+ (Standard Library preferred; minimal external dependencies).
- **Process & Git Isolation**: Every worker runs in its own Git worktree or shadow repo as managed by [`isolation.py`](file:///Users/neohbz/Workspace/orch_poc/handoff_app/isolation.py).
- **Error Handling & Logging**: Use low-cardinality, structured logging with stable message formats:
  ```python
  # Example:
  # logger.info({"run_id": run_id, "worker_id": worker_id}, "Worker verification started")
  # logger.error({"error": str(err), "pid": pid}, "Process reap failed")
  ```
- **Verification Rule**: Before completing a workstream, run:
  ```sh
  PYTHONPYCACHEPREFIX=/private/tmp/orch_poc-pycache python3 -m unittest discover tests
  ```
  Ensure all existing tests pass and all newly added tests pass with 0 errors.

---

## Overview of Workstreams

| Workstream | Role & Title | Dedicated Modules / Files | Primary Dependencies | Status |
| :--- | :--- | :--- | :--- | :--- |
| **WS-1** | Process Lifecycle & PID Safety Engineer | [`run_control.py`](file:///Users/neohbz/Workspace/orch_poc/handoff_app/run_control.py), [`process_runner.py`](file:///Users/neohbz/Workspace/orch_poc/handoff_app/process_runner.py), [`tests/test_run_control.py`](file:///Users/neohbz/Workspace/orch_poc/tests/test_run_control.py) | None | **Completed & Verified** |
| **WS-2** | Quality Gate & Verification Engineer | [`verifier.py`](file:///Users/neohbz/Workspace/orch_poc/handoff_app/verifier.py), [`handoff.py`](file:///Users/neohbz/Workspace/orch_poc/handoff_app/handoff.py), [`tests/test_verifier.py`](file:///Users/neohbz/Workspace/orch_poc/tests/test_verifier.py) | None | **Completed & Verified** |
| **WS-3** | Merge Intelligence & Conflict Resolver Engineer | `conflict_resolver.py` (New), [`isolation.py`](file:///Users/neohbz/Workspace/orch_poc/handoff_app/isolation.py), `tests/test_conflict_resolver.py` (New) | None | Pending |
| **WS-4** | Resumability & Step Journaling Engineer | `journal.py` (New), [`handoff.py`](file:///Users/neohbz/Workspace/orch_poc/handoff_app/handoff.py), `tests/test_journal.py` (New) | None | Pending |
| **WS-5** | Web Control Center & Action API Engineer | [`webui.py`](file:///Users/neohbz/Workspace/orch_poc/handoff_app/webui.py), [`webui.html`](file:///Users/neohbz/Workspace/orch_poc/web/index.html), `tests/test_webui_actions.py` (New) | None | Pending |
| **WS-6** | Database & Scalable Registry Engineer | `db.py` (New), [`webui.py`](file:///Users/neohbz/Workspace/orch_poc/handoff_app/webui.py), [`handoff.py`](file:///Users/neohbz/Workspace/orch_poc/handoff_app/handoff.py), `tests/test_db.py` (New) | None | Pending |
| **WS-7** | Dynamic Topology & DAG Planner Engineer | `dag.py` (New), [`handoff.schema.json`](file:///Users/neohbz/Workspace/orch_poc/handoff.schema.json), [`handoff.py`](file:///Users/neohbz/Workspace/orch_poc/handoff_app/handoff.py), `tests/test_dag.py` (New) | None | Pending |

---

## Detailed Workstream Specifications

---

### Workstream 1 (WS-1): Process Lifecycle & PID Safety

#### 1. Objective
Eliminate the risk of POSIX PID collisions during orphan process cleanup (`kill_orphans`). When processes terminate, the OS recycles PIDs rapidly. Signaling a raw PID recorded hours earlier can accidentally terminate unrelated system processes.

#### 2. Scope & Target Files
- Modify: [`run_control.py`](file:///Users/neohbz/Workspace/orch_poc/handoff_app/run_control.py)
- Modify: [`process_runner.py`](file:///Users/neohbz/Workspace/orch_poc/handoff_app/process_runner.py)
- Update: [`tests/test_run_control.py`](file:///Users/neohbz/Workspace/orch_poc/tests/test_run_control.py)

#### 3. Technical Requirements
1. **Record Process Start Time**:
   - In [`process_runner.run()`](file:///Users/neohbz/Workspace/orch_poc/handoff_app/process_runner.py#L58-L70), capture the actual OS process start time (`pid_start_time`) using a portable POSIX lookup:
     ```python
     def get_process_start_time(pid: int) -> str | None:
         # Portable for macOS and Linux
         try:
             res = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)],
                                  capture_output=True, text=True, check=True)
             return res.stdout.strip() or None
         except (subprocess.SubprocessError, OSError):
             return None
     ```
   - Store `"pid_start_time": get_process_start_time(proc.pid)` in the `.process.json` file.
2. **Verify Process Identity Before Signaling**:
   - In [`run_control.kill_orphans()`](file:///Users/neohbz/Workspace/orch_poc/handoff_app/run_control.py#L153-L170), read `pid_start_time` from `.process.json`.
   - Before calling `process_runner.signal_group()` or `process_runner.reap_group()`, verify that the currently running process at `pid` has the matching start time.
   - If the start time differs or the process is gone, treat it as already terminated; **do not send signals**.
3. **Supervisor Heartbeat Protection**:
   - Ensure [`run_control.RunOwner`](file:///Users/neohbz/Workspace/orch_poc/handoff_app/run_control.py#L80-L126) also records its own `pid_start_time` in `supervisor.json`.
   - In `supervisor_status()`, if PID is alive but `pid_start_time` does not match, return `"dead"` (not `"stale"` or `"running"`).

#### 4. Success Criteria & Verification
- Unit test in `tests/test_run_control.py`:
  - Test verifying that if `.process.json` has a mismatched `pid_start_time`, `kill_orphans()` skips signaling and safely logs the discrepancy.
  - Test confirming normal orphan cleanup terminates matching processes cleanly.
- Command:
  ```sh
  PYTHONPYCACHEPREFIX=/private/tmp/orch_poc-pycache python3 tests/test_run_control.py
  ```

---

### Workstream 2 (WS-2): Mechanical Verification & Quality Gate

#### 1. Objective
Introduce automated verification commands (e.g. `bun test`, `pytest`, `cargo check`, linter) into the run lifecycle. Currently, code transitions from worker execution to integration and review without running a compiler or test runner. LLM review cannot replace automated tests.

#### 2. Scope & Target Files
- Create: `verifier.py`
- Modify: [`handoff.py`](file:///Users/neohbz/Workspace/orch_poc/handoff_app/handoff.py) (call verifier hooks only)
- Create: `tests/test_verifier.py`

#### 3. Technical Requirements
1. **Module `verifier.py` Design**:
   Implement a clean verification manager:
   ```python
   # verifier.py
   from dataclasses import dataclass
   from pathlib import Path
   import subprocess
   import time
   from typing import Optional

   @dataclass
   class VerificationResult:
       passed: bool
       command: str
       exit_code: int
       duration_seconds: float
       stdout: str
       stderr: str
       error_message: Optional[str] = None

   def run_verification(cwd: Path, command: str, timeout: int = 300) -> VerificationResult:
       """Execute a verification command inside the target worktree."""
       ...
   ```
2. **Test Command Detection**:
   Support automatic test framework detection when no command is explicitly passed:
   - If `package.json` exists $\to$ inspect `scripts.test` and run `bun test` or `bun run test`.
   - If `pytest.ini`, `setup.cfg`, `pyproject.toml`, or `tests/` exists $\to$ run `python3 -m unittest` or `pytest`.
   - If `Cargo.toml` exists $\to$ run `cargo test`.
   - Allow optional CLI flag `--verify-cmd "<command>"` on `handoff start` to override.
3. **Integration into Worker & Supervisor Lifecycle**:
   - In [`handoff.run_worker()`](file:///Users/neohbz/Workspace/orch_poc/handoff_app/handoff.py#L174-L230): After the worker agent finishes, run the worker verification command in its worktree. If verification fails, record `verification_result` in `result.json` and mark the worker failed or `failed_verification`.
   - In [`handoff.supervise()`](file:///Users/neohbz/Workspace/orch_poc/handoff_app/handoff.py#L278-L386): In the integration worktree before invoking Lead review, run `integration_verify_command`. Save result to `verification.json` and include the test results in the prompt for Lead review.

#### 4. Success Criteria & Verification
- Unit tests in `tests/test_verifier.py`:
  - Test verifying successful verification passing command.
  - Test verifying failing command captures stdout/stderr and sets `passed=False`.
  - Test auto-detect logic for `package.json` (`bun test`) and python tests.
  - End-to-end integration test verifying that a failing test marks the worker failed and records output.
- Command:
  ```sh
  PYTHONPYCACHEPREFIX=/private/tmp/orch_poc-pycache python3 -m unittest tests/test_verifier.py
  ```

---

### Workstream 3 (WS-3): Merge Intelligence & Conflict Resolver Subagent

#### 1. Objective
Prevent silent worker omission during Git integration. In [`isolation.integrate`](file:///Users/neohbz/Workspace/orch_poc/handoff_app/isolation.py#L251-L282), when two parallel workers touch overlapping lines, the second worker is aborted and discarded entirely. We need an LLM-assisted conflict resolver that automatically reconciles standard merge conflicts.

#### 2. Scope & Target Files
- Create: `conflict_resolver.py`
- Modify: [`isolation.py`](file:///Users/neohbz/Workspace/orch_poc/handoff_app/isolation.py)
- Create: `tests/test_conflict_resolver.py`

#### 3. Technical Requirements
1. **Module `conflict_resolver.py`**:
   - When `git merge` produces unmerged files with conflict markers (`<<<<<<<`, `=======`, `>>>>>>>`), extract each conflicted file and its 3-way context (`git checkout --conflict=merge`).
   - Create a structured resolver function:
     ```python
     def resolve_conflicts(repo_path: Path, conflicted_files: list[str],
                           agent: str, model: str, effort: str) -> dict[str, bool]:
         """Attempts LLM resolution for each conflicted file. Returns {filename: success_bool}."""
     ```
   - Build a focused prompt with the conflicted file content, instructing the model to return ONLY the resolved file content with all conflict markers removed and both workers' intended logic preserved.
   - Write resolved files, stage them (`git add <file>`), and complete the merge commit (`git commit --no-edit`).
2. **Integration into `isolation.py`**:
   - In [`isolation.integrate()`](file:///Users/neohbz/Workspace/orch_poc/handoff_app/isolation.py#L251-L282), when `_run(path, "merge", ...)` returns a conflict:
     - Instead of immediately running `merge --abort`, check if an `agent` is provided.
     - Call `conflict_resolver.resolve_conflicts()`.
     - If resolution succeeds and verification passes, mark worker as `merged_with_resolution`.
     - Only if conflict resolution fails, call `git merge --abort` and record the conflict.

#### 4. Success Criteria & Verification
- Unit tests in `tests/test_conflict_resolver.py`:
  - Synthetic 3-way conflict in a Git test repository.
  - Test verifying that conflict resolver parses conflicting chunks, replaces them with resolved code, and stages the commit cleanly.
  - Test verifying fallback when resolution cannot be completed.
- Command:
  ```sh
  PYTHONPYCACHEPREFIX=/private/tmp/orch_poc-pycache python3 -m unittest tests/test_conflict_resolver.py
  ```

---

### Workstream 4 (WS-4): Resumability & Step Journaling

#### 1. Objective
Currently, if a worker times out or crashes midway through a run, the entire run fails. The user cannot retry just the failed worker without re-running the Lead planner and all other workers. Implement step-level journaling and a `handoff retry` command.

#### 2. Scope & Target Files
- Create: `journal.py`
- Modify: [`handoff.py`](file:///Users/neohbz/Workspace/orch_poc/handoff_app/handoff.py)
- Create: `tests/test_journal.py`

#### 3. Technical Requirements
1. **Module `journal.py`**:
   - Define formal run steps: `PLAN`, `PREPARE`, `WORKER_EXEC`, `VERIFY`, `MERGE`, `REVIEW`, `APPLY`.
   - Maintain an append-only event stream in `<run>/journal.jsonl`:
     ```json
     {"timestamp": 1727670000.1, "step": "WORKER_EXEC", "worker_id": "02", "status": "STARTED"}
     {"timestamp": 1727670045.3, "step": "WORKER_EXEC", "worker_id": "02", "status": "COMPLETED"}
     ```
   - Provide helper functions:
     ```python
     def record_step(run_dir: Path, step: str, status: str, metadata: dict = None) -> None: ...
     def get_step_status(run_dir: Path, step: str, entity_id: str = None) -> str: ...
     def can_resume_from(run_dir: Path) -> dict: ...
     ```
2. **Worker Retry CLI**:
   - Add CLI command in [`handoff.py`](file:///Users/neohbz/Workspace/orch_poc/handoff_app/handoff.py):
     ```sh
     handoff retry <run-id> [--worker <id>]
     ```
   - Logic:
     - Check if run is in a retryable terminal state (`failed` or `completed_with_errors`).
     - If `--worker 02` is passed, recreate only worker 02's worktree from the base commit, re-execute worker 02 using its saved `prompt.txt`, update `state.json`, and then re-run `integrate` and `review`.
     - Avoid re-executing already completed workers.

#### 4. Success Criteria & Verification
- Unit test in `tests/test_journal.py`:
  - Run supervisor with 3 workers where worker 02 fails intentionally.
  - Invoke retry for worker 02 with fixed mock output.
  - Verify workers 01 and 03 are NOT re-executed, worker 02 completes, integration merges all 3, and status transitions to `completed`.
- Command:
  ```sh
  PYTHONPYCACHEPREFIX=/private/tmp/orch_poc-pycache python3 -m unittest tests/test_journal.py
  ```

---

### Workstream 5 (WS-5): Web UI Control Center & Action API

#### 1. Objective
Transform the local dashboard from a read-only viewer into a full interactive control center. Enable users to apply patches, test dry-runs, discard worktrees, cancel running tasks, and view syntax-highlighted diffs directly within the browser.

#### 2. Scope & Target Files
- Modify: [`webui.py`](file:///Users/neohbz/Workspace/orch_poc/handoff_app/webui.py)
- Modify: [`webui.html`](file:///Users/neohbz/Workspace/orch_poc/web/index.html)
- Create: `tests/test_webui_actions.py`

#### 3. Technical Requirements
1. **API Endpoints in `webui.py`**:
   Implement standard POST endpoints in `Handler`:
   - `POST /api/runs/{id}/apply`: Calls `handoff.apply_run(run, dry_run=False)`. Accepts JSON `{"dry_run": bool, "keep": bool}`. Returns apply status and conflict info.
   - `POST /api/runs/{id}/discard`: Calls `handoff.discard_run(run)`. Removes worktrees and branches.
   - `POST /api/runs/{id}/cancel`: Calls `handoff.cancel_run(run)`.
   - `GET /api/runs/{id}/diff`: Returns raw patch text for `final.patch` or worker diffs.
2. **Dashboard UI Enhancements in `webui.html`**:
   - In the run detail view header, when status is `completed` or `completed_with_errors` and changes are `pending_apply`:
     - Render **"Apply Changes"** primary button.
     - Render **"Dry-Run"** secondary button.
     - Render **"Discard"** ghost button.
   - When status is active (`workers_running`, `planning`, etc.):
     - Render **"Cancel Run"** danger button.
   - Add a modal or collapsible section displaying the full syntax-highlighted diff (`diff` view) with file list navigation.
   - Add status alerts when apply succeeds or if conflicts need resolution.

#### 4. Success Criteria & Verification
- Integration tests in `tests/test_webui_actions.py`:
  - HTTP test against `Handler` verifying `/api/runs/{id}/apply` with dry-run returns correct JSON.
  - HTTP test verifying `/api/runs/{id}/cancel` triggers cancellation.
  - Security validation verifying CSRF/Origin/Host checks remain intact.
- Command:
  ```sh
  PYTHONPYCACHEPREFIX=/private/tmp/orch_poc-pycache python3 -m unittest tests/test_webui_actions.py
  ```

---

### Workstream 6 (WS-6): SQLite Registry & Scalable Run Store

#### 1. Objective
Replace the slow recursive filesystem globbing (`~/Workspace/*/*/.handoff/...`) and unindexed `runs.jsonl` with an embedded SQLite database configured in WAL (Write-Ahead Logging) mode. This ensures instant run listing, filtering, and pagination without I/O freezes.

#### 2. Scope & Target Files
- Create: `db.py`
- Modify: [`webui.py`](file:///Users/neohbz/Workspace/orch_poc/handoff_app/webui.py)
- Modify: [`handoff.py`](file:///Users/neohbz/Workspace/orch_poc/handoff_app/handoff.py)
- Create: `tests/test_db.py`

#### 3. Technical Requirements
1. **Module `db.py`**:
   - Location: `~/.local/state/codex-antigravity/handoff.db`.
   - Schema:
     ```sql
     CREATE TABLE IF NOT EXISTS runs (
         run_id TEXT PRIMARY KEY,
         workspace TEXT NOT NULL,
         environment TEXT NOT NULL,
         status TEXT NOT NULL,
         task TEXT NOT NULL,
         leader TEXT NOT NULL,
         follower TEXT NOT NULL,
         worker_count INTEGER NOT NULL,
         started_at REAL NOT NULL,
         completed_at REAL,
         run_path TEXT NOT NULL
     );
     CREATE INDEX IF NOT EXISTS idx_runs_workspace ON runs(workspace);
     CREATE INDEX IF NOT EXISTS idx_runs_started_at ON runs(started_at DESC);
     ```
   - Database connection helper enabling `PRAGMA journal_mode=WAL;` and `PRAGMA busy_timeout=5000;`.
   - Functions:
     ```python
     def upsert_run(run_data: dict) -> None: ...
     def list_runs(workspace: Optional[str] = None, limit: int = 50, offset: int = 0) -> list[dict]: ...
     def get_run(run_id: str) -> Optional[dict]: ...
     def sync_from_disk(run_path: Path) -> None: ...
     ```
2. **Integration**:
   - In [`handoff.py`](file:///Users/neohbz/Workspace/orch_poc/handoff_app/handoff.py): Call `db.upsert_run()` on state transitions (`planning`, `delegated`, `workers_running`, `completed`, `failed`).
   - In [`webui.py`](file:///Users/neohbz/Workspace/orch_poc/handoff_app/webui.py): Replace `run_paths()` and filesystem glob scanning with `db.list_runs()`. Maintain backwards-compatible fallback that imports existing `runs.jsonl` into the database on initial boot.

#### 4. Success Criteria & Verification
- Unit test in `tests/test_db.py`:
  - Test verifying WAL mode initialization.
  - Test verifying concurrent writes do not lock database (`busy_timeout`).
  - Test verifying run upserts, filtering by workspace, and sorting by `started_at DESC`.
  - Benchmark test showing 1,000 runs queried in under 10ms.
- Command:
  ```sh
  PYTHONPYCACHEPREFIX=/private/tmp/orch_poc-pycache python3 -m unittest tests/test_db.py
  ```

---

### Workstream 7 (WS-7): Dynamic Topology & DAG Task Planning

#### 1. Objective
Relax the rigid constraint that mandates *exactly N parallel assignments*. Enable the Lead agent to propose between 1 and `max_workers` assignments, with optional dependency edges (`depends_on: ["01"]`) so multi-stage tasks (e.g. database migration before frontend UI) can execute cleanly.

#### 2. Scope & Target Files
- Create: `dag.py`
- Modify: [`handoff.schema.json`](file:///Users/neohbz/Workspace/orch_poc/handoff.schema.json)
- Modify: [`handoff.py`](file:///Users/neohbz/Workspace/orch_poc/handoff_app/handoff.py)
- Create: `tests/test_dag.py`

#### 3. Technical Requirements
1. **Schema Update (`handoff.schema.json`)**:
   Add optional `depends_on` array to worker assignment items:
   ```json
   {
     "type": "object",
     "properties": {
       "title": {"type": "string"},
       "worker_prompt": {"type": "string"},
       "success_criterion": {"type": "string"},
       "depends_on": {
         "type": "array",
         "items": {"type": "string"},
         "description": "IDs of worker assignments that must complete and merge before this assignment starts"
       }
     },
     "required": ["title", "worker_prompt", "success_criterion"]
   }
   ```
2. **Module `dag.py`**:
   - Implement topological sort and cycle detection:
     ```python
     def build_execution_stages(workers: list[dict]) -> list[list[dict]]:
         """Returns groups of worker assignments that can run in parallel stages."""
     ```
   - If no dependencies exist, all workers land in a single parallel stage (preserving existing behavior).
   - If Stage 1 workers (`01`) complete, their changes are merged into base before Stage 2 workers (`02` depending on `01`) branch off.
3. **Prompt & Coordinator Updates in `handoff.py`**:
   - Update planning prompt: Allow the Lead to decide optimal worker count up to `--workers` (1 to N).
   - Replace single `ThreadPoolExecutor` block with a staged loop:
     ```python
     for stage_index, stage_workers in enumerate(execution_stages):
         # Execute concurrent stage workers
         # Merge completed stage workers into intermediate integration
         # Rebase subsequent worktrees if needed
     ```

#### 4. Success Criteria & Verification
- Unit test in `tests/test_dag.py`:
  - Test verifying topological sort correctly splits sequential vs parallel assignments.
  - Test verifying cycle detection raises a clear validation error.
  - Test verifying execution where Worker 02 successfully reads edits committed by Worker 01 in the preceding stage.
- Command:
  ```sh
  PYTHONPYCACHEPREFIX=/private/tmp/orch_poc-pycache python3 -m unittest tests/test_dag.py
  ```

---

## Conflict Avoidance Checklist for Workers

When working in parallel, observe these strict boundaries:

1. **New Modules First**: Put logic in the designated new files (`verifier.py`, `conflict_resolver.py`, `journal.py`, `db.py`, `dag.py`) rather than appending hundreds of lines to [`handoff.py`](file:///Users/neohbz/Workspace/orch_poc/handoff_app/handoff.py).
2. **Minimal Invasiveness in Shared Files**:
   - In [`handoff.py`](file:///Users/neohbz/Workspace/orch_poc/handoff_app/handoff.py), only add import statements and single-line hook dispatches.
   - Do not reformat unrelated functions or change variable names across shared files.
3. **No Cross-Workstream Test Dependencies**: Each test suite must be completely standalone with its own mock fixtures.
4. **Clean Git Commits**: Commit each completed workstream with descriptive prefix:
   - `feat(process): WS-1 safe PID tracking and verification`
   - `feat(verify): WS-2 automated quality gates and test hooks`
   - `feat(merge): WS-3 LLM conflict resolver for Git integrations`
   - `feat(resume): WS-4 step-level journaling and worker retry CLI`
   - `feat(ui): WS-5 interactive control center and diff viewer API`
   - `feat(db): WS-6 SQLite WAL run index and persistence`
   - `feat(dag): WS-7 dynamic topology and staged DAG execution`
