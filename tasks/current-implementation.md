# Current implementation: agent handoff

The application lives in `handoff_app/`, with schemas in `schemas/` and dashboard assets in `web/`. Root scripts remain compatibility launchers. Python 3.9 or later is required; runtime dependencies are standard library only. `pip install .` installs `handoff` and `handoff-ui` commands and the schemas, launchers, and dashboard assets.

## Run lifecycle

1. The CLI or dashboard accepts a task, workspace, lead and worker agents, models and efforts, and 1–4 workers. The terminal wizard provides guided selection. The agents are Codex, Antigravity (`agy`), and Claude Code.
2. `handoff.start()` creates `<workspace>/.handoff/runs/<uuid>/`, writes `state.json`, registers the run, and starts the dashboard if needed. The dashboard first records `launching` and invokes the same CLI flow.
3. The lead inspects the workspace and produces sourced research plus exactly the requested number of assignments. Planning runs synchronously, then a detached supervisor owns the remaining flow.
4. By default, the supervisor snapshots the workspace and creates a worktree per worker. Uncommitted and nonignored untracked files are included. A workspace without Git uses a shadow repository. `--in-place` skips isolation. Ignored `.env` files are copied when present.
5. Workers run concurrently, return structured results, and have their edits captured as commits and patches. Mechanical verification runs in each worker workspace. `--verify-cmd` selects a command; otherwise detection uses declared JavaScript test scripts and package managers, Bun tests, Python test configuration/directories, or Cargo.
6. Completed workers are merged into an integration worktree in worker-number order. Conflict resolution can invoke an agent; unresolved conflicts exclude the affected worker. The supervisor writes the aggregate and final patch, then verifies the integration workspace.
7. A fresh lead invocation reviews the integration workspace and verification diagnostics. A temporary `.handoff-review/` bundle contains review inputs. The final answer is saved to `final.txt` and state.
8. The user inspects the diff and applies or discards the run. Apply supports dry-run and keeping worktrees. Git conflicts record `needs_resolution`; successful apply normally removes worktrees.

`completed` means the flow ended without worker, integration, or verification errors. `completed_with_errors` records those errors after review. These statuses do not certify every task criterion. Planning or supervisor errors set `failed`; cooperative cancellation sets `cancelled`.

## Storage and concurrency

Each run stores state, plan, worker prompts/events/results/diffs, aggregate, verification results, final patch, and final answer. Review events retain the filename `resume.jsonl`. A step journal records orchestration progress, but automatic restart and retries are not implemented.

Terminal state saves also write `completion.json`; retrying to an active state clears it. `handoff wait` owns state checks in Python and emits one terminal event. `start --on-complete` launches a detached waiter and invokes an explicit JSON argv callback with that event on stdin. Callback claims prevent duplicate delivery for the same completion; delivery failure is recorded and does not change the run outcome. The launch output on stderr tells the invoking AI to persist the no-polling workflow in its applicable project agent file; stdout remains the run path. Host callbacks are opt-in and do not imply automatic conversation resumption.

State writes use a shared file lock and atomic replacement. A late planner or supervisor cannot overwrite a terminal state. Apply and discard share a per-run action lock. The discovery registry is `~/.local/state/codex-antigravity/runs.jsonl`. Dashboard discovery also scans shallow paths under `~/Workspace`; results are cached for two seconds and registry changes invalidate the cache. Run contents are reread separately, so status updates do not wait for discovery expiry.

## Processes and dashboard

Agent processes run in separate process groups with deadlines, bounded logs, and cancellation checks. Stdin is written alongside output draining, so large prompts cannot prevent timeout checks. All agent prompts travel through stdin. Credential filtering applies to agent and verification subprocesses. Agent logs are private from creation and known credential values are redacted after execution.

`supervisor.json` records PID identity and heartbeats. Cancellation requests stop active agents cooperatively. Dead owners, or stale/unknown owners with `--force`, can have recorded orphan process groups cleaned up and the run marked failed. Worktrees remain for inspection or discard.

The dashboard binds to `127.0.0.1` and enforces Host checks on GET and POST plus Origin checks on POST. It provides launch, status/activity, combined and worker diffs, apply, dry-run apply, discard, and cancel. `/api/health` answers without discovering runs. File changes stream to the UI; the run list refreshes every five seconds.

Worktrees separate files but are not a complete security boundary. Agent permissions and local Git access still govern what tools can do. Owned paths are not enforced. Tests exercise fake agents and real Git/process operations; live authenticated CLI compatibility still needs explicit verification.
