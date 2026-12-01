# Learnings integration

Ideas taken from five reference orchestrators and built into handoff, in the owner's priority
order. Target flow: Claude plans, Antigravity (`agy`) builds with no prompts, Claude reviews the
diff and applies it to a local branch.

## Architecture map (before this work)

```text
handoff start ──► agent_cli.run(leader, read-only)  ──► plan.json      (handoff.start)
      │            spawns detached `handoff supervise` and, with --on-complete, `handoff wait`
      ▼
supervise ──► isolation.prepare_base + add_worktree ×N            (handoff._supervise)
          ──► ThreadPool: run_worker ×N ──► agent_cli.run(follower) in its worktree
          │                             ──► verifier.run_verification (exit code recorded)
          │                             ──► isolation.commit_worker + export_patch
          ──► integrate_changes ──► isolation.integrate (merge --no-ff, optional AI resolver)
          ──► verifier on the integration worktree ──► verification.json
          ──► agent_cli.run(leader, role=review) ──► final.txt (free text)
          ──► state.json terminal ──► completion.record ──► completion.json
handoff wait     polls state.json every 10 s in Python, prints one JSON event, runs callback
handoff apply    isolation.apply_patch(final.patch) onto the user's tree (clean, then 3-way)
worker_retry     retry/resume one worker, then finalize_run (a copy of the supervisor tail)
webui            stdlib HTTP server on 127.0.0.1, Host check, SSE snapshot stream, actions
journal          append-only journal.jsonl of step boundaries
run_control      owner lock, supervisor.json heartbeat, cancel flag, orphan killing
```

State lives in `<workspace>/.handoff/runs/<id>/`. `state.json` is the source of truth and is
written under an owner lock by `handoff.save`.

## What is taken, from where, and why

### Augani_agent-orchestrator (MIT)

- Taken: coordinator-replay cost model. A long-lived coordinator woken repeatedly is the dominant
  cost, so the leader should wait once and resume from a compact checkpoint. Becomes
  `handoff summary` and the `summary` block in `completion.json`.
- Taken: desktop notifications for completion and failure, passing text to `osascript` as argv
  (never interpolated into AppleScript) and carrying no task or repository content.
  Reimplemented, not copied.
- Taken: per-run path allow/deny rules and a changed-file limit checked after the worker exits.
- Taken: an Antigravity profile without `--dangerously-skip-permissions`, with permission rules
  supplied through settings instead.
- Rejected: plans, checklist items, executor pools and Terra fallback. Handoff already has one plan
  per run, and pool routing adds state the owner's flow does not need.
- Rejected for now: the worker question channel (priority 5).

### andyyaro_orkestra (Apache-2.0)

- Taken: "intelligence proposes, determinism disposes". The supervisor's own verify exit codes are
  the truth; a worker's claim has no effect. Handoff already did this for one command; this work
  adds several commands, each with its own recorded exit code.
- Taken: an independent reviewer that can differ from the implementer, with an opt-in rule that
  refuses a run whose reviewer is the worker agent.
- Taken: a structured review verdict (`approve` or `request_changes`, findings, required changes).
- Taken: a bounded repair loop. Verification failure repairs in the same workspace with the failing
  output fenced as data, not instructions. Review "request changes" hands the required changes back.
- Rejected: SQLite state, capability probes, token ledger and DAG scheduling. Handoff's JSON files
  and fixed plan-then-workers shape are simpler and already tested.

### open-mercato_cezar (MIT)

- Taken: check steps with a bounded `onFail` retry, and feeding the failing output into the retried
  agent's prompt. Same mechanism as Orkestra, so implemented once.
- Taken: show reported token usage and reported cost only when a CLI reports it. Missing usage is
  "unavailable", never zero.
- Rejected: YAML workflows, variants x2/x3, webhooks (priority 5; `--on-complete` already runs any
  notifier command).

### OrchestratorInc_agent-orchestrator (Apache-2.0)

- Taken: a board whose lanes come from derived status, with "Needs you" on top. Lanes here:
  Needs you, Working, Done.
- Rejected: PR, CI and merge lanes. Handoff ends at a local patch, not a pull request.

### harun-yardimci_agentflow (Apache-2.0)

- Looked at the pipeline board idea only. Nothing separate taken; the board above covers it.
- Rejected: React, MCP server, Slack and Telegram. They need a build step or new dependencies.

## Checklist

### 0. Baseline

- [x] Tests pass explicit model IDs and stub the `agy --help` preflight, so they never call the
      installed CLI (`agy models` exits 1 on this machine and broke 6 cases before this work).

### 1. Notify the orchestrator instead of having it watch (priority 1)

- [x] `completion.summary(run)`: status, per-worker result, diffstat, verify, review verdict, scope,
      repair rounds, patch path, next commands. Small enough to read in one go.
- [x] `completion.json` carries the summary; `handoff wait` prints it.
- [x] `handoff summary [RUN] [--json]`: the compact checkpoint a leader resumes from.
- [x] `handoff wait --format text` for a host that reads command output.
- [x] Per-worker completion events in `progress.jsonl`, written for first runs and retries.
- [x] `handoff wait --events`: one line per worker completion, then the final event.
- [x] Built-in desktop notifier (`--notify`, or `HANDOFF_NOTIFY=1`): osascript, terminal-notifier
      or notify-send if present, best effort, no new dependency, once per completion.
- [x] Claude Code host pattern documented in `skills/handoff/SKILL.md` and `README.md`.
- [x] Tests added and passing.

### 2. Web UI revamp (priority 2)

- [x] Server derives a lane per run (`needs_you`, `working`, `done`) with a reason.
- [x] Board view with "Needs you" on top, reachable from the sidebar.
- [x] Run view shows gates: verify commands and exit codes, review verdict, scope result, repair
      rounds, diffstat, path to `final.patch`. Scope and repair tiles fill in once features 3 and 4
      write those fields.
- [x] Worker tiles show files changed, diffstat, verify exit code, tokens, reported cost.
- [x] Apply, dry-run, discard, cancel and retry controls kept.
- [x] Still bound to 127.0.0.1 with the Host check; light and dark both styled.
- [x] Tests added and passing.

### 3. Stronger gates (priority 3)

- [x] `--verify-cmd` repeatable; each command's exit code recorded; all must pass.
- [x] A user-supplied verify command runs through `/bin/sh -c`, so the README's
      `cd backend && bun test` example works (it could not under `shlex.split`).
- [x] `--reviewer`, `--reviewer-model`, `--reviewer-effort`; `--independent-review` refuses a
      reviewer that is the worker agent.
- [x] Structured review verdict (`schemas/review.schema.json`), rendered into `final.txt`.
- [x] `--repair-rounds N` (0 to 3, default 0): worker-level repair on verify failure, run-level
      repair on integration verify failure or a "request changes" verdict.
- [x] Tests added and passing.

### 4. Safety for unattended workers (priority 4)

- [x] `--allow-path`, `--deny-path` (repeatable globs) and `--max-changed-files N`, checked per
      worker before integration and on any repair commit. Violators are excluded and reported.
- [x] `--agy-safe` drops `--dangerously-skip-permissions`; `--agy-settings PATH` passes
      `--settings PATH` so permission rules can be supplied.
- [x] Tests added and passing.
- [x] Dashboard new-run form gained a **Gates and safety** section for features 3 and 4,
      validated again on the server (`webui.gate_arguments`).

### 5. Lower priority (only if 1 to 4 are solid)

- [ ] Worker question channel.
- [ ] Token budget per agent.
- [ ] Webhook notifier.

Not started. Priorities 1 to 4 used this pass. A webhook can already be sent with `--on-complete`, which runs any argv with the completion JSON on stdin.

### Review fixes (after `4aa119b`)

Each item got a test that failed on the old code first, then the fix.

- [x] 1. Path limits match workspace-relative paths. A subfolder workspace (`repo/app`) with
      `--allow-path 'src/*'` no longer rejects everything, `--deny-path 'secrets/*'` catches
      `app/secrets/key`, and with any limit set a change outside the subfolder is a violation.
- [x] 2. The merge-conflict resolver gets the run's agent options (`--agy-safe`,
      `--agy-settings`, gemini safe/policy/project/location/sandbox) and runs read-only
      (role `resolver`, not `follower`). Both option tests now produce a real conflict.
- [x] 3. Untrusted text in prompts (check output, reviewer required changes, a retried
      worker's error and report) is fenced with per-call random-nonce markers; fence-like text
      inside is replaced. `wait --format text` / `summary` label agent-written lines untrusted.
- [x] 4. Each finish resets `repair`, `review`, `final`, `error` and `final.txt` first, so a
      retry after a repaired run, or a retry whose review raises, keeps no stale verdict.
      Found on the way: retry reloaded state after integration and dropped the new
      `changes` record; fixed in item 6's commit.
- [x] 5. A review without a `review.schema.json` verdict fails the run (dead free-text fallback
      removed). README status meanings, a "Behaviour changes" section, the `cli-reference.md`
      exit-code paragraph and SKILL say `request_changes` gives `completed_with_errors` and
      `handoff wait` exit 1.
- [x] 6. When no worker survives integration (scope or conflict), the run is `failed` and skips
      verify, review and repair, as for all workers failed.
- [x] 7. Globs without `/` match a name at any depth (`.env*` catches `config/.env`), a leading
      `./` is stripped, a trailing `/` means the directory. Rules documented in README, CLI
      help, `cli-reference.md` and SKILL.
- [x] 8. An unavailable summary prints `run <id> <status>: <error>. Details: handoff status <id>`
      instead of `run ? None`; the gates panel shows `resuming` as pending; tokens and cost
      include earlier reviews (`resume-N.jsonl`), run-level repair agents (`repairs/*/`) and
      worker repair rounds.
- [x] 9. A run where any role is Gemini does not copy the project `.env` into worktrees
      (`--copy-env` opts in). Only `GOOGLE_CLOUD_PROJECT`/`GOOGLE_CLOUD_LOCATION` are read from
      it; a `GOOGLE_API_KEY`/`GEMINI_API_KEY` found only there stops the launch with a fix.
- [x] 10. Covered by 2.
- [ ] Not done: the dashboard new-run form has no `--copy-env` switch.
- [ ] Not done: conflict-resolver token usage (logs under the worktree root) is not counted.
- [ ] Remaining Gemini exposure, documented: a Gemini lead plans in the workspace and loads its
      `.env`; a `.env` that is not git-ignored is in the snapshot every worktree is made from.

## Test log

| Change | Command | Time | Result |
| --- | --- | --- | --- |
| Baseline, before any change | `python3 -m unittest discover -s tests` | 30.4 s | 176 run, 1 error (import of `test_supervisor_e2e` calls `agy models`), 1 skipped |
| Baseline, before any change | `python3 tests/test_run_control.py` | 18.4 s | 5 FAIL, all `agy models` or a planning interrupt |
| After test fix | `python3 tests/test_run_control.py` | 3.8 s | all ok |
| After test fix | `python3 tests/test_supervisor_e2e.py` | 1.2 s | exit 0, workers 01-03 completed, 04 crashes by design |
| Feature 1 (completion) | `python3 -m unittest discover -s tests` | 29.5 s | 186 run, OK, 1 skipped |
| Feature 1 | 5 standalone scripts | 0.1 + 4.8 + 2.9 + 4.1 + 1.2 s | all exit 0 |
| Feature 2 (board, gates) | `python3 -m unittest discover -s tests` | 28.2 s | 193 run, OK, 1 skipped |
| Feature 2 | 5 standalone scripts | 0.1 + 4.2 + 2.9 + 3.8 + 1.0 s | all exit 0 |
| Feature 2 manual | dashboard on port 8799 against 61 existing runs, then stopped | ~3 s | `/` 200, lanes 56 done / 5 needs you, rebinding Host 403 |
| Feature 3 (gates) | `python3 -m unittest discover -s tests` | 29.7 s | 202 run, OK, 1 skipped |
| Feature 3 | 5 standalone scripts | 0.1 + 4.5 + 2.8 + 3.7 + 1.1 s | all exit 0 |
| Feature 4 (safety) | `python3 -m unittest discover -s tests` | 32.1 s | 212 run, OK, 1 skipped |
| Feature 4 | 5 standalone scripts | 0.1 + 4.7 + 2.9 + 3.8 + 1.1 s | all exit 0 |
| Review fixes, baseline at `4aa119b` | `python3 -m unittest discover -s tests` | 33.6 s | 245 run, OK, 1 skipped |
| Review fixes 1-9 | `python3 -m unittest discover -s tests` | 39.8 s | 266 run, OK, 1 skipped |
| Review fixes 1-9 | 5 standalone scripts | 0.1 + 4.5 + 2.8 + 3.5 + 1.2 s | all exit 0 |
| Review fixes manual | dashboard on port 8797 against 61 existing runs, then stopped | ~3 s | `/` 200, `/api/runs` 200, detail has `leader_usage.repair` |

## Second review findings, open (2026-12-01, not fixed; review of `28e053b..48ce951`)

Until 1 and 2 are fixed, do not use `gemini` as the reviewer. Claude or Codex as lead and reviewer is not affected by 1 and 2.

- [ ] 1. High. JSON extraction can flip a verdict: on a schema miss it tries nested objects and earlier turns (`agent_cli.py:226`, `:278-299`). Accept one top-level object from the final answer, else fail.
- [ ] 2. High. Gemini reviewer cannot see the diff, plan or worker results (policy denies shell, `.handoff-review/` is git-excluded, `diff.patch` is outside the workspace). Inline a capped, fenced diff, git log and plan summary into the review prompt.
- [ ] 3. Medium. A worker can commit `.gemini/settings.json` (maybe `.claude/settings.json`); read-only reviewer and resolver then run its hooks and MCP servers. Treat agent config dirs as path violations unless allowed.
- [ ] 4. Medium. Gemini expands `@path`, `@agent` and a leading `/` even inside fences. Escape `@`, never start a prompt with `/`; fence worker file contents in `conflict_resolver.py:165`.
- [ ] 5. Medium. Gemini auth preflight accepts a `.env` above the workspace, but only `workspace/.env` values reach workers (`agent_cli.py:194`, `handoff.py:225`).
- [ ] 6. Medium. Retry whose review fails ends `completed_with_errors`, supervised run ends `failed` (`worker_retry.py:315`).
- [ ] 7. Low. `--gemini-policy` also reaches lead, reviewer and resolver (`agent_cli.py:559`).
- [ ] 8. Low. An unneeded API key in the project `.env` blocks launch, and the message suggests exporting it, which switches gemini to express mode (`handoff.py:232`).
- [ ] 9. Low. A comma in `HOME`/`XDG_CACHE_HOME` splits `--policy` and silently drops the read-only policy.
- [ ] 10. Low. `secrets/` is anchored at the root, unlike `.gitignore`; case-sensitive deny lets `Secrets/x` through on macOS.
- [ ] 11. Low. No-survivor run shows `review: unknown` and labels handoff's own error as untrusted reviewer text (`completion.py:212`).
- [ ] 12. Low. On a gemini non-zero exit, the error in the stdout `result` event is lost.
- [ ] 13. Low. Dashboard form lacks `--copy-env`, `--gemini-project`, `--gemini-location`; resolver tokens not counted; resolver gets no `cancel_path`; README "Both were accepted" sentence sits above three items.
