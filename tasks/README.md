# Handoff project notes

These notes describe the `review-improvements` worktree, not the older Python files at the project root.

- [Current implementation](current-implementation.md): how a run starts, stores data, isolates edits, and ends.
- [Next work](next-work.md): prioritized tasks, acceptance checks, and known limits.

The implementation is in `../review-improvements/` on branch `review-improvements` at commit `93fb84d`. Its Git repository lives in `../.review-repo/`. The root `handoff.py` and the shell function that points to it still use the older implementation. The new worktree has not been tested with live Codex, Antigravity, or Claude CLI runs.

To run the worktree's checks:

```sh
cd review-improvements
python3 tests/test_process_runner.py
python3 tests/test_isolation.py
python3 tests/test_supervisor_e2e.py
python3 tests/test_run_control.py
```

On this machine, set `PYTHONPYCACHEPREFIX=/private/tmp/orch_poc-pycache` for these commands because the default Python cache location is restricted.
