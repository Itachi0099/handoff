import json, os, signal, subprocess, sys, tempfile, textwrap, time, unittest
from unittest import mock
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from handoff_app import handoff, process_runner, run_control  # noqa: E402

SLEEP = str(90000 + os.getpid() % 9000)   # unique duration so ps can find our agents

FAKE_SUPERVISOR = textwrap.dedent(f"""
    import sys; sys.path.insert(0, {str(REPO)!r})
    from pathlib import Path
    from handoff_app import handoff, isolation, process_runner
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
    from handoff_app import isolation
    isolation.STATE_ROOT = tmp / "state"
    handoff.REGISTRY = tmp / "state/runs.jsonl"
    handoff.ensure_dashboard = lambda: None
    handoff.agent_cli.preflight = lambda agent: None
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
    handoff.subprocess.Popen = lambda *a, **k: type("P", (), {"pid": 999999})() if (a and "supervise" in a[0]) else real(*a, **k)
    try:
        handoff.start("t", 2, ws, None, None, "m", "m", None, None)
    finally:
        handoff.subprocess.Popen = real
    run = next((ws / ".handoff/runs").iterdir())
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
        from handoff_app import handoff, process_runner
        handoff.REGISTRY = Path({str(tmp)!r}) / "runs.jsonl"; handoff.ensure_dashboard = lambda: None
        handoff.agent_cli.preflight = lambda agent: None
        def fake(agent, model, effort, workspace, prompt, schema, log, cancel_path=None, **_):
            process_runner.run(["sleep", {SLEEP!r}], workspace, None, log, log.with_suffix(".err"),
                               lambda l: None, 600, cancel_path)
        handoff.agent_cli.run = fake
        handoff.start("t", 1, Path({str(ws)!r}), None, None, "m", "m", None, None)
    """))
    proc = subprocess.Popen([sys.executable, str(script)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    assert wait_for(lambda: (ws / ".handoff/runs").exists() and
                    any(agents_alive(path) == 1 for path in (ws / ".handoff/runs").iterdir()))
    proc.send_signal(signal.SIGINT)   # Ctrl-C
    proc.wait(timeout=15)
    run = next((ws / ".handoff/runs").iterdir())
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


def test_kill_orphans_skips_mismatched_pid_identity(tmp):
    proc_file = tmp / "worker.process.json"
    proc_file.write_text(json.dumps({
        "pid": 12345,
        "pgid": 12345,
        "pid_start_time": "Wed Sep 30 10:00:00 2026",
        "status": "running",
    }))
    with mock.patch("handoff_app.process_runner.get_process_start_time", return_value="Wed Sep 30 11:00:00 2026"), \
         mock.patch("handoff_app.process_runner.signal_group") as mock_signal, \
         mock.patch("handoff_app.process_runner.reap_group") as mock_reap:
        killed = run_control.kill_orphans(tmp)
        assert killed == []
        mock_signal.assert_not_called()
        mock_reap.assert_not_called()
        info = json.loads(proc_file.read_text())
        assert info["status"] == "abandoned"


def test_kill_orphans_skips_missing_or_empty_start_identity(tmp):
    p1 = tmp / "w1.process.json"
    p1.write_text(json.dumps({"pid": 12345, "status": "running"}))
    p2 = tmp / "w2.process.json"
    p2.write_text(json.dumps({"pid": 12346, "pid_start_time": "   ", "status": "running"}))
    with mock.patch("handoff_app.process_runner.get_process_start_time") as mock_get, \
         mock.patch("handoff_app.process_runner.signal_group") as mock_signal, \
         mock.patch("handoff_app.process_runner.reap_group") as mock_reap:
        killed = run_control.kill_orphans(tmp)
        assert killed == []
        mock_get.assert_not_called()
        mock_signal.assert_not_called()
        mock_reap.assert_not_called()
        assert json.loads(p1.read_text())["status"] == "abandoned"
        assert json.loads(p2.read_text())["status"] == "abandoned"


def test_kill_orphans_handles_absent_process(tmp):
    proc_file = tmp / "absent.process.json"
    proc_file.write_text(json.dumps({
        "pid": 99999,
        "pid_start_time": "Wed Sep 30 10:00:00 2026",
        "status": "running",
    }))
    with mock.patch("handoff_app.process_runner.get_process_start_time", return_value=None), \
         mock.patch("handoff_app.process_runner.signal_group", return_value=False) as mock_signal, \
         mock.patch("handoff_app.process_runner.reap_group") as mock_reap:
        killed = run_control.kill_orphans(tmp)
        assert killed == []
        mock_signal.assert_called_once_with(99999, 0)
        mock_reap.assert_not_called()
        info = json.loads(proc_file.read_text())
        assert info["status"] == "exited"


def test_kill_orphans_reaps_matching_identity(tmp):
    proc_file = tmp / "match.process.json"
    start_time = "Wed Sep 30 10:00:00 2026"
    proc_file.write_text(json.dumps({
        "pid": 54321,
        "pgid": 54321,
        "pid_start_time": start_time,
        "status": "running",
    }))
    with mock.patch("handoff_app.process_runner.get_process_start_time", return_value=start_time), \
         mock.patch("handoff_app.process_runner.signal_group", return_value=True) as mock_signal, \
         mock.patch("handoff_app.process_runner.reap_group") as mock_reap:
        killed = run_control.kill_orphans(tmp)
        assert killed == [54321]
        mock_signal.assert_called_once_with(54321, 0)
        mock_reap.assert_called_once_with(54321)
        info = json.loads(proc_file.read_text())
        assert info["status"] == "killed"


def test_supervisor_status_mismatch_returns_dead(tmp):
    sup_file = tmp / "supervisor.json"
    sup_file.write_text(json.dumps({
        "pid": os.getpid(),
        "role": "supervise",
        "started_at": time.time(),
        "heartbeat_at": time.time(),
        "pid_start_time": "Wed Sep 30 08:00:00 2026",
    }))
    with mock.patch("handoff_app.process_runner.get_process_start_time", return_value="Wed Sep 30 09:00:00 2026"):
        status, _ = run_control.supervisor_status(tmp)
        assert status == "dead"


def test_supervisor_records_pid_start_time(tmp):
    run = tmp / "run"
    run.mkdir()
    fake_start = "Wed Sep 30 12:00:00 2026"
    with mock.patch("handoff_app.process_runner.get_process_start_time", return_value=fake_start):
        with run_control.RunOwner(run, "planning") as owner:
            info = json.loads((run / "supervisor.json").read_text())
            assert info["pid_start_time"] == fake_start
            assert info["pid"] == os.getpid()
            assert info["role"] == "planning"
        info_done = json.loads((run / "supervisor.json").read_text())
        assert info_done["pid_start_time"] == fake_start
        assert info_done["finished_at"] is not None


def test_record_owner_preserves_pid_start_time(tmp):
    run = tmp / "run"
    run.mkdir()
    fake_start = "Wed Sep 30 13:00:00 2026"
    with mock.patch("handoff_app.process_runner.get_process_start_time", return_value=fake_start):
        run_control.record_owner(run, 12345, "supervise")
    info = json.loads((run / "supervisor.json").read_text())
    assert info["pid_start_time"] == fake_start
    assert info["pid"] == 12345
    assert info["role"] == "supervise"


def test_supervisor_status_missing_identity_returns_dead(tmp):
    sup_file = tmp / "supervisor.json"
    sup_file.write_text(json.dumps({
        "pid": os.getpid(),
        "role": "supervise",
        "started_at": time.time(),
        "heartbeat_at": time.time(),
    }))
    status, _ = run_control.supervisor_status(tmp)
    assert status == "dead"


def test_kill_orphans_alive_lookup_failure_marks_abandoned(tmp):
    proc_file = tmp / "alive_fail.process.json"
    proc_file.write_text(json.dumps({
        "pid": 55555,
        "pgid": 55555,
        "pid_start_time": "Wed Sep 30 10:00:00 2026",
        "status": "running",
    }))
    with mock.patch("handoff_app.process_runner.get_process_start_time", return_value=None), \
         mock.patch("handoff_app.process_runner.signal_group", return_value=True) as mock_signal, \
         mock.patch("handoff_app.process_runner.reap_group") as mock_reap:
        killed = run_control.kill_orphans(tmp)
        assert killed == []
        mock_signal.assert_called_once_with(55555, 0)
        mock_reap.assert_not_called()
        info = json.loads(proc_file.read_text())
        assert info["status"] == "abandoned"


def test_process_runner_metadata_persists_pid_start_time(tmp):
    fake_start = "Wed Sep 30 14:00:00 2026"
    stdout_path = tmp / "test.stdout.txt"
    stderr_path = tmp / "test.stderr.txt"
    proc_json = stdout_path.with_suffix(".process.json")
    with mock.patch("handoff_app.process_runner.get_process_start_time", return_value=fake_start):
        rc = process_runner.run([sys.executable, "-c", "print('hello')"], tmp, None,
                                stdout_path, stderr_path, lambda l: None, 30)
        assert rc == 0
        assert proc_json.is_file()
        info = json.loads(proc_json.read_text())
        assert info["pid_start_time"] == fake_start
        assert info["status"] == "exited"


class RunControlUnitTest(unittest.TestCase):
    def test_kill_orphans_mismatch(self):
        with tempfile.TemporaryDirectory() as td:
            test_kill_orphans_skips_mismatched_pid_identity(Path(td))

    def test_kill_orphans_missing_identity(self):
        with tempfile.TemporaryDirectory() as td:
            test_kill_orphans_skips_missing_or_empty_start_identity(Path(td))

    def test_kill_orphans_absent(self):
        with tempfile.TemporaryDirectory() as td:
            test_kill_orphans_handles_absent_process(Path(td))

    def test_kill_orphans_alive_lookup_failure(self):
        with tempfile.TemporaryDirectory() as td:
            test_kill_orphans_alive_lookup_failure_marks_abandoned(Path(td))

    def test_kill_orphans_match(self):
        with tempfile.TemporaryDirectory() as td:
            test_kill_orphans_reaps_matching_identity(Path(td))

    def test_supervisor_mismatch(self):
        with tempfile.TemporaryDirectory() as td:
            test_supervisor_status_mismatch_returns_dead(Path(td))

    def test_supervisor_missing_identity(self):
        with tempfile.TemporaryDirectory() as td:
            test_supervisor_status_missing_identity_returns_dead(Path(td))

    def test_supervisor_metadata(self):
        with tempfile.TemporaryDirectory() as td:
            test_supervisor_records_pid_start_time(Path(td))

    def test_record_owner_start_time(self):
        with tempfile.TemporaryDirectory() as td:
            test_record_owner_preserves_pid_start_time(Path(td))

    def test_process_runner_metadata(self):
        with tempfile.TemporaryDirectory() as td:
            test_process_runner_metadata_persists_pid_start_time(Path(td))


def _safe_cleanup_test_dir(td_path):
    for path in td_path.rglob("*.process.json"):
        try:
            info = json.loads(path.read_text())
            pid = info.get("pid")
            recorded_start = info.get("pid_start_time")
            if not isinstance(pid, int) or not recorded_start:
                continue
            cur_start = process_runner.get_process_start_time(pid)
            if cur_start and cur_start == recorded_start:
                pgid = info.get("pgid", pid)
                os.killpg(pgid, signal.SIGKILL)
        except (OSError, ValueError, KeyError):
            pass


if __name__ == "__main__":
    failed = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            with tempfile.TemporaryDirectory() as td:
                try:
                    fn(Path(td)); print(f"ok   {name}")
                except Exception as e:  # noqa: BLE001
                    failed += 1; print(f"FAIL {name}: {e!r}")
                finally:
                    _safe_cleanup_test_dir(Path(td))
    sys.exit(1 if failed else 0)
