# Handoff CLI Reference

This document provides a comprehensive reference for all `handoff` commands, flags, arguments, environment variables, and directory artifacts.

---

## 1. CLI Commands

### `handoff` (Interactive Wizard)
Launches a terminal-guided setup wizard in the current directory:
- Checks installed CLIs (`codex`, `agy`, `claude`, `gemini`).
- Interactively selects lead agent, lead model, worker agent, worker model, and reasoning effort.
- Prompts for number of workers (1–4) and task description.
- Previews the configuration summary before confirmation.

```sh
handoff
```

---

### `handoff start`
Begins coordinated orchestration. Plans the task with the coordinator agent, launches the background supervisor, creates isolated worktrees, and starts worker processes.

```sh
handoff start "<task>" [options]
```

#### Arguments & Options
| Flag | Aliases | Description | Default |
| :--- | :--- | :--- | :--- |
| `<task>` | | Positional string describing the overall task. | *(Required)* |
| `--workers <N>` | `-w`, `--parallel` | Number of parallel workers (1 to 4). | `3` |
| `--workspace <dir>` | | Target directory for the task. | Current directory |
| `--lead <agent>` | `--leader` | Lead agent CLI (`codex`, `agy`, `claude`, `gemini`). | `codex` |
| `--worker-agent <agent>` | `--follower` | Follower agent CLI (`codex`, `agy`, `claude`, `gemini`). | `agy` |
| `--lead-model <model>` | `--leader-model` | Model name or alias for the lead agent. | Resolved default |
| `--worker-model <model>` | `--follower-model` | Model name or alias for worker agents. | Resolved default |
| `--lead-effort <effort>` | `--leader-effort` | Lead reasoning effort (`low`, `medium`, `high`, `default`). | `default` |
| `--worker-effort <effort>` | `--follower-effort`| Worker reasoning effort (`low`, `medium`, `high`, `default`). | `default` |
| `--select` | | Interactively prompt for agents and models before starting. | `false` |
| `--verify-cmd <cmd>` | | Check the supervisor runs itself in each worker and in the integration tree. Repeat for several; they run in order, stop at the first failure, and every exit code is recorded in `verification.json`. A command with shell syntax (`&&`, `;`, `|`, `cd ...`) runs through `/bin/sh -c`; a plain one runs without a shell. | Detected from project files |
| `--reviewer <agent>` | | Agent for the final review. `--reviewer-model` and `--reviewer-effort` go with it. | The lead agent |
| `--independent-review` | | Refuse to start when the reviewer agent is the worker agent. | Off |
| `--allow-path <glob>` | | Workspace-relative glob a worker may change; repeatable. A worker that changes any other file, or any file outside the selected workspace folder, is excluded at integration. A pattern without `/` matches a file or directory name at any depth (`*.md`, `secrets`); a pattern with `/` matches from the workspace root and its `*` also matches `/` (`src/*`). A leading `./` is ignored; a trailing `/` means everything under that directory. | No limit |
| `--deny-path <glob>` | | Glob a worker must not change, same rules as `--allow-path`; repeatable. `'.env*'` catches `.env` and `config/.env.local`. | None |
| `--max-changed-files <N>` | | Exclude a worker, or discard a repair commit, that changes more than N files. | No limit |
| `--agy-safe` | | Run Antigravity in every role without `--dangerously-skip-permissions`. | Off |
| `--agy-settings <file>` | | Settings JSON passed to `agy --settings` (permission rules for `--agy-safe`). | None |
| `--gemini-safe` | | Gemini workers use `--approval-mode auto_edit` instead of `yolo`: edits approved, shell commands denied unless `--gemini-policy` allows them. | Off |
| `--gemini-policy <file>` | | Gemini policy TOML passed to every gemini call with `--policy`. | None |
| `--safe-agent-mode` | | Both `--agy-safe` and `--gemini-safe`. | Off |
| `--gemini-sandbox` | | Add `gemini --sandbox`. Gemini then copies the prompt into the sandboxed process's argv. | Off |
| `--gemini-project <id>` / `--gemini-location <region>` | | Vertex AI project and location, set as `GOOGLE_CLOUD_PROJECT` / `GOOGLE_CLOUD_LOCATION` for gemini only. | From environment, else read from the project `.env` (these two names only) |
| `--copy-env` | | Copy the project `.env` into worker worktrees in a run where any role is Gemini. Off by default because `gemini --skip-trust` loads every variable in that file past handoff's credential filter. Without it, a `GOOGLE_API_KEY` or `GEMINI_API_KEY` that exists only in the project `.env` stops the launch. Other agents always get `.env` copied. | Off |
| `--repair-rounds <0-3>` | | Bounded repair. A worker whose checks fail gets the fenced failing output and fixes its own worktree, then the supervisor re-runs the checks. After integration, a failed check or a `request_changes` verdict sends the combined tree back to the worker agent, which is then verified and reviewed again. One bound covers each loop. Recorded under `repair` in `state.json`. | `0` |
| `--in-place` | | Run workers directly in workspace instead of Git worktrees. | `false` (isolated worktrees) |
| `--run-id <uuid>` | | Explicit UUID for the run (must be unique). | Auto-generated UUID |
| `--on-complete <JSON argv>` | | Launch a detached Python waiter which invokes this notifier with completion JSON on stdin, without a shell. | Disabled |
| `--notify` | | Desktop notification when each worker finishes and when the run finishes. Uses `terminal-notifier`, `osascript` (macOS) or `notify-send` if present. Messages carry the run ID and statuses only. `HANDOFF_NOTIFY=1` turns it on by default. | Off |

---

### `handoff wait`
Wait in Python for one terminal state, without progress output or model-driven polling.

```sh
handoff wait RUN_ID
handoff wait RUN_ID --timeout 3600
handoff wait RUN_ID --on-complete '["/path/to/notifier"]'
handoff wait RUN_ID --format text            # compact text summary instead of JSON
handoff wait RUN_ID --events --format text   # one line per worker, then one final line
```

`RUN_ID` accepts the same IDs, prefixes and paths as status; omission selects the latest run. `--workspace` selects a project. Timeout defaults to 86400 seconds and does not cancel the run. Exit codes: 0 for `completed` only. 1 for every other terminal status: `completed_with_errors` (including a run whose only problem is a `request_changes` review verdict that repair did not clear), `failed` (including a review that did not return a `review.schema.json` verdict), `timed_out` and `cancelled`. 2 for wait/callback errors, 130 for an interrupted wait. A script that launches the next stage only after exit 0 therefore stops on a change request. Emits one completion JSON object. The optional command receives that object on stdin with the run directory as cwd and a 60-second deadline. Delivery is claimed once per completion before invocation; failed delivery is recorded and not retried automatically. `notification.json` records delivery; callbacks configured at start also have private stdout/stderr logs.

The completion JSON has a `summary` object: status, task (clipped), per-worker status, files changed, diffstat, verification commands with exit codes, review verdict, repair rounds, scope exclusions, `final.patch` path and the next commands to run. Every text field is clipped, so the whole event stays a few KB. `--format text` prints that summary as plain lines. `--events` also prints each per-worker completion event as it is written to `progress.jsonl`, including events written before the wait began; with `--format text` each event is one line and the final event is one line, which suits a monitor that turns each output line into one notification.

### `handoff summary`

Prints the same summary for any run, finished or not: `handoff summary [RUN_ID] [--json]`. A leader resumes from this checkpoint instead of reading worker logs or the full review.

At `start`, the CLI instructs the invoking AI on stderr to update its project's applicable agent file with the printed `handoff:workflow` block. The CLI does not edit that file. The AI must preserve unrelated instructions and append or replace only that block. Launch once, record the run, and return control while Python waits. A host notifier resumes the conversation only if it explicitly implements that integration. Without one, resume on the next user request; never promise an automatic follow-up.

`handoff workflow` prints that block without launching a run. Persist it before launch so the workspace snapshot includes it. If the run is already active, defer editing the agent file until completion to avoid workspace drift.

---

### `handoff status`
Inspects the current state of a run or lists recent runs.

```sh
handoff status               # Latest run in the current workspace
handoff status <run-id>      # Inspect by run ID or ID prefix
handoff status /path/to/run  # Inspect by run directory path
handoff status --list        # List recent runs across the workspace
```

#### Status Lifecycle Values
- `launching`: Run initialized, lead planning prompt dispatched.
- `planning`: Lead agent inspecting workspace and writing `plan.json`.
- `delegated`: Lead completed plan with valid sourced research and assignments.
- `preparing`: Supervisor creating Git snapshot and worker worktrees.
- `workers_running`: Parallel worker processes active in their worktrees.
- `merging`: Integrating completed worker commits into the integration branch.
- `resuming`: Lead review agent evaluating integrated changes.
- `completed`: All workers and review finished without errors, the integration checks passed, and the review verdict was `approve`.
- `completed_with_errors`: Review finished, but one or more workers failed or were excluded (scope), a merge conflicted, the integration checks failed, or the review verdict was `request_changes` and repair rounds (if any) did not clear it.
- `failed`: Planning, preparation, integration, or review suffered an unrecoverable failure, including a review that did not return a `review.schema.json` verdict, or no worker's change survived (every worker failed, was excluded by a path limit, or conflicted); verification, review and repair are then skipped.
- `cancelled`: Run was cancelled via `handoff cancel`.

---

### `handoff resume`
Resumes interrupted, timed-out, or failed worker agent sessions and re-triggers review. Uses the existing conversation/thread ID and worktree files where the worker left off.

```sh
handoff resume <run-id>                   # Resume all incomplete workers and re-review
handoff resume <run-id> --worker 02       # Resume a specific worker session
handoff resume <run-id> --timeout 4500    # Custom resume timeout in seconds
```

---

### `handoff retry`
Reruns a failed or timed-out worker and re-triggers review.

```sh
handoff retry <run-id> --worker 02                 # Restart with previous failure diagnostics
handoff retry <run-id> --worker 02 --resume        # Resume existing agent session (full resume)
handoff retry <run-id> --worker 02 --without-context # Clean worktree restart without failure context
```

---

### `handoff diff`
Inspects code changes produced by the workers.

```sh
handoff diff                 # Combined diff of all merged workers for latest run
handoff diff <run-id>        # Combined diff for a specific run
handoff diff --stat          # Summary diffstat (files changed, insertions, deletions)
handoff diff --worker 01     # Inspect diff produced specifically by Worker 01
handoff diff --worker 02     # Inspect diff produced specifically by Worker 02
```

---

### `handoff apply`
Applies the integrated `final.patch` to the target workspace.

```sh
handoff apply <run-id-or-path> [--dry-run] [--keep]
```

#### Options
- `--dry-run`: Tests applying the patch using `git apply --check` without modifying any workspace files.
- `--keep`: Retains worktrees and branches after a successful apply (by default, clean application cleans up worktrees).

---

### `handoff discard`
Deletes the temporary worktrees, branches, and shadow repository for a run without applying any changes.

```sh
handoff discard <run-id-or-path>
```

---

### `handoff cancel`
Sends a termination signal to all active process groups and marks the run as cancelled.

```sh
handoff cancel               # Cancel active run in the current workspace
handoff cancel <run-id>      # Cancel specific run
handoff cancel --force       # Force cleanup even if supervisor heartbeat is stale/unknown
```

---

### `handoff models`
Lists models available to an agent CLI.

```sh
handoff models codex         # List models discovered through codex CLI
handoff models agy           # List models discovered through antigravity (agy) CLI
handoff models claude        # List models and aliases for claude CLI
handoff models gemini        # List models from `gemini models -o json`
handoff models agy --refresh # Force cache refresh
```

---

### `handoff cache`
Manages cached model discovery lists.

```sh
handoff cache clear          # Clear model cache for all agents
handoff cache clear agy      # Clear model cache for Antigravity only
```

---

### `handoff ui`
Launches the local web dashboard.

```sh
handoff ui                   # Starts server at http://127.0.0.1:8765
handoff ui --port 9000       # Starts server on custom port
```

---

## 2. Environment Variables

| Variable | Description |
| :--- | :--- |
| `HANDOFF_PASSTHROUGH_ENV` | Comma-separated list of additional environment variable names to pass to agent subprocesses (e.g. `MY_API_KEY,CUSTOM_CONFIG`). |
| `OPENAI_API_KEY` | Passed automatically to `codex` subprocesses. |
| `GOOGLE_API_KEY` / `GEMINI_API_KEY` | Passed automatically to `agy` subprocesses. |
| `ANTHROPIC_API_KEY` | Passed automatically to `claude` subprocesses. |
| `GEMINI_API_KEY` / `GOOGLE_API_KEY` / `GOOGLE_APPLICATION_CREDENTIALS` / `GOOGLE_CLOUD_ACCESS_TOKEN` | Passed automatically to `gemini` subprocesses. |
| `GOOGLE_CLOUD_PROJECT` / `GOOGLE_CLOUD_LOCATION` | Required by `gemini` with Vertex AI auth (or `GOOGLE_API_KEY` for express mode); checked before planning. |
| `PYTHONPYCACHEPREFIX` | Controls Python bytecode cache path (recommended: `/private/tmp/orch_poc-pycache` if default directory is restricted). |

---

## 3. Stored Run Directory Structure

All artifacts for a run are written under:
`<workspace>/.handoff/runs/<run-id>/`

```text
<workspace>/.handoff/runs/<run-id>/
├── state.json              # Live run state (status, timestamps, worker statuses, errors)
├── supervisor.json         # Supervisor process PID and periodic heartbeat timestamp
├── completion.json         # Durable terminal event; removed while a retry is active
├── notification.json       # Optional callback delivery claim and result
├── plan.json               # Final structured plan from lead agent (research + workers)
├── plan.jsonl              # Raw JSONL streaming event log from lead planning phase
├── runner.stdout.txt       # Supervisor background runner stdout log
├── runner.stderr.txt       # Supervisor background runner stderr log
├── aggregate.json          # Combined results of all workers + integration metadata
├── resume.jsonl            # Raw JSONL streaming event log from lead review phase
├── final.patch             # Unified git patch of all integrated worker changes
├── final.txt               # Plaintext review summary and verdict produced by reviewer
└── workers/
    ├── 01/
    │   ├── prompt.txt          # Resolved prompt given to Worker 01
    │   ├── events.jsonl        # Streamed CLI events from Worker 01
    │   ├── events.stderr.txt   # Stderr log from Worker 01 process
    │   ├── raw.json            # Raw model result event
    │   ├── result.json         # Worker 01 record (commit, diff, files_changed, status)
    │   └── diff.patch          # Individual patch produced by Worker 01
    └── 02/...
```

---

## 4. Timeouts

| Phase | Default Timeout | Behavior on Timeout |
| :--- | :---: | :--- |
| **Planning Phase** | 900s (15 min) | Supervisor marks run `failed` ("planning timeout"). |
| **Worker Execution** | 3600s (60 min / 1 hr) | Worker process is killed; marked `failed` in `aggregate.json`. |
| **Worker Retry** | 4500s (75 min / 1 hr 15 min) | Retried worker process is killed; marked `failed` in `aggregate.json`. |
| **Integration Setup** | 900s (15 min) | Worktree preparation aborted. |
| **Review Phase** | 900s (15 min) | Review process killed; marked `failed`. |
