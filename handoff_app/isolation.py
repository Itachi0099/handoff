"""Per-worker git worktree isolation for handoff runs.

Lifecycle (called from the supervisor in handoff.py):

    base  = prepare_base(workspace, worktree_root(run_id), run_id)
    cwd, warns = add_worktree(base, "w1", setup="bun install --frozen-lockfile", copy_paths=[".env"])
    res   = commit_worker(base, "w1")                  # after the worker process exits
    integ = integrate(base, [res1, res2, ...])         # after all workers
    export_patch(base, integ["head"], run_dir / "final.patch")
    apply_patch(base, run_dir / "final.patch")         # `handoff apply`
    cleanup(base)                                      # `handoff apply | discard | prune`

The user's working tree, index and branches are not modified until apply_patch.
Non-git workspaces are copied into a throwaway "shadow" repo so the same flow applies.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import process_runner

STATE_ROOT = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "codex-antigravity"

# Neutralise user config that would change commits or patch format.
_GIT_CFG = [
    "-c", "core.hooksPath=/dev/null",
    "-c", "commit.gpgsign=false",
    "-c", "user.name=handoff",
    "-c", "user.email=handoff@localhost",
    "-c", "core.autocrlf=false",
    "-c", "advice.detachedHead=false",
]
_GIT_ENV = {"GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}
_DIFF_OPTS = ["--binary", "--no-color", "--no-ext-diff", "--no-textconv", "--no-relative",
              "--src-prefix=a/", "--dst-prefix=b/"]

SHADOW_EXCLUDES = frozenset({".git", ".handoff", "node_modules", ".venv", "venv", "__pycache__",
                             ".next", "dist", "build", "target"})


class GitError(RuntimeError):
    pass


def _run(cwd, *args, env=None) -> tuple[int, str, str]:
    p = subprocess.run(["git", *_GIT_CFG, "-C", str(cwd), *args], capture_output=True, text=True,
                       env={**os.environ, **_GIT_ENV, **(env or {})})
    return p.returncode, p.stdout.strip(), p.stderr.strip()


def git(cwd, *args, env=None) -> str:
    rc, out, err = _run(cwd, *args, env=env)
    if rc != 0:
        raise GitError(f"git {' '.join(args)} (in {cwd}) exited {rc}: {err or out}")
    return out


def _nul_list(out: str) -> list[str]:
    return [p for p in out.split("\0") if p]


@dataclass
class Base:
    run_id: str
    workspace: str          # directory the user selected
    repo: str               # repo that owns the objects: workspace toplevel, or the shadow repo
    apply_root: str         # where final.patch is applied
    subdir: str             # workspace relative to repo root ("" if identical)
    sha: str                # commit every worker starts from
    root: str               # directory holding this run's worktrees
    shadow: bool = False
    snapshot_dirty: bool = False    # base includes uncommitted or untracked changes
    warnings: list[str] = field(default_factory=list)

    def branch(self, name: str) -> str:
        return f"handoff/{self.run_id}/{name}"

    def worktree(self, name: str) -> Path:
        return Path(self.root) / name

    def cwd(self, name: str) -> Path:
        return self.worktree(name) / self.subdir if self.subdir else self.worktree(name)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Base":
        return cls(**d)


def worktree_root(run_id: str) -> Path:
    return STATE_ROOT / "worktrees" / run_id


EXCLUDED = (".handoff/", ".handoff-review/")


def ensure_excluded(top: Path, patterns=EXCLUDED) -> None:
    """Keep run directories and the review bundle out of `git status`, snapshots and diffs.
    info/exclude lives in the common git dir, so this also covers every worktree."""
    p = Path(git(top, "rev-parse", "--git-path", "info/exclude"))
    p = p if p.is_absolute() else top / p
    p.parent.mkdir(parents=True, exist_ok=True)
    text = p.read_text() if p.exists() else ""
    missing = [pattern for pattern in patterns if pattern not in text.splitlines()]
    if missing:
        p.write_text(text + ("" if not text or text.endswith("\n") else "\n")
                     + "".join(pattern + "\n" for pattern in missing))


def _working_tree(top: Path) -> str:
    """Tree object for the current working tree (tracked + untracked, minus ignored),
    built in a temporary index so the user's index is never touched."""
    idx = Path(git(top, "rev-parse", "--git-path", "index"))
    idx = idx if idx.is_absolute() else top / idx
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td) / "index"
        if idx.exists():
            shutil.copy2(idx, tmp)  # keeps the stat cache, so `add -A` stays fast
        env = {"GIT_INDEX_FILE": str(tmp)}
        git(top, "add", "-A", env=env)
        return git(top, "write-tree", env=env)


def _snapshot(top: Path) -> tuple[str, bool]:
    """Commit the current working tree without touching the user's index, working tree
    or refs. Returns (sha, dirty)."""
    rc, head, _ = _run(top, "rev-parse", "--verify", "-q", "HEAD")
    tree = _working_tree(top)
    if rc == 0 and git(top, "rev-parse", "HEAD^{tree}") == tree:
        return head, False
    parents = ["-p", head] if rc == 0 else []
    return git(top, "commit-tree", tree, *parents, "-m", "handoff: snapshot of uncommitted state"), True


def drift(base: "Base") -> list[str]:
    """Files in the user's workspace that changed since the snapshot (by the user, or by a
    worker that wrote outside its worktree). Empty for shadow runs."""
    if base.shadow:
        return []
    tree = _working_tree(Path(base.repo))
    return _nul_list(git(base.repo, "diff-tree", "-r", "--name-only", "--no-renames", "-z",
                         f"{base.sha}^{{tree}}", tree))


def _make_shadow(ws: Path, repo: Path) -> None:
    shutil.copytree(ws, repo, symlinks=True,
                    ignore=lambda _d, names: [n for n in names if n in SHADOW_EXCLUDES])
    git(repo, "init", "-q")
    ensure_excluded(repo)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--allow-empty", "-m", "handoff: shadow snapshot")


def prepare_base(workspace, root, run_id: str) -> Base:
    ws = Path(workspace).resolve()
    root = Path(root).resolve()
    if root.exists():
        raise FileExistsError(f"worktree root already exists: {root}")
    root.mkdir(parents=True)

    rc, top, _ = _run(ws, "rev-parse", "--show-toplevel")
    if rc != 0:
        repo = root / "shadow"
        _make_shadow(ws, repo)
        return Base(run_id, str(ws), str(repo), str(ws), "", git(repo, "rev-parse", "HEAD"), str(root),
                    shadow=True,
                    warnings=["workspace is not a git repo; workers use a copy excluding: "
                              + ", ".join(sorted(SHADOW_EXCLUDES))])

    top = Path(top).resolve()
    ensure_excluded(top)
    warnings = []
    if (top / ".gitmodules").exists():
        warnings.append("submodules are not checked out in worker worktrees")
    if git(top, "ls-files", "-u"):
        warnings.append("workspace has unresolved merge conflicts; they are snapshotted as-is")
    sha, dirty = _snapshot(top)
    subdir = "" if ws == top else str(ws.relative_to(top))
    return Base(run_id, str(ws), str(top), str(top), subdir, sha, str(root),
                snapshot_dirty=dirty, warnings=warnings)


def remove_worktree(base: Base, name: str) -> None:
    path = base.worktree(name)
    _run(base.repo, "worktree", "remove", "--force", "--force", str(path))
    if path.exists():
        shutil.rmtree(path)
    _run(base.repo, "worktree", "prune")


def add_worktree(base: Base, name: str, setup: str | None = None, copy_paths=(),
                 setup_timeout: int = 900, cancel_path=None, log_dir=None) -> tuple[Path, list[str]]:
    """Create (or recreate, for retries) a worker worktree at the base commit.
    copy_paths: ignored files the worker needs (e.g. ".env"), relative to the workspace.
    setup: shell command run in the worker cwd (e.g. "bun install --frozen-lockfile")."""
    remove_worktree(base, name)
    git(base.repo, "worktree", "add", "-q", "-B", base.branch(name), str(base.worktree(name)), base.sha)
    cwd = base.cwd(name)
    for rel in copy_paths:
        relative = Path(rel)
        if relative.is_absolute() or ".." in relative.parts or relative == Path("."):
            raise ValueError(f"worktree_copy must contain workspace-relative paths: {rel}")
        src, dst = Path(base.workspace) / relative, cwd / relative
        if not src.resolve().is_relative_to(Path(base.workspace).resolve()):
            raise ValueError(f"worktree_copy resolves outside the workspace: {rel}")
        if src.is_dir():
            shutil.copytree(src, dst, symlinks=True, dirs_exist_ok=True)
        elif src.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
    warnings = []
    if setup:
        # Same runner as the agents: own process group, timeout, cancellable, logged.
        log_dir = Path(log_dir) if log_dir else Path(base.root)
        log_dir.mkdir(parents=True, exist_ok=True)
        out, err = log_dir / "setup.stdout.txt", log_dir / "setup.stderr.txt"
        rc = process_runner.run(["/bin/sh", "-c", setup], cwd, None, out, err, lambda _line: None,
                                setup_timeout, cancel_path)
        if rc != 0:
            tail = (err.read_text(errors="replace") or out.read_text(errors="replace"))[-2000:]
            raise RuntimeError(f"worktree setup failed ({rc}); see {err}: {tail}")
        dirty = git(base.worktree(name), "status", "--porcelain")
        if dirty:
            warnings.append(f"setup modified tracked files; they will appear in {name}'s diff:\n{dirty}")
    return cwd, warnings


def changed_files(base: Base, ref: str, since: str | None = None) -> list[str]:
    return _nul_list(git(base.repo, "diff", "--name-only", "--no-renames", "-z", since or base.sha, ref))


def commit_worker(base: Base, name: str, message: str | None = None) -> dict:
    """Commit whatever the worker left in its worktree. Workers should not commit themselves,
    but if they did, their commits are kept."""
    wt = base.worktree(name)
    git(wt, "add", "-A")
    if _run(wt, "diff", "--cached", "--quiet")[0] == 1:
        git(wt, "commit", "-q", "--no-verify", "-m", message or f"handoff {base.run_id}: {name}")
    head = git(wt, "rev-parse", "HEAD")
    return {"name": name, "branch": base.branch(name), "commit": head,
            "files_changed": changed_files(base, head)}


def integrate(base: Base, results: list[dict], resolver_agent: str | None = None,
              resolver_model: str | None = None, resolver_effort: str | None = None,
              **kwargs) -> dict:
    """Merge worker commits in the given order into a fresh integration worktree.
    A conflicting worker is skipped (merge aborted) and reported, or resolved if a resolver
    is configured; later workers still merge."""
    if resolver_agent is None and "resolver" in kwargs:
        res = kwargs["resolver"]
        if isinstance(res, dict):
            resolver_agent = res.get("agent")
            resolver_model = resolver_model or res.get("model")
            resolver_effort = resolver_effort or res.get("effort")
        elif isinstance(res, str):
            resolver_agent = res
    if resolver_agent is None and "agent" in kwargs:
        resolver_agent = kwargs["agent"]
    if resolver_model is None and "model" in kwargs:
        resolver_model = kwargs["model"]
    if resolver_effort is None and "effort" in kwargs:
        resolver_effort = kwargs["effort"]

    name = "integration"
    remove_worktree(base, name)
    path = base.worktree(name)
    git(base.repo, "worktree", "add", "-q", "-B", base.branch(name), str(path), base.sha)

    merged, merged_with_resolution, empty, conflicts = [], [], [], {}
    for r in results:
        if not r.get("files_changed"):
            empty.append(r["name"])
            continue
        rc, out, err = _run(path, "merge", "--no-ff", "--no-edit",
                            "-m", f"handoff {base.run_id}: merge {r['name']}", r["commit"])
        if rc == 0:
            merged.append(r["name"])
            continue

        files = _nul_list(git(path, "diff", "--name-only", "--diff-filter=U", "-z"))
        resolved = False
        if files and resolver_agent:
            from . import conflict_resolver
            try:
                conflict_resolver.resolve_merge_conflict(
                    worktree=path,
                    base=base,
                    worker=r,
                    conflicted_files=files,
                    agent=resolver_agent,
                    model=resolver_model,
                    effort=resolver_effort,
                    **kwargs,
                )
                merged_with_resolution.append(r["name"])
                resolved = True
            except Exception as exc:
                _run(path, "merge", "--abort")
                conflicts[r["name"]] = {"files": files, "error": str(exc)}

        if not resolved and r["name"] not in conflicts:
            _run(path, "merge", "--abort")
            conflicts[r["name"]] = {"files": files, "error": "" if files else (err or out)}

    touched: dict[str, list[str]] = {}
    for r in results:
        for f in r.get("files_changed", []):
            touched.setdefault(f, []).append(r["name"])
    head = git(path, "rev-parse", "HEAD")
    return {"branch": base.branch(name), "path": str(path), "cwd": str(base.cwd(name)), "head": head,
            "merged": merged, "merged_with_resolution": merged_with_resolution,
            "empty": empty, "conflicts": conflicts,
            "overlaps": {f: n for f, n in touched.items() if len(n) > 1},
            "files_changed": changed_files(base, head)}


def export_patch(base: Base, ref: str, out, since: str | None = None) -> dict:
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("wb") as f:
        p = subprocess.run(["git", *_GIT_CFG, "-C", base.repo, "diff", *_DIFF_OPTS, since or base.sha, ref],
                           stdout=f, stderr=subprocess.PIPE, env={**os.environ, **_GIT_ENV})
    if p.returncode != 0:
        raise GitError(f"git diff failed: {p.stderr.decode(errors='replace')}")
    return {"patch": str(out), "bytes": out.stat().st_size,
            "shortstat": git(base.repo, "diff", "--shortstat", since or base.sha, ref)}


def apply_patch(base: Base, patch, dry_run: bool = False) -> dict:
    """Apply final.patch to the user's workspace. Tries a clean apply first; for git
    workspaces falls back to a 3-way apply, which stages the result and may leave conflicts."""
    patch = Path(patch).resolve()
    if patch.stat().st_size == 0:
        return {"applied": False, "clean": True, "reason": "empty patch"}
    root = base.apply_root
    rc, _, err = _run(root, "apply", "--check", "--whitespace=nowarn", str(patch))
    if rc == 0:
        if not dry_run:
            git(root, "apply", "--whitespace=nowarn", str(patch))
        return {"applied": not dry_run, "clean": True, "method": "clean"}
    if dry_run or base.shadow:
        return {"applied": False, "clean": False, "error": err}
    rc, out, err = _run(root, "apply", "--3way", "--whitespace=nowarn", str(patch))
    unmerged = _nul_list(git(root, "diff", "--name-only", "--diff-filter=U", "-z"))
    return {"applied": rc == 0 or bool(unmerged), "clean": False, "method": "3way",
            "conflicts": unmerged, "output": out or err}


def cleanup(base: Base, keep_branches: bool = False) -> None:
    root = Path(base.root).resolve()
    if not base.shadow:
        _, out, _ = _run(base.repo, "worktree", "list", "--porcelain")
        for line in out.splitlines():
            if line.startswith("worktree "):
                p = Path(line[len("worktree "):]).resolve()
                if root in p.parents:
                    _run(base.repo, "worktree", "remove", "--force", "--force", str(p))
        _run(base.repo, "worktree", "prune")
        if not keep_branches:
            refs = git(base.repo, "for-each-ref", "--format=%(refname:short)",
                       f"refs/heads/handoff/{base.run_id}/")
            for ref in filter(None, refs.splitlines()):
                _run(base.repo, "branch", "-D", ref)
    shutil.rmtree(root, ignore_errors=True)
