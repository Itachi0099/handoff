#!/usr/bin/env python3
"""Local dashboard and launcher for handoff runs."""

import argparse
import contextlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
from urllib.parse import parse_qs, urlparse
import uuid

from . import agent_cli
from . import completion
from . import handoff


ROOT = Path(__file__).resolve().parents[1]
if not (ROOT / "schemas").is_dir():
    ROOT = Path(sys.prefix) / "share" / "handoff"
REGISTRY = Path.home() / ".local" / "state" / "codex-antigravity" / "runs.jsonl"
# Run actions capture output with contextlib.redirect_stdout, which swaps the process-wide
# sys.stdout, so they must not overlap across request threads.
ACTION_LOCK = threading.Lock()
RUN_PATHS_LOCK = threading.Lock()
RUN_PATHS_TTL = 2.0
_run_paths_cache = None


def read_json(path):
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return None


ACTIVE_STATUSES = ("launching", "planning", "delegated", "preparing", "workers_running",
                   "merging", "resuming")


def lane(run, state):
    """Board placement derived from state: (needs_you | working | done, reason)."""
    status = state.get("status")
    changes = state.get("changes") or {}
    if status in ACTIVE_STATUSES:
        if status == "launching":
            return "working", "launching"
        from . import run_control
        owner, _ = run_control.supervisor_status(run)
        if owner in ("dead", "stale"):
            return "needs_you", f"supervisor {owner}; cancel to clean up"
        return "working", status.replace("_", " ")
    review = state.get("review") or {}
    if changes.get("state") == "needs_resolution":
        return "needs_you", "apply left merge conflicts to resolve"
    if changes.get("state") == "pending_apply":
        notes = []
        if review.get("verdict") == "request_changes":
            notes.append("review requested changes")
        verification = read_json(Path(run) / "verification.json") or {}
        if verification and not verification.get("passed"):
            notes.append("verification failed")
        if status != "completed":
            notes.append(status.replace("_", " "))
        return "needs_you", "ready to review and apply" + (f" ({', '.join(notes)})" if notes else "")
    if status in ("failed", "completed_with_errors", "timed_out") and state.get("isolation") \
            and not changes.get("worktrees_removed"):
        first = (state.get("error") or status).strip().splitlines()[0][:160]
        return "needs_you", f"{status.replace('_', ' ')}: {first}"
    if changes.get("state") in ("applied", "discarded"):
        return "done", "changes " + changes["state"]
    return "done", (status or "unknown").replace("_", " ")


def display_state(state):
    state = dict(state)
    if state.get("status") == "completed" and any(
        worker.get("status") == "failed" for worker in state.get("workers", [])):
        state["status"] = "completed_with_errors"
    return state


def workspace_info(workspace):
    info = {"project": workspace, "worktree": None, "branch": None}
    if not workspace:
        return info
    try:
        result = subprocess.run(
            ["git", "-C", workspace, "rev-parse", "--show-toplevel",
             "--absolute-git-dir", "--git-common-dir", "--abbrev-ref", "HEAD"],
            capture_output=True, text=True, timeout=2, check=True)
        top, git_dir, common_dir, branch = result.stdout.strip().splitlines()
        common = (Path(workspace) / common_dir).resolve()
        trees = subprocess.run(
            ["git", "-C", workspace, "worktree", "list", "--porcelain"],
            capture_output=True, text=True, timeout=2, check=True)
        first = trees.stdout.splitlines()[0]
        if not first.startswith("worktree "):
            return info
        project = first[len("worktree "):]
        info.update(project=project, branch=branch if branch != "HEAD" else "Detached HEAD")
        if Path(git_dir).resolve() != common:
            info["worktree"] = top
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        pass
    return info


def run_paths():
    global _run_paths_cache
    workspace_root = Path.home() / "Workspace"
    try:
        stat = REGISTRY.stat()
        registry_version = (stat.st_mtime_ns, stat.st_size)
    except OSError:
        registry_version = None
    key = (REGISTRY, workspace_root, registry_version)
    with RUN_PATHS_LOCK:
        now = time.monotonic()
        if _run_paths_cache is not None:
            cached_key, expires, paths = _run_paths_cache
            if cached_key == key and now < expires:
                return dict(paths)
        paths = _scan_run_paths(workspace_root)
        _run_paths_cache = (key, time.monotonic() + RUN_PATHS_TTL, paths)
        return dict(paths)


def _scan_run_paths(workspace_root):
    paths = set()
    if REGISTRY.exists():
        for line in REGISTRY.read_text().splitlines():
            try:
                paths.add(Path(json.loads(line)["run"]))
            except (ValueError, KeyError, TypeError):
                continue
    for pattern in (".handoff/runs/*/state.json",
                    ".handoff/*/runs/*/state.json",
                    "*/.handoff/runs/*/state.json",
                    "*/.handoff/*/runs/*/state.json",
                    "*/*/.handoff/runs/*/state.json",
                    "*/*/.handoff/*/runs/*/state.json"):
        for state_path in workspace_root.glob(pattern):
            paths.add(state_path.parent)
    return {path.name: path for path in paths if (path / "state.json").is_file()}


def stages(run, state):
    files = [("plan", run / "plan.jsonl")]
    worker_ids = [worker.get("id") for worker in state.get("workers", [])]
    if (run / "workers").is_dir():
        worker_ids = sorted(set(worker_ids) | {p.name for p in (run / "workers").iterdir()
                                               if p.is_dir()})
    for worker_id in worker_ids:
        if worker_id:
            directory = run / "workers" / worker_id
            files.append((f"worker:{worker_id}", directory / "events.jsonl"))
            if not (directory / "events.jsonl").exists():
                files.append((f"worker:{worker_id}", directory / "raw.json"))
    files.append(("resume", run / "resume.jsonl"))
    return files


def normalize(stage, event):
    if event.get("event") == "step_update":
        step = event.get("step_update") or {}
        if step.get("step_type") == "tool":
            info = step.get("tool_info") or {}
            return {"stage": stage, "kind": "tool", "state": step.get("state"),
                    "title": step.get("tool_name") or info.get("name") or "Tool",
                    "text": str(info.get("parameters") or info.get("error") or "")[:2000]}
        if step.get("text_delta"):
            return {"stage": stage, "kind": "text", "state": step.get("state"),
                    "text": step["text_delta"]}
        if step.get("subagent_info"):
            return {"stage": stage, "kind": "agent", "text": json.dumps(step["subagent_info"])[:2000]}
    if event.get("event") == "result":
        result = event.get("result") or {}
        return {"stage": stage, "kind": "result", "title": result.get("status", "Result"),
                "text": str(result.get("response") or result.get("structured_output") or "")[:4000]}
    if "status" in event and "event" not in event and "type" not in event:
        return {"stage": stage, "kind": "result", "title": event.get("status"),
                "text": str(event.get("response") or "")[:4000]}
    item = event.get("item") or {}
    event_type = event.get("type", "")
    if event_type.startswith("item."):
        if item.get("type") == "agent_message":
            return {"stage": stage, "kind": "text", "state": event_type,
                    "text": item.get("text", "")}
        if item.get("type") in ("command_execution", "file_change", "mcp_tool_call"):
            return {"stage": stage, "kind": "tool", "state": event_type,
                    "title": item.get("type"),
                    "text": str(item.get("command") or item.get("changes") or "")[:2000]}
    if event_type == "assistant":
        blocks = (event.get("message") or {}).get("content") or []
        parts = [block.get("text", "") for block in blocks if block.get("type") == "text"]
        tools = [block.get("name", "") for block in blocks if block.get("type") == "tool_use"]
        if parts or tools:
            return {"stage": stage, "kind": "tool" if tools else "text",
                    "title": ", ".join(tools) if tools else None,
                    "text": "\n".join(parts)[:4000]}
    if event_type == "result":
        return {"stage": stage, "kind": "result",
                "title": "Error" if event.get("is_error") else "Result",
                "text": str(event.get("result") or event.get("structured_output") or "")[:4000]}
    if event_type in ("turn.failed", "error"):
        return {"stage": stage, "kind": "error", "text": str(event)[:2000]}
    return None


def events_from_file(stage, path, limit=100):
    if not path.is_file():
        return []
    events = []
    timestamp_path = path.with_suffix(".timestamps.jsonl")
    timestamps = []
    if timestamp_path.is_file():
        try:
            with timestamp_path.open() as stream:
                timestamps = [json.loads(line).get("at") for line in stream]
        except (OSError, json.JSONDecodeError):
            timestamps = []
    try:
        with path.open() as stream:
            event_index = 0
            for line in stream:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                normalized = normalize(stage, event)
                if normalized:
                    ts = timestamps[event_index] if event_index < len(timestamps) else None
                    normalized["at"] = ts or event.get("_handoff_at") or event.get("timestamp") or event.get("at")
                    events.append(normalized)
                event_index += 1
    except OSError:
        return []
    return events[-limit:]


token_count = completion.token_count


def tokens_from_file(path):
    turns = []
    result = None
    try:
        with path.open() as stream:
            for line in stream:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(event, dict):
                    continue
                if event.get("type") == "turn.completed":
                    count = token_count(event.get("usage"))
                    if count is not None:
                        turns.append(count)
                elif event.get("type") == "result" or event.get("event") == "result":
                    raw = event.get("result")
                    usage = raw.get("usage") if isinstance(raw, dict) else None
                    if usage is None:  # Gemini reports totals in result.stats
                        usage = event.get("usage") if event.get("usage") is not None else event.get("stats")
                    count = token_count(usage)
                    if count is not None:
                        result = count
                elif event.get("stage") == "plan" and "Planning skipped" in str((event.get("item") or {}).get("text", "")):
                    result = 0
                elif event.get("usage") is not None and result is None:
                    count = token_count(event.get("usage"))
                    if count is not None:
                        result = count
    except OSError:
        pass
    return result if result is not None else sum(turns) if turns else None


def cost_from_file(path):
    """Reported cost in USD from a Claude stream (result.total_cost_usd), or None."""
    cost = None
    try:
        with path.open() as stream:
            for line in stream:
                if "total_cost_usd" not in line:
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                value = event.get("total_cost_usd") if isinstance(event, dict) else None
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    cost = value
    except OSError:
        pass
    return cost


def usage_from_files(paths):
    """Tokens and reported cost summed over several agent streams (a stage that ran more than
    once). Tokens are None when no stream reported any; started when any stream exists."""
    paths = [path for path in paths if path.is_file()]
    counts = [count for count in (tokens_from_file(path) for path in paths) if count is not None]
    costs = [cost for cost in (cost_from_file(path) for path in paths) if cost is not None]
    usage = {"total_tokens": sum(counts) if counts else None, "started": bool(paths)}
    if costs:
        usage["cost_usd"] = sum(costs)
    return usage


def detail(run):
    state = display_state(read_json(run / "state.json") or {})
    plan = read_json(run / "plan.json")
    assignments = (plan or {}).get("workers", [])
    workers = []
    for index, worker in enumerate(state.get("workers", [])):
        worker_id = worker["id"]
        result = read_json(run / "workers" / worker_id / "result.json")
        count = token_count((result or {}).get("usage"))
        if count is None:
            directory = run / "workers" / worker_id
            count = tokens_from_file(directory / "events.jsonl")
            if count is None:
                raw = read_json(directory / "raw.json") or {}
                nested = raw.get("result")
                count = token_count(nested.get("usage") if isinstance(nested, dict)
                                    else raw.get("usage"))
        # Worker-level repair rounds run the same agent again; count them with the worker.
        repairs = usage_from_files(sorted((run / "workers" / worker_id).glob("repair-*.events.jsonl")))
        if repairs["total_tokens"] is not None:
            count = (count or 0) + repairs["total_tokens"]
        cost = (result or {}).get("cost_usd")
        if cost is None:
            cost = cost_from_file(run / "workers" / worker_id / "events.jsonl")
        if repairs.get("cost_usd") is not None:
            cost = (cost or 0) + repairs["cost_usd"]
        assignment = assignments[index] if index < len(assignments) else {}
        workers.append({**worker, "agent": (result or {}).get("agent") or state.get("follower", "agy"),
                        "model": (result or {}).get("model") or state.get("follower_model") or state.get("worker_model"),
                        "effort": state.get("follower_effort"),
                        "criterion": (result or {}).get("success_criterion") or assignment.get("success_criterion"),
                        "result": result, "token_count": count, "cost_usd": cost})
    activity = []
    for stage, path in stages(run, state):
        activity.extend(events_from_file(stage, path, 80))
    plan_skipped = bool(state.get("plan_skipped"))
    leader_usage = {}
    leader_usage["plan"] = usage_from_files([run / "plan.jsonl"])
    if plan_skipped:
        leader_usage["plan"]["total_tokens"] = 0
    # Each review before a repair round is kept as resume-N.jsonl; the last is resume.jsonl.
    leader_usage["resume"] = usage_from_files([run / "resume.jsonl",
                                               *sorted(run.glob("resume-*.jsonl"))])
    # Run-level repair rounds (the worker agent on the combined tree).
    leader_usage["repair"] = usage_from_files(sorted(run.glob("repairs/*/events.jsonl")))
    try:
        brief = completion.summary(run, state)
    except Exception as exc:  # the page must still render
        brief = {"error": f"summary unavailable: {exc}"}
    run_lane, reason = lane(run, state)
    return {"id": run.name, "path": str(run), "state": state,
            "summary": brief, "lane": run_lane, "lane_reason": reason,
            "plan": plan, "workers": workers,
            "leader_usage": leader_usage,
            "aggregate": read_json(run / "aggregate.json"),
            "activity": activity, "final": (run / "final.txt").read_text()
            if (run / "final.txt").is_file() else None}


def fingerprint(run, state):
    paths = [run / "state.json", run / "plan.json", run / "aggregate.json", run / "final.txt", run / "final.patch"]
    paths += [path for _, path in stages(run, state)]
    paths += [run / "workers" / worker.get("id", "") / "result.json"
              for worker in state.get("workers", [])]
    paths += [run / "workers" / worker.get("id", "") / "diff.patch"
              for worker in state.get("workers", [])]
    result = []
    for path in paths:
        try:
            stat = path.stat()
            result.append((str(path), stat.st_mtime_ns, stat.st_size))
        except OSError:
            continue
    return tuple(result)


def _string_list(body, key, limit=20):
    value = body.get(key)
    if value is None:
        return []
    if (not isinstance(value, list) or len(value) > limit
            or any(not isinstance(item, str) or not item.strip() or len(item) > 500
                   or "\0" in item for item in value)):
        raise ValueError(f"{key} must be a list of up to {limit} non-empty strings")
    return [item.strip() for item in value]


def gate_arguments(body):
    """Validated gate and safety options from the new-run form, as `handoff start` flags.
    Passed as argv to a subprocess without a shell; handoff.start validates them again."""
    args = []
    for command in _string_list(body, "verify_cmds", 10):
        args.append("--verify-cmd=" + command)
    reviewer = body.get("reviewer")
    if reviewer is not None:
        if reviewer not in agent_cli.AGENTS:
            raise ValueError("Unknown reviewer agent")
        args += ["--reviewer", reviewer]
        model = body.get("reviewer_model")
        if model is not None:
            handoff.validate_agent_value("model", model)
            args += ["--reviewer-model", model]
    rounds = body.get("repair_rounds", 0)
    if type(rounds) is not int or not 0 <= rounds <= handoff.MAX_REPAIR_ROUNDS:
        raise ValueError(f"repair_rounds must be 0-{handoff.MAX_REPAIR_ROUNDS}")
    if rounds:
        args += ["--repair-rounds", str(rounds)]
    allow, deny = _string_list(body, "allow_paths"), _string_list(body, "deny_paths")
    limit = body.get("max_changed_files")
    handoff.scope_settings(allow, deny, limit)
    for pattern in allow:
        args.append("--allow-path=" + pattern)
    for pattern in deny:
        args.append("--deny-path=" + pattern)
    if limit is not None:
        args += ["--max-changed-files", str(limit)]
    for key, flag in (("independent_review", "--independent-review"), ("agy_safe", "--agy-safe"),
                      ("gemini_safe", "--gemini-safe"), ("notify", "--notify")):
        value = body.get(key, False)
        if type(value) is not bool:
            raise ValueError(f"{key} must be a boolean")
        if value:
            args.append(flag)
    return args


class DashboardServer(ThreadingHTTPServer):
    daemon_threads = True
    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionAbortedError,
                                           ConnectionResetError)):
            return
        super().handle_error(request, client_address)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format_string, *args):
        pass

    def json_response(self, value, status=200):
        body = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self.check_host():
            return
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/api/health":
            self.json_response({"status": "ok", "service": "handoff"})
            return
        if path == "/":
            body = (ROOT / "web" / "index.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        assets = {"/assets/agent-codex.svg": "image/svg+xml",
                  "/assets/agent-claude.svg": "image/svg+xml",
                  "/assets/agent-antigravity.svg": "image/svg+xml",
                  "/assets/agent-gemini.svg": "image/svg+xml"}
        assets.update({"/assets/" + name: mime + "; charset=utf-8"
                       for mime, names in (("text/css", ("mission.css", "graph.css")),
                                           ("text/javascript", ("graph.js", "commands.js")))
                       for name in names})
        if path in assets:
            body = (ROOT / "web" / path.lstrip("/")).read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", assets[path])
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/api/options":
            workspaces = list(dict.fromkeys(row["workspace"] for row in self.list_runs()
                                            if row["workspace"]))
            self.json_response({"agents": {agent: {"installed": bool(shutil.which(agent)),
                                                   "path": shutil.which(agent),
                                                   "account": agent_cli.account(agent) if shutil.which(agent) else {}}
                                           for agent in agent_cli.AGENTS},
                                "workspaces": workspaces,
                                "default_workspace": str(Path.cwd())})
            return
        if path == "/api/models":
            query = parse_qs(parsed.query)
            agent = query.get("agent", [""])[0]
            model = query.get("model", [""])[0]
            if agent not in agent_cli.AGENTS:
                self.json_response({"error": "Unknown agent"}, 400)
                return
            if not shutil.which(agent):
                self.json_response({"error": agent + " is not installed"}, 400)
                return
            try:
                models = agent_cli.models(agent, refresh=query.get("refresh", [""])[0] == "1")
                selected_model = model or (models[0][0] if models else "")
                self.json_response({"models": models,
                                    "efforts": agent_cli.efforts(agent, selected_model)})
            except (OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
                self.json_response({"models": [], "error": str(exc)})
            return
        if path == "/api/runs":
            self.json_response(self.list_runs())
            return
        parts = path.strip("/").split("/")
        if len(parts) >= 3 and parts[:2] == ["api", "runs"]:
            run = run_paths().get(parts[2])
            if not run:
                self.json_response({"error": "Run not found"}, 404)
                return
            if len(parts) == 3:
                self.json_response(detail(run))
                return
            if len(parts) == 4 and parts[3] == "stream":
                self.stream(run)
                return
            if parts[3] == "diff":
                query = parse_qs(parsed.query)
                worker = query.get("worker", [None])[0]
                if len(parts) == 5:
                    if worker is not None and worker != parts[4]:
                        self.json_response({"error": "Conflicting worker selector"}, 400)
                        return
                    worker = parts[4]
                elif len(parts) > 5:
                    self.json_response({"error": "Not found"}, 404)
                    return

                if worker is not None:
                    if not (isinstance(worker, str) and len(worker) == 2 and worker.isdigit()):
                        self.json_response({"error": "Worker ID must be two digits, for example 01"}, 400)
                        return
                    diff_file = run / "workers" / worker / "diff.patch"
                else:
                    state = read_json(run / "state.json") or {}
                    changes_patch = (state.get("changes") or {}).get("patch")
                    diff_file = Path(changes_patch) if changes_patch else run / "final.patch"

                try:
                    resolved_patch = diff_file.resolve()
                    resolved_run = run.resolve()
                    if not resolved_patch.is_relative_to(resolved_run):
                        self.json_response({"error": "Path traversal detected"}, 400)
                        return
                except (ValueError, RuntimeError):
                    self.json_response({"error": "Invalid patch path"}, 400)
                    return

                if not resolved_patch.is_file():
                    self.json_response({"error": f"Patch not found: {diff_file.name}"}, 404)
                    return

                try:
                    patch_text = resolved_patch.read_text(errors="replace")
                except OSError as exc:
                    self.json_response({"error": f"Could not read patch: {exc}"}, 500)
                    return

                if self.headers.get("Accept") == "text/plain":
                    body = patch_text.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                self.json_response({
                    "diff": patch_text,
                    "worker": worker,
                    "path": str(resolved_patch),
                    "filename": resolved_patch.name
                })
                return
        self.json_response({"error": "Not found"}, 404)

    def list_runs(self):
        rows = []
        workspaces = {}
        for run in run_paths().values():
            state = read_json(run / "state.json")
            if state:
                state = display_state(state)
                run_lane, reason = lane(run, state)
                workspace = state.get("workspace", "")
                if workspace not in workspaces:
                    workspaces[workspace] = workspace_info(workspace)
                rows.append({"id": run.name, "path": str(run),
                             "workspace": workspace, **workspaces[workspace],
                             "task": state.get("task", ""),
                             "status": state.get("status", "unknown"),
                             "started_at": state.get("started_at", run.stat().st_mtime),
                             "leader": state.get("leader", "codex"),
                             "follower": state.get("follower", "agy"),
                             "worker_count": state.get("worker_count", 0),
                             "workers": state.get("workers", []),
                             "lane": run_lane, "lane_reason": reason,
                             "review_verdict": (state.get("review") or {}).get("verdict"),
                             "changes_state": (state.get("changes") or {}).get("state"),
                             "shortstat": (state.get("changes") or {}).get("shortstat")})
        rows.sort(key=lambda row: row["started_at"], reverse=True)
        return rows

    def check_host(self):
        # Reject DNS-rebinding requests: a hostile page that resolves to 127.0.0.1 still
        # sends its own name in Host, and must not read runs, diffs or account details.
        host = self.headers.get("Host", "")
        if host.split(":", 1)[0] not in ("127.0.0.1", "localhost"):
            self.json_response({"error": "Localhost requests only"}, 403)
            return False
        return True

    def check_security(self):
        origin = self.headers.get("Origin")
        host = self.headers.get("Host", "")
        if not self.check_host():
            return False
        if origin and origin != "http://" + host:
            self.json_response({"error": "Cross-origin requests are blocked"}, 403)
            return False
        if self.headers.get("Content-Type", "").split(";", 1)[0] != "application/json":
            self.json_response({"error": "Expected application/json"}, 415)
            return False
        return True

    def read_json_body(self):
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if size < 1 or size > 65536:
                raise ValueError("Request must be 1–65536 bytes")
            body = json.loads(self.rfile.read(size))
            if not isinstance(body, dict):
                raise ValueError("Expected a JSON object")
            return body
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            self.json_response({"error": str(exc)}, 400)
            return None

    def do_POST(self):
        if not self.check_security():
            return
        body = self.read_json_body()
        if body is None:
            return

        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/api/runs":
            self.handle_create_run(body)
            return

        parts = path.strip("/").split("/")
        if len(parts) == 6 and parts[0] == "api" and parts[1] == "runs" and parts[3] == "workers" and parts[5] in ("retry", "resume"):
            run_id = parts[2]
            worker_id = parts[4]
            action = parts[5]
            run = run_paths().get(run_id)
            if not run:
                self.json_response({"error": "Run not found"}, 404)
                return
            resume = (action == "resume") or bool(body.get("resume"))
            self.handle_retry_worker(run, worker_id, body, resume=resume)
            return

        if len(parts) == 4 and parts[0] == "api" and parts[1] == "runs" and parts[3] == "resume":
            run_id = parts[2]
            run = run_paths().get(run_id)
            if not run:
                self.json_response({"error": "Run not found"}, 404)
                return
            self.handle_resume_run(run, body)
            return

        if len(parts) == 4 and parts[0] == "api" and parts[1] == "runs" and parts[3] in ("apply", "discard", "cancel"):
            run_id = parts[2]
            action = parts[3]
            run = run_paths().get(run_id)
            if not run:
                self.json_response({"error": "Run not found"}, 404)
                return
            handler = {"apply": self.handle_apply_run, "discard": self.handle_discard_run,
                       "cancel": self.handle_cancel_run}[action]
            with ACTION_LOCK:
                handler(run, body)
            return

        self.json_response({"error": "Not found"}, 404)

    def handle_apply_run(self, run, body):
        extra_keys = set(body.keys()) - {"dry_run", "keep"}
        if extra_keys:
            self.json_response({"error": f"Unexpected field(s): {', '.join(sorted(extra_keys))}"}, 400)
            return
        dry_run = body.get("dry_run", False)
        keep = body.get("keep", False)
        if type(dry_run) is not bool:
            self.json_response({"error": "dry_run must be a boolean"}, 400)
            return
        if type(keep) is not bool:
            self.json_response({"error": "keep must be a boolean"}, 400)
            return

        stdout_buf = io.StringIO()
        apply_result = None
        try:
            with contextlib.redirect_stdout(stdout_buf):
                res = handoff.apply_run(run, dry_run=dry_run, keep=keep)
                if isinstance(res, dict):
                    apply_result = res
        except ValueError as exc:
            self.json_response({"error": str(exc)}, 409)
            return
        except SystemExit as exc:
            captured = stdout_buf.getvalue().strip()
            res = {}
            if captured:
                try:
                    res = json.loads(captured)
                except Exception:
                    pass
            self.json_response({
                "error": str(exc),
                "applied": False,
                "clean": res.get("clean", False),
                "conflicts": res.get("conflicts", []),
                "dry_run": False,
                "result": res
            }, 409)
            return
        except Exception as exc:
            self.json_response({"error": str(exc)}, 500)
            return

        captured = stdout_buf.getvalue().strip()
        captured_result = {}
        if captured:
            try:
                captured_result = json.loads(captured)
            except Exception:
                pass

        state = read_json(run / "state.json") or {}
        changes = state.get("changes") or {}
        apply_result = apply_result or captured_result or changes.get("apply_result") or {}

        applied = apply_result.get("applied", False) if dry_run else apply_result.get("applied", True)
        clean = apply_result.get("clean", False)
        conflicts = apply_result.get("conflicts", [])

        self.json_response({
            "ok": True,
            "dry_run": dry_run,
            "applied": applied,
            "clean": clean,
            "conflicts": conflicts,
            "state": changes.get("state"),
            "result": apply_result
        }, 200)

    def handle_discard_run(self, run, body):
        if body:
            self.json_response({"error": "discard takes no parameters"}, 400)
            return
        stdout_buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(stdout_buf):
                handoff.discard_run(run)
        except ValueError as exc:
            self.json_response({"error": str(exc)}, 409)
            return
        except Exception as exc:
            self.json_response({"error": str(exc)}, 500)
            return
        state = read_json(run / "state.json") or {}
        self.json_response({"ok": True, "status": "discarded", "id": run.name, "changes": state.get("changes")}, 200)

    def handle_cancel_run(self, run, body):
        extra_keys = set(body.keys()) - {"force"}
        if extra_keys:
            self.json_response({"error": f"Unexpected field(s): {', '.join(sorted(extra_keys))}"}, 400)
            return
        force = body.get("force", False)
        if type(force) is not bool:
            self.json_response({"error": "force must be a boolean"}, 400)
            return
        stdout_buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(stdout_buf):
                handoff.cancel_run(run, force=force)
        except ValueError as exc:
            self.json_response({"error": str(exc)}, 409)
            return
        except Exception as exc:
            self.json_response({"error": str(exc)}, 500)
            return
        state = read_json(run / "state.json") or {}
        self.json_response({"ok": True, "status": state.get("status", "cancelled"), "id": run.name}, 200)

    def handle_retry_worker(self, run, worker_id, body, resume: bool = False):
        extra_keys = set(body.keys()) - {"with_context", "resume"}
        if extra_keys:
            self.json_response({"error": f"Unexpected field(s): {', '.join(sorted(extra_keys))}"}, 400)
            return
        with_context = body.get("with_context", True)
        if type(with_context) is not bool:
            self.json_response({"error": "with_context must be a boolean"}, 400)
            return
        if "resume" in body:
            resume = bool(body["resume"])
        if not (isinstance(worker_id, str) and len(worker_id) == 2 and worker_id.isdigit()):
            self.json_response({"error": "Worker ID must be two digits, for example 01"}, 400)
            return

        state = read_json(run / "state.json") or {}
        if state.get("status") in ("launching", "planning", "merging", "resuming"):
            self.json_response({"error": f"Run is currently active ({state.get('status')})"}, 409)
            return
        workers = state.get("workers", [])
        worker = next((w for w in workers if w.get("id") == worker_id), None)
        if not worker:
            self.json_response({"error": f"Worker {worker_id} not found"}, 404)
            return
        if worker.get("status") not in ("failed", "timed_out", "cancelled", "completed_with_errors"):
            self.json_response({"error": f"Worker {worker_id} is {worker.get('status')}; only failed workers can be retried"}, 400)
            return

        from . import worker_retry

        def run_retry_async():
            with ACTION_LOCK:
                try:
                    worker_retry.retry_worker(run, worker_id, with_context=with_context, resume=resume)
                except Exception:
                    pass

        thread = threading.Thread(target=run_retry_async, daemon=True)
        thread.start()
        self.json_response({"ok": True, "worker_id": worker_id, "status": "workers_running", "with_context": with_context, "resume": resume}, 202)

    def handle_resume_run(self, run, body):
        extra_keys = set(body.keys()) - {"worker_id", "timeout"}
        if extra_keys:
            self.json_response({"error": f"Unexpected field(s): {', '.join(sorted(extra_keys))}"}, 400)
            return
        worker_id = body.get("worker_id")
        if worker_id is not None and not (isinstance(worker_id, str) and len(worker_id) == 2 and worker_id.isdigit()):
            self.json_response({"error": "Worker ID must be two digits, for example 01"}, 400)
            return

        state = read_json(run / "state.json") or {}
        if state.get("status") in ("launching", "planning", "merging", "resuming"):
            self.json_response({"error": f"Run is currently active ({state.get('status')})"}, 409)
            return

        from . import worker_retry

        def run_resume_async():
            with ACTION_LOCK:
                try:
                    worker_retry.resume_run(run, worker_id=worker_id)
                except Exception:
                    pass

        thread = threading.Thread(target=run_resume_async, daemon=True)
        thread.start()
        self.json_response({"ok": True, "worker_id": worker_id, "status": "resuming"}, 202)

    def handle_create_run(self, body):
        try:
            task = body.get("task", "")
            if not isinstance(task, str) or not task.strip() or len(task) > 20000:
                raise ValueError("Enter a task (up to 20000 characters)")
            workspace_value = body.get("workspace")
            if not isinstance(workspace_value, str) or not workspace_value.strip():
                raise ValueError("Choose an existing workspace directory")
            workspace = Path(workspace_value).expanduser().resolve()
            if not workspace.is_dir():
                raise ValueError("Choose an existing workspace directory")
            count = body.get("workers")
            if type(count) is not int or count not in range(1, 5):
                raise ValueError("Choose 1–4 parallel workers")

            plan_doc_value = body.get("plan_document") or body.get("plan_file")
            skip_planning = bool(body.get("skip_planning") or plan_doc_value)
            loaded_plan = None
            if skip_planning:
                if not plan_doc_value or not isinstance(plan_doc_value, str) or not plan_doc_value.strip():
                    raise ValueError("Provide a plan document path or content to skip planning")
                from . import plan_loader
                try:
                    loaded_plan = plan_loader.load_plan(plan_doc_value, workspace=workspace, default_count=count)
                    count = len(loaded_plan["workers"])
                except Exception as exc:
                    raise ValueError(f"Invalid plan document: {exc}")

            leader = body.get("leader") or "codex"
            follower = body.get("follower") or "agy"
            for agent in (leader, follower):
                if agent not in agent_cli.AGENTS or not shutil.which(agent):
                    raise ValueError(f"{agent} is not an installed agent CLI")
            models = (body.get("leader_model"), body.get("follower_model"))
            if any(not isinstance(model, str) or not model.strip() or len(model) > 200
                   for model in models):
                raise ValueError("Choose a model for each agent")
            for model in models:
                handoff.validate_agent_value("model", model)
            efforts = (body.get("leader_effort", "default"),
                       body.get("follower_effort", "default"))
            for agent, model, effort in zip((leader, follower), models, efforts):
                if effort not in ["default"] + agent_cli.efforts(agent, model):
                    raise ValueError(f"Invalid effort for {agent}: {effort}")
            gate_args = gate_arguments(body)
        except (ValueError, TypeError) as exc:
            self.json_response({"error": str(exc)}, 400)
            return
        run_id = str(uuid.uuid4())
        run = workspace / ".handoff" / "runs" / run_id
        initial = {"status": "launching", "task": task.strip(),
                   "workspace": str(workspace), "leader": leader, "follower": follower,
                   "leader_model": models[0], "follower_model": models[1],
                   "leader_effort": efforts[0], "follower_effort": efforts[1],
                   "worker_count": count, "started_at": time.time()}
        try:
            run.mkdir(parents=True)
            plan_file_arg = None
            if loaded_plan:
                cand = (workspace / plan_doc_value).resolve() if not Path(plan_doc_value).is_absolute() else Path(plan_doc_value).resolve()
                if cand.is_file():
                    plan_file_arg = str(cand)
                else:
                    saved_path = run / "provided_plan.json"
                    saved_path.write_text(json.dumps(loaded_plan, indent=2) + "\n")
                    plan_file_arg = str(saved_path)

            handoff.save(run / "state.json", initial)
            REGISTRY.parent.mkdir(parents=True, exist_ok=True)
            with REGISTRY.open("a") as registry:
                registry.write(json.dumps({"run": str(run), "workspace": str(workspace),
                                           "started_at": initial["started_at"]}) + "\n")
            command = [sys.executable, str(ROOT / "handoff.py"), "start", task.strip(),
                       "--workers", str(count), "--workspace", str(workspace),
                       "--leader", leader, "--leader-model", models[0],
                       "--leader-effort", efforts[0], "--follower", follower,
                       "--follower-model", models[1], "--follower-effort", efforts[1],
                       "--run-id", run_id]
            if plan_file_arg:
                command.extend(["--plan-file", plan_file_arg])
            command.extend(gate_args)
            with (run / "launch.stdout.txt").open("w") as stdout, \
                    (run / "launch.stderr.txt").open("w") as stderr:
                subprocess.Popen(command, cwd=workspace, stdin=subprocess.DEVNULL,
                                 stdout=stdout, stderr=stderr, start_new_session=True)
        except OSError as exc:
            if run.is_dir():
                initial["status"] = "failed"
                initial["error"] = str(exc)
                handoff.save(run / "state.json", initial)
            self.json_response({"error": str(exc)}, 500)
            return
        self.json_response({"id": run_id, "path": str(run)}, 202)

    def stream(self, run):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        previous = None
        try:
            while True:
                state = display_state(read_json(run / "state.json") or {})
                current = fingerprint(run, state)
                if current != previous:
                    self.send_event("snapshot", detail(run))
                    previous = current
                self.wfile.write(b": heartbeat\n\n")
                self.wfile.flush()
                time.sleep(1)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return

    def send_event(self, kind, value):
        self.wfile.write(f"event: {kind}\ndata: {json.dumps(value)}\n\n".encode())
        self.wfile.flush()


def main():
    parser = argparse.ArgumentParser(description="Local handoff dashboard")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    try:
        server = DashboardServer(("127.0.0.1", args.port), Handler)
    except OSError as exc:
        if exc.errno == 48:
            print(f"Error: port {args.port} is already in use.", file=sys.stderr)
            print(f"You can specify a different port with: handoff ui --port <number>", file=sys.stderr)
            sys.exit(1)
        raise
    print(f"Handoff dashboard: http://127.0.0.1:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
