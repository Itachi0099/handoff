"""Step-level journaling and run resumability helpers.

Maintains an append-only event stream in <run>/journal.jsonl capturing formal
lifecycle boundaries: PLAN, PREPARE, WORKER_EXEC, VERIFY, MERGE, REVIEW, APPLY.
Supports safe concurrent writers across threads/processes and durable appends.
"""

from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import threading
import time
from typing import Any, Dict, List, Optional, Set, Tuple, Union

# Formal run steps defined in the handoff architecture specification
VALID_STEPS: frozenset[str] = frozenset({
    "PLAN",
    "PREPARE",
    "WORKER_EXEC",
    "VERIFY",
    "MERGE",
    "REVIEW",
    "REPAIR",
    "APPLY",
})

# Allowed event statuses at lifecycle boundaries
VALID_STATUSES: frozenset[str] = frozenset({
    "STARTED",
    "COMPLETED",
    "FAILED",
    "TIMED_OUT",
})

# In-process lock to coordinate concurrent threads writing to journal files
_JOURNAL_THREAD_LOCK = threading.Lock()


def validate_step(step: str) -> str:
    """Validate and normalize a lifecycle step name."""
    if not isinstance(step, str):
        raise ValueError(f"Step must be a string, got {type(step).__name__}")
    step_norm = step.upper().strip()
    if step_norm not in VALID_STEPS:
        raise ValueError(
            f"Invalid step: {step!r}. Valid steps are: {sorted(VALID_STEPS)}"
        )
    return step_norm


def validate_status(status: str) -> str:
    """Validate and normalize an event status."""
    if not isinstance(status, str):
        raise ValueError(f"Status must be a string, got {type(status).__name__}")
    status_norm = status.upper().strip()
    if status_norm not in VALID_STATUSES:
        raise ValueError(
            f"Invalid status: {status!r}. Valid statuses are: {sorted(VALID_STATUSES)}"
        )
    return status_norm


def record_step(
    run_dir: Union[str, Path],
    step: str,
    status: str,
    metadata: Optional[Dict[str, Any]] = None,
    *,
    worker_id: Optional[str] = None,
    entity_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Append a durable lifecycle event to <run_dir>/journal.jsonl.

    Args:
        run_dir: Path to the run directory.
        step: One of VALID_STEPS (PLAN, PREPARE, WORKER_EXEC, VERIFY, MERGE, REVIEW, APPLY).
        status: One of VALID_STATUSES (STARTED, COMPLETED, FAILED).
        metadata: Optional dictionary with additional event context.
        worker_id: Optional worker identifier (e.g. '01').
        entity_id: Optional entity identifier (defaults to worker_id if given).

    Returns:
        The recorded event dictionary.

    Raises:
        ValueError: If step, status, or metadata is invalid.
    """
    step_norm = validate_step(step)
    status_norm = validate_status(status)

    if metadata is not None and not isinstance(metadata, dict):
        raise ValueError(f"metadata must be a dictionary, got {type(metadata).__name__}")

    target_worker_id = worker_id
    target_entity_id = entity_id

    # Extract worker_id / entity_id from metadata if present
    if metadata:
        if target_worker_id is None and "worker_id" in metadata:
            target_worker_id = str(metadata["worker_id"])
        if target_entity_id is None and "entity_id" in metadata:
            target_entity_id = str(metadata["entity_id"])

    if target_worker_id is not None:
        target_worker_id = str(target_worker_id)
        if target_entity_id is None:
            target_entity_id = target_worker_id
    elif target_entity_id is not None:
        target_entity_id = str(target_entity_id)

    event: Dict[str, Any] = {
        "timestamp": time.time(),
        "step": step_norm,
    }

    if target_worker_id is not None:
        event["worker_id"] = target_worker_id
    if target_entity_id is not None and target_entity_id != target_worker_id:
        event["entity_id"] = target_entity_id

    event["status"] = status_norm

    # Merge additional metadata
    if metadata:
        for k, v in metadata.items():
            if k not in event:
                event[k] = v

    run_path = Path(run_dir)
    journal_path = run_path / "journal.jsonl"
    journal_path.parent.mkdir(parents=True, exist_ok=True)

    line = json.dumps(event) + "\n"
    line_bytes = line.encode("utf-8")

    # Safe concurrent writing: in-process mutex + POSIX flock + O_APPEND + fsync
    with _JOURNAL_THREAD_LOCK:
        fd = os.open(str(journal_path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                os.write(fd, line_bytes)
                os.fsync(fd)
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    return event


def read_journal(run_dir: Union[str, Path]) -> List[Dict[str, Any]]:
    """Read all valid event records from <run_dir>/journal.jsonl."""
    journal_path = Path(run_dir) / "journal.jsonl"
    if not journal_path.is_file():
        return []

    events: List[Dict[str, Any]] = []
    with open(journal_path, "r", encoding="utf-8") as stream:
        for line in stream:
            line_str = line.strip()
            if not line_str:
                continue
            try:
                item = json.loads(line_str)
                if isinstance(item, dict):
                    events.append(item)
            except json.JSONDecodeError:
                # Durable stream gracefully ignores incomplete/corrupted trailing lines
                continue
    return events


def get_step_status(
    run_dir: Union[str, Path],
    step: str,
    entity_id: Optional[str] = None,
) -> Optional[str]:
    """Retrieve the latest status for a step and optional entity_id.

    Args:
        run_dir: Path to run directory.
        step: Lifecycle step name.
        entity_id: Optional entity/worker identifier. If None, considers events
                   for that step without entity filtering.

    Returns:
        Latest status string ('STARTED', 'COMPLETED', 'FAILED') or None if not found.
    """
    step_norm = validate_step(step)
    events = read_journal(run_dir)

    target_id = str(entity_id) if entity_id is not None else None
    latest_status: Optional[str] = None

    for ev in events:
        if ev.get("step") != step_norm:
            continue

        ev_worker = str(ev["worker_id"]) if ev.get("worker_id") is not None else None
        ev_entity = str(ev["entity_id"]) if ev.get("entity_id") is not None else None
        ev_id = ev_worker or ev_entity

        if target_id is not None:
            if ev_id == target_id:
                latest_status = ev.get("status")
        else:
            latest_status = ev.get("status")

    return latest_status


def get_worker_statuses(run_dir: Union[str, Path]) -> Dict[str, str]:
    """Return a mapping of worker_id -> latest WORKER_EXEC status."""
    events = read_journal(run_dir)
    worker_statuses: Dict[str, str] = {}

    for ev in events:
        if ev.get("step") == "WORKER_EXEC":
            w_id = ev.get("worker_id") or ev.get("entity_id")
            if w_id is not None:
                worker_statuses[str(w_id)] = ev.get("status", "UNKNOWN")

    return worker_statuses


def get_latest_events(run_dir: Union[str, Path]) -> Dict[Tuple[str, Optional[str]], Dict[str, Any]]:
    """Return mapping of (step, entity_id) -> latest event dictionary."""
    events = read_journal(run_dir)
    latest: Dict[Tuple[str, Optional[str]], Dict[str, Any]] = {}

    for ev in events:
        step = ev.get("step")
        if not step:
            continue
        w_id = ev.get("worker_id") or ev.get("entity_id")
        key = (step, str(w_id) if w_id is not None else None)
        latest[key] = ev

    return latest


def can_resume_from(run_dir: Union[str, Path]) -> Dict[str, Any]:
    """Analyze the run journal and state to determine resume/retry eligibility.

    Inspects the latest event per step and worker entity, detecting interrupted
    STARTED states (e.g. killed supervisor or worker processes) and terminal
    failures. Returns structured data designed to be directly consumable by
    subsequent retry/resume orchestrators.

    Returns:
        dict with keys:
            - can_resume (bool): True if run can be retried or resumed.
            - reason (str): Human-readable explanation.
            - step (Optional[str]): Recommended step to resume from.
            - steps (Dict[str, str]): Latest status per formal step.
            - workers (Dict[str, str]): Latest status per worker.
            - retryable_workers (List[str]): Worker IDs that failed or were interrupted.
            - completed_workers (List[str]): Worker IDs that completed successfully.
            - interrupted (bool): True if any step or worker was left in STARTED.
            - interrupted_steps (List[Dict[str, Any]]): Events left in STARTED status.
    """
    run_path = Path(run_dir)
    events = read_journal(run_path)

    state_path = run_path / "state.json"
    state: Dict[str, Any] = {}
    if state_path.is_file():
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except Exception:
            state = {}

    if not events and not state:
        return {
            "can_resume": False,
            "reason": "Run directory not found or journal is empty",
            "step": None,
            "steps": {},
            "workers": {},
            "retryable_workers": [],
            "completed_workers": [],
            "interrupted": False,
            "interrupted_steps": [],
        }

    # Track latest event per (step, entity_id)
    latest_by_entity = get_latest_events(run_path)

    # Track latest status per step overall
    step_statuses: Dict[str, str] = {}
    for ev in events:
        step_name = ev.get("step")
        if step_name and "status" in ev:
            step_statuses[step_name] = ev["status"]

    # Identify interrupted STARTED events
    interrupted_steps: List[Dict[str, Any]] = [
        ev for ev in latest_by_entity.values() if ev.get("status") == "STARTED"
    ]
    interrupted = bool(interrupted_steps)

    # Gather worker statuses
    worker_statuses = get_worker_statuses(run_path)
    if "workers" in state and isinstance(state["workers"], list):
        for w in state["workers"]:
            if isinstance(w, dict) and "id" in w:
                wid = str(w["id"])
                if wid not in worker_statuses:
                    # Reflect state.json status if not recorded in journal
                    worker_statuses[wid] = (w.get("status") or "pending").upper()

    completed_workers = sorted([
        wid for wid, st in worker_statuses.items() if st == "COMPLETED"
    ])
    failed_workers = sorted([
        wid for wid, st in worker_statuses.items() if st in ("FAILED", "TIMED_OUT")
    ])
    interrupted_workers = sorted([
        wid for wid, st in worker_statuses.items() if st == "STARTED"
    ])
    retryable_workers = sorted(set(failed_workers + interrupted_workers))

    changes = state.get("changes") or {}
    changes_state = changes.get("state")

    # Check terminal non-resumable conditions
    if changes_state == "discarded" or state.get("status") == "discarded":
        return {
            "can_resume": False,
            "reason": "Run changes and worktrees were discarded",
            "step": None,
            "steps": step_statuses,
            "workers": worker_statuses,
            "retryable_workers": retryable_workers,
            "completed_workers": completed_workers,
            "interrupted": interrupted,
            "interrupted_steps": interrupted_steps,
        }

    if step_statuses.get("APPLY") == "COMPLETED" or changes_state == "applied":
        return {
            "can_resume": False,
            "reason": "Run changes have already been applied to workspace",
            "step": None,
            "steps": step_statuses,
            "workers": worker_statuses,
            "retryable_workers": retryable_workers,
            "completed_workers": completed_workers,
            "interrupted": interrupted,
            "interrupted_steps": interrupted_steps,
        }

    # Evaluate lifecycle steps in execution order to determine resumption point
    # 1. PLAN
    if step_statuses.get("PLAN") in ("FAILED", "TIMED_OUT", "STARTED"):
        return {
            "can_resume": True,
            "reason": "Planning step failed or was interrupted",
            "step": "PLAN",
            "steps": step_statuses,
            "workers": worker_statuses,
            "retryable_workers": retryable_workers,
            "completed_workers": completed_workers,
            "interrupted": interrupted,
            "interrupted_steps": interrupted_steps,
        }

    # 2. PREPARE
    if step_statuses.get("PREPARE") in ("FAILED", "STARTED"):
        return {
            "can_resume": True,
            "reason": "Worktree preparation step failed or was interrupted",
            "step": "PREPARE",
            "steps": step_statuses,
            "workers": worker_statuses,
            "retryable_workers": retryable_workers,
            "completed_workers": completed_workers,
            "interrupted": interrupted,
            "interrupted_steps": interrupted_steps,
        }

    # 3. WORKER_EXEC
    if retryable_workers or step_statuses.get("WORKER_EXEC") in ("FAILED", "STARTED"):
        reason_msg = (
            f"Workers need retry: {', '.join(retryable_workers)}"
            if retryable_workers
            else "Worker execution step failed or was interrupted"
        )
        return {
            "can_resume": True,
            "reason": reason_msg,
            "step": "WORKER_EXEC",
            "steps": step_statuses,
            "workers": worker_statuses,
            "retryable_workers": retryable_workers,
            "completed_workers": completed_workers,
            "interrupted": interrupted,
            "interrupted_steps": interrupted_steps,
        }

    # 4. MERGE
    if step_statuses.get("MERGE") in ("FAILED", "STARTED"):
        return {
            "can_resume": True,
            "reason": "Integration merge step failed or was interrupted",
            "step": "MERGE",
            "steps": step_statuses,
            "workers": worker_statuses,
            "retryable_workers": retryable_workers,
            "completed_workers": completed_workers,
            "interrupted": interrupted,
            "interrupted_steps": interrupted_steps,
        }

    # 5. VERIFY
    if step_statuses.get("VERIFY") in ("FAILED", "STARTED"):
        return {
            "can_resume": True,
            "reason": "Verification quality gate failed or was interrupted",
            "step": "VERIFY",
            "steps": step_statuses,
            "workers": worker_statuses,
            "retryable_workers": retryable_workers,
            "completed_workers": completed_workers,
            "interrupted": interrupted,
            "interrupted_steps": interrupted_steps,
        }

    # 6. REVIEW
    if step_statuses.get("REVIEW") in ("FAILED", "STARTED"):
        return {
            "can_resume": True,
            "reason": "Lead review step failed or was interrupted",
            "step": "REVIEW",
            "steps": step_statuses,
            "workers": worker_statuses,
            "retryable_workers": retryable_workers,
            "completed_workers": completed_workers,
            "interrupted": interrupted,
            "interrupted_steps": interrupted_steps,
        }

    # 7. APPLY
    if step_statuses.get("APPLY") in ("FAILED", "STARTED"):
        return {
            "can_resume": True,
            "reason": "Patch apply failed or was interrupted",
            "step": "APPLY",
            "steps": step_statuses,
            "workers": worker_statuses,
            "retryable_workers": retryable_workers,
            "completed_workers": completed_workers,
            "interrupted": interrupted,
            "interrupted_steps": interrupted_steps,
        }

    # Run state failed / completed_with_errors
    run_status = state.get("status")
    if run_status in ("failed", "timed_out", "completed_with_errors", "cancelled"):
        return {
            "can_resume": True,
            "reason": f"Run ended with status: {run_status}",
            "step": "WORKER_EXEC" if retryable_workers else "REVIEW",
            "steps": step_statuses,
            "workers": worker_statuses,
            "retryable_workers": retryable_workers,
            "completed_workers": completed_workers,
            "interrupted": interrupted,
            "interrupted_steps": interrupted_steps,
        }

    if run_status == "completed" and not retryable_workers and not interrupted:
        return {
            "can_resume": False,
            "reason": "Run completed successfully with no failed steps or workers",
            "step": None,
            "steps": step_statuses,
            "workers": worker_statuses,
            "retryable_workers": retryable_workers,
            "completed_workers": completed_workers,
            "interrupted": False,
            "interrupted_steps": [],
        }

    # Default fallback
    return {
        "can_resume": False,
        "reason": f"Run is in state '{run_status or 'unknown'}' and not eligible for resume",
        "step": None,
        "steps": step_statuses,
        "workers": worker_statuses,
        "retryable_workers": retryable_workers,
        "completed_workers": completed_workers,
        "interrupted": interrupted,
        "interrupted_steps": interrupted_steps,
    }
