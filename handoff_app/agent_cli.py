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


AGENTS = ("codex", "agy", "claude", "gemini")
SECRET_ENV_NAME = re.compile(r"(?:^|_)(?:API_KEY|TOKEN|SECRET|PASSWORD|CREDENTIALS?|ACCESS_KEY|PRIVATE_KEY)(?:_|$)")
AUTH_ENV = {"codex": {"OPENAI_API_KEY"}, "agy": {"GOOGLE_API_KEY", "GEMINI_API_KEY"},
            "claude": {"ANTHROPIC_API_KEY"},
            # Gemini CLI reads these itself (Vertex express key, service-account key file path,
            # Code Assist access token). GOOGLE_CLOUD_PROJECT/LOCATION and
            # GOOGLE_GENAI_USE_VERTEXAI have no credential-like name and pass like any variable.
            "gemini": {"GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS",
                       "GOOGLE_CLOUD_ACCESS_TOKEN"}}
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


GEMINI_AUTH_NAMES = {"vertex-ai": "Vertex AI", "gemini-api-key": "Gemini API key",
                     "oauth-personal": "Google login", "compute-default-credentials": "Compute ADC"}
GEMINI_PROJECT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.:_-]{0,99}$")
GEMINI_LOCATION = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
GEMINI_SCHEMA_INSTRUCTION = (
    "\n\nFinal answer format: end with exactly one JSON object and nothing after it. No prose "
    "around it and no Markdown fence. It must validate against this JSON Schema:\n")
GEMINI_READONLY_POLICY = """# Written by handoff. Leader planning and review run gemini in plan mode; headless plan
# mode still auto-approves exit_plan_mode (which switches to yolo) and allows writing .md
# plan files. These rules keep those roles read-only.
[[rule]]
toolName = ["exit_plan_mode", "write_file", "replace", "run_shell_command"]
decision = "deny"
priority = 990
denyMessage = "handoff runs this role read-only."
"""


def gemini_options_env(options):
    """Vertex project and location from --gemini-project/--gemini-location (gemini only)."""
    options = options or {}
    env = {}
    if options.get("gemini_project"):
        env["GOOGLE_CLOUD_PROJECT"] = options["gemini_project"]
    if options.get("gemini_location"):
        env["GOOGLE_CLOUD_LOCATION"] = options["gemini_location"]
    return env


def agent_environment(agent, options=None, source=None):
    env = child_environment(agent, source)
    if agent == "gemini":
        env.update(gemini_options_env(options))
    return env


def gemini_home(source=None):
    source = os.environ if source is None else source
    return Path(source.get("GEMINI_CLI_HOME") or source.get("HOME") or str(Path.home()))


def _json_file(path):
    try:
        data = json.loads(Path(path).read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _selected_type(settings):
    security = settings.get("security")
    auth = security.get("auth") if isinstance(security, dict) else None
    value = auth.get("selectedType") if isinstance(auth, dict) else None
    return value if isinstance(value, str) and value else None


def gemini_auth_type(workspace, env=None):
    """Mirror gemini 0.71: settings.security.auth.selectedType (workspace settings over user
    settings, since handoff passes --skip-trust), else the environment variables it checks."""
    env = os.environ if env is None else env
    home = gemini_home(env)
    selected = (_selected_type(_json_file(Path(workspace) / ".gemini" / "settings.json"))
                or _selected_type(_json_file(home / ".gemini" / "settings.json")))
    if selected:
        return selected
    if env.get("GOOGLE_GENAI_USE_GCA") == "true":
        return "oauth-personal"
    if env.get("GOOGLE_GENAI_USE_VERTEXAI") == "true":
        return "vertex-ai"
    if env.get("GOOGLE_GEMINI_BASE_URL"):
        return "gateway"
    if env.get("GEMINI_API_KEY"):
        return "gemini-api-key"
    if env.get("CLOUD_SHELL") == "true" or env.get("GEMINI_CLI_USE_COMPUTE_ADC") == "true":
        return "compute-default-credentials"
    return None


def gemini_env_file(workspace, env=None):
    """The one .env file gemini loads for a trusted folder: walking up from the workspace,
    .gemini/.env then .env in each folder, then ~/.gemini/.env, then ~/.env."""
    home = Path((os.environ if env is None else env).get("HOME") or str(Path.home()))
    current = Path(workspace).resolve()
    while True:
        for candidate in (current / ".gemini" / ".env", current / ".env"):
            if candidate.is_file():
                return candidate
        if current.parent == current:
            break
        current = current.parent
    for candidate in (home / ".gemini" / ".env", home / ".env"):
        if candidate.is_file():
            return candidate
    return None


def _env_file_pairs(path):
    try:
        lines = Path(path).read_text().splitlines()
    except (OSError, UnicodeDecodeError):
        return
    for line in lines:
        line = line.strip()
        if line.startswith("export "):
            line = line[7:].lstrip()
        name, sep, value = line.partition("=")
        name, value = name.strip(), value.strip().strip("'\"")
        if sep and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) and value:
            yield name, value


def _env_file_names(path):
    """Names assigned in a dotenv file; values are never returned."""
    return {name for name, _ in _env_file_pairs(path)}


GEMINI_PUBLIC_ENV = ("GOOGLE_CLOUD_PROJECT", "GOOGLE_CLOUD_LOCATION")
GEMINI_KEY_ENV = ("GOOGLE_API_KEY", "GEMINI_API_KEY")


def gemini_public_env_values(path):
    """GOOGLE_CLOUD_PROJECT and GOOGLE_CLOUD_LOCATION from a dotenv file. Only these two
    names are read: they select a Vertex project and region and are not credentials."""
    return {name: value for name, value in _env_file_pairs(path) if name in GEMINI_PUBLIC_ENV}


def preflight_gemini_auth(workspace, options=None, source=None):
    """Fail before planning when gemini would refuse to start for missing auth settings.
    Checks presence only and never prints a value."""
    env = agent_environment("gemini", options, source)
    auth = gemini_auth_type(workspace, env)
    if auth is None:
        raise ValueError("Gemini CLI has no auth method: set security.auth.selectedType in "
                         "~/.gemini/settings.json (for example \"vertex-ai\") or set "
                         "GOOGLE_GENAI_USE_VERTEXAI=true or GEMINI_API_KEY")
    if auth != "vertex-ai":
        return auth
    present = {name for name in ("GOOGLE_CLOUD_PROJECT", "GOOGLE_CLOUD_LOCATION", "GOOGLE_API_KEY")
               if env.get(name)}
    env_file = gemini_env_file(workspace, env)
    if env_file:
        present |= _env_file_names(env_file) & {"GOOGLE_CLOUD_PROJECT", "GOOGLE_CLOUD_LOCATION",
                                                "GOOGLE_API_KEY"}
    if {"GOOGLE_CLOUD_PROJECT", "GOOGLE_CLOUD_LOCATION"} <= present or "GOOGLE_API_KEY" in present:
        return auth
    missing = [name for name in ("GOOGLE_CLOUD_PROJECT", "GOOGLE_CLOUD_LOCATION")
               if name not in present]
    raise ValueError("Gemini CLI uses Vertex AI but " + " and ".join(missing) + " "
                     + ("is" if len(missing) == 1 else "are") + " not set. Export "
                     "GOOGLE_CLOUD_PROJECT and GOOGLE_CLOUD_LOCATION (for example us-central1), "
                     "put them in ~/.gemini/.env, or pass --gemini-project and "
                     "--gemini-location. Vertex express mode uses GOOGLE_API_KEY instead.")


def gemini_readonly_policy():
    """Path of the policy that keeps gemini's plan-mode roles read-only; rewritten if changed."""
    path = MODEL_CACHE_DIR / "gemini-read-only.toml"
    try:
        if path.read_text() == GEMINI_READONLY_POLICY:
            return path
    except OSError:
        pass
    MODEL_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=MODEL_CACHE_DIR, prefix="gemini-policy-",
                                     delete=False) as output:
        output.write(GEMINI_READONLY_POLICY)
        temporary = Path(output.name)
    temporary.replace(path)
    return path


def _json_candidates(text):
    """JSON objects in text: the whole text, fenced blocks, then each balanced {...} span,
    last first, so a final object after some prose wins."""
    stripped = text.strip()
    yield stripped
    for match in reversed(list(re.finditer(r"```(?:json)?\s*\n(.*?)```", text, re.S))):
        yield match.group(1).strip()
    decoder = json.JSONDecoder()
    found = []
    for index, char in enumerate(text):
        if char == "{":
            try:
                value, end = decoder.raw_decode(text, index)
            except ValueError:
                continue
            if isinstance(value, dict):
                found.append(text[index:end])
    yield from reversed(found)


def schema_errors(value, schema, path="$"):
    """Small JSON Schema subset used by handoff's schemas: type, properties, required,
    additionalProperties false, items, enum, minItems and maxItems."""
    kinds = {"object": dict, "array": list, "string": str, "boolean": bool,
             "integer": int, "number": (int, float)}
    expected = schema.get("type")
    if expected in kinds and (not isinstance(value, kinds[expected]) or (
            expected in ("integer", "number") and isinstance(value, bool))):
        return [f"{path} is not {expected}"]
    errors = []
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path} is not one of {schema['enum']}")
    if isinstance(value, dict):
        properties = schema.get("properties") or {}
        errors += [f"{path}.{key} is missing" for key in schema.get("required", [])
                   if key not in value]
        if schema.get("additionalProperties") is False:
            errors += [f"{path}.{key} is not allowed" for key in value if key not in properties]
        for key, item in value.items():
            if key in properties:
                errors += schema_errors(item, properties[key], f"{path}.{key}")
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            errors.append(f"{path} has fewer than {schema['minItems']} items")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append(f"{path} has more than {schema['maxItems']} items")
        if isinstance(schema.get("items"), dict):
            for index, item in enumerate(value):
                errors += schema_errors(item, schema["items"], f"{path}[{index}]")
    return errors


def gemini_structured(answer, full_text, schema):
    """Gemini has no structured-output flag: the prompt asks for JSON matching the schema and
    this finds the object in the final text and validates it."""
    schema_data = json.loads(Path(schema).read_text())
    first_errors = None
    for text in (answer, full_text):
        if not isinstance(text, str) or not text.strip():
            continue
        for candidate in _json_candidates(text):
            try:
                value = json.loads(candidate)
            except ValueError:
                continue
            if not isinstance(value, dict):
                continue
            errors = schema_errors(value, schema_data)
            if not errors:
                return value
            first_errors = first_errors or errors
    if first_errors:
        raise RuntimeError("gemini returned JSON that does not match the schema: "
                           + "; ".join(first_errors[:5]))
    raise RuntimeError("gemini returned no structured result")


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
    if agent == "gemini":
        method = GEMINI_AUTH_NAMES.get(gemini_auth_type(Path.cwd()))
        return {"method": method} if method else {}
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
    if agent == "gemini":
        return []  # gemini 0.71 has no reasoning-effort flag; the model config decides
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
    if agent == "gemini":
        proc = subprocess.run(["gemini", "models", "-o", "json"], capture_output=True, text=True,
                              timeout=30, check=True, stdin=subprocess.DEVNULL,
                              env=child_environment(agent))
        return parse_gemini_models(proc.stdout)
    raise ValueError("Unknown agent: " + agent)


def parse_gemini_models(text):
    """`gemini models -o json` prints a JSON array of {id, displayName, ...}."""
    data = json.loads(text)
    if not isinstance(data, list):
        raise ValueError("gemini models returned no list")
    found = []
    for item in data:
        if isinstance(item, dict):
            model_id = item.get("id") or item.get("modelId")
            if isinstance(model_id, str) and model_id:
                found.append((model_id, item.get("displayName") or item.get("name") or model_id))
    return found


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


GEMINI_REQUIRED_FLAGS = ("--approval-mode", "--output-format", "stream-json", "--skip-trust",
                         "--policy", "--resume", "--prompt")


def preflight(agent):
    if agent == "gemini":
        try:
            proc = subprocess.run(["gemini", "--help"], capture_output=True, text=True, timeout=15,
                                  check=True, stdin=subprocess.DEVNULL,
                                  env=child_environment(agent))
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError("Cannot inspect Gemini CLI; install gemini 0.71 or a compatible "
                             "version") from exc
        missing = [flag for flag in GEMINI_REQUIRED_FLAGS if flag not in proc.stdout + proc.stderr]
        if missing:
            raise ValueError("Unsupported Gemini CLI: missing " + ", ".join(missing)
                             + ". Install gemini 0.71 or a compatible version.")
        return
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
    if agent == "gemini":
        # The prompt goes on stdin: `-p ""` selects headless mode and gemini prepends stdin to
        # the (empty) -p text, so the task never appears in this process's argv. --skip-trust
        # because handoff worktrees are new folders and headless gemini exits in an untrusted
        # one. Never pass gemini's own -w/--worktree; handoff owns worktrees.
        args = ["gemini", "-p", "", "-m", model, "-o", "stream-json", "--skip-trust"]
        if role == "follower":
            args += ["--approval-mode", "auto_edit" if options.get("gemini_safe") else "yolo"]
        else:
            args += ["--approval-mode", "plan", "--policy", str(gemini_readonly_policy())]
        if options.get("gemini_policy"):
            args += ["--policy", str(options["gemini_policy"])]
        if options.get("gemini_sandbox"):
            args.append("--sandbox")
        for directory in add_dirs:
            args += ["--include-directories", str(directory)]
        if session_id:
            args += ["--resume", session_id]
        if schema:
            prompt = prompt + GEMINI_SCHEMA_INSTRUCTION + Path(schema).read_text().strip() + "\n"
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
        elif agent == "gemini":
            if event.get("type") == "init":
                session_id = event.get("session_id") or session_id
            if event.get("type") == "result":
                if event.get("status") != "success":
                    error = event.get("error") or {}
                    raise RuntimeError("Gemini result: " + str(
                        (error.get("message") if isinstance(error, dict) else error)
                        or event.get("status")))
                session_id = event.get("session_id") or session_id
                answer = event.get("response")
                if schema:
                    answer = gemini_structured(answer, event.get("full_response"), schema)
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
    gemini_text = {"segment": [], "full": []}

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
                agent == "claude" and event.get("type") == "system") or (
                agent == "gemini" and event.get("type") == "init"):
            session_event = event
        if agent == "gemini":
            # Gemini streams the answer as assistant message deltas and its result event carries
            # only status and stats. Keep the text after the last tool call as the answer.
            kind = event.get("type")
            if kind == "message" and event.get("role") == "assistant":
                content = event.get("content")
                if isinstance(content, str):
                    if not event.get("delta"):
                        gemini_text["segment"].clear()
                    gemini_text["segment"].append(content)
                    gemini_text["full"].append(content)
            elif kind in ("tool_use", "tool_result"):
                gemini_text["segment"].clear()
            elif kind == "result":
                event = dict(event, response="".join(gemini_text["segment"]),
                             full_response="".join(gemini_text["full"]))
        if (agent == "codex" and event.get("type") == "item.completed" and
                (event.get("item") or {}).get("type") == "agent_message") or (
                agent == "agy" and event.get("event") == "result") or (
                agent in ("claude", "gemini") and event.get("type") == "result"):
            final_events.append(event)
            if len(final_events) > 16:
                del final_events[:-16]
        if metadata is not None:
            if event.get("event") == "init" and event.get("conversation_id"):
                metadata["conversation_id"] = event["conversation_id"]
            elif event.get("type") == "thread.started" and event.get("thread_id"):
                metadata["conversation_id"] = event["thread_id"]
            elif event.get("type") in ("system", "init") and event.get("session_id"):
                metadata["conversation_id"] = event["session_id"]
            if event.get("event") == "result" or event.get("type") == "result":
                raw = event.get("result") or {}
                if not isinstance(raw, dict):
                    raw = {}
                metadata["raw_event"] = event
                metadata["usage"] = raw.get("usage", event.get("usage", event.get("stats", {})))
                cost = event.get("total_cost_usd")
                if isinstance(cost, (int, float)) and not isinstance(cost, bool):
                    metadata["cost_usd"] = cost
                metadata["conversation_id"] = raw.get("conversation_id", event.get("session_id")) or metadata.get("conversation_id")

    secrets = secret_values()
    with private_open(timestamp_path) as timestamps:
        returncode = process_runner.run(args, workspace, stdin_text, log,
                                        log.parent / (log.stem + ".stderr.txt"), collect,
                                        timeout, cancel_path, env=agent_environment(agent, options))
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
