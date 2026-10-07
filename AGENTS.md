# Project instructions

<!-- handoff:workflow:start -->
## Handoff workflow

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
- Without a host callback, record the run and return control; inspect it on the
  next user request. Do not promise an automatic follow-up.
- Workers wait for their own commands to finish before validation and returning
  structured results. Never leave required work unfinished in the background.
- After completion, inspect the final review and diff, dry-run apply, and apply
  according to the user's existing authorization. Preserve explicit agent/model
  choices and sequential execution requirements.
<!-- handoff:workflow:end -->
