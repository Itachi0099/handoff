# CLI agent handoff

The lead makes one plan with independent assignments and exits. A detached Python supervisor launches 1–4 worker CLI processes, waits for all of them locally, integrates their changes, and starts a fresh lead review. No lead model request runs while workers are active. Choose Codex, Antigravity (`agy`), Claude Code, or Gemini CLI (`gemini`) for either role. Each run uses the selected workspace and stores handoff files in its `.handoff/runs/` directory.

Prerequisites: Python 3.9 or later (standard library only), and authenticated CLIs for the agents you choose on `PATH`, with access to their selected models. Antigravity followers use `--mode accept-edits --sandbox --dangerously-skip-permissions`. Codex followers use its `workspace-write` sandbox with approval prompts disabled. Claude followers use `acceptEdits` with permission prompts denied; tool calls that need approval may fail. Gemini followers use `--approval-mode yolo`; a Gemini lead and reviewer use `--approval-mode plan` plus a policy file handoff writes to `~/.cache/handoff/gemini-read-only.toml`, which denies `exit_plan_mode`, `write_file`, `replace` and `run_shell_command` (headless plan mode alone would auto-approve leaving plan mode and allows writing `.md` files). These modes do not guarantee a whole-process workspace jail, so use trusted tasks and review your agent settings. `--agy-safe` runs Antigravity without `--dangerously-skip-permissions`, so its tool calls follow agy's own permission rules; `--agy-settings FILE` passes a settings JSON (for example those rules) through `agy --settings`. A safe-mode worker may stop or fail on a tool call its rules do not allow, so give it rules for the paths and commands the task needs. `--gemini-safe` runs Gemini workers with `--approval-mode auto_edit` instead of yolo: file edits inside the workspace are approved and shell commands are denied unless `--gemini-policy FILE` (a Gemini policy TOML, passed to every gemini call with `--policy`) allows them. `--safe-agent-mode` turns on both `--agy-safe` and `--gemini-safe`. Gemini runs without its own sandbox by default because `gemini --sandbox` copies the stdin prompt into the sandboxed process's argv; `--gemini-sandbox` opts in anyway.

Per-run scope limits are checked by the supervisor after each worker exits and before its commit is merged: `--allow-path GLOB` and `--deny-path GLOB` (both repeatable) and `--max-changed-files N`. Globs match the path relative to the selected workspace, also when the workspace is a subfolder of a repository; with any limit set, a worker that changes a file outside that subfolder breaks the limit too. Pattern rules, close to `.gitignore`:

- `fnmatch` syntax: `*`, `?` and `[...]`; matching is case-sensitive.
- A pattern without `/` matches one path component at any depth: `--deny-path '.env*'` catches `.env`, `config/.env` and `a/b/.env.local`, and `--deny-path secrets` catches every file under any directory named `secrets`.
- A pattern with `/` is matched against the whole workspace-relative path, and `*` also matches `/`: `src/*` covers everything under `src/` at any depth but not `lib/src/a.py`.
- A leading `./` is ignored (`./src/*` is `src/*`) and a trailing `/` means everything under that directory (`secrets/` is `secrets/*`).

A worker that breaks a limit is marked failed with the reason, excluded from `final.patch`, and listed under `changes.scope_excluded_workers`; a repair commit that breaks one is discarded. Limits need worktree isolation, so they cannot be combined with `--in-place`.

Install with `python3 -m pip install .` to get the `handoff` and `handoff-ui` commands, or use the repository launchers and shell integration below. The package includes its dashboard assets and output schemas.

Agent subprocesses omit inherited environment variables with credential-like names unless they are authentication variables for that CLI (`OPENAI_API_KEY` for Codex, `GOOGLE_API_KEY` or `GEMINI_API_KEY` for Antigravity, `ANTHROPIC_API_KEY` for Claude, and `GEMINI_API_KEY`, `GOOGLE_API_KEY`, `GOOGLE_APPLICATION_CREDENTIALS` and `GOOGLE_CLOUD_ACCESS_TOKEN` for Gemini). `GOOGLE_CLOUD_PROJECT`, `GOOGLE_CLOUD_LOCATION` and `GOOGLE_GENAI_USE_VERTEXAI` have no credential-like name and pass through like any other variable; `HOME` is kept, so Application Default Credentials and `~/.gemini/settings.json` are found. Set `HANDOFF_PASSTHROUGH_ENV=NAME,OTHER_NAME` to pass additional variables a task needs. The same filter applies to verification commands, which run code the workers wrote. Known inherited credential values are redacted from stored agent output, and event and error logs are created with owner-only permissions. Redaction of saved logs cannot hide a credential from an agent that can read it through its tools; pass only credentials that agent needs.

## Behaviour changes

Changes on this branch that alter what a default run does. Both were accepted on purpose.

- **The review must return `schemas/review.schema.json`.** A reviewer that answers in free text, or with an object that has no `approve`/`request_changes` verdict, now fails the run (`failed`, with the reason in `error`). Before, free text was kept as the review with an unknown verdict.
- **A `request_changes` verdict is an error.** A run whose review asks for changes, and whose repair rounds (default 0) do not clear them, ends as `completed_with_errors` instead of `completed`, and `handoff wait` exits 1 instead of 0. Scripts that chain stages on exit 0 stop there. Read the required changes with `handoff summary`, then apply anyway, retry, or rerun with `--repair-rounds`.
- **Path limits are workspace-relative and `.gitignore`-like.** A glob without `/` now matches a name at any depth (`.env*` catches `config/.env`), a leading `./` is ignored, and with a subfolder workspace a change outside that subfolder breaks the limit.

## Use from any directory

`~/.ezsh/codex-antigravity` is a symlink to this project. `~/.ezsh/load.sh` sources `ezsh-handoff.sh` through that link, defining the `handoff` shell function. Open a new zsh session or reload it once with `source ~/.ezsh/load.sh`.

Run `handoff` with no arguments for guided setup. It shows which of Codex, Antigravity, Claude Code, and Gemini CLI are installed; asks for lead and worker agents, their models and reasoning effort, the number of parallel workers (1–4), and the task; then shows a summary before starting. Completed choices appear in each following prompt's header, so they remain visible while you make the next choice. Gum provides the menus when installed. Without Gum, the same flow uses numbered terminal prompts. Escape, `q` in the numbered prompts, or declining the final summary exits without starting a run. The no-argument wizard needs an interactive terminal and uses the current directory as its workspace.

```sh
cd /path/to/your/project
handoff
```

Change to the project you want the agents to work on and give the full task in quotes. `start` begins orchestration immediately and prints an absolute run directory after the coordinator has planned the work:

```sh
cd /path/to/your/project
handoff start "Find the squares of 7 and 11. Assign one number to each worker and combine the answers." --workers 2
```

Choose agents and models interactively before the run starts:

```sh
handoff start "Your task here" --workers 2 --select
```

Or specify them directly:

```sh
handoff start "Your task here" --workers 2 \
  --lead claude --lead-model opus \
  --worker-agent codex --worker-model gpt-6-luna --worker-effort low
```

`--lead`/`--leader` and `--worker-agent`/`--follower` are interchangeable spellings. `--parallel` is an alias for `--workers`. The model and effort flags have corresponding lead/leader and worker/follower aliases. Effort flags override each CLI's reasoning effort when supported; `default` uses the CLI default. If omitted for a custom agent, that CLI chooses its default. Default agents are Codex for the lead and Antigravity for workers. Changing an agent usually requires selecting its model. Inspect available choices without starting a run:

```sh
handoff models codex
handoff models agy
handoff models claude
handoff models gemini
```

Model lists are cached under `${XDG_CACHE_HOME:-~/.cache}/handoff/`. Each lookup checks the CLI's resolved binary path and `--version`; a new binary version automatically refreshes its list. Codex's list also refreshes when its `models_cache.json` changes. Claude Code has no noninteractive model listing command; the picker reads aliases from `claude --help` and accepts a full model ID typed manually. Gemini's list comes from `gemini models -o json`. Gemini CLI has no reasoning-effort flag, so a Gemini role only accepts `default` effort. Available models may vary by account and change over time. To force rediscovery or clear a stale list:

```sh
handoff models agy --refresh
handoff cache clear agy  # or omit the agent to clear all model lists
```

The dashboard model API also accepts `refresh=1` for forced rediscovery.

You can also target another project without changing directories: `handoff start "Your task" --workspace /path/to/project`.

The invoking AI records the run ID and returns control while the supervisor works. At launch, the CLI prints a workflow block on stderr and instructs the AI to add or update it in the project's applicable `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, or equivalent. The CLI itself does not edit these files. Existing stdout remains the run directory for script compatibility.

Use `handoff workflow` to get and persist the block before launching, so the change is included in the workspace snapshot. If the AI first sees the instruction after a run starts, it follows the workflow immediately and defers the file edit until completion to avoid workspace drift.

Scripts and sequential stages can wait once in Python:

```sh
handoff wait RUN_ID
```

For a Claude Code host, run it as a background command with text output. The session gets one notice when it exits, and the output is a compact summary:

```sh
handoff wait RUN_ID --format text            # status, workers, diffstat, verify, review, patch, next steps
handoff wait RUN_ID --events --format text   # one line per worker as each finishes, then one final line
handoff summary RUN_ID                       # the same summary on demand; add --json for JSON
```

The leader should resume from `handoff summary` rather than worker logs. Per-worker completion events are appended to `progress.jsonl` in the run directory, including for retried workers. `handoff start --notify` (or `HANDOFF_NOTIFY=1`) also sends a desktop notification per worker and at the end, through `terminal-notifier`, `osascript` on macOS or `notify-send` when present; the message holds the run ID and statuses only.

This command emits one JSON completion event, with exit code 0 for `completed`, 1 for any other terminal status (`completed_with_errors`, including a `request_changes` review verdict, `failed`, `timed_out`, `cancelled`), or 2 for waiter/callback errors. `--timeout SECONDS` defaults to 86400; timing out stops only the waiter. The run also stores `completion.json`, which includes the `summary` object, when state becomes terminal. A retry clears that marker while active.

To notify a host after completion, supply a JSON argv array:

```sh
handoff start "Your task" --on-complete '["/absolute/path/to/notifier"]'
```

A detached Python waiter invokes the command without a shell, with completion JSON on stdin and the run directory as cwd. Inspect `notification.json` and `notification.stdout.txt` / `notification.stderr.txt` for delivery results. Delivery is claimed before invocation to prevent duplicate callbacks for the same completion; failed or interrupted delivery is not retried automatically. Callbacks have a 60-second deadline. This is an opt-in host integration, not automatic chat resumption. Without one, inspect results on the next user request. Do not have the model pulse-check state, worker logs, download sizes, or short tool waits. Ordinary supervisor heartbeats and dashboard refreshes continue locally without model calls.

For a user-requested status check, provide a run ID or path, or use the latest run:

```sh
handoff status               # checks the latest run in the current workspace
handoff status RUN_ID        # or by run ID prefix / full ID / directory path
handoff status --list        # list recent runs in the workspace
cat /path/to/your/project/.handoff/runs/RUN_ID/final.txt
```

`handoff start` launches the local dashboard on port 8765 if it is not already running. You can also start it separately from any directory:

```sh
handoff ui
```

Visit `http://127.0.0.1:8765`. The dashboard reads registered runs and older `.handoff` runs under `~/Workspace` (up to two project folders deep). The dashboard opens on a **Board** with three lanes derived from run state. **Needs you** is on top: a patch ready to review and apply (with a note when verification failed or the review asked for changes), an apply that left conflicts, a failed run whose worktrees still need a discard, or a run whose supervisor died. **Working** holds active runs and **Done** the rest. In a run, the Overview tab starts with **Gates**: the verification commands and exit codes the supervisor measured, the review verdict and reviewer, the change state and diffstat, repair rounds, reported cost when a CLI reports it, the `final.patch` path and the next commands. Worker tiles show files changed, their verify result, tokens and reported cost. The new-run form's **Gates and safety** section sets the verify commands, reviewer, repair rounds, path limits, `--agy-safe` and desktop notices. Select **New handoff** to choose a workspace, lead and worker agents, their models and efforts, and 1–4 parallel workers. The form shows installed CLIs and discovers models through each CLI; it also accepts a model ID typed directly. **Start handoff** launches the same `handoff start` flow as the terminal and immediately creates a run in the selected workspace. The sequence shows the lead planning step, separate worker tiles, and the lead review. Each tile opens activity scoped to that agent. The dashboard receives file changes over a live event stream, and the chat list refreshes every five seconds.

Use `handoff ui --port 9000` to choose another port for manual startup. The server binds to `127.0.0.1`; opening the page or creating a run from the web form does not happen as part of installation. If automatic startup fails, see `~/.local/state/codex-antigravity/dashboard.log`.

The default is three workers; `--workers` accepts 1–4. For edits to one feature or file set, start with one worker. By default, each worker runs in a separate Git worktree made from a snapshot of the selected workspace, including uncommitted and untracked files that Git does not ignore. For a directory without Git, the app makes a temporary shadow repository. Workers' commits are merged into an integration worktree in worker-number order. When a worker's merge conflicts, the lead agent is asked, read-only and with the same agent options as every other call (`--agy-safe`, `--gemini-project` and so on), for the resolved contents of the conflicted files; if that fails, the worker is skipped and reported. Later workers are still considered. The original workspace is not changed until `handoff apply` is run. Use `--in-place` to run all workers directly in the workspace instead.

Worktrees are stored under `~/.local/state/codex-antigravity/worktrees/<run-id>/` by default. Worktrees copy the workspace's ignored `.env` when present, except in a run where any role is Gemini (see the Gemini adapter notes); `--copy-env` copies it anyway. The snapshot does not modify the user's Git index or branch, but adds `.handoff/` and `.handoff-review/` to the repository's local Git exclude file. Agent subprocesses run with bounded timeouts (15 minutes for planning and review, 60 minutes for workers, 75 minutes for worker retries).

All three agents receive prompts through stdin. Input delivery runs alongside output draining and timeout/cancellation checks. Worker and integration verification can be selected with `--verify-cmd`, repeated for several commands. The supervisor runs them itself, in order, stops at the first failure and records every exit code; a worker's claim that tests pass has no effect. A command with shell syntax such as `cd backend && bun test` runs through `/bin/sh -c` (before this change such a command was split into words and could not work); plain commands run without a shell. Otherwise automatic JavaScript detection uses `packageManager` or a Bun, pnpm, yarn, or npm lockfile, defaulting to npm for a declared test script. Projects without a test script are skipped unless they select Bun. The selected package manager must be installed.

The review is structured. The reviewer returns `approve` or `request_changes` with findings and required changes (`schemas/review.schema.json`); handoff renders it into `final.txt` and keeps the verdict in `state.json`. `--reviewer claude --reviewer-model opus` uses a different agent from the lead for that review, and `--independent-review` refuses to start when the reviewer is the worker agent. `--repair-rounds N` (0 to 3, default 0) adds a bounded repair loop: a worker whose checks fail fixes its own worktree with the failing output fenced as data, and after integration a failed check or a `request_changes` verdict sends the combined tree back to the worker agent, then verifies and reviews again. Each repair is committed in the integration worktree and folded into `final.patch`. Text an agent wrote that goes into another agent's prompt (check output, the reviewer's required changes, a failed worker's error and report on `handoff retry`) is wrapped in a block whose begin and end markers carry a random ID chosen per prompt, with anything in the text that looks like a marker removed, and the prompt says the block is untrusted data. `handoff wait --format text` and `handoff summary` label the reviewer summary, worker errors and the run error as untrusted.

`completed` in `state.json` means all workers and final review finished without a worker or integration error, the integration checks passed, and the review did not request changes. It does not certify that the task succeeded. `completed_with_errors` means review finished but a worker failed or was excluded by a path limit, an integration conflict occurred, the integration checks failed, or the review verdict was `request_changes` and no repair round cleared it. `failed` means planning, integration, or review failed (including a review that did not return a `review.schema.json` verdict), or no worker's change is left to review because every worker failed, was excluded by a path limit, or conflicted at merge (verification, lead review and repair are skipped in that case); `cancelled` means a cancellation request stopped the run. Worktrees remain available for inspection after failure or cancellation.

Inspect, resume, and apply an isolated run with:

```sh
handoff status
handoff resume <run-id>             # Resume all incomplete worker agent sessions
handoff retry <run-id> --worker 02  # Retry worker 02 (with failure context or --resume)
handoff diff --stat
handoff diff --worker 01
handoff apply <run-id-or-path> --dry-run
handoff apply <run-id-or-path>
```

`handoff discard /path/to/run` removes a finished run's worktrees and branches without applying its patch. `handoff cancel /path/to/run` requests cancellation of an active run; active agent process groups are stopped. If the supervisor died, `cancel` kills recorded orphan agent groups and marks the run failed, making `discard` available. A stale or unknown supervisor requires `cancel --force`. `apply` cleans up worktrees after a clean application unless `--keep` is specified. A three-way apply can leave conflicts in the user's Git index and records `needs_resolution` in run state. The final patch is retained in the run directory.

For Git projects, add `.handoff/` to that project's `.gitignore` if you do not want run logs to appear as untracked files.

The supervisor writes:

```text
<project>/.handoff/runs/<run-id>/
  state.json
  plan.json
  plan.jsonl
  workers/
    01/prompt.txt
    01/events.jsonl
    01/raw.json
    01/result.json
    01/events.stderr.txt
    02/...
  aggregate.json
  progress.jsonl      one line per finished worker
  resume.jsonl
  final.patch
  final.txt
  completion.json     terminal event with the compact summary
```

Workers receive `worker.schema.json` through their structured output option and emit JSON events. The supervisor records events as they arrive and reads the final structured result. Failed workers remain in the aggregate with an error. The final review is a new read-only lead invocation in the integration worktree, with a local copy of the plan and aggregate for inspection. The event file retains the name `resume.jsonl` for compatibility. A small run index is stored at `~/.local/state/codex-antigravity/runs.jsonl` so the dashboard can find runs from different projects.

Worker retries and session resumption are supported via `handoff retry` and `handoff resume` (or through the web dashboard), resuming existing agent sessions in their isolated worktrees. If a supervisor process crashes, a dead run can be cleaned up or cancelled as described above. The owner records its PID and heartbeat in `supervisor.json`, and each agent records its process group in a `.process.json` file. CLI output and error logs are capped at 32 MiB per stream; agent processes have per-step deadlines. The dashboard shows each run's combined and per-worker diffs and provides dry-run apply, apply, discard, and cancel controls; they call the same code as the CLI commands above, and one apply or discard at a time is allowed per run. The dashboard answers only requests addressed to `127.0.0.1` or `localhost`, so a web page that rebinds its DNS name to your machine cannot read run data.

The new three-agent adapters and the Gemini adapter have not been exercised with a fresh model run. Repeated leader context can be expensive, so compare total cost and quality against a single leader run before using this for routine tasks.

## Agent Skill Support (Claude, Antigravity, Codex, Gemini)

A unified agent skill for `handoff` is provided under `skills/handoff/`, exposing instructions, operational rules, CLI references, workflow patterns, and coordination/worker guides to AI coding assistants:

- **Claude Code**: Discovered via `~/.claude/skills/handoff` or workspace `.claude/skills/handoff`.
- **Antigravity (`agy`)**: Discovered via `~/.gemini/config/skills/handoff` or workspace `.agents/skills/handoff`.
- **Codex**: Discovered via `~/.codex/skills/handoff` or workspace `.codex/skills/handoff`, with UI metadata in `agents/openai.yaml`.
- **Gemini CLI**: Discovered via workspace `.agents/skills/handoff` (the same link as Antigravity), or link it into `~/.gemini/skills/handoff`.

Run `skills/handoff/scripts/check_handoff.sh` to verify your environment, agent CLI installations, and dashboard status.

## Repository layout

```text
handoff_app/           Python application modules (CLI, agents, supervisor, dashboard)
schemas/               Structured lead and worker output contracts
web/                   Dashboard HTML and static assets
tests/                 Unit and integration tests
skills/handoff/        Shared agent skill and reference guides
tasks/                 Implementation notes and planned work
handoff.py             CLI launcher, used by the handoff shell function
webui.py               Dashboard launcher
ezsh-handoff.sh        zsh integration
```

The `.agents/`, `.claude/`, and `.codex/` skill links point to `skills/handoff/`.
Generated run data lives in ignored `runs/` and `.handoff/` directories.

Run the test suite from the repository root with `python3 -m pytest tests` if pytest is installed. Without pytest, run `python3 -m unittest discover -s tests` for the unittest cases, then run the standalone checks:

```sh
python3 tests/test_activity.py
python3 tests/test_isolation.py
python3 tests/test_process_runner.py
python3 tests/test_run_control.py
python3 tests/test_supervisor_e2e.py
```
The script entry points also work from other directories: `python3 /path/to/handoff/handoff.py --help`.


### Antigravity adapter compatibility

The stream-input adapter is verified with `agy 1.2.15`. It sends one NDJSON
`{"event":"user","message":{"content":"..."}}` record through stdin with
`--input-format stream-json --output-format stream-json`, without a print flag.
Before planning, Handoff checks that the installed CLI advertises the required
streaming and structured-output options. This capability check does not prove
protocol compatibility for every other version. To test a replacement CLI:

```sh
HANDOFF_TEST_AGY_LIVE=1 python3 -m unittest discover -s tests -p test_agy_adapter.py
```

This opt-in test uses the installed CLI and account and makes one model request.
Set `HANDOFF_TEST_AGY_MODEL` to override its `gemini-3.8-flash-low` model.
Nonzero CLI exits include a redacted stderr excerpt in worker and top-level run
errors; the complete stderr file remains available beside the event log.

### Gemini CLI adapter

Written against `gemini 0.71.1`. Every call is
`gemini -p "" -m MODEL -o stream-json --skip-trust --approval-mode MODE ...` with the
prompt on stdin: gemini prepends stdin to the empty `-p` text, so the task is not in
the process list. `--skip-trust` is needed because headless gemini exits in an
untrusted folder and handoff worktrees are new folders; it also makes gemini load
that folder's `.gemini/settings.json` and `.env` into its own environment, and its
shell commands inherit them, past handoff's credential filter. So in a run where any
role is Gemini, handoff does not copy the project `.env` into worker worktrees. If
that `.env` sets `GOOGLE_CLOUD_PROJECT` or `GOOGLE_CLOUD_LOCATION` (and the
environment and `--gemini-project`/`--gemini-location` do not), handoff reads only
those two values and passes them as if given with the flags. If it sets
`GOOGLE_API_KEY` or `GEMINI_API_KEY` that the environment does not, the run refuses
to start: export the key, move it to `~/.gemini/.env`, or pass `--copy-env` to copy
`.env` into the worktrees anyway. Remaining exposure: a Gemini lead plans in the
workspace itself and loads that `.env` there (a lead reads files, but it is told to
plan only and runs read-only); a `.env` that is not git-ignored is part of the
snapshot every worktree is made from; and walking up from a worktree, gemini still
finds `~/.gemini/.env` and `~/.env`, which are the user's own files. Handoff never passes gemini's own
`-w/--worktree`. Resume uses `--resume SESSION_ID` from the `init` event, in the same
directory. Gemini has no structured-output flag, so the schema is appended to the
prompt and handoff takes the JSON object from the final assistant text (after the
last tool call) and validates it against the schema. Token totals come from the
`result` event's `stats`; gemini reports no cost.

Auth comes from `~/.gemini/settings.json` (`security.auth.selectedType`). With
`vertex-ai`, gemini needs `GOOGLE_CLOUD_PROJECT` and `GOOGLE_CLOUD_LOCATION` (or
`GOOGLE_API_KEY` for Vertex express mode), from the environment or from the first
`.env` file gemini finds (`.gemini/.env` or `.env` walking up from the workspace, then
`~/.gemini/.env`, then `~/.env`). Handoff checks this before planning and names the
missing variables without printing values. `--gemini-project ID` and
`--gemini-location REGION` set the two variables for gemini subprocesses only.
Passing any `--policy` makes gemini skip `~/.gemini/policies`, so put user rules you
need into `--gemini-policy`.
