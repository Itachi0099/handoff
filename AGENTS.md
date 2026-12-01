# Project instructions

<!-- handoff:workflow:start -->
## Handoff workflow

- Only trigger or launch handoff when the user explicitly requests the `handoff` CLI
  or tool (e.g. `handoff`, `handoff start`, or explicit request for the handoff CLI).
  Do not trigger handoff solely based on conversational use of the verb "handoff"
  or "delegate".
- NEVER trigger handoff, background runners, or detached workflows based on heuristics,
  benchmarks, long task durations (e.g. tasks taking >60 seconds), builds, or deployments.
  All tasks run directly in the active session unless the user explicitly requests handoff.
- Do not construct detached command runners or custom background scripts to bypass
  this restriction; background delegation is strictly manual-trigger only.
- Before launching, use `handoff workflow` to refresh this block in the applicable
  project agent file. Preserve unrelated instructions; replace only this block.
- Launch handoff once and record the run ID. The Python supervisor owns waiting,
  integration, verification and lead review.
- Do not loop over status, worker logs, download sizes, sleep/check calls or short
  tool waits. Check status when the user asks, or inspect results after completion.
- Use `handoff start ... --on-complete '["/path/to/notifier"]'` when the host has
  a supported notification/resume command. It receives completion JSON on stdin.
  The callback is opt-in; a detached run does not automatically resume this chat.
- For scripts and sequential stages, call `handoff wait RUN_ID` once. Waiting and
  state checks belong in Python, not in repeated model turns. If a tool yields,
  use completion events or its longest practical wait; do not add a status loop.
- In Claude Code, run `handoff wait RUN_ID --format text` once as a background
  command. Its one completion notice carries the compact summary. For one notice
  per worker, monitor `handoff wait RUN_ID --events --format text` instead.
- After completion, resume from `handoff summary RUN_ID`, not from worker logs.
- Without a host callback, record the run and return control; inspect it on the
  next user request. Do not promise an automatic follow-up.
- Workers wait for their own commands to finish before validation and returning
  structured results. Never leave required work unfinished in the background.
- After completion, inspect the final review and diff, dry-run apply, and apply
  according to the user's existing authorization. Preserve explicit agent/model
  choices and sequential execution requirements.
<!-- handoff:workflow:end -->

## Agents

Handoff drives four CLIs: `codex`, `agy` (Antigravity), `claude` and `gemini` (Gemini CLI).
Each has its argv, environment filter and result parsing in `handoff_app/agent_cli.py`;
a new agent also needs `AGENTS`, the wizard names, the dashboard picker and icon, and a
fake-binary test (see `tests/test_gemini_adapter.py`). No test may call a real agent CLI.
