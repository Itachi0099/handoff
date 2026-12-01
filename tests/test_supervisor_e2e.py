"""Stubbed-agent run of start + supervise + apply. Run: python3 tests/test_supervisor_e2e.py"""
import json, subprocess, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from handoff_app import handoff, agent_cli, isolation  # noqa: E402

tmp = Path(tempfile.mkdtemp()).resolve(); isolation.STATE_ROOT = tmp / "state"
handoff.REGISTRY = tmp / "state/runs.jsonl"; handoff.ensure_dashboard = lambda: None
real_preflight = agent_cli.preflight; agent_cli.preflight = lambda agent: None
ws = tmp / "proj"; ws.mkdir()
sh = lambda *c: subprocess.run(c, cwd=ws, check=True, capture_output=True, text=True).stdout
sh("git", "init", "-q"); sh("git", "config", "user.email", "t@t"); sh("git", "config", "user.name", "t")
sh("git", "config", "commit.gpgsign", "false")
(ws / "a.txt").write_text("a1\na2\na3\n"); (ws / ".gitignore").write_text(".env\n")
sh("git", "add", "-A"); sh("git", "commit", "-qm", "init")
(ws / ".env").write_text("K=1\n"); (ws / "wip.txt").write_text("uncommitted\n")
calls = []

def fake_run(agent, model, effort, workspace, prompt, schema, log, session_id=None, role="leader",
             add_dirs=(), timeout=3600, cancel_path=None, metadata=None):
    calls.append({"role": role, "cwd": str(workspace), "add_dirs": list(map(str, add_dirs)), "resume": bool(session_id)})
    log.write_text(json.dumps({"type": "item.completed", "item": {"type": "command_execution"}}) + "\n" if role == "leader" else "")
    if role == "leader":
        return "sess-1", {"research": [{"source": "a.txt", "finding": "Existing text has three lines."}], "workers": [
            {"title": "t1", "worker_prompt": f"edit {ws}/a.txt line 2 -> ONE", "success_criterion": "c"},
            {"title": "t2", "worker_prompt": "edit a.txt line 2 -> TWO (conflicts)", "success_criterion": "c"},
            {"title": "t3", "worker_prompt": "create b.txt", "success_criterion": "c"},
            {"title": "t4", "worker_prompt": "crash", "success_criterion": "c"}]}
    if role == "follower":
        w = Path(workspace)
        assert str(ws) + "/" not in prompt, "absolute original path leaked into worker prompt"
        assert (w / ".env").exists() and (w / "wip.txt").exists()
        if "ONE" in prompt: (w / "a.txt").write_text("a1\nONE\na3\n")
        elif "TWO" in prompt: (w / "a.txt").write_text("a1\nTWO\na3\n")
        elif "b.txt" in prompt: (w / "b.txt").write_text("b\n")
        else: (w / "partial.txt").write_text("x\n"); raise RuntimeError("worker crashed")
        return None, {"summary": "done"}
    assert role == "review" and Path(workspace).is_dir()
    assert (Path(workspace) / ".handoff-review" / "plan.json").is_file()
    assert (Path(workspace) / ".handoff-review" / "aggregate.json").is_file()
    assert "git diff " in prompt
    return None, {"verdict": "approve", "summary": "final review", "findings": [], "required_changes": [], "changed_files": []}

real_agent_cli_run = handoff.agent_cli.run
handoff.agent_cli.run = fake_run
real_popen = subprocess.Popen
handoff.subprocess.Popen = lambda *a, **k: type("P", (), {"pid": 999999})() if "supervise" in a[0] else real_popen(*a, **k)
try:
    handoff.start("task", 4, ws, None, None, "m", "m", None, None)
    run = next((ws / ".handoff/runs").iterdir())
    subprocess.Popen = real_popen
    handoff.supervise(run)
    state = json.loads((run / "state.json").read_text())
    print("status:", state["status"]); print("changes:", json.dumps(state["changes"], indent=1))
    print("workers:", [(w["id"], w["status"]) for w in state["workers"]])
    print("review cwd is integration:", calls[-1]["cwd"] != str(ws), "fresh session:", not calls[-1]["resume"])
    assert (ws / "a.txt").read_text() == "a1\na2\na3\n" and not (ws / "b.txt").exists()
    from handoff_app import completion  # noqa: E402
    progress, _ = completion.read_progress(run)
    assert sorted(e["worker"] for e in progress) == ["01", "02", "03", "04"], progress
    summary = json.loads((run / "completion.json").read_text())["summary"]
    assert summary["workers_ok"] == 3 and summary["changes"]["conflicts"] == ["w02"], summary
    print("summary line:", completion.summary_line(summary))
    assert not (Path(calls[-1]["cwd"]) / ".handoff-review").exists()
    print("git status before apply:", sh("git", "status", "--porcelain").split())
    handoff.apply_run(run, dry_run=True)
    handoff.apply_run(run)
    print("a.txt:", (ws / "a.txt").read_text().split(), "b.txt exists:", (ws / "b.txt").exists(), "partial.txt:", (ws / "partial.txt").exists())
    print("branches left:", sh("git", "branch").split(), "worktrees:", sh("git", "worktree", "list").count("\n"))
    print("wip preserved:", (ws / "wip.txt").read_text().strip())
finally:
    handoff.agent_cli.run = real_agent_cli_run
    agent_cli.preflight = real_preflight
    handoff.subprocess.Popen = real_popen
