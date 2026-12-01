"""Run with: python3 tests/test_process_runner.py"""

import json
from pathlib import Path
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from handoff_app import process_runner  # noqa: E402


def test_stream_and_cap(tmp):
    out, err = tmp / "out.jsonl", tmp / "err.txt"
    lines = []
    old_cap = process_runner.MAX_LOG_BYTES
    process_runner.MAX_LOG_BYTES = 12
    try:
        code = process_runner.run(
            [sys.executable, "-c", "print('first'); print('final')"], tmp, None,
            out, err, lines.append, timeout=5)
    finally:
        process_runner.MAX_LOG_BYTES = old_cap
    assert code == 0 and lines == ["first", "final"]
    assert out.stat().st_size == 12
    assert json.loads((tmp / "out.process.json").read_text())["returncode"] == 0


def test_timeout(tmp):
    out, err = tmp / "slow.jsonl", tmp / "slow.err"
    started = time.monotonic()
    try:
        process_runner.run([sys.executable, "-c", "import time; time.sleep(30)"], tmp,
                           None, out, err, lambda line: None, timeout=0.2)
    except TimeoutError:
        pass
    else:
        raise AssertionError("expected timeout")
    assert time.monotonic() - started < 5
    assert json.loads((tmp / "slow.process.json").read_text())["status"] == "timed out"


def test_cancel(tmp):
    marker = tmp / "cancel.requested"
    marker.write_text("cancel\n")
    try:
        process_runner.run([sys.executable, "-c", "import time; time.sleep(30)"], tmp,
                           None, tmp / "cancel.jsonl", tmp / "cancel.err", lambda line: None,
                           timeout=5, cancel_path=marker)
    except process_runner.CancelledError:
        pass
    else:
        raise AssertionError("expected cancellation")


def test_background_child_does_not_hold_pipe_open(tmp):
    lines = []
    started = time.monotonic()
    code = process_runner.run(
        [sys.executable, "-c", "import subprocess; subprocess.Popen(['sleep', '30']); print('done')"],
        tmp, None, tmp / "child.jsonl", tmp / "child.err", lines.append, timeout=10)
    assert code == 0 and lines == ["done"]
    assert time.monotonic() - started < 7


if __name__ == "__main__":
    for test in (test_stream_and_cap, test_timeout, test_cancel,
                 test_background_child_does_not_hold_pipe_open):
        with tempfile.TemporaryDirectory() as directory:
            test(Path(directory))
            print("ok  ", test.__name__)
