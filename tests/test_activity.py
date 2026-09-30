"""Check activity timestamps and legacy logs. Run: python3 tests/test_activity.py"""

import json
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from handoff_app import agent_cli  # noqa: E402
from handoff_app import webui  # noqa: E402


with tempfile.TemporaryDirectory() as directory:
    log = Path(directory) / "plan.jsonl"
    original_run = agent_cli.process_runner.run

    def fake_run(_args, _workspace, _input, stdout, _stderr, on_line, _timeout, _cancel,
                 env=None):
        events = [
            {"type": "thread.started", "thread_id": "session-1"},
            {"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps({"research": [{"source": "README.md", "finding": "Project purpose"}], "workers": []})}},
        ]
        with stdout.open("w") as stream:
            for event in events:
                line = json.dumps(event)
                stream.write(line + "\n")
                stream.flush()
                on_line(line)
        return 0

    agent_cli.process_runner.run = fake_run
    try:
        agent_cli.run("codex", "model", "low", directory, "prompt", "schema.json", log)
    finally:
        agent_cli.process_runner.run = original_run

    events = webui.events_from_file("plan", log)
    assert len(events) == 1 and isinstance(events[0]["at"], float)
    assert len(log.with_suffix(".timestamps.jsonl").read_text().splitlines()) == 2

    log.with_suffix(".timestamps.jsonl").unlink()
    assert webui.events_from_file("plan", log)[0]["at"] is None

print("Activity timestamp checks passed")
