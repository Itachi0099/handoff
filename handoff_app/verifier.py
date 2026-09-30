from dataclasses import asdict, dataclass
import json
import logging
import os
from pathlib import Path
import re
import selectors
import shlex
import signal
import subprocess
import time
from typing import Any, Dict, List, Optional, Union

from . import agent_cli


logger = logging.getLogger("handoff.verifier")


class StructuredLoggerAdapter(logging.LoggerAdapter):
    """Adapter supporting low-cardinality structured logging:
    logger.info({'key': 'val'}, 'Stable message')
    """
    def process(self, msg, kwargs):
        return msg, kwargs

    def info(self, extra_or_msg, msg=None, *args, **kwargs):
        if msg is not None and isinstance(extra_or_msg, dict):
            extra = dict(self.extra or {})
            extra.update(extra_or_msg)
            kwargs["extra"] = extra
            self.logger.info(msg, *args, **kwargs)
        else:
            self.logger.info(extra_or_msg, *args, **kwargs)

    def error(self, extra_or_msg, msg=None, *args, **kwargs):
        if msg is not None and isinstance(extra_or_msg, dict):
            extra = dict(self.extra or {})
            extra.update(extra_or_msg)
            kwargs["extra"] = extra
            self.logger.error(msg, *args, **kwargs)
        else:
            self.logger.error(extra_or_msg, *args, **kwargs)

    def warning(self, extra_or_msg, msg=None, *args, **kwargs):
        if msg is not None and isinstance(extra_or_msg, dict):
            extra = dict(self.extra or {})
            extra.update(extra_or_msg)
            kwargs["extra"] = extra
            self.logger.warning(msg, *args, **kwargs)
        else:
            self.logger.warning(extra_or_msg, *args, **kwargs)


log = StructuredLoggerAdapter(logger, {})


@dataclass
class VerificationResult:
    passed: bool
    command: str
    exit_code: int
    duration_seconds: float
    stdout: str
    stderr: str
    error_message: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "VerificationResult":
        return cls(
            passed=bool(data.get("passed", False)),
            command=str(data.get("command", "")),
            exit_code=int(data.get("exit_code", 1)),
            duration_seconds=float(data.get("duration_seconds", 0.0)),
            stdout=str(data.get("stdout", "")),
            stderr=str(data.get("stderr", "")),
            error_message=data.get("error_message"),
        )


def _clean_process_group(pgid: int, grace: float = 1.0, proc: Optional[subprocess.Popen] = None) -> None:
    """Terminate and reap an entire process group."""
    try:
        os.killpg(pgid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        return

    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        if proc is not None:
            proc.poll()
        try:
            os.killpg(pgid, 0)
        except (ProcessLookupError, PermissionError, OSError):
            return
        time.sleep(0.05)

    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        pass


def detect_verification_command(cwd: Union[Path, str]) -> Optional[str]:
    """Detect test suite command for a given workspace cwd.
    
    Deterministic precedence:
    1. Node / JS / TS (package.json):
       - If scripts.test exists and is non-empty:
         - If scripts.test explicitly echoes 'no test specified' or similar placeholder, ignore or fall through?
           We check if scripts.test is present and non-empty. If present, returns 'bun run test'.
         - If package.json exists without scripts.test: returns 'bun test'.
    2. Python test configuration / tests directory:
       - If pytest configuration exists (pytest.ini, pyproject.toml with [tool.pytest] or pytest in setup.cfg):
         returns 'pytest'.
       - Otherwise, if a tests/ (or else test/) directory exists:
         returns 'python3 -m unittest discover <that directory>'.
    3. Cargo / Rust:
       - If Cargo.toml exists: returns 'cargo test'.
    
    Returns None if no test suite is detected.
    """
    path = Path(cwd)
    if not path.is_dir():
        return None

    # 1. Node / package.json
    pkg_json_path = path / "package.json"
    if pkg_json_path.is_file():
        try:
            content = json.loads(pkg_json_path.read_text(encoding="utf-8"))
            if isinstance(content, dict):
                scripts = content.get("scripts")
                if isinstance(scripts, dict) and "test" in scripts and str(scripts["test"]).strip():
                    return "bun run test"
                return "bun test"
        except (json.JSONDecodeError, OSError) as err:
            log.warning({"cwd": str(path), "error": str(err)}, "Malformed package.json encountered")
            # If package.json is malformed, we still know it was intended as a JS/TS project;
            # fallback to bun test
            return "bun test"

    # 2. Python
    pytest_ini = path / "pytest.ini"
    pyproject_toml = path / "pyproject.toml"
    setup_cfg = path / "setup.cfg"
    tests_dir = path / "tests"
    test_dir = path / "test"

    has_pytest_config = False
    if pytest_ini.is_file():
        has_pytest_config = True
    elif pyproject_toml.is_file():
        try:
            text = pyproject_toml.read_text(encoding="utf-8")
            if "tool.pytest" in text:
                has_pytest_config = True
        except OSError:
            pass
    elif setup_cfg.is_file():
        try:
            text = setup_cfg.read_text(encoding="utf-8")
            if "[tool:pytest]" in text or "[pytest]" in text:
                has_pytest_config = True
        except OSError:
            pass

    if has_pytest_config:
        return "pytest"

    # Discover only a directory that exists: `unittest discover tests` without tests/ fails,
    # which would mark every worker failed for a reason unrelated to its change.
    for directory in (tests_dir, test_dir):
        if directory.is_dir():
            return f"python3 -m unittest discover {directory.name}"

    # 3. Cargo
    cargo_toml = path / "Cargo.toml"
    if cargo_toml.is_file():
        return "cargo test"

    return None


def run_verification(
    cwd: Union[Path, str],
    command: Optional[str] = None,
    timeout: int = 300,
    cancel_path: Optional[Union[Path, str]] = None,
) -> Optional[VerificationResult]:
    """Execute a verification command inside the target worktree.
    
    If command is None, attempts auto-detection via detect_verification_command.
    If no command is detected, returns None (no-suite explicitly represented).
    
    If cancel_path is provided and exists, raises CancelledError or returns cancelled result.
    To preserve cooperative run cancellation, checks cancel_path before and during execution.
    """
    path = Path(cwd)
    effective_cmd = command.strip() if (command and command.strip()) else detect_verification_command(path)
    if not effective_cmd:
        log.info({"cwd": str(path)}, "No verification suite detected")
        return None

    # Check cooperative cancellation before launch
    if cancel_path and Path(cancel_path).is_file():
        log.info({"cwd": str(path), "command": effective_cmd}, "Verification cancelled before launch")
        return VerificationResult(
            passed=False,
            command=effective_cmd,
            exit_code=130,
            duration_seconds=0.0,
            stdout="",
            stderr="",
            error_message="Verification cancelled before launch",
        )

    log.info({"cwd": str(path), "command": effective_cmd}, "Verification started")
    start_time = time.monotonic()

    MAX_CAPTURE_BYTES = 10 * 1024 * 1024  # 10 MB per stream
    DRAIN_GRACE_SECONDS = 0.5

    proc = None
    try:
        proc = subprocess.Popen(
            shlex.split(effective_cmd),
            cwd=str(path),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            # The suite runs code workers just wrote; give it no more credentials than an agent.
            env=agent_cli.child_environment(None),
        )
    except Exception as exc:
        duration = time.monotonic() - start_time
        err_msg = f"Failed to execute command '{effective_cmd}': {exc}"
        log.error(
            {"command": effective_cmd, "cwd": str(path), "exit_code": 127, "duration": duration, "error": str(exc)},
            "Verification launch error",
        )
        return VerificationResult(
            passed=False,
            command=effective_cmd,
            exit_code=127,
            duration_seconds=duration,
            stdout="",
            stderr="",
            error_message=err_msg,
        )

    pgid = proc.pid
    selector = selectors.DefaultSelector()
    selector.register(proc.stdout, selectors.EVENT_READ, "stdout")
    selector.register(proc.stderr, selectors.EVENT_READ, "stderr")
    buffers = {"stdout": bytearray(), "stderr": bytearray()}
    captured = {"stdout": 0, "stderr": 0}
    exited_at = None
    stopped_for = None

    try:
        while selector.get_map():
            now = time.monotonic()
            if exited_at is None and proc.poll() is not None:
                exited_at = now

            if stopped_for is None and exited_at is None:
                if cancel_path and Path(cancel_path).is_file():
                    stopped_for = "cancelled"
                    _clean_process_group(pgid, grace=0.5, proc=proc)
                    exited_at = time.monotonic()
                elif now - start_time >= timeout:
                    stopped_for = "timed_out"
                    _clean_process_group(pgid, grace=0.5, proc=proc)
                    exited_at = time.monotonic()

            if exited_at is not None and time.monotonic() - exited_at >= DRAIN_GRACE_SECONDS:
                for key in list(selector.get_map().values()):
                    selector.unregister(key.fileobj)
                break

            for key, _ in selector.select(timeout=0.1):
                kind = key.data
                try:
                    chunk = os.read(key.fd, 65536)
                except OSError:
                    chunk = b""
                if not chunk:
                    selector.unregister(key.fileobj)
                    continue
                remaining = MAX_CAPTURE_BYTES - captured[kind]
                if remaining > 0:
                    buffers[kind].extend(chunk[:remaining])
                    captured[kind] += min(len(chunk), remaining)

        # Cleanup pipes and wait for process
        for pipe in (proc.stdout, proc.stderr):
            try:
                pipe.close()
            except OSError:
                pass
        try:
            proc.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            _clean_process_group(pgid, grace=0.5, proc=proc)
            proc.poll()

        duration = time.monotonic() - start_time
        stdout_str = buffers["stdout"].decode("utf-8", errors="replace")
        stderr_str = buffers["stderr"].decode("utf-8", errors="replace")

        if stopped_for == "cancelled":
            log.info(
                {"command": effective_cmd, "cwd": str(path), "exit_code": 130, "duration": duration},
                "Verification cancelled during execution",
            )
            return VerificationResult(
                passed=False,
                command=effective_cmd,
                exit_code=130,
                duration_seconds=duration,
                stdout=stdout_str,
                stderr=stderr_str,
                error_message="Verification cancelled during execution",
            )

        if stopped_for == "timed_out":
            err_msg = f"Verification timed out after {timeout} seconds"
            log.error(
                {"command": effective_cmd, "cwd": str(path), "exit_code": -1, "duration": duration, "error": err_msg},
                "Verification timed out",
            )
            return VerificationResult(
                passed=False,
                command=effective_cmd,
                exit_code=-1,
                duration_seconds=duration,
                stdout=stdout_str,
                stderr=stderr_str,
                error_message=err_msg,
            )

        exit_code = proc.returncode if proc.returncode is not None else 0
        passed = (exit_code == 0)
        err_msg = None if passed else f"Command failed with exit code {exit_code}"
        log_level = log.info if passed else log.error
        log_level(
            {"command": effective_cmd, "cwd": str(path), "exit_code": exit_code, "duration": duration, "error": err_msg or ""},
            "Verification finished",
        )
        return VerificationResult(
            passed=passed,
            command=effective_cmd,
            exit_code=exit_code,
            duration_seconds=duration,
            stdout=stdout_str,
            stderr=stderr_str,
            error_message=err_msg,
        )

    except Exception as exc:
        if proc and proc.poll() is None:
            _clean_process_group(pgid, grace=0.5, proc=proc)
        for pipe in (proc.stdout, proc.stderr) if proc else ():
            try:
                pipe.close()
            except OSError:
                pass
        duration = time.monotonic() - start_time
        stdout_str = buffers["stdout"].decode("utf-8", errors="replace")
        stderr_str = buffers["stderr"].decode("utf-8", errors="replace")
        err_msg = f"Unexpected verification failure: {exc}"
        log.error(
            {"command": effective_cmd, "cwd": str(path), "exit_code": 1, "duration": duration, "error": str(exc)},
            "Verification exception",
        )
        return VerificationResult(
            passed=False,
            command=effective_cmd,
            exit_code=1,
            duration_seconds=duration,
            stdout=stdout_str,
            stderr=stderr_str,
            error_message=err_msg,
        )
