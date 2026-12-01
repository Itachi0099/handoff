# Next work

Work in this repository's `handoff_app/`, `web/`, and `tests/` directories. The root launchers and shell function already invoke this application.

## 1. Prove live CLI compatibility

Run a small task through each intended lead/worker combination. Check schema output, stdin prompt transport, event parsing, permissions, deadlines, verification, and fresh review. Exercise Git and non-Git workspaces. Record CLI versions and run directories.

Done when planning, worker execution, review, diff inspection, and dry-run apply succeed with expected artifacts. Fake-agent tests do not establish model-backed compatibility.

## 2. Add resumable steps

Build restart and retry behavior on the existing step journal. Declare inputs, outputs, and completion markers; define downstream invalidation when inputs change. Support retrying a failed worker or review without repeating completed work.

Done when interruption after each step can be recovered without duplicate work or corrupted state.

## 3. Separate task outcome from lifecycle

Mechanical worker/integration verification exists. Add structured review verdicts per success criterion and distinguish lifecycle completion from verified task outcome. Define the policy for selecting model-proposed verification commands before accepting such commands automatically.

Done when a finished process with failed criteria is clearly different from a process failure.

## 4. Refactor agent adapters

Separate capabilities, policy-to-flag mapping, command construction, event normalization, and result extraction by CLI. Save normalized events as they arrive. Add recorded fixtures and a built-in fake adapter.

Done when a CLI format change is confined to one adapter and dashboard snapshots do not reparse three raw formats.

## Later architecture choices

- Replace registry-plus-scan discovery with an index if the short discovery cache proves insufficient. Retain inspectable file artifacts.
- Add a local daemon only if restart recovery or global concurrency limits justify it.
- Consolidate lead/leader/coordinator and worker/follower configuration aliases.
- Add dependency-aware assignments only alongside state and UI support for requested versus actual worker counts.
