"""Worker retry and re-review orchestration."""

from __future__ import annotations

import concurrent.futures
import json
from pathlib import Path
import shutil
import time

from . import agent_cli
from . import isolation
from . import journal
from . import run_control
from . import verifier


def read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return None


DEFAULT_RETRY_TIMEOUT = 4500


def get_worker_session_id(worker_dir: Path, target: dict | None = None) -> str | None:
    """Find previous session/conversation ID for a worker to enable resumption."""
    if target:
        sid = target.get("conversation_id") or target.get("thread_id") or target.get("session_id")
        if sid:
            return str(sid)

    result = read_json(worker_dir / "result.json") or {}
    sid = result.get("conversation_id") or result.get("thread_id") or result.get("session_id")
    if sid:
        return str(sid)

    raw = read_json(worker_dir / "raw.json") or {}
    sid = raw.get("conversation_id") or raw.get("thread_id") or raw.get("session_id")
    if sid:
        return str(sid)

    events_path = worker_dir / "events.jsonl"
    if events_path.is_file():
        try:
            with events_path.open() as stream:
                for line in stream:
                    try:
                        ev = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(ev, dict):
                        sid = ev.get("conversation_id") or ev.get("thread_id") or ev.get("session_id")
                        if sid:
                            return str(sid)
                        if ev.get("type") == "thread.started" and ev.get("thread_id"):
                            return str(ev["thread_id"])
                        if ev.get("type") == "init" and ev.get("session_id"):
                            return str(ev["session_id"])
                        if isinstance(ev.get("item"), dict):
                            item = ev["item"]
                            sid = item.get("thread_id") or item.get("conversation_id") or item.get("session_id")
                            if sid:
                                return str(sid)
        except OSError:
            pass

    for attempt_dir in sorted(worker_dir.glob("attempt_*"), reverse=True):
        if attempt_dir.is_dir():
            attempt_res = read_json(attempt_dir / "result.json") or {}
            sid = attempt_res.get("conversation_id") or attempt_res.get("thread_id") or attempt_res.get("session_id")
            if sid:
                return str(sid)
    return None


def finalize_run(run: Path, state: dict, base, aggregate: dict, workspace: Path) -> dict:
    """Run merge/integration (if worktree isolation), verification, and lead review."""
    from . import handoff

    state_path = run / "state.json"
    integration = None
    if base:
        state = read_json(state_path) or state
        state["status"] = "merging"
        handoff.save(state_path, state, allow_terminal_update=True)
        journal.record_step(run, "MERGE", "STARTED")
        integration = handoff.integrate_changes(run, state, base, aggregate)
        journal.record_step(run, "MERGE", "COMPLETED",
                            metadata={"conflicts": integration.get("conflicts", []),
                                      "merged": integration.get("merged", [])})
        handoff.save(run / "aggregate.json", aggregate)
        if handoff.fail_without_survivors(run, state, aggregate, integration,
                                          allow_terminal_update=True):
            return {"status": state["status"], "final": state["final"]}
    else:
        state = read_json(state_path) or state
    # Keep the in-memory state after integration: integrate_changes records the new
    # integration (changes, scope exclusions) on it, and a reload would drop that.
    state["status"] = "resuming"
    handoff.save(state_path, state, allow_terminal_update=True)
    handoff.finish_run(run, state, base, integration, aggregate, workspace,
                       allow_terminal_update=True, wait_policy=False)
    return {"status": state["status"], "final": state["final"]}


def _run_single_worker_attempt(run: Path, state_path: Path, worker_id: str,
                               with_context: bool = True, timeout: int = DEFAULT_RETRY_TIMEOUT,
                               resume: bool = False) -> dict:
    from . import handoff

    state = read_json(state_path) or {}
    workers = state.get("workers", [])
    target = next((w for w in workers if w.get("id") == worker_id), None)
    if not target:
        raise ValueError(f"Worker {worker_id} not found in run")

    # 1. Archive the previous attempt record and artifacts
    attempts = target.setdefault("attempts", [])
    attempt_number = len(attempts) + 1
    worker_dir = run / "workers" / worker_id
    worker_dir.mkdir(parents=True, exist_ok=True)
    result_file = worker_dir / "result.json"
    existing_result = read_json(result_file) or {}

    prev_record = {
        "attempt": attempt_number,
        "status": target.get("status", "failed"),
        "error": target.get("error") or existing_result.get("error") or "Worker failed",
        "started_at": target.get("started_at") or existing_result.get("started_at"),
        "finished_at": target.get("finished_at") or existing_result.get("finished_at") or time.time(),
        "with_context": target.get("with_context"),
        "result": existing_result.get("result") or existing_result,
        "token_count": target.get("token_count") or (existing_result.get("usage") or {}).get("total_tokens"),
        "resumed": resume,
    }
    attempts.append(prev_record)

    # Archive directory artifacts for this attempt
    archive_dir = worker_dir / f"attempt_{attempt_number}"
    archive_dir.mkdir(parents=True, exist_ok=True)
    if result_file.is_file():
        shutil.copy2(result_file, archive_dir / "result.json")
    if (worker_dir / "events.jsonl").is_file():
        shutil.copy2(worker_dir / "events.jsonl", archive_dir / "events.jsonl")
    if (worker_dir / "diff.patch").is_file():
        shutil.copy2(worker_dir / "diff.patch", archive_dir / "diff.patch")

    # Determine previous session_id if resuming
    session_id = get_worker_session_id(worker_dir, target) if resume else None

    # 2. Mark worker running and update run state
    target["status"] = "running"
    target["error"] = None
    target["with_context"] = with_context
    target["started_at"] = time.time()
    target["resumed"] = resume
    state["status"] = "workers_running"
    handoff.save(state_path, state, allow_terminal_update=True)
    journal.record_step(run, "WORKER_EXEC", "STARTED", worker_id=worker_id,
                        metadata={"with_context": with_context, "attempt": attempt_number + 1,
                                  "retry": True, "resume": resume, "session_id": session_id})

    try:
        workspace = Path(state["workspace"])
        base = None
        if state.get("isolation"):
            base = isolation.Base.from_dict(state["isolation"])
            if not with_context and not resume:
                copy_paths = [".env"] if (workspace / ".env").is_file() else []
                cwd, _ = isolation.add_worktree(base, "w" + worker_id, copy_paths=copy_paths,
                                                setup_timeout=handoff.DEFAULT_SETUP_TIMEOUT,
                                                cancel_path=run_control.cancel_path(run),
                                                log_dir=worker_dir)
            else:
                cwd = base.cwd("w" + worker_id)
                if not cwd.is_dir():
                    copy_paths = [".env"] if (workspace / ".env").is_file() else []
                    cwd, _ = isolation.add_worktree(base, "w" + worker_id, copy_paths=copy_paths,
                                                    setup_timeout=handoff.DEFAULT_SETUP_TIMEOUT,
                                                    cancel_path=run_control.cancel_path(run),
                                                    log_dir=worker_dir)
        else:
            cwd = workspace

        # Locate assignment from plan
        plan = read_json(run / "plan.json") or {}
        assignments = plan.get("workers", [])
        worker_idx = int(worker_id) - 1
        if worker_idx < len(assignments):
            assignment = assignments[worker_idx]
        else:
            prompt_text = (worker_dir / "prompt.txt").read_text() if (worker_dir / "prompt.txt").is_file() else ""
            assignment = {"title": target.get("title", f"Worker {worker_id}"),
                          "worker_prompt": prompt_text,
                          "success_criterion": target.get("criterion", "Complete worker task")}

        if with_context and not resume:
            prev_err = prev_record["error"]
            prev_summary = ""
            if isinstance(prev_record.get("result"), dict):
                res_dict = prev_record["result"]
                prev_summary = res_dict.get("summary") or (res_dict.get("result") or {}).get("summary", "")
            context_prefix = (
                f"[RETRY ATTEMPT {attempt_number + 1} CONTEXT]\n"
                f"Your previous attempt on this assignment failed with the error below.\n"
                + handoff.fenced_output(str(prev_err), 4000, kind="the previous attempt's error")
            )
            if prev_summary:
                context_prefix += ("\nPrevious attempt report:\n"
                                   + handoff.fenced_output(str(prev_summary), 4000,
                                                           kind="the previous attempt's report"))
            context_prefix += "\nPlease inspect the current workspace files, resolve the issues, and fulfill the assignment.\n\n"
            retry_assignment = dict(assignment)
            retry_assignment["worker_prompt"] = context_prefix + assignment.get("worker_prompt", "")
        else:
            retry_assignment = dict(assignment)

        # Run the retried / resumed worker
        result = handoff.run_worker(
            run, retry_assignment, worker_id,
            state.get("follower", "agy"),
            state.get("worker_model") or state.get("follower_model"),
            state.get("follower_effort"),
            cwd, base, workspace,
            timeout=timeout,
            verify_cmd=state.get("verify_cmd"),
            session_id=session_id,
            resume=resume,
            repair_rounds=state.get("repair_rounds", 0),
            options=handoff.agent_options(state).get("options"),
        )

        state = read_json(state_path) or {}
        target = next((w for w in state.get("workers", []) if w.get("id") == worker_id), target)
        target["status"] = result["status"]
        if result.get("error"):
            target["error"] = result["error"]
        else:
            target["error"] = None
        target["finished_at"] = result.get("finished_at", time.time())
        target["result"] = result
        if result.get("conversation_id"):
            target["conversation_id"] = result["conversation_id"]
        handoff.save(state_path, state, allow_terminal_update=True)
        journal.record_step(run, "WORKER_EXEC", "COMPLETED" if result.get("status") == "completed" else "FAILED",
                            worker_id=worker_id,
                            metadata={"attempt": attempt_number + 1, "retry": True, "resume": resume,
                                      "error": result.get("error")})

        # Update aggregate
        aggregate = read_json(run / "aggregate.json") or {"task": state["task"], "workers": []}
        updated_workers = []
        found = False
        for w in aggregate.get("workers", []):
            if w.get("id") == worker_id:
                updated_workers.append(result)
                found = True
            else:
                updated_workers.append(w)
        if not found:
            updated_workers.append(result)
        aggregate["workers"] = updated_workers
        handoff.save(run / "aggregate.json", aggregate)
        return result
    except Exception as exc:
        state = read_json(state_path) or {}
        target = next((w for w in state.get("workers", []) if w.get("id") == worker_id), None)
        if target:
            target["status"] = "failed"
            target["error"] = str(exc)
        handoff.save(state_path, state, allow_terminal_update=True)
        journal.record_step(run, "WORKER_EXEC", "FAILED", worker_id=worker_id,
                            metadata={"error": str(exc), "attempt": attempt_number + 1})
        raise


def retry_worker(run: Path, worker_id: str, with_context: bool = True,
                 timeout: int = DEFAULT_RETRY_TIMEOUT, resume: bool = False) -> dict:
    """Rerun or resume a failed/timed-out worker (with or without previous failure context) and re-trigger review.

    Preserves the failed attempt record so it can be rendered as a shadow/dotted outline.
    """
    state_path = run / "state.json"
    if not state_path.is_file():
        raise ValueError(f"Run state not found at {state_path}")

    state = read_json(state_path) or {}
    if state.get("status") in ("launching", "planning", "merging", "resuming"):
        raise ValueError(f"Run is currently active ({state.get('status')})")

    workers = state.get("workers", [])
    target = next((w for w in workers if w.get("id") == worker_id), None)
    if not target:
        raise ValueError(f"Worker {worker_id} not found in run")
    if target.get("status") not in ("failed", "timed_out", "cancelled", "completed_with_errors"):
        raise ValueError(f"Worker {worker_id} status is {target.get('status')}; only failed workers can be retried")

    try:
        result = _run_single_worker_attempt(
            run, state_path, worker_id, with_context=with_context, timeout=timeout, resume=resume
        )

        state = read_json(state_path) or {}
        workspace = Path(state["workspace"])
        base = isolation.Base.from_dict(state["isolation"]) if state.get("isolation") else None
        aggregate = read_json(run / "aggregate.json") or {"task": state["task"], "workers": []}

        finalize_run(run, state, base, aggregate, workspace)
        return {"ok": True, "worker_id": worker_id, "status": result["status"]}
    except Exception as exc:
        state = read_json(state_path) or {}
        state["status"] = "completed_with_errors" if any(w.get("status") == "completed" for w in state.get("workers", [])) else "failed"
        state["error"] = str(exc)
        state["completed_at"] = time.time()
        from . import handoff
        handoff.save(state_path, state, allow_terminal_update=True)
        raise


def resume_worker(run: Path, worker_id: str, timeout: int = DEFAULT_RETRY_TIMEOUT) -> dict:
    """Resume a specific worker's agent session and re-trigger review."""
    return retry_worker(run, worker_id, with_context=True, timeout=timeout, resume=True)


def resume_run(run: Path, worker_id: str | None = None,
               timeout: int = DEFAULT_RETRY_TIMEOUT) -> dict:
    """Resume all incomplete workers in a run (or a specific worker) and re-trigger review."""
    if worker_id is not None:
        return resume_worker(run, worker_id, timeout=timeout)

    state_path = run / "state.json"
    if not state_path.is_file():
        raise ValueError(f"Run state not found at {state_path}")

    state = read_json(state_path) or {}
    if state.get("status") in ("launching", "planning", "merging", "resuming"):
        raise ValueError(f"Run is currently active ({state.get('status')})")

    workers = state.get("workers", [])
    incomplete = [w["id"] for w in workers if w.get("status") not in ("completed",)]

    workspace = Path(state["workspace"])
    base = isolation.Base.from_dict(state["isolation"]) if state.get("isolation") else None
    aggregate = read_json(run / "aggregate.json") or {"task": state["task"], "workers": []}

    if not incomplete:
        finalize_run(run, state, base, aggregate, workspace)
        updated_state = read_json(state_path) or {}
        return {"ok": True, "resumed_workers": [], "status": updated_state.get("status", "completed")}

    if len(incomplete) == 1:
        _run_single_worker_attempt(run, state_path, incomplete[0], with_context=True, timeout=timeout, resume=True)
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(incomplete), 8)) as executor:
            future_to_wid = {
                executor.submit(_run_single_worker_attempt, run, state_path, wid, True, timeout, True): wid
                for wid in incomplete
            }
            for future in concurrent.futures.as_completed(future_to_wid):
                future.result()

    state = read_json(state_path) or {}
    aggregate = read_json(run / "aggregate.json") or {"task": state["task"], "workers": []}
    finalize_run(run, state, base, aggregate, workspace)
    updated_state = read_json(state_path) or {}
    return {"ok": True, "resumed_workers": incomplete, "status": updated_state.get("status", "completed")}
