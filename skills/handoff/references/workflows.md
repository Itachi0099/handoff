# Handoff Workflows & Best Practices

This guide covers initiating runs, waiting in Python, and inspecting completed work.

---

## 1. The Standard Execution Lifecycle

```mermaid
flowchart TD
    A["1. Formulate Task & Partitioning"] --> B["2. handoff start '<task>' -w N"]
    B --> C["3. Python waits; invoking AI returns control"]
    C --> D{"Completion event or next user request"}
    D -- "Failed / Cancelled" --> E["Inspect logs & handoff discard"]
    D -- "Completed" --> F["4. Inspect: handoff diff --stat"]
    F --> G["5. Dry Run: handoff apply <id> --dry-run"]
    G --> H{"Approved?"}
    H -- "Yes" --> I["6. Apply: handoff apply <id>"]
    H -- "No" --> J["6. Discard: handoff discard <id>"]
```

### Step 1: Formulate the Task
Only invoke handoff when the user explicitly requests using the `handoff` CLI or tool. Do not trigger handoff solely from the conversational verb "handoff" or "delegate".

Before launching, run `handoff workflow` and persist the printed block in the project's applicable agent file. Update only an existing `handoff:workflow` block or append it once; preserve unrelated instructions. If a run is already active, defer the file edit until completion to avoid workspace drift.

Formulate a task that explicitly suggests how work can be divided across 1–4 independent workers. Clear boundaries prevent workers from editing the same files:
```sh
handoff start "Implement user notification preferences. \
Worker 01: Database migration and user settings model in src/db/. \
Worker 02: REST API endpoints for preference updates in src/api/preferences.py. \
Worker 03: Unit and integration tests in tests/test_preferences.py." \
--workers 3
```

### Step 2: Start the Run
Run the command in your project workspace. If you want to use specific models or effort tiers:
```sh
handoff start "Task prompt" \
  --workers 2 \
  --lead claude --lead-model opus --lead-effort high \
  --worker-agent agy --worker-model gemini-2.5-pro --worker-effort medium
```

### Step 3: Let Python Wait
Record the run ID and follow the workflow persisted before launch. The invoking agent owns project instructions; planners and isolated workers do not edit them as part of orchestration.

For automation and sequential stages, call once:
```sh
handoff wait RUN_ID
```
The Python process checks state locally and emits one completion event. It exits 0 for `completed`, 1 for any other terminal status (including `completed_with_errors` from a `request_changes` review verdict), and 2 for a waiter/callback error. Its timeout leaves the run running. A yielding tool is not a completion signal: use host notifications or the longest practical tool wait rather than pulse-checking the waiter.

When the host provides a supported notification/resume command, register its argv at launch:

```sh
handoff start "Task" --on-complete '["/path/to/notifier"]'
```

The callback receives completion JSON on stdin and is executed without a shell. It does not automatically resume an AI conversation unless the configured host command provides that integration. Without a callback, return control after recording the run and inspect it on the next user request. Explicit user status requests and manual dashboard monitoring are allowed; repeated model-driven `status`, log, size, or sleep/check loops are not the workflow.

In Claude Code, the host can notify the model itself. Run the wait as a background Bash command; the session gets one notice when it exits, with the compact summary as its output:

```sh
handoff wait RUN_ID --format text      # Bash tool with run_in_background: true
```

For one notice per worker, start a Monitor on `handoff wait RUN_ID --events --format text`; it prints one line per worker completion and one final line, then exits. After the notice, read `handoff summary RUN_ID` and `handoff diff RUN_ID --stat`, dry-run the apply, and apply. Do not open worker logs unless the summary names a failure you need to explain.

For sequential runs, have a script call start and wait for each stage, launching the next only after exit 0. The invoking model does not monitor each stage.

### Step 4: Inspect the Changes
Review the diffstat summary and read the final review:
```sh
handoff diff --stat
cat .handoff/runs/<run-id>/final.txt
```
To inspect a single worker's work:
```sh
handoff diff --worker 01
```

### Step 5: Test Apply (Dry Run)
Before modifying the active workspace, verify that the patch applies cleanly:
```sh
handoff apply <run-id> --dry-run
```

### Step 6: Apply or Discard
- If satisfied:
  ```sh
  handoff apply <run-id>
  ```
- If you reject the changes:
  ```sh
  handoff discard <run-id>
  ```

---

## 2. Common Partitioning Patterns

### Pattern A: Full-Stack / Multi-Layer Feature (3 Workers)
- **Worker 01**: Data layer (migrations, schema definitions, repository queries).
  - Scope: `src/models/`, `migrations/`
- **Worker 02**: Business logic & HTTP API layer (endpoints, request validation, serialization).
  - Scope: `src/api/`, `src/services/`
- **Worker 03**: Tests & documentation (unit tests, mock data, API docs).
  - Scope: `tests/`, `docs/`

### Pattern B: Decoupled Multi-Package Refactoring (2 Workers)
- **Worker 01**: Refactor internal module A without breaking public signatures.
  - Scope: `pkg/auth/`, `pkg/token/`
- **Worker 02**: Refactor internal module B.
  - Scope: `pkg/cache/`, `pkg/store/`

### Pattern C: Bug Fix with Regression Test (2 Workers)
- **Worker 01**: Write a failing regression test capturing the bug.
  - Scope: `tests/test_regression.py`
- **Worker 02**: Implement the bug fix in the target implementation file.
  - Scope: `src/core/parser.py`

### Pattern D: Broad Test Suite Expansion (4 Workers)
- **Worker 01**: Tests for authentication and session management.
- **Worker 02**: Tests for billing and invoice generation.
- **Worker 03**: Tests for background task workers.
- **Worker 04**: Tests for external webhook integrations.

---

## 3. Recommended Agent & Model Pairings

| Use Case | Lead Agent & Model | Worker Agent & Model | Rationale |
| :--- | :--- | :--- | :--- |
| **Default / Balanced** | `codex` (default) | `agy` (default) | Fast planning, solid parallel code generation. |
| **High Precision / Complex Architecture** | `claude` (`opus`, effort `high`) | `agy` (`gemini-2.5-pro`) | Maximum reasoning for workspace decomposition; fast workers in parallel. |
| **Strict Type Safety & Verification** | `codex` (`gpt-6-sol`, effort `high`) | `codex` (`gpt-6-luna`, effort `medium`) | Deep code analysis across lead and workers. |
| **Rapid Iteration / Low Cost** | `agy` (`gemini-2.5-pro`) | `agy` (`gemini-2.5-flash`) | Minimizes execution latency and API token costs. |

---

## 4. Key Rules for Maximum Success

1. **Strict File Disjointness**: Workers run concurrently in separate worktrees. If Worker 01 and Worker 02 both edit `src/main.py`, the integration phase will attempt a 3-way merge. If there are merge conflicts, Worker 02 will be excluded and flagged in `state.json`. Keep worker file boundaries strictly disjoint!
2. **Relative Paths**: Always specify file paths relative to the workspace root (`src/foo.py`), never absolute paths (`/Users/.../src/foo.py`).
3. **No Intermediate Commits by Workers**: The supervisor automatically commits all file modifications when each worker completes. Workers should never run `git commit` or `git checkout`.
4. **Independent Verifiability**: Ensure every worker assignment contains a concrete `success_criterion` (e.g. `bun test tests/test_auth.ts passes with 0 failures`).
