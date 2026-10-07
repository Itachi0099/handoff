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
from . import handoff


ROOT = Path(__file__).resolve().parents[1]
if not (ROOT / "schemas").is_dir():
    ROOT = Path(sys.prefix) / "share" / "handoff"
REGISTRY = Path.home() / ".local" / "state" / "codex-antigravity" / "runs.jsonl"
# Run actions capture output with contextlib.redirect_stdout, which swaps the process-wide
# sys.stdout, so they must not overlap across request threads.
ACTION_LOCK = threading.Lock()


def read_json(path):
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return None


def display_state(state):
    state = dict(state)
    if state.get("status") == "completed" and any(
        worker.get("status") == "failed" for worker in state.get("workers", [])):
        state["status"] = "completed_with_errors"
    return state


def run_paths():
    paths = set()
    if REGISTRY.exists():
        for line in REGISTRY.read_text().splitlines():
            try:
                paths.add(Path(json.loads(line)["run"]))
            except (ValueError, KeyError, TypeError):
                continue
    workspace_root = Path.home() / "Workspace"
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


def detail(run):
    state = display_state(read_json(run / "state.json") or {})
    plan = read_json(run / "plan.json")
    assignments = (plan or {}).get("workers", [])
    workers = []
    for index, worker in enumerate(state.get("workers", [])):
        worker_id = worker["id"]
        result = read_json(run / "workers" / worker_id / "result.json")
        assignment = assignments[index] if index < len(assignments) else {}
        workers.append({**worker, "agent": (result or {}).get("agent") or state.get("follower", "agy"),
                        "model": (result or {}).get("model") or state.get("follower_model") or state.get("worker_model"),
                        "effort": state.get("follower_effort"),
                        "criterion": (result or {}).get("success_criterion") or assignment.get("success_criterion"),
                        "result": result})
    activity = []
    for stage, path in stages(run, state):
        activity.extend(events_from_file(stage, path, 80))
    return {"id": run.name, "path": str(run), "state": state,
            "plan": plan, "workers": workers,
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
                  "/assets/agent-antigravity.svg": "image/svg+xml"}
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
        for run in run_paths().values():
            state = read_json(run / "state.json")
            if state:
                state = display_state(state)
                rows.append({"id": run.name, "path": str(run),
                             "workspace": state.get("workspace", ""),
                             "task": state.get("task", ""),
                             "status": state.get("status", "unknown"),
                             "started_at": state.get("started_at", run.stat().st_mtime),
                             "leader": state.get("leader", "codex"),
                             "follower": state.get("follower", "agy"),
                             "worker_count": state.get("worker_count", 0),
                             "workers": state.get("workers", [])})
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
            (run / "state.json").write_text(json.dumps(initial))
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
            with (run / "launch.stdout.txt").open("w") as stdout, \
                    (run / "launch.stderr.txt").open("w") as stderr:
                subprocess.Popen(command, cwd=workspace, stdin=subprocess.DEVNULL,
                                 stdout=stdout, stderr=stderr, start_new_session=True)
        except OSError as exc:
            if run.is_dir():
                initial["status"] = "failed"
                initial["error"] = str(exc)
                (run / "state.json").write_text(json.dumps(initial))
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
    server = DashboardServer(("127.0.0.1", args.port), Handler)
    print(f"Handoff dashboard: http://127.0.0.1:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
