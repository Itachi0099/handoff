"""Wait for a run in Python and deliver an optional completion callback."""

import json
import math
from pathlib import Path
import subprocess
import sys
import time

from . import run_control


TERMINAL_STATUSES = ("completed", "completed_with_errors", "failed", "timed_out", "cancelled")
WAIT_POLICY = (
    "The supervisor owns waiting, integration, verification and lead review. "
    "Do not pulse-check status, logs, download sizes or other agents while work runs. "
    "For a long-running command, use a completion notification or one blocking tool wait; "
    "do independent work while it runs. If the tool yields without a completion notification, "
    "use its longest practical wait rather than repeated short checks. "
    "Inspect results after completion/failure, or when the user explicitly requests status."
)
WORKFLOW_BLOCK = """<!-- handoff:workflow:start -->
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
- Without a host callback, record the run and return control; inspect it on the
  next user request. Do not promise an automatic follow-up.
- Workers wait for their own commands to finish before validation and returning
  structured results. Never leave required work unfinished in the background.
- After completion, inspect the final review and diff, dry-run apply, and apply
  according to the user's existing authorization. Preserve explicit agent/model
  choices and sequential execution requirements.
<!-- handoff:workflow:end -->"""


def callback_argv(value):
    try:
        command = json.loads(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("--on-complete must be a JSON argv array") from exc
    if (not isinstance(command, list) or not command or
            any(not isinstance(arg, str) or "\0" in arg for arg in command) or
            not command[0].strip()):
        raise ValueError("--on-complete must be a nonempty JSON array of strings")
    return command


def record(run, state):
    """Called while state.json is locked; state remains the source of truth."""
    path = run / "completion.json"
    if state.get("status") not in TERMINAL_STATUSES:
        path.unlink(missing_ok=True)
        return None
    event = {
        "event": "handoff.completed", "run_id": run.name, "run": str(run),
        "status": state["status"], "completed_at": state.get("completed_at"),
        "error": state.get("error"), "review": str(run / "final.txt"),
        "patch": str(run / "final.patch"),
    }
    run_control._save_unlocked(path, event)
    return event


def wait(run, timeout=86400, interval=10):
    run = Path(run)
    if not all(math.isfinite(value) and value > 0 for value in (timeout, interval)):
        raise ValueError("wait timeout and interval must be finite and positive")
    deadline = time.monotonic() + timeout
    while True:
        with run_control._owner_lock(run / "state.json"):
            state = json.loads((run / "state.json").read_text())
            if state.get("status") in TERMINAL_STATUSES:
                return record(run, state)
            if state.get("status") not in (
                    "launching", "planning", "delegated", "preparing",
                    "workers_running", "merging", "resuming"):
                raise ValueError(f"unknown run status: {state.get('status')}")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"wait timed out; run continues: {run}")
        time.sleep(min(interval, remaining))


def notify(run, event, command):
    """Claim before delivery so concurrent waiters cannot repeat the callback."""
    path = Path(run) / "notification.json"
    identity = {"status": event["status"], "completed_at": event["completed_at"]}
    with run_control._owner_lock(path):
        if path.exists() and json.loads(path.read_text()).get("completion") == identity:
            return
        result = {"completion": identity, "status": "delivering"}
        run_control._save_unlocked(path, result)
    try:
        delivered = subprocess.run(command, input=json.dumps(event) + "\n", text=True,
                                   cwd=run, timeout=60, check=True, stdout=sys.stderr)
        result.update(status="delivered", exit_code=delivered.returncode)
    except (OSError, subprocess.SubprocessError) as exc:
        result.update(status="failed", error=str(exc))
        raise
    finally:
        with run_control._owner_lock(path):
            current = json.loads(path.read_text())
            if current.get("completion") == identity:
                run_control._save_unlocked(path, result)
