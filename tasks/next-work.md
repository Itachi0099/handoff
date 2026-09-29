# Next work

Pick up work in `review-improvements/`. Keep the original project-root files untouched until the new version has passed real CLI tests and an adoption decision is made.

## 1. Prove real CLI compatibility

Run a small task through each CLI intended for use as lead and worker. Verify planning schema output, event parsing, worker permissions, timeouts, and fresh review from the integration worktree. Test both Git and non-Git workspaces. Record CLI versions and the resulting run directories. The existing tests stub the agent CLIs, so this is the main release gate.

Done when at least the intended default `testing` and `live` combinations complete planning, worker execution, review, `diff`, and `apply --dry-run` with expected artifacts and no unexplained state.

## 2. Audit process recovery and apply safety

Review `run_control.py` for PID or process-group ID reuse and the `cancel --force` behavior when a heartbeat is stale but the owner is still alive. Check that an old owner cannot overwrite a terminal state after a force cleanup. Exercise interrupted worktree setup, merge, review, and patch application. Add tests for these cases before changing recovery behavior.

Done when cancellation and crash cleanup neither leave agent processes running nor signal an unrelated process, and terminal state cannot be overwritten by a late writer.

## 3. Add resumable run steps

Turn the long supervisor flow into explicit steps such as snapshot, plan, prepare, work, integrate, verify, review, and apply. Give each step declared inputs, outputs, and a completion marker. Append transition events to a run journal and rebuild `state.json` from that journal. Add retry and review-only commands that skip completed steps. Decide how to invalidate downstream steps when an upstream artifact changes.

Done when a process can be killed after each step and restarted without repeating completed work or corrupting state, and a failed worker or review can be retried independently.

## 4. Separate task outcome from process lifecycle

Add mechanical verification before lead review. Treat model-proposed shell commands as untrusted input and decide when they require user selection or a constrained command policy. Have review return structured verdicts per success criterion. Store lifecycle (`running`, `finished`, `failed`, `cancelled`) separately from outcome (`verified`, `reviewed_pass`, `reviewed_fail`, `unverified`).

Done when a run that finishes but fails checks is clearly distinct from a run whose process failed.

## 5. Refactor agent adapters

Give Codex, Antigravity, and Claude separate adapters for capabilities, policy-to-flag mapping, command construction, event normalization, and final-result extraction. Store normalized events as they arrive so the dashboard does not reparse three raw formats on each snapshot. Add recorded event fixtures and a built-in fake adapter for integration tests.

Done when command and event contracts are tested without monkeypatching `agent_cli.run`, and a CLI format change is confined to one adapter.

## 6. Finish the review and adoption workflow

Add dashboard controls for viewing a per-worker or combined diff, dry-run apply, apply, discard, and cancel. Show integration conflicts, excluded workers, pending changes, and `needs_resolution` clearly. Then choose how to make the new worktree the active app: the current `ezsh-handoff.sh` still points to the older root `handoff.py`.

Done when users can complete the full inspect/apply/discard workflow from the chosen interface and the shell entry point invokes the tested code.

## Later architecture choices

- Move run artifacts out of the workspace and replace registry-plus-scan discovery with an index. Keep file artifacts even if an index uses SQLite.
- Consider one local daemon only when automatic restart recovery, global concurrency limits, or live push updates justify its lifecycle cost.
- Consolidate lead/leader/coordinator and worker/follower names through one typed config resolver. Remove legacy state aliases after a migration plan.
- Relax the exact-N assignment rule only alongside UI and state changes that distinguish requested maximum workers from actual assignments. Add dependency edges only if real tasks require them.
