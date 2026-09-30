"""Liveness and shutdown for the process that owns a run (planning or supervising).

The owner writes supervisor.json (pid + heartbeat). Signals never raise inside the owner on
the first delivery: they write cancel.requested, and process_runner stops every agent it is
running, so the normal cancellation path unwinds state. A second signal raises
KeyboardInterrupt to force exit.

If the owner is gone without finishing (SIGKILL, crash, reboot), `handoff cancel` uses
supervisor_status() to notice, kills orphaned agent process groups from *.process.json,
and marks the run failed so apply/discard work again.
"""

import json
import os
from pathlib import Path
import signal
import threading
import time
from contextlib import contextmanager
import fcntl

import process_runner

HEARTBEAT_SECONDS = 5
STALE_SECONDS = 120   # generous: a sleeping laptop stops heartbeats without the owner dying


@contextmanager
def _owner_lock(path):
    lock_path = path.with_suffix(".lock")
    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _save_unlocked(path, data):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, indent=2) + "\n")
    temporary.replace(path)


def _save(path, data):
    with _owner_lock(path):
        _save_unlocked(path, data)


def cancel_path(run):
    return Path(run) / "cancel.requested"


def cancel_requested(run):
    return cancel_path(run).exists()


def request_cancel(run, reason):
    path = cancel_path(run)
    if not path.exists():
        path.write_text(json.dumps({"requested_at": time.time(), "reason": reason}) + "\n")


def record_owner(run, pid, role):
    """Called by `handoff start` right after spawning the supervisor, so there is no window
    in which the run has an active status but no recorded owner."""
    now = time.time()
    path = Path(run) / "supervisor.json"
    with _owner_lock(path):
        try:
            current = json.loads(path.read_text())
        except (OSError, ValueError):
            current = {}
        if current.get("pid") == pid and current.get("role") == role:
            return
        _save_unlocked(path, {"pid": pid, "role": role, "started_at": now,
                              "heartbeat_at": now})


class RunOwner:
    """Context manager for the process that owns a run."""

    def __init__(self, run, role):
        self.run = Path(run)
        self.role = role
        self.path = self.run / "supervisor.json"
        self._stop = threading.Event()
        self._thread = None
        self._previous = {}
        self._signals_seen = 0
        self.info = {}

    def _beat(self):
        while not self._stop.wait(HEARTBEAT_SECONDS):
            self.info["heartbeat_at"] = time.time()
            try:
                _save(self.path, self.info)
            except OSError:
                pass

    def _on_signal(self, signum, _frame):
        self._signals_seen += 1
        request_cancel(self.run, f"signal {signal.Signals(signum).name}")
        if self._signals_seen > 1:
            raise KeyboardInterrupt

    def __enter__(self):
        now = time.time()
        self.info = {"pid": os.getpid(), "role": self.role, "started_at": now, "heartbeat_at": now}
        _save(self.path, self.info)
        self._thread = threading.Thread(target=self._beat, daemon=True)
        self._thread.start()
        if threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
                self._previous[sig] = signal.signal(sig, self._on_signal)
        return self

    def __exit__(self, *_exc):
        self._stop.set()
        self._thread.join(timeout=HEARTBEAT_SECONDS)
        for sig, handler in self._previous.items():
            signal.signal(sig, handler)
        self.info["finished_at"] = time.time()
        _save(self.path, self.info)
        return False


def _pid_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def supervisor_status(run):
    """One of: running, stale, finished, dead, unknown (no supervisor.json: pre-upgrade run)."""
    try:
        info = json.loads((Path(run) / "supervisor.json").read_text())
    except (OSError, ValueError):
        return "unknown", {}
    if info.get("finished_at"):
        return "finished", info
    if not _pid_alive(info["pid"]):
        return "dead", info
    if time.time() - info.get("heartbeat_at", 0) > STALE_SECONDS:
        return "stale", info   # pid alive but silent: hung, or the pid was reused
    return "running", info


def kill_orphans(run):
    """Kill agent process groups that process_runner recorded as running. Returns pids."""
    killed = []
    for path in Path(run).rglob("*.process.json"):
        try:
            info = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if info.get("status") != "running":
            continue
        pgid = info.get("pgid", info.get("pid"))
        if pgid and process_runner.signal_group(pgid, 0):
            process_runner.reap_group(pgid)
            killed.append(pgid)
        info.update(status="killed", finished_at=time.time())
        _save(path, info)
    return killed
