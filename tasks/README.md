# Handoff project notes

These notes describe the application in this repository's `handoff_app/` directory. The root `handoff.py` and `webui.py` are compatibility launchers; the shell function uses the root launcher.

- [Current implementation](current-implementation.md): lifecycle, storage, isolation, verification, and dashboard behavior.
- [Next work](next-work.md): remaining compatibility and architecture work.
- [October 1 audit](audit-2026-10-01.md): findings and their fixes.
- [Background workflow](background-workflow.md): Python-owned waiting, completion callbacks, and persistent agent instructions.

Run checks from the repository root:

```sh
python3 -m unittest discover -s tests
python3 tests/test_activity.py
python3 tests/test_isolation.py
python3 tests/test_process_runner.py
python3 tests/test_run_control.py
python3 tests/test_supervisor_e2e.py
```

CI runs these checks on Python 3.9 and 3.13 and checks the installed CLI entry points. Tests use fake agent responses; fresh model runs remain necessary to establish live CLI compatibility.
