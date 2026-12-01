# Response to the AuthScale CLI failure report

Reviewed 2026-10-03. Original report:
`/Users/neohbz/Workspace/authscale/new_infra/handoff-cli-error-report.md`.
The paused AuthScale rewrite and its two terminal runs were left untouched.

## Implemented

- Antigravity uses `--input-format stream-json --output-format stream-json`,
  without a print flag. Stdin is one `event: user` record with `message.content`.
  This matches Google's [headless CLI documentation](https://www.antigravity.google/docs/cli/headless/).
  Empty `--print=` with text stdin was tested and rejected by the installed CLI.
- Before planning, an Antigravity capability preflight rejects CLIs that do not
  advertise the required streaming, schema, mode, and sandbox options. This is
  a capability check, not a guarantee that every version has compatible framing.
- Nonzero process errors include a redacted stderr excerpt and full log paths.
  Worker errors are copied into run status; partial failures, conflicts, and
  integration verification failures populate the top-level error.
- If every worker fails, the run ends as `failed`, reports zero successful workers
  and no integrated implementation, saves the aggregate and final explanation,
  and skips integration verification and paid lead review. Failed worktrees are
  retained for inspection.
- Repaired `~/.local/bin/handoff` to point to this checkout's `handoff.py` and
  replaced stale schema links in the local Handoff skill and coordinator guide.

## Verification

- Installed `agy`: 1.2.15; model: `gemini-3.8-flash-low`; effort: low.
- A real single-turn call returned the exact stdin marker `HANDOFF_STDIN_7d941`
  and all five worker-schema fields with the expected types and values.
- Two real workers ran concurrently in separate disposable Git worktrees,
  wrote `worker-01.txt` and `worker-02.txt`, and were both recorded completed.
  The supervisor's worker capture and isolation integration functions produced
  a 290-byte patch: two files, two insertions. Both integrated contents were checked.
  This exercises worker execution and merging, not a fresh paid leader planning/review run.
- Smoke artifacts are retained at
  `/var/folders/n1/g5x6s85n48z2bnj2lxz383600000gn/T/handoff-agy-parallel-y11dijjz`.
- `python3 -m unittest discover -s tests -q`: 144 tests, OK, one live test skipped.
- `HANDOFF_TEST_AGY_LIVE=1 python3 -m unittest discover -s tests -p test_agy_adapter.py -q`:
  five tests, OK, including the real CLI call.
- The repaired installed `handoff --help` succeeds.

## Recommended follow-up fixes

1. Expose an explicit `--setup-cmd` and setup timeout. Persist them in state,
   run setup in every worker worktree and again in the integration tree before
   verification, and keep bootstrap logs separate from test failures. The
   existing `isolation.add_worktree(setup=...)` hook only handles workers and is
   currently unused by normal launches. Do not add an undocumented flag to runbooks.

   For AuthScale, the source files indicate this bootstrap candidate, run from
   each worktree root:

   ```sh
   (cd backend && bun install --frozen-lockfile && DATABASE_URL='postgresql://test:test@127.0.0.1:1/test' bunx prisma generate)
   ```

   This command is a proposal, not a tested fix in AuthScale. Client generation
   should use dummy configuration; tests that actually connect need a disposable
   test database. Do not run migrations against a production database. Root
   `package.json` has no test script, so use an explicit verification command for
   backend and daemon rather than relying on root autodetection.

2. Add explicit copy-path configuration and stop implicitly copying root `.env`
   in `prepare_isolation`. Generate test configuration from a committed template
   or the setup command instead. Setup currently inherits the environment through
   `process_runner`; apply the same credential filtering used by verification.

3. Keep executable checks in supervisor verification, which already runs outside
   the read-only lead sandbox. Prepare writable temporary and cache directories
   there for Go (`TMPDIR`, `GOCACHE`, and `GOMODCACHE`). Have the read-only reviewer
   consume saved verification results. If the reviewer needs to rerun commands,
   provide a separate controlled verification step; merely setting a path that
   the sandbox cannot write does not fix the reported failure.

4. Add a version compatibility matrix and run the opt-in real CLI test for each
   supported version. The current help-based preflight catches missing features
   but cannot detect a future protocol change that retains the same flags.

5. Add a durable installer/update check for the executable link. The repair in
   this session fixes this machine; moving or removing the checkout can break
   that link again. The project's packaged console entry point is an alternative.
