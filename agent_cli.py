"""CLI adapters and model discovery for handoff agents."""

import json
import os
from pathlib import Path
import re
import subprocess


AGENTS = ("codex", "agy", "claude")


def efforts(agent, model):
    if agent == "codex":
        try:
            cache = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))) / "models_cache.json"
            for item in json.loads(cache.read_text()).get("models", []):
                if item.get("slug") == model:
                    return [entry["effort"] for entry in item.get("supported_reasoning_levels", [])]
        except (OSError, ValueError, KeyError):
            pass
        return ["low", "medium", "high"]
    if agent == "agy":
        return ["low", "medium", "high", "max"]
    if agent == "claude":
        return ["low", "medium", "high", "xhigh", "max"]
    raise ValueError("Unknown agent: " + agent)


def models(agent):
    if agent == "agy":
        proc = subprocess.run(["agy", "models"], capture_output=True, text=True,
                              timeout=30, check=True)
        return [(line.split("\t", 1)[0], line.split("\t", 1)[-1])
                for line in proc.stdout.splitlines() if "\t" in line]
    if agent == "codex":
        cache = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))) / "models_cache.json"
        data = json.loads(cache.read_text())
        return [(item["slug"], item.get("display_name", item["slug"]))
                for item in data["models"] if item.get("visibility") == "list"]
    if agent == "claude":
        proc = subprocess.run(["claude", "--help"], capture_output=True, text=True,
                              timeout=15, check=True)
        match = re.search(r"alias for the latest model \(e\.g\.\s*'([^']+)'\s*,\s*'([^']+)'\s*,\s*or\s*'([^']+)'", proc.stdout)
        if not match:
            return []
        return [(alias, alias + " (CLI alias)") for alias in match.groups()]
    raise ValueError("Unknown agent: " + agent)


def choose(label, options, default):
    print("\n" + label + ":")
    for index, (value, name) in enumerate(options, 1):
        print(f"  {index}. {name}" + (f" [{value}]" if name != value else ""))
    if default and default not in [value for value, _ in options]:
        print(f"  Current: {default}")
    suffix = f" [{default}]" if default else ""
    answer = input(f"Select number or enter ID{suffix}: ").strip()
    if not answer:
        return default
    if answer.isdigit() and 1 <= int(answer) <= len(options):
        return options[int(answer) - 1][0]
    return answer


def command(agent, model, effort, workspace, prompt, schema, session_id=None, role="leader"):
    if agent == "codex":
        args = ["codex", "exec", "--skip-git-repo-check", "-C", str(workspace),
                "-m", model, "--json"]
        if effort:
            args += ["-c", f'model_reasoning_effort="{effort}"']
        if role == "follower":
            args += ["-s", "workspace-write", "-c", 'approval_policy="never"']
        else:
            args += ["-s", "read-only"]
        if schema:
            args += ["--output-schema", str(schema)]
        if session_id:
            args += ["resume", session_id]
        return args + ["-"], prompt
    if agent == "agy":
        args = ["agy", "-p", prompt, "--model", model, "--output-format", "stream-json",
                "--sandbox"]
        if schema:
            args += ["--json-schema", str(schema)]
        if role == "follower":
            args += ["--mode", "accept-edits", "--dangerously-skip-permissions"]
        else:
            args += ["--mode", "plan"]
        if effort:
            args += ["--effort", effort]
        if session_id:
            args += ["--conversation", session_id]
        return args, None
    if agent == "claude":
        args = ["claude", "-p", prompt, "--model", model, "--output-format", "stream-json",
                "--verbose"]
        if schema:
            args += ["--json-schema", schema.read_text()]
        if effort:
            args += ["--effort", effort]
        if role == "follower":
            args += ["--permission-mode", "acceptEdits", "--permission-prompts", "none"]
        else:
            args += ["--permission-mode", "plan", "--permission-prompts", "none"]
        if session_id:
            args += ["--resume", session_id]
        return args, None
    raise ValueError("Unknown agent: " + agent)


def extract(agent, events, schema, require_session=True):
    session_id = None
    answer = None
    for event in events:
        if agent == "codex":
            if event.get("type") == "thread.started":
                session_id = event.get("thread_id")
            item = event.get("item") or {}
            if event.get("type") == "item.completed" and item.get("type") == "agent_message":
                answer = item.get("text")
        elif agent == "agy" and event.get("event") == "result":
            result = event.get("result") or {}
            if result.get("status") != "SUCCESS":
                raise RuntimeError("Antigravity result: " + str(result.get("error") or result.get("status")))
            session_id = result.get("conversation_id") or session_id
            answer = result.get("structured_output") or result.get("response")
        elif agent == "claude":
            if event.get("type") in ("system", "result"):
                session_id = event.get("session_id") or session_id
            if event.get("type") == "result":
                if event.get("is_error"):
                    raise RuntimeError("Claude result: " + str(event.get("result")))
                answer = event.get("structured_output") or event.get("result")
    if require_session and not session_id:
        raise RuntimeError(agent + " returned no resumable session ID")
    if isinstance(answer, str) and schema:
        answer = json.loads(answer)
    if schema and not isinstance(answer, dict):
        raise RuntimeError(agent + " returned no structured result")
    if answer is None:
        raise RuntimeError(agent + " returned no final message")
    return session_id, answer


def run(agent, model, effort, workspace, prompt, schema, log, session_id=None, role="leader"):
    args, stdin_text = command(agent, model, effort, workspace, prompt, schema, session_id, role)
    events = []
    with log.open("w") as output, (log.parent / (log.stem + ".stderr.txt")).open("w") as error:
        proc = subprocess.Popen(args, cwd=workspace, stdin=subprocess.PIPE if stdin_text else subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=error, text=True, bufsize=1)
        if stdin_text:
            proc.stdin.write(stdin_text)
            proc.stdin.close()
        for line in proc.stdout:
            output.write(line)
            output.flush()
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                pass
        returncode = proc.wait()
    if returncode:
        raise RuntimeError(f"{agent} exited {returncode}; see {log} and {log.stem}.stderr.txt")
    extracted_id, answer = extract(agent, events, schema,
                                   require_session=(role == "leader" and session_id is None))
    return extracted_id or session_id, answer
