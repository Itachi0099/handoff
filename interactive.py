"""Optional Gum wizard for starting a handoff from a terminal."""

from pathlib import Path
import shutil
import subprocess

import agent_cli


NAMES = {"codex": "Codex", "agy": "Antigravity", "claude": "Claude Code"}


class Cancelled(Exception):
    pass


class Picker:
    def __init__(self):
        self.gum = shutil.which("gum")
        self.selections = []

    def header(self, title):
        if not self.selections:
            return title
        return title + "\n" + "\n".join(f"✓ {label}: {value}"
                                         for label, value in self.selections)

    def record(self, label, value):
        self.selections.append((label, value))
        print(f"  ✓ {label}: {value}", flush=True)

    def choose(self, title, options, default=None):
        if not options:
            raise ValueError("No choices available for " + title)
        ordered = sorted(options, key=lambda item: item[0] != default)
        labels = [label for _, label in ordered]
        if self.gum:
            height = min(len(labels) + 2, 16,
                         max(3, shutil.get_terminal_size().lines - len(self.selections) - 4))
            result = subprocess.run([self.gum, "choose", "--header", self.header(title),
                                     "--height", str(height), *labels],
                                    text=True, stdout=subprocess.PIPE)
            if result.returncode:
                raise Cancelled()
            selected = result.stdout.strip()
            for value, label in ordered:
                if label == selected:
                    return value
            raise Cancelled()
        print("\n" + self.header(title))
        for index, (_, label) in enumerate(ordered, 1):
            print(f"  {index}. {label}")
        while True:
            answer = input(f"Choose 1-{len(ordered)} [1], or q to cancel: ").strip()
            if answer.lower() in ("q", "quit"):
                raise Cancelled()
            if not answer:
                return ordered[0][0]
            if answer.isdigit() and 1 <= int(answer) <= len(ordered):
                return ordered[int(answer) - 1][0]
            print("Enter one of the listed numbers.")

    def text(self, title, default=""):
        if self.gum:
            args = [self.gum, "input", "--header", self.header(title), "--char-limit", "0"]
            if default:
                args += ["--value", default]
            result = subprocess.run(args, text=True, stdout=subprocess.PIPE)
            if result.returncode:
                raise Cancelled()
            return result.stdout.strip()
        suffix = f" [{default}]" if default else ""
        answer = input(f"{self.header(title)}{suffix}: ").strip()
        return answer or default

    def confirm(self, title):
        if self.gum:
            return subprocess.run([self.gum, "confirm", title],
                                  stdout=subprocess.DEVNULL).returncode == 0
        return input(title + " [y/N]: ").strip().lower() in ("y", "yes")


def select_model(picker, role, agent, default):
    try:
        available = agent_cli.models(agent)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
        print(f"Could not list {NAMES[agent]} models: {exc}")
        available = []
    if agent == "claude":
        print("Claude Code exposes aliases in --help; enter a full model ID if needed.")
    options = [(model, f"{name}  [{model}]") for model, name in available]
    if default and default not in [model for model, _ in available]:
        options.insert(0, (default, f"{default}  [profile default]"))
    options.append(("__custom__", "Enter a model ID"))
    selected = picker.choose(role + " model", options, default)
    if selected == "__custom__":
        selected = picker.text(role + " model ID")
    if not selected:
        raise Cancelled()
    return selected


def select_effort(picker, role, agent, model, default):
    levels = agent_cli.efforts(agent, model)
    options = [("default", "CLI default effort")] + [(level, level) for level in levels]
    return picker.choose(role + " reasoning effort", options, default or "default")


def setup(environments_or_workspace, workspace=None):
    if isinstance(environments_or_workspace, (str, Path)) and workspace is None:
        workspace = Path(environments_or_workspace)
        environments = None
    elif isinstance(environments_or_workspace, dict):
        environments = environments_or_workspace
        workspace = Path(workspace or Path.cwd().resolve())
    else:
        environments = None
        workspace = Path(workspace or environments_or_workspace or Path.cwd().resolve())

    picker = Picker()
    print(f"\nHandoff setup  ·  {workspace}")
    print("Lead agent plans and reviews; worker agents run assignments in parallel.\n")
    installed = []
    for agent in agent_cli.AGENTS:
        executable = shutil.which(agent)
        print(f"  {NAMES[agent]:14} {'installed: ' + executable if executable else 'not installed'}")
        if executable:
            installed.append(agent)
    if not installed:
        raise ValueError("Install at least one of codex, agy, or claude to start a handoff")

    if environments:
        environment = picker.choose("Environment", [(name, name) for name in environments], "testing")
        picker.record("Environment", environment)
        profile = environments[environment]
    else:
        environment = "testing"
        profile = {}

    lead_default = profile.get("leader", "codex")
    worker_default = profile.get("follower", "agy")
    agent_options = [(agent, NAMES[agent]) for agent in installed]
    leader = picker.choose("Lead agent · plans and reviews", agent_options,
                           lead_default if lead_default in installed else None)
    picker.record("Lead agent", NAMES[leader])
    leader_model = select_model(picker, "Lead agent", leader,
                                profile.get("leader_model") if leader == lead_default else None)
    picker.record("Lead model", leader_model)
    leader_effort = select_effort(picker, "Lead agent", leader, leader_model,
                                  profile.get("leader_effort") if leader == lead_default else None)
    picker.record("Lead effort", leader_effort)
    follower = picker.choose("Worker agent · runs assignments", agent_options,
                             worker_default if worker_default in installed else None)
    picker.record("Worker agent", NAMES[follower])
    follower_model = select_model(picker, "Worker agent", follower,
                                  profile.get("follower_model") if follower == worker_default else None)
    picker.record("Worker model", follower_model)
    follower_effort = select_effort(picker, "Worker agent", follower, follower_model,
                                    profile.get("follower_effort") if follower == worker_default else None)
    picker.record("Worker effort", follower_effort)
    count = picker.choose("Parallel workers", [(n, f"{n} worker" + ("s" if n > 1 else ""))
                                                for n in range(1, 5)], 2)
    picker.record("Parallel workers", count)
    task = picker.text("Task for this workspace")
    if not task:
        raise ValueError("A task is required")
    picker.record("Task", task)
    print("\nRun summary")
    print(f"  Workspace: {workspace}")
    if environments:
        print(f"  Environment: {environment}")
    print(f"  Lead agent: {NAMES[leader]} · {leader_model} · {leader_effort}")
    print(f"  Workers: {count} × {NAMES[follower]} · {follower_model} · {follower_effort}")
    print(f"  Task: {task}")
    if not picker.confirm("Start this handoff?"):
        raise Cancelled()
    if environments:
        return (task, count, environment, workspace, leader, follower, leader_model,
                follower_model, leader_effort, follower_effort)
    return (task, count, workspace, leader, follower, leader_model,
            follower_model, leader_effort, follower_effort)
