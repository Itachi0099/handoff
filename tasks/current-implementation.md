# Current implementation: agent handoff

Scope: `review-improvements/` at commit `93fb84d`. This is a local, standard-library Python app. It has a CLI, an optional terminal wizard, and a localhost dashboard. It orchestrates one lead agent and 1–4 concurrent workers through Codex, Antigravity (`agy`), or Claude Code CLIs.

## Run lifecycle

1. The CLI or dashboard accepts a task, existing workspace, `testing` or `live` profile, lead and worker CLI/model/effort, and a worker count. A profile supplies defaults and per-step timeouts. All workers in a run use the same CLI and model.
2. `handoff.start()` creates `<workspace>/.handoff/<environment>/runs/<uuid>/`, writes `state.json`, appends a row to `~/.local/state/codex-antigravity/runs.jsonl`, and starts the dashboard if needed. The web route first writes a `launching` state and starts `handoff start` in a detached process.
3. The lead plans synchronously in read-only or plan mode. Its schema requires exactly the requested number of assignments, each with `title`, `worker_prompt`, and `success_criterion`. The app checks their count and nonempty fields, then saves `plan.json` and starts a detached supervisor.
4. By default, the supervisor snapshots the selected Git workspace without changing its index or branch, then makes one worktree per worker. Uncommitted and nonignored untracked files are included. A non-Git workspace is copied to a temporary shadow repository. `--in-place` skips isolation. Worktree setup and explicitly configured ignored-file copies are optional.
5. Workers run concurrently in their own directories. Each emits structured results and events. The supervisor captures even a failed worker's partial edits as a worktree commit and patch. It updates worker statuses in `state.json` as processes finish.
6. The supervisor merges completed workers into an integration worktree in worker-number order. A conflicting worker is skipped, the conflict is recorded, and later workers are still considered. It writes `aggregate.json` and `final.patch`. The original workspace is unchanged at this point.
7. A fresh, read-only lead invocation reviews the integration worktree. A temporary `.handoff-review/` folder inside that worktree contains the plan and aggregate, so the reviewer can read them from its own working directory. It is removed after review. The lead's answer goes to `final.txt` and `state.json`.
8. The user inspects the diff and runs `handoff apply <run>` to apply the combined patch, or `handoff discard <run>` to remove the worktrees. `apply --dry-run` checks the patch first. A clean apply removes worktrees unless `--keep` is given. A three-way apply may leave conflicts and records `needs_resolution`.

`completed` means the process flow and review finished without a worker or merge error. It does not mean the task passed mechanical checks. `completed_with_errors` means review finished with a worker failure or merge conflict. Planning, preparation, integration, or review failures set `failed`; cooperative cancellation sets `cancelled`.

## Storage and reading

The run directory is the source of truth. There is no database or append-only state journal. `state.json` holds status, configuration, timestamps, worker summaries, isolation details, pending-apply state, and the final answer. Most state writes use a temporary file followed by an atomic rename. The user-level `runs.jsonl` is a discovery index. The dashboard also scans shallow paths under `~/Workspace` and keys discovered runs by UUID directory name.

Typical artifacts are `plan.json`, `plan.jsonl`, `workers/<id>/prompt.txt`, worker event and result files, per-worker `diff.patch`, `aggregate.json`, `final.patch`, `resume.jsonl`, and `final.txt`. `resume.jsonl` retains its old filename even though review now uses a fresh session. Agent stdout and stderr logs are capped at 32 MiB per stream. A `.process.json` beside each CLI event log records its PID, process group, deadline, and exit status. `supervisor.json` records the run owner's PID and heartbeat. Artifacts remain on disk until removed manually.

The dashboard in `webui.py` serves only on `127.0.0.1`. Its GET routes return options, models, run lists, run details, and a server-sent event stream. Its POST route starts a run after checking request size, fields, installed CLIs, Host, and Origin. The UI rereads files when their modification times or sizes change and refreshes the run list every five seconds. It can start and observe runs; it has no apply, discard, or cancel controls.

## Process ownership and limits

`process_runner.py` starts agent and worktree-setup commands in their own process groups. It enforces timeouts, watches `cancel.requested`, streams bounded logs, and stops child processes that hold pipes open after the main CLI exits. `run_control.py` records the planner or supervisor as run owner, handles termination signals, sends heartbeats, and can kill recorded orphan agent groups when an owner dies. `handoff cancel` requests cooperative cancellation; recovery from a dead owner marks the run failed so its worktrees can be discarded. It does not resume that run.

Worktree isolation is file separation, not a full security boundary. The prompt asks workers to stay inside their directory, but CLI permissions and local Git access govern what they can actually do. The planner asks for distinct assignments; owned paths are not enforced. There are no automatic retries, resumable steps, mechanical verification commands, or structured verdicts per success criterion. The agent adapters still mix CLI flags and event extraction in `agent_cli.py`, while the dashboard parses CLI-specific event formats again in `webui.py`.

## Audit entry points

- `handoff.py`: orchestration, status transitions, apply/discard/cancel commands.
- `isolation.py`: snapshots, worktrees, commits, merges, patch application, cleanup.
- `agent_cli.py`: CLI command construction and result extraction.
- `process_runner.py` and `run_control.py`: deadlines, cancellation, process groups, owner liveness.
- `webui.py` and `webui.html`: localhost API, dashboard views, and file-change streaming.
- `handoff.schema.json`, `worker.schema.json`, `environments.json`: output contracts and defaults.

The automated checks use fake agent responses and real Git/process operations. They do not establish compatibility with the currently installed agent CLIs.
