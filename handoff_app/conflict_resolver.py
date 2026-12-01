"""Automated conflict resolution using configured agent CLI for handoff integration."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
from dataclasses import dataclass
from typing import Any

from . import agent_cli, isolation


class ConflictResolutionError(Exception):
    """Base error for conflict resolution failures."""
    pass


class UnsafePathError(ConflictResolutionError):
    """Raised when a file path is unsafe, contains directory traversal, or escapes the worktree."""
    pass


class BinaryConflictError(ConflictResolutionError):
    """Raised when a conflicting file is binary."""
    pass


class AgentResolutionError(ConflictResolutionError):
    """Raised when agent execution or output parsing fails."""
    pass


class ValidationError(ConflictResolutionError):
    """Raised when validation of resolved files or staged index fails."""
    pass


@dataclass
class ConflictedFile:
    path: str
    base_content: str | None = None
    ours_content: str | None = None
    theirs_content: str | None = None
    conflict_content: str | None = None
    is_binary: bool = False


def validate_confined_path(worktree: Path, rel_path: str) -> Path:
    """Ensure rel_path is confined to worktree and does not escape via traversal or symlinks."""
    if not rel_path or not rel_path.strip():
        raise UnsafePathError("Empty file path")
    p = Path(rel_path)
    if p.is_absolute() or ".." in p.parts:
        raise UnsafePathError(f"Unsafe path traversal: {rel_path}")

    worktree_resolved = worktree.resolve()
    target = (worktree / rel_path).resolve()
    try:
        target.relative_to(worktree_resolved)
    except ValueError:
        raise UnsafePathError(f"Path escapes worktree: {rel_path}")

    current = target
    while current != worktree_resolved:
        if current.is_symlink():
            try:
                current.resolve().relative_to(worktree_resolved)
            except ValueError:
                raise UnsafePathError(f"Symlink escapes worktree: {rel_path}")
        current = current.parent
    return target


def is_binary_bytes(data: bytes) -> bool:
    """Return True if byte content represents binary data."""
    if b"\x00" in data:
        return True
    try:
        data.decode("utf-8")
        return False
    except UnicodeDecodeError:
        return True


def git_show_stage(worktree: Path, stage: int, rel_path: str) -> bytes | None:
    """Retrieve raw bytes of a git index stage (1=ancestor, 2=ours, 3=theirs)."""
    p = subprocess.run(
        ["git", *isolation._GIT_CFG, "-C", str(worktree), "show", f":{stage}:{rel_path}"],
        capture_output=True,
        env={**os.environ, **isolation._GIT_ENV, "GIT_CONFIG_GLOBAL": "/dev/null"},
    )
    if p.returncode != 0:
        return None
    return p.stdout


def extract_conflict_stages(worktree: Path, files: list[str]) -> dict[str, ConflictedFile]:
    """Extract three-way stage contents and conflict context for all unmerged files."""
    result: dict[str, ConflictedFile] = {}
    for rel_path in files:
        validate_confined_path(worktree, rel_path)

        stage1 = git_show_stage(worktree, 1, rel_path)
        stage2 = git_show_stage(worktree, 2, rel_path)
        stage3 = git_show_stage(worktree, 3, rel_path)

        disk_path = worktree / rel_path
        disk_bytes = disk_path.read_bytes() if disk_path.is_file() else None

        for b in (stage1, stage2, stage3, disk_bytes):
            if b is not None and is_binary_bytes(b):
                raise BinaryConflictError(f"Binary conflict in file '{rel_path}' cannot be resolved by agent")

        base_text = stage1.decode("utf-8") if stage1 is not None else None
        ours_text = stage2.decode("utf-8") if stage2 is not None else None
        theirs_text = stage3.decode("utf-8") if stage3 is not None else None
        conflict_text = disk_bytes.decode("utf-8") if disk_bytes is not None else None

        result[rel_path] = ConflictedFile(
            path=rel_path,
            base_content=base_text,
            ours_content=ours_text,
            theirs_content=theirs_text,
            conflict_content=conflict_text,
            is_binary=False,
        )
    return result


def has_conflict_markers(text: str) -> bool:
    """Return True if text contains Git conflict markers."""
    marker_prefixes = ("<<<<<<<", "=======", ">>>>>>>", "|||||||")
    for line in text.splitlines():
        if line.startswith(marker_prefixes):
            return True
    return False


def build_conflict_prompt(
    worker_name: str,
    worker_commit: str,
    conflicted_files: dict[str, ConflictedFile],
) -> str:
    """Build the prompt instructing the agent on how to resolve the three-way merge conflict."""
    lines = [
        f"You are resolving a Git three-way merge conflict for worker '{worker_name}' (commit {worker_commit}).",
        "The following file(s) have merge conflicts that must be resolved:",
        "",
    ]
    for rel_path, cfile in conflicted_files.items():
        lines.append(f"=== File: {rel_path} ===")
        if cfile.base_content is not None:
            lines.append(f"--- Stage 1: Base (Common Ancestor) ---\n{cfile.base_content}")
        else:
            lines.append("--- Stage 1: Base (Common Ancestor) ---\n<File did not exist in base>")

        if cfile.ours_content is not None:
            lines.append(f"--- Stage 2: Ours (Integration HEAD) ---\n{cfile.ours_content}")
        else:
            lines.append("--- Stage 2: Ours (Integration HEAD) ---\n<File deleted in ours>")

        if cfile.theirs_content is not None:
            lines.append(f"--- Stage 3: Theirs (Worker {worker_name}) ---\n{cfile.theirs_content}")
        else:
            lines.append(f"--- Stage 3: Theirs (Worker {worker_name}) ---\n<File deleted in theirs>")

        if cfile.conflict_content is not None:
            lines.append(f"--- Current working file with conflict markers ---\n{cfile.conflict_content}")
        lines.append("")

    lines.extend([
        "CRITICAL REQUIREMENTS:",
        "1. Reconcile both sets of changes logically to resolve the conflicts cleanly.",
        "2. The resolved content MUST NOT contain any Git conflict markers (such as '<<<<<<<', '=======', '>>>>>>>', or '|||||||').",
        "3. Every affected file listed above MUST be resolved completely.",
        "4. Return the complete final content for each resolved file.",
    ])
    return "\n".join(lines)


def parse_agent_response(response: Any, expected_files: list[str]) -> dict[str, str]:
    """Parse agent response into a dictionary mapping rel_path -> resolved_content."""
    if response is None:
        raise AgentResolutionError("Agent returned no response")

    if isinstance(response, str):
        trimmed = response.strip()
        try:
            parsed = json.loads(trimmed)
            if isinstance(parsed, (dict, list)):
                response = parsed
        except (json.JSONDecodeError, TypeError):
            if len(expected_files) == 1:
                fence_match = re.match(r"^```[a-zA-Z0-9_-]*\n(.*)\n```$", trimmed, re.DOTALL)
                content = fence_match.group(1) if fence_match else trimmed
                return {expected_files[0]: content}

    resolutions: dict[str, str] = {}
    if isinstance(response, dict):
        if "resolved_files" in response:
            rf = response["resolved_files"]
            if isinstance(rf, list):
                for item in rf:
                    if isinstance(item, dict) and "path" in item and "content" in item:
                        resolutions[item["path"]] = str(item["content"])
            elif isinstance(rf, dict):
                resolutions.update({str(k): str(v) for k, v in rf.items()})
        elif "files" in response:
            f = response["files"]
            if isinstance(f, dict):
                resolutions.update({str(k): str(v) for k, v in f.items()})
            elif isinstance(f, list):
                for item in f:
                    if isinstance(item, dict) and "path" in item and "content" in item:
                        resolutions[item["path"]] = str(item["content"])
        elif len(expected_files) == 1 and "content" in response:
            resolutions[expected_files[0]] = str(response["content"])
        else:
            for ef in expected_files:
                if ef in response:
                    resolutions[ef] = str(response[ef])

    elif isinstance(response, list):
        for item in response:
            if isinstance(item, dict) and "path" in item and "content" in item:
                resolutions[item["path"]] = str(item["content"])

    if not resolutions:
        raise AgentResolutionError(f"Agent response could not be parsed into resolved file contents: {response}")

    return resolutions


def validate_and_stage_resolutions(
    worktree: Path,
    expected_files: list[str],
    resolutions: dict[str, str],
) -> None:
    """Validate resolved files, write to worktree, stage, and check index and diff."""
    # 1. Path safety and unexpected file check
    for rel_path in resolutions:
        validate_confined_path(worktree, rel_path)
        if rel_path not in expected_files:
            raise ValidationError(f"Agent resolved unexpected file: {rel_path}")

    # 2. Partial resolution check
    missing = set(expected_files) - set(resolutions.keys())
    if missing:
        raise ValidationError(f"Partial conflict resolution: missing files {sorted(missing)}")

    for rel_path, content in resolutions.items():
        target_path = validate_confined_path(worktree, rel_path)
        if has_conflict_markers(content):
            raise ValidationError(f"Resolved content for '{rel_path}' contains merge conflict markers")

        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_text(content, encoding="utf-8")

        rc, _, err = isolation._run(worktree, "add", "--", rel_path)
        if rc != 0:
            raise ValidationError(f"Failed to stage '{rel_path}': {err}")

    unmerged = isolation._nul_list(isolation.git(worktree, "diff", "--name-only", "--diff-filter=U", "-z"))
    if unmerged:
        raise ValidationError(f"Remaining unmerged files in git index: {unmerged}")

    ls_unmerged = isolation.git(worktree, "ls-files", "-u")
    if ls_unmerged.strip():
        raise ValidationError(f"Remaining unmerged entries in git index: {ls_unmerged.strip()}")

    rc, diff_out, diff_err = isolation._run(worktree, "diff", "--cached")
    if rc != 0:
        raise ValidationError(f"Staged diff check failed: {diff_err or diff_out}")

    for line in diff_out.splitlines():
        if line.startswith(("+<<<<<<<", "+=======", "+>>>>>>>", "+|||||||")):
            raise ValidationError(f"Staged diff contains conflict marker: {line}")


def complete_merge_commit(worktree: Path, run_id: str, worker_name: str) -> str:
    """Commit the resolved merge with both parents."""
    commit_msg = f"handoff {run_id}: merge {worker_name} (resolved conflicts)"
    rc, out, err = isolation._run(worktree, "commit", "--no-edit", "-m", commit_msg)
    if rc != 0:
        raise ConflictResolutionError(f"Merge commit failed ({rc}): {err or out}")

    head = isolation.git(worktree, "rev-parse", "HEAD")
    parents = isolation.git(worktree, "rev-parse", "HEAD^@").split()
    if len(parents) < 2:
        raise ConflictResolutionError(f"Commit {head} is not a valid merge commit (parents: {parents})")
    return head


def resolve_merge_conflict(
    worktree: Path,
    base: isolation.Base,
    worker: dict,
    conflicted_files: list[str],
    agent: str,
    model: str | None = None,
    effort: str | None = None,
    log_dir: Path | str | None = None,
    timeout: int = 3600,
    cancel_path: Path | str | None = None,
    schema: Path | None = None,
    role: str = "resolver",
    options: dict | None = None,
    **kwargs,
) -> str:
    """Resolve a genuine merge conflict for worker in worktree.

    The resolver is the run's leader agent. It returns file contents as structured output and
    handoff writes them, so it runs read-only (any role other than "follower"). options are the
    run's per-agent CLI options (agy_safe, gemini_project, ...), the same every other call gets.

    Returns the new HEAD commit SHA on success.
    On any failure, aborts the merge, cleans worktree, and raises ConflictResolutionError.
    """
    try:
        stages = extract_conflict_stages(worktree, conflicted_files)
        prompt = build_conflict_prompt(worker["name"], worker["commit"], stages)

        if not model:
            try:
                available = agent_cli.models(agent)
                model = available[0][0] if available else None
            except Exception:
                model = None

        logs_path = Path(log_dir) if log_dir else Path(base.root) / "logs"
        logs_path.mkdir(parents=True, exist_ok=True)
        log_file = logs_path / f"conflict_resolver_{worker['name']}.jsonl"

        schema_file = schema
        if schema_file is None:
            schema_file = logs_path / "resolver.schema.json"
            if not schema_file.exists():
                schema_content = {
                    "$schema": "http://json-schema.org/draft-07/schema#",
                    "title": "ConflictResolution",
                    "type": "object",
                    "properties": {
                        "resolved_files": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "path": {"type": "string"},
                                    "content": {"type": "string"}
                                },
                                "required": ["path", "content"]
                            }
                        }
                    },
                    "required": ["resolved_files"]
                }
                schema_file.write_text(json.dumps(schema_content, indent=2))

        try:
            _, response = agent_cli.run(
                agent=agent,
                model=model,
                effort=effort,
                workspace=worktree,
                prompt=prompt,
                schema=schema_file,
                log=log_file,
                role=role,
                timeout=timeout,
                cancel_path=cancel_path,
                options=options,
            )
        except Exception as exc:
            raise AgentResolutionError(f"Agent CLI error: {exc}") from exc

        resolutions = parse_agent_response(response, conflicted_files)
        validate_and_stage_resolutions(worktree, conflicted_files, resolutions)
        head = complete_merge_commit(worktree, base.run_id, worker["name"])
        return head

    except Exception:
        isolation._run(worktree, "merge", "--abort")
        isolation._run(worktree, "reset", "--hard", "HEAD")
        isolation._run(worktree, "clean", "-fd")
        raise
