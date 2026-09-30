"""Real-process tests for signals, crashes and cleanup. Run: python3 tests/test_run_control.py"""
import json, os, signal, subprocess, sys, tempfile, textwrap, time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
import handoff, run_control  # noqa: E402

SLEEP = str(90000 + os.getpid() % 9000)   # unique duration so ps can find our agents

FAKE_SUPERVISOR = textwrap.dedent(f"""
    import sys; sys.path.insert(0, {str(REPO)!r})
    from pathlib import Path
    import handoff, isolation, process_runner
    isolation.STATE_ROOT = Path(sys.argv[2])
    def fake(agent, model, effort, workspace, prompt, schema, log, role="leader", timeout=None,
             cancel_path=None, **_):
        if role == "follower":
            process_runner.run(["sleep", {SLEEP!r}], workspace, None, log,
                               log.with_suffix(".err"), lambda l: None, 600, cancel_path)
            return None, {{}}
        return None, "review"
    handoff.agent_cli.run = fake
    handoff.supervise(Path(sys.argv[1]))
""")


def agent_pids(run):
    return [json.loads(path.read_text())["pid"]
            for path in Path(run).rglob("*.process.json")]


def agents_alive(run):
    return sum(run_control._pid_alive(pid) for pid in agent_pids(run))


def wait_for(cond, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.2)
    return False


def make_run(tmp):
    import isolation
    isolation.STATE_ROOT = tmp / "state"
    handoff.REGISTRY = tmp / "state/runs.jsonl"
    handoff.ensure_dashboard = lambda: None
    ws = tmp / "ws"; ws.mkdir()
    subprocess.run("git init -q && git -c commit.gpgsign=false -c user.name=t -c user.email=t@t commit -q --allow-empty -m i",
                   shell=True, cwd=ws, check=True)
    plan = {"research": [{"source": "workspace", "finding": "The workspace is a new test repository."}],
            "workers": [{"title": f"t{i}", "worker_prompt": "p", "success_criterion": "c"} for i in (1, 2)]}
    def fake_plan(*args, **kwargs):
        args[6].write_text(json.dumps({"type": "item.completed", "item": {"type": "command_execution"}}) + "\n")
        return "sess", plan
    handoff.agent_cli.run = fake_plan
    real = subprocess.Popen
    handoff.subprocess.Popen = lambda *a, **k: type("P", (), {"pid": 999999})()
    try:
        handoff.start("t", 2, "testing", ws, None, None, None, None, None, None)
    finally:
        handoff.subprocess.Popen = real
    run = next((ws / ".handoff/testing/runs").iterdir())
    script = tmp / "fake_supervisor.py"; script.write_text(FAKE_SUPERVISOR)
    proc = subprocess.Popen([sys.executable, str(script), str(run), str(tmp / "state")],
                            start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    assert wait_for(lambda: agents_alive(run) == 2), "agents did not start"
    return run, proc


def state(run):
    return json.loads((run / "state.json").read_text())


def test_sigterm_stops_agents_and_marks_cancelled(tmp):
    run, proc = make_run(tmp)
    proc.send_signal(signal.SIGTERM)
    assert proc.wait(timeout=15) == 0
    assert wait_for(lambda: agents_alive(run) == 0), "agents orphaned after SIGTERM"
    assert state(run)["status"] == "cancelled", state(run)["status"]
    assert [w["status"] for w in state(run)["workers"]] == ["failed", "failed"]  # partial work captured
    assert run_control.supervisor_status(run)[0] == "finished"


def test_handoff_cancel_while_running(tmp):
    run, proc = make_run(tmp)
    handoff.cancel_run(run)
    assert proc.wait(timeout=15) == 0
    assert wait_for(lambda: agents_alive(run) == 0) and state(run)["status"] == "cancelled"


def test_sigkill_then_cancel_recovers(tmp):
    run, proc = make_run(tmp)
    os.kill(proc.pid, signal.SIGKILL); proc.wait()
    assert agents_alive(run) == 2, "expected orphans after SIGKILL"
    assert run_control.supervisor_status(run)[0] == "dead"
    try:
        handoff.apply_run(run)
        raise AssertionError("apply should refuse an active run")
    except ValueError:
        pass
    handoff.cancel_run(run)
    assert wait_for(lambda: agents_alive(run) == 0), "orphans not killed"
    assert state(run)["status"] == "failed"
    handoff.discard_run(run)   # works again: run is no longer stuck


def test_supervise_refuses_non_delegated_run(tmp):
    run, proc = make_run(tmp)
    handoff.cancel_run(run); proc.wait(timeout=15)
    handoff.supervise(run)     # a late or duplicate supervisor must not restart a finished run
    assert state(run)["status"] == "cancelled"


def test_interrupt_during_planning(tmp):
    ws = tmp / "ws"; ws.mkdir()
    script = tmp / "plan.py"
    script.write_text(textwrap.dedent(f"""
        import sys; sys.path.insert(0, {str(REPO)!r})
        from pathlib import Path
        import handoff, process_runner
        handoff.REGISTRY = Path({str(tmp)!r}) / "runs.jsonl"; handoff.ensure_dashboard = lambda: None
        def fake(agent, model, effort, workspace, prompt, schema, log, cancel_path=None, **_):
            process_runner.run(["sleep", {SLEEP!r}], workspace, None, log, log.with_suffix(".err"),
                               lambda l: None, 600, cancel_path)
        handoff.agent_cli.run = fake
        handoff.start("t", 1, "testing", Path({str(ws)!r}), None, None, None, None, None, None)
    """))
    proc = subprocess.Popen([sys.executable, str(script)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    assert wait_for(lambda: (ws / ".handoff/testing/runs").exists() and
                    any(agents_alive(path) == 1 for path in (ws / ".handoff/testing/runs").iterdir()))
    proc.send_signal(signal.SIGINT)   # Ctrl-C
    proc.wait(timeout=15)
    run = next((ws / ".handoff/testing/runs").iterdir())
    assert wait_for(lambda: agents_alive(run) == 0) and state(run)["status"] == "cancelled", state(run)["status"]


def test_late_launcher_record_keeps_finished_supervisor(tmp):
    run = tmp / "run"
    run.mkdir()
    with run_control.RunOwner(run, "supervise"):
        pass
    before = json.loads((run / "supervisor.json").read_text())
    run_control.record_owner(run, os.getpid(), "supervise")
    after = json.loads((run / "supervisor.json").read_text())
    assert after == before and run_control.supervisor_status(run)[0] == "finished"


if __name__ == "__main__":
    failed = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            with tempfile.TemporaryDirectory() as td:
                try:
                    fn(Path(td)); print(f"ok   {name}")
                except Exception as e:  # noqa: BLE001
                    failed += 1; print(f"FAIL {name}: {e!r}")
                finally:
                    for path in Path(td).rglob("*.process.json"):
                        try:
                            info = json.loads(path.read_text())
                            os.killpg(info.get("pgid", info["pid"]), signal.SIGKILL)
                        except (OSError, ValueError, KeyError):
                            pass
    sys.exit(1 if failed else 0)
