"""Run a CLI in its own process group while streaming bounded logs."""

from __future__ import annotations

import json
import os
from pathlib import Path
import selectors
import signal
import subprocess
import time


MAX_LOG_BYTES = 32 * 1024 * 1024
MAX_LINE_BYTES = 4 * 1024 * 1024
# After the main process exits (or is stopped), keep reading this long for buffered output.
# Anything still holding the pipes after that (a background dev server, a setsid daemon)
# must not keep the run alive.
DRAIN_SECONDS = 2.0


class CancelledError(RuntimeError):
    pass


def signal_group(pgid, sig):
    try:
        os.killpg(pgid, sig)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def reap_group(pgid, grace=2.0, proc=None):
    """SIGTERM the whole group, then SIGKILL whatever is left. Safe if the group is gone.
    Pass the leader's Popen so its zombie is reaped and does not keep the group alive."""
    if not signal_group(pgid, signal.SIGTERM):
        return
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        if proc is not None:
            proc.poll()
        if not signal_group(pgid, 0):
            return
        time.sleep(0.1)
    signal_group(pgid, signal.SIGKILL)


def _stop_group(proc):
    reap_group(proc.pid, proc=proc)
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()



def _private_binary(path):
    """Open for writing with owner-only permissions from creation: agent output can contain
    credentials until agent_cli redacts it after the run."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(fd, 0o600)  # O_CREAT does not change the mode of an existing file
    return os.fdopen(fd, "wb")


def get_process_start_time(pid: int) -> str | None:
    """Portable process start time lookup using ps -o lstart= -p <pid>."""
    try:
        res = subprocess.run(
            ["ps", "-o", "lstart=", "-p", str(pid)],
            capture_output=True,
            text=True,
            check=True,
        )
        return res.stdout.strip() or None
    except (subprocess.SubprocessError, OSError):
        return None


def run(args, cwd, stdin_text, stdout_path, stderr_path, on_line, timeout,
        cancel_path=None, env=None):
    """Return the exit code. The callback receives complete stdout lines as text."""
    stdout_path = Path(stdout_path)
    stderr_path = Path(stderr_path)
    process_path = stdout_path.with_suffix(".process.json")
    started = time.time()
    monotonic_started = time.monotonic()
    proc = subprocess.Popen(args, cwd=cwd, stdin=subprocess.PIPE if stdin_text else subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
                            env=env)
    pid_start_time = get_process_start_time(proc.pid)
    process_path.write_text(json.dumps({"pid": proc.pid, "pgid": proc.pid,
                                        "pid_start_time": pid_start_time,
                                        "started_at": started,
                                        "timeout_seconds": timeout, "status": "running"}) + "\n")
    selector = selectors.DefaultSelector()
    selector.register(proc.stdout, selectors.EVENT_READ, "stdout")
    selector.register(proc.stderr, selectors.EVENT_READ, "stderr")
    buffers = {"stdout": bytearray(), "stderr": bytearray()}
    dropping_long_line = False
    logged = {"stdout": 0, "stderr": 0}
    stopped_for = None
    exited_at = None
    try:
        pending_input = memoryview(stdin_text.encode()) if stdin_text else None
        if pending_input is not None:
            os.set_blocking(proc.stdin.fileno(), False)
            selector.register(proc.stdin, selectors.EVENT_WRITE, "stdin")
        with _private_binary(stdout_path) as stdout, _private_binary(stderr_path) as stderr:
            streams = {"stdout": stdout, "stderr": stderr}
            while selector.get_map() or proc.poll() is None:
                now = time.monotonic()
                if exited_at is None and proc.poll() is not None:
                    exited_at = now
                if stopped_for is None and exited_at is None:
                    if cancel_path and Path(cancel_path).exists():
                        stopped_for = "cancelled"
                        _stop_group(proc)
                        exited_at = time.monotonic()
                    elif timeout and now - monotonic_started >= timeout:
                        stopped_for = "timed out"
                        _stop_group(proc)
                        exited_at = time.monotonic()
                if exited_at is not None and time.monotonic() - exited_at >= DRAIN_SECONDS:
                    for key in list(selector.get_map().values()):
                        selector.unregister(key.fileobj)
                    break
                for key, _ in selector.select(timeout=0.2):
                    kind = key.data
                    if kind == "stdin":
                        try:
                            written = os.write(key.fd, pending_input[:4096])
                            pending_input = pending_input[written:]
                        except BlockingIOError:
                            continue
                        except BrokenPipeError:
                            pending_input = pending_input[:0]
                        if not pending_input:
                            selector.unregister(key.fileobj)
                            proc.stdin.close()
                        continue
                    chunk = os.read(key.fd, 65536)
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    remaining = MAX_LOG_BYTES - logged[kind]
                    if remaining > 0:
                        streams[kind].write(chunk[:remaining])
                        streams[kind].flush()
                        logged[kind] += min(len(chunk), remaining)
                    if kind == "stdout":
                        buffers[kind].extend(chunk)
                        while b"\n" in buffers[kind]:
                            line, _, rest = buffers[kind].partition(b"\n")
                            buffers[kind] = bytearray(rest)
                            if dropping_long_line:
                                dropping_long_line = False
                            elif len(line) <= MAX_LINE_BYTES:
                                on_line(line.decode(errors="replace"))
                        if len(buffers[kind]) > MAX_LINE_BYTES:
                            buffers[kind].clear()
                            dropping_long_line = True
            if buffers["stdout"] and not dropping_long_line and len(buffers["stdout"]) <= MAX_LINE_BYTES:
                on_line(buffers["stdout"].decode(errors="replace"))
        code = proc.wait()
        reap_group(proc.pid)  # background children the agent left behind
        if stopped_for == "cancelled":
            raise CancelledError(f"process cancelled; see {stdout_path}")
        if stopped_for == "timed out":
            raise TimeoutError(f"process timed out after {timeout}s; see {stdout_path}")
        return code
    finally:
        selector.close()
        if proc.poll() is None:
            _stop_group(proc)
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            if pipe is not None:
                pipe.close()
        process_path.write_text(json.dumps({"pid": proc.pid, "pgid": proc.pid,
                                            "pid_start_time": pid_start_time,
                                            "started_at": started,
                                            "finished_at": time.time(),
                                            "timeout_seconds": timeout,
                                            "status": stopped_for or "exited",
                                            "returncode": proc.returncode}) + "\n")
