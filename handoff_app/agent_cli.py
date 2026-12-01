"""CLI adapters and model discovery for handoff agents."""

import base64
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time

from . import process_runner


AGENTS = ("codex", "agy", "claude")
SECRET_ENV_NAME = re.compile(r"(?:^|_)(?:API_KEY|TOKEN|SECRET|PASSWORD|CREDENTIALS?|ACCESS_KEY|PRIVATE_KEY)(?:_|$)")
AUTH_ENV = {"codex": {"OPENAI_API_KEY"}, "agy": {"GOOGLE_API_KEY", "GEMINI_API_KEY"},
            "claude": {"ANTHROPIC_API_KEY"}}
MODEL_CACHE_DIR = Path(os.environ.get("XDG_CACHE_HOME", str(Path.home() / ".cache"))) / "handoff"


def child_environment(agent, source=None):
    """Pass CLI authentication through, but omit unrelated inherited credentials.
    agent=None passes no CLI authentication (for commands that are not agents)."""
    source = os.environ if source is None else source
    allowed = (AUTH_ENV[agent] if agent else set()) | {name.strip() for name in
                                 source.get("HANDOFF_PASSTHROUGH_ENV", "").split(",") if name.strip()}
    return {name: value for name, value in source.items()
            if not SECRET_ENV_NAME.search(name) or name in allowed}


def secret_values(source=None):
    source = os.environ if source is None else source
    return sorted({value for name, value in source.items()
                   if SECRET_ENV_NAME.search(name) and len(value) >= 8}, key=len, reverse=True)


def redact(text, secrets):
    for value in secrets:
        text = text.replace(value, "[REDACTED]")
        text = text.replace(json.dumps(value)[1:-1], "[REDACTED]")
    return text


def private_open(path):
    return os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w")


def account(agent):
    """Return display-only identity details; never expose credential material."""
    if agent == "codex":
        try:
            auth = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))) / "auth.json"
            data = json.loads(auth.read_text())
            if data.get("auth_mode") == "chatgpt":
                status = subprocess.run(["codex", "login", "status"], capture_output=True,
                                        text=True, timeout=5)
                if status.returncode == 0 and "Logged in" in (status.stdout + status.stderr):
                    token = data.get("tokens", {}).get("id_token", "")
                    payload = json.loads(base64.urlsafe_b64decode(token.split(".")[1] + "==="))
                    return {"email": payload.get("email"), "method": "ChatGPT"}
            if data.get("auth_mode") == "apikey" or os.environ.get("OPENAI_API_KEY"):
                return {"method": "API key"}
        except (OSError, ValueError, IndexError, KeyError, subprocess.SubprocessError):
            pass
        return {}
    if agent == "claude":
        try:
            proc = subprocess.run(["claude", "auth", "status", "--json"], capture_output=True,
                                  text=True, timeout=5)
            data = json.loads(proc.stdout)
            if proc.returncode == 0 and data.get("loggedIn"):
                return {"email": data.get("email"), "method": data.get("authMethod"),
                        "organization": data.get("orgName")}
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        return {}
    if agent == "agy":
        return {}
    raise ValueError("Unknown agent: " + agent)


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


def model_cache_key(agent):
    executable = shutil.which(agent)
    if not executable:
        raise FileNotFoundError(agent + " is not installed")
    proc = subprocess.run([executable, "--version"], capture_output=True, text=True,
                          timeout=5, check=True)
    version = (proc.stdout or proc.stderr).strip()
    if not version:
        raise ValueError(agent + " returned no version")
    key = {"executable": str(Path(executable).resolve()), "version": version}
    if agent == "codex":
        source = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))) / "models_cache.json"
        stat = source.stat()
        key["source"] = str(source.resolve())
        key["source_mtime_ns"] = stat.st_mtime_ns
        key["source_size"] = stat.st_size
    return key


def clear_model_cache(agent=None):
    if agent is not None and agent not in AGENTS:
        raise ValueError("Unknown agent: " + agent)
    for name in (agent,) if agent else AGENTS:
        (MODEL_CACHE_DIR / (name + "-models.json")).unlink(missing_ok=True)


def models(agent, refresh=False):
    if agent not in AGENTS:
        raise ValueError("Unknown agent: " + agent)
    key = model_cache_key(agent)
    cache = MODEL_CACHE_DIR / (agent + "-models.json")
    if not refresh:
        try:
            saved = json.loads(cache.read_text())
            if saved.get("key") == key and isinstance(saved.get("models"), list):
                return [tuple(item) for item in saved["models"]]
        except (OSError, ValueError, TypeError, AttributeError):
            pass
    available = discover_models(agent)
    try:
        MODEL_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", dir=MODEL_CACHE_DIR, prefix=agent + "-",
                                         delete=False) as output:
            temporary = Path(output.name)
            json.dump({"key": key, "models": available}, output)
        temporary.replace(cache)
    except OSError:
        pass
    return available


def discover_models(agent):
    if agent == "agy":
        proc = subprocess.run(["agy", "models"], capture_output=True, text=True,
                              timeout=30, check=True)
        return [(line.split("\t", 1)[0], line.split("\t", 1)[-1])
                for line in proc.stdout.splitlines() if "\t" in line]
    if agent == "codex":
        cache = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))) / "models_cache.json"
        data = json.loads(cache.read_text())
        return [(item["slug"], item.get("display_name", item["slug"]))
                for item in data["models"]]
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


def preflight(agent):
    if agent != "agy":
        return
    try:
        proc = subprocess.run(["agy", "--help"], capture_output=True, text=True,
                              timeout=5, check=True, env=child_environment(agent))
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("Cannot inspect Antigravity CLI; install agy 1.2.15 or a compatible "
                         "version with stream-json input/output support") from exc
    help_text = proc.stdout + proc.stderr
    if not all(flag in help_text for flag in ("--input-format", "--output-format", "stream-json",
                                              "--json-schema", "--mode", "--sandbox")):
        raise ValueError("Unsupported Antigravity CLI: stream-json input/output and structured "
                         "results are required. Install agy 1.2.15 or a compatible version.")


def command(agent, model, effort, workspace, prompt, schema, session_id=None, role="leader",
            add_dirs=(), options=None):
    """options: per-run CLI switches. agy_safe drops --dangerously-skip-permissions from every
    Antigravity role; agy_settings passes a settings file (permission rules) via --settings."""
    options = options or {}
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
        args = ["agy", "--input-format", "stream-json", "--model", model, "--output-format", "stream-json",
                "--sandbox"]
        if schema:
            args += ["--json-schema", str(schema)]
        args += ["--mode", "accept-edits" if role == "follower" else "plan"]
        if not options.get("agy_safe"):
            args.append("--dangerously-skip-permissions")
        if options.get("agy_settings"):
            args += ["--settings", str(options["agy_settings"])]
        if effort:
            args += ["--effort", effort]
        if session_id:
            args += ["--conversation", session_id]
        message = {"event": "user", "message": {"content": prompt}}
        return args, json.dumps(message) + "\n"
    if agent == "claude":
        args = ["claude", "-p", "--model", model, "--output-format", "stream-json",
                "--verbose"]
        if schema:
            args += ["--json-schema", schema.read_text()]
        if effort:
            args += ["--effort", effort]
        if role == "follower":
            args += ["--permission-mode", "acceptEdits", "--permission-prompts", "none"]
        else:
            args += ["--permission-mode", "plan", "--permission-prompts", "none"]
        for directory in add_dirs:
            args += ["--add-dir", str(directory)]
        if session_id:
            args += ["--resume", session_id]
        return args, prompt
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


def run(agent, model, effort, workspace, prompt, schema, log, session_id=None, role="leader",
        add_dirs=(), timeout=3600, cancel_path=None, metadata=None, options=None):
    args, stdin_text = command(agent, model, effort, workspace, prompt, schema, session_id, role,
                               add_dirs, options)
    session_event = None
    final_events = []
    timestamp_path = log.with_suffix(".timestamps.jsonl")

    def collect(line):
        nonlocal session_event
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            return
        if not isinstance(event, dict):
            return
        timestamps.write(json.dumps({"at": time.time()}) + "\n")
        timestamps.flush()
        if (agent == "codex" and event.get("type") == "thread.started") or (
                agent == "claude" and event.get("type") == "system"):
            session_event = event
        if (agent == "codex" and event.get("type") == "item.completed" and
                (event.get("item") or {}).get("type") == "agent_message") or (
                agent == "agy" and event.get("event") == "result") or (
                agent == "claude" and event.get("type") == "result"):
            final_events.append(event)
            if len(final_events) > 16:
                del final_events[:-16]
        if metadata is not None:
            if event.get("event") == "init" and event.get("conversation_id"):
                metadata["conversation_id"] = event["conversation_id"]
            elif event.get("type") == "thread.started" and event.get("thread_id"):
                metadata["conversation_id"] = event["thread_id"]
            elif event.get("type") == "system" and event.get("session_id"):
                metadata["conversation_id"] = event["session_id"]
            if event.get("event") == "result" or event.get("type") == "result":
                raw = event.get("result") or {}
                if not isinstance(raw, dict):
                    raw = {}
                metadata["raw_event"] = event
                metadata["usage"] = raw.get("usage", event.get("usage", {}))
                cost = event.get("total_cost_usd")
                if isinstance(cost, (int, float)) and not isinstance(cost, bool):
                    metadata["cost_usd"] = cost
                metadata["conversation_id"] = raw.get("conversation_id", event.get("session_id")) or metadata.get("conversation_id")

    secrets = secret_values()
    with private_open(timestamp_path) as timestamps:
        returncode = process_runner.run(args, workspace, stdin_text, log,
                                        log.parent / (log.stem + ".stderr.txt"), collect,
                                        timeout, cancel_path, env=child_environment(agent))
    if log.is_file():
        try:
            log.chmod(0o600)
            log.write_text(redact(log.read_text(), secrets))
            log.chmod(0o600)
        except OSError:
            pass
    error_path = log.parent / (log.stem + ".stderr.txt")
    if error_path.is_file():
        try:
            error_path.write_text(redact(error_path.read_text(), secrets))
            error_path.chmod(0o600)
        except OSError:
            pass
    if returncode:
        detail = error_path.read_text().strip()[-2000:] if error_path.is_file() else ""
        raise RuntimeError(f"{agent} exited {returncode}; see {log} and {error_path}"
                           + (f"\n{detail}" if detail else ""))
    events = ([session_event] if session_event else []) + final_events
    extracted_id, answer = extract(agent, events, schema,
                                   require_session=(role == "leader" and session_id is None))
    if isinstance(answer, str):
        answer = redact(answer, secrets)
    return extracted_id or session_id, answer
