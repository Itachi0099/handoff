# CLI agent handoff

The lead makes one plan with independent assignments and exits. A detached Python supervisor launches 1–4 worker CLI processes, waits for all of them locally, integrates their changes, and starts a fresh lead review. No lead model request runs while workers are active. Choose Codex, Antigravity (`agy`), or Claude Code for either role. Each run uses the selected workspace and stores handoff files in its `.handoff/<environment>/runs/` directory.

Choose one profile from `environments.json` when starting a run (defaults to `testing`):

| Environment | Default leader | Default followers |
| --- | --- | --- |
| `testing` | GPT-6 Luna, low effort | Gemini 3.8 Flash, low |
| `live` | GPT-6 Sol, medium effort | Gemini 3.8 Flash, low |

Prerequisites: authenticated CLIs for the agents you choose on `PATH`, with access to their selected models. Antigravity followers use `--mode accept-edits --sandbox --dangerously-skip-permissions`. Codex followers use its `workspace-write` sandbox with approval prompts disabled. Claude followers use `acceptEdits` with permission prompts denied; tool calls that need approval may fail. These modes do not guarantee a whole-process workspace jail, so use trusted tasks and review your agent settings.

Agent subprocesses omit inherited environment variables with credential-like names unless they are authentication variables for that CLI (`OPENAI_API_KEY` for Codex, `GOOGLE_API_KEY` or `GEMINI_API_KEY` for Antigravity, `ANTHROPIC_API_KEY` for Claude). Set `HANDOFF_PASSTHROUGH_ENV=NAME,OTHER_NAME` to pass additional variables a task needs. Known inherited credential values are redacted from stored agent output, and event logs are created with owner-only permissions. Redaction of saved logs cannot hide a credential from an agent that can read it through its tools; pass only credentials that agent needs.

## Use from any directory

`~/.ezsh/codex-antigravity` is a symlink to this project. `~/.ezsh/load.sh` sources `ezsh-handoff.sh` through that link, defining the `handoff` shell function. Open a new zsh session or reload it once with `source ~/.ezsh/load.sh`.

Run `handoff` with no arguments for guided setup. It shows which of Codex, Antigravity, and Claude Code are installed; asks for an environment, lead agent, worker agent, their models and reasoning effort, the number of parallel workers (1–4), and the task; then shows a summary before starting. Completed choices appear in each following prompt's header, so they remain visible while you make the next choice. Gum provides the menus when installed. Without Gum, the same flow uses numbered terminal prompts. Escape, `q` in the numbered prompts, or declining the final summary exits without starting a run. The no-argument wizard needs an interactive terminal and uses the current directory as its workspace.

```sh
cd /path/to/your/project
handoff
```

Change to the project you want the agents to work on, choose an environment, and give the full task in quotes. `start` begins orchestration immediately and prints an absolute run directory after the coordinator has planned the work:

```sh
cd /path/to/your/project
handoff start "Find the squares of 7 and 11. Assign one number to each worker and combine the answers." --env testing --workers 2
```

For live work:

```sh
handoff start "Your task here" --env live --workers 3
```

Choose agents and models interactively before the run starts:

```sh
handoff start "Your task here" --env testing --workers 2 --select
```

Or specify them directly:

```sh
handoff start "Your task here" --env testing --workers 2 \
  --lead claude --lead-model opus \
  --worker-agent codex --worker-model gpt-6-luna --worker-effort low
```

`--lead`/`--leader` and `--worker-agent`/`--follower` are interchangeable spellings. `--parallel` is an alias for `--workers`. The model and effort flags have corresponding lead/leader and worker/follower aliases. Effort flags override each CLI's reasoning effort when supported; `default` uses the CLI default. If omitted for a custom agent, that CLI chooses its default. Omitted agents and models use the environment profile. Changing an agent usually requires selecting its model. Inspect available choices without starting a run:

```sh
handoff models codex
handoff models agy
handoff models claude
```

Model lists are cached under `${XDG_CACHE_HOME:-~/.cache}/handoff/`. Each lookup checks the CLI's resolved binary path and `--version`; a new binary version automatically refreshes its list. Codex's list also refreshes when its `models_cache.json` changes. Claude Code has no noninteractive model listing command; the picker reads aliases from `claude --help` and accepts a full model ID typed manually. Available models may vary by account and change over time. To force rediscovery or clear a stale list:

```sh
handoff models agy --refresh
handoff cache clear agy  # or omit the agent to clear all model lists
```

The dashboard model API also accepts `refresh=1` for forced rediscovery.

You can also target another project without changing directories: `handoff start "Your task" --env testing --workspace /path/to/project`.

Use the printed path to check progress and read the final answer. Replace `RUN_ID` below with the ID printed by `start`:

```sh
handoff status /path/to/your/project/.handoff/testing/runs/RUN_ID
cat /path/to/your/project/.handoff/testing/runs/RUN_ID/final.txt
```

`handoff start` launches the local dashboard on port 8765 if it is not already running. You can also start it separately from any directory:

```sh
handoff ui
```

Visit `http://127.0.0.1:8765`. The dashboard reads registered runs and older `.handoff` runs under `~/Workspace` (up to two project folders deep). Select **New chat** to choose a workspace, lead and worker agents, their models and efforts, and 1–4 parallel workers. The form shows installed CLIs and discovers models through each CLI; it also accepts a model ID typed directly. **Start handoff** launches the same `handoff start` flow as the terminal and immediately creates a run in the selected workspace. The sequence shows the lead planning step, separate worker tiles, and the lead review. Each tile opens activity scoped to that agent. The dashboard receives file changes over a live event stream, and the chat list refreshes every five seconds.

Use `handoff ui --port 9000` to choose another port for manual startup. The server binds to `127.0.0.1`; opening the page or creating a run from the web form does not happen as part of installation. If automatic startup fails, see `~/.local/state/codex-antigravity/dashboard.log`.

The default is three workers; `--workers` accepts 1–4. For edits to one feature or file set, start with one worker. By default, each worker runs in a separate Git worktree made from a snapshot of the selected workspace, including uncommitted and untracked files that Git does not ignore. For a directory without Git, the app makes a temporary shadow repository. Workers' commits are merged into an integration worktree in worker-number order. A conflicting worker is skipped and reported; later workers are still considered. The original workspace is not changed until `handoff apply` is run. Use `--in-place` to run all workers directly in the workspace instead.

Worktrees are stored under `~/.local/state/codex-antigravity/worktrees/<run-id>/` by default. A profile can set `worktree_copy` to a list of ignored relative paths needed by workers, and `worktree_setup` to a shell command run in each worktree before work starts. A setup command uses the same bounded, cancellable process runner as an agent; `setup_timeout_seconds` defaults to 900. Treat copied secrets and setup commands accordingly. The snapshot does not modify the user's Git index or branch, but adds `.handoff/` and `.handoff-review/` to the repository's local Git exclude file. Each environment also sets planning, worker, and review timeouts in seconds.

`completed` in `state.json` means all workers and final review finished without a worker or integration error. It does not certify that the task succeeded. `completed_with_errors` means review finished but a worker failed or an integration conflict occurred. `failed` means planning, integration, or review failed; `cancelled` means a cancellation request stopped the run. Worktrees remain available for inspection after failure or cancellation.

Inspect and apply an isolated run with:

```sh
handoff status /path/to/run
handoff diff /path/to/run --stat
handoff diff /path/to/run --worker 01
handoff apply /path/to/run --dry-run
handoff apply /path/to/run
```

`handoff discard /path/to/run` removes a finished run's worktrees and branches without applying its patch. `handoff cancel /path/to/run` requests cancellation of an active run; active agent process groups are stopped. If the supervisor died, `cancel` kills recorded orphan agent groups and marks the run failed, making `discard` available. A stale or unknown supervisor requires `cancel --force`. `apply` cleans up worktrees after a clean application unless `--keep` is specified. A three-way apply can leave conflicts in the user's Git index and records `needs_resolution` in run state. The final patch is retained in the run directory.

For Git projects, add `.handoff/` to that project's `.gitignore` if you do not want run logs to appear as untracked files.

The supervisor writes:

```text
<project>/.handoff/<environment>/runs/<run-id>/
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
  resume.jsonl
  final.patch
  final.txt
```

Workers receive `worker.schema.json` through their structured output option and emit JSON events. The supervisor records events as they arrive and reads the final structured result. Failed workers remain in the aggregate with an error. The final review is a new read-only lead invocation in the integration worktree, with a local copy of the plan and aggregate for inspection. The event file retains the name `resume.jsonl` for compatibility. A small run index is stored at `~/.local/state/codex-antigravity/runs.jsonl` so the dashboard can find runs from different projects.

This is an external CLI handoff. It does not yet implement retries or resuming work after a supervisor crash; a dead run can be cleaned up as described above. The owner records its PID and heartbeat in `supervisor.json`, and each agent records its process group in a `.process.json` file. CLI output and error logs are capped at 32 MiB per stream; agent processes have per-step deadlines. The dashboard displays the proposed result but does not provide apply, discard, or cancel controls; use the CLI commands above.

The new three-agent adapters have not been exercised with a fresh model run. Repeated leader context can be expensive, so compare total cost and quality against a single leader run before using this for routine tasks.
