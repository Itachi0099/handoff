"""Run: python3 tests/test_isolation.py   (or: python3 -m pytest tests/test_isolation.py)"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from handoff_app import isolation as iso  # noqa: E402


def sh(cwd, *cmd):
    return subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, text=True).stdout


def make_repo(d: Path) -> Path:
    d.mkdir(parents=True)
    sh(d, "git", "init", "-q")
    sh(d, "git", "config", "user.email", "t@t")
    sh(d, "git", "config", "user.name", "t")
    sh(d, "git", "config", "commit.gpgsign", "false")
    (d / "a.txt").write_text("a1\na2\na3\n")
    (d / "b.txt").write_text("b1\n")
    (d / ".gitignore").write_text(".env\n")
    sh(d, "git", "add", "-A")
    sh(d, "git", "commit", "-qm", "init")
    return d


def fresh(tmp: Path, name: str):
    return iso.prepare_base(tmp / "ws", tmp / "wt" / name, name)


def test_clean_two_workers_merge_and_apply(tmp: Path):
    ws = make_repo(tmp / "ws")
    (ws / ".env").write_text("SECRET=1\n")
    base = fresh(tmp, "r1")
    assert not base.snapshot_dirty
    c1, _ = iso.add_worktree(base, "w1", copy_paths=[".env"])
    c2, _ = iso.add_worktree(base, "w2")
    assert (c1 / ".env").exists() and not (c2 / ".env").exists()
    (c1 / "a.txt").write_text("a1\nW1\na3\n")
    (c2 / "new.txt").write_text("from w2\n")
    r = [iso.commit_worker(base, "w1"), iso.commit_worker(base, "w2")]
    assert r[0]["files_changed"] == ["a.txt"] and r[1]["files_changed"] == ["new.txt"]
    integ = iso.integrate(base, r)
    assert integ["merged"] == ["w1", "w2"] and not integ["conflicts"]
    assert (ws / "a.txt").read_text() == "a1\na2\na3\n"      # user tree untouched so far
    p = iso.export_patch(base, integ["head"], tmp / "final.patch")
    res = iso.apply_patch(base, p["patch"])
    assert res["applied"] and res["clean"], res
    assert (ws / "a.txt").read_text() == "a1\nW1\na3\n" and (ws / "new.txt").exists()
    iso.cleanup(base)
    assert "handoff/" not in sh(ws, "git", "branch")
    assert not Path(base.root).exists()


def test_dirty_snapshot_does_not_touch_user_index(tmp: Path):
    ws = make_repo(tmp / "ws")
    (ws / "b.txt").write_text("b1 dirty\n")
    (ws / "untracked.txt").write_text("u\n")
    sh(ws, "git", "add", "b.txt")
    before = sh(ws, "git", "status", "--porcelain")
    base = fresh(tmp, "r2")
    assert base.snapshot_dirty
    assert sh(ws, "git", "status", "--porcelain") == before
    assert ".handoff/" in (ws / ".git/info/exclude").read_text()
    c1, _ = iso.add_worktree(base, "w1")
    assert (c1 / "untracked.txt").read_text() == "u\n"
    assert (c1 / "b.txt").read_text() == "b1 dirty\n"
    (c1 / "untracked.txt").write_text("u changed\n")
    integ = iso.integrate(base, [iso.commit_worker(base, "w1")])
    p = iso.export_patch(base, integ["head"], tmp / "final.patch")
    assert iso.apply_patch(base, p["patch"])["clean"]
    assert (ws / "untracked.txt").read_text() == "u changed\n"
    assert (ws / "b.txt").read_text() == "b1 dirty\n"
    iso.cleanup(base)


def test_conflict_is_reported_and_skipped(tmp: Path):
    make_repo(tmp / "ws")
    base = fresh(tmp, "r3")
    c1, _ = iso.add_worktree(base, "w1")
    c2, _ = iso.add_worktree(base, "w2")
    c3, _ = iso.add_worktree(base, "w3")
    (c1 / "a.txt").write_text("a1\nONE\na3\n")
    (c2 / "a.txt").write_text("a1\nTWO\na3\n")
    (c3 / "b.txt").write_text("b3\n")
    r = [iso.commit_worker(base, n) for n in ("w1", "w2", "w3")]
    integ = iso.integrate(base, r)
    assert integ["merged"] == ["w1", "w3"], integ
    assert integ["conflicts"]["w2"]["files"] == ["a.txt"]
    assert integ["overlaps"] == {"a.txt": ["w1", "w2"]}
    iso.cleanup(base)


def test_empty_worker_and_subdir_workspace(tmp: Path):
    repo = make_repo(tmp / "repo")
    (repo / "pkg").mkdir()
    (repo / "pkg" / "x.txt").write_text("x\n")
    sh(repo, "git", "add", "-A")
    sh(repo, "git", "commit", "-qm", "pkg")
    base = iso.prepare_base(repo / "pkg", tmp / "wt" / "r4", "r4")
    assert base.subdir == "pkg"
    c1, _ = iso.add_worktree(base, "w1")
    iso.add_worktree(base, "w2")
    assert c1.name == "pkg" and (c1 / "x.txt").exists()
    (c1 / "x.txt").write_text("x2\n")
    integ = iso.integrate(base, [iso.commit_worker(base, "w1"), iso.commit_worker(base, "w2")])
    assert integ["merged"] == ["w1"] and integ["empty"] == ["w2"]
    p = iso.export_patch(base, integ["head"], tmp / "final.patch")
    assert iso.apply_patch(base, p["patch"])["applied"]
    assert (repo / "pkg" / "x.txt").read_text() == "x2\n"
    iso.cleanup(base)


def test_non_git_workspace_uses_shadow(tmp: Path):
    ws = tmp / "ws"
    (ws / "node_modules").mkdir(parents=True)
    (ws / "node_modules" / "big.js").write_text("x")
    (ws / "main.txt").write_text("m\n")
    base = fresh(tmp, "r5")
    assert base.shadow
    c1, _ = iso.add_worktree(base, "w1")
    assert not (c1 / "node_modules").exists()
    (c1 / "main.txt").write_text("m2\n")
    integ = iso.integrate(base, [iso.commit_worker(base, "w1")])
    p = iso.export_patch(base, integ["head"], tmp / "final.patch")
    assert iso.apply_patch(base, p["patch"])["applied"]
    assert (ws / "main.txt").read_text() == "m2\n"
    iso.cleanup(base)


def test_copy_paths_cannot_escape_workspace(tmp: Path):
    make_repo(tmp / "ws")
    base = fresh(tmp, "r7")
    try:
        iso.add_worktree(base, "w1", copy_paths=["../outside"])
    except ValueError:
        pass
    else:
        raise AssertionError("accepted a path outside the workspace")
    iso.cleanup(base)


def test_worktree_setup_uses_deadline(tmp: Path):
    make_repo(tmp / "ws")
    base = fresh(tmp, "r8")
    logs = tmp / "setup-logs"
    try:
        iso.add_worktree(base, "w1", setup="sleep 30", setup_timeout=0.2,
                         log_dir=logs)
    except TimeoutError:
        pass
    else:
        raise AssertionError("setup exceeded its deadline")
    assert (logs / "setup.stdout.process.json").exists()
    iso.cleanup(base)


def test_apply_falls_back_to_3way_when_user_edited_meanwhile(tmp: Path):
    ws = make_repo(tmp / "ws")
    base = fresh(tmp, "r6")
    c1, _ = iso.add_worktree(base, "w1")
    (c1 / "a.txt").write_text("a1\na2\na3\nW1 appended\n")
    integ = iso.integrate(base, [iso.commit_worker(base, "w1")])
    p = iso.export_patch(base, integ["head"], tmp / "final.patch")
    (ws / "a.txt").write_text("USER\na2\na3\n")   # user edits during the run
    sh(ws, "git", "commit", "-qam", "user edit")
    res = iso.apply_patch(base, p["patch"])
    assert res["applied"], res
    assert (ws / "a.txt").read_text() == "USER\na2\na3\nW1 appended\n"
    iso.cleanup(base)


if __name__ == "__main__":
    failed = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            with tempfile.TemporaryDirectory() as td:
                try:
                    fn(Path(td))
                    print(f"ok   {name}")
                except Exception as e:  # noqa: BLE001
                    failed += 1
                    print(f"FAIL {name}: {e!r}")
    sys.exit(1 if failed else 0)
