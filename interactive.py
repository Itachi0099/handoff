"""Optional Gum wizard for starting a handoff from a terminal."""

import shutil
import subprocess

import agent_cli


NAMES = {"codex": "Codex", "agy": "Antigravity", "claude": "Claude Code"}


class Cancelled(Exception):
    pass


class Picker:
    def __init__(self):
        self.gum = shutil.which("gum")

    def choose(self, title, options, default=None):
        if not options:
            raise ValueError("No choices available for " + title)
        ordered = sorted(options, key=lambda item: item[0] != default)
        labels = [label for _, label in ordered]
        if self.gum:
            result = subprocess.run([self.gum, "choose", "--header", title,
                                     "--height", str(min(len(labels) + 2, 16)), *labels],
                                    text=True, capture_output=True)
            if result.returncode:
                raise Cancelled()
            selected = result.stdout.strip()
            for value, label in ordered:
                if label == selected:
                    return value
            raise Cancelled()
        print("\n" + title)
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
            args = [self.gum, "input", "--header", title, "--char-limit", "0"]
            if default:
                args += ["--value", default]
            result = subprocess.run(args, text=True, capture_output=True)
            if result.returncode:
                raise Cancelled()
            return result.stdout.strip()
        suffix = f" [{default}]" if default else ""
        answer = input(f"{title}{suffix}: ").strip()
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


def setup(environments, workspace):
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

    environment = picker.choose("Environment", [(name, name) for name in environments], "testing")
    profile = environments[environment]
    lead_default = profile.get("leader", "codex")
    worker_default = profile.get("follower", "agy")
    agent_options = [(agent, NAMES[agent]) for agent in installed]
    leader = picker.choose("Lead agent · plans and reviews", agent_options,
                           lead_default if lead_default in installed else None)
    leader_model = select_model(picker, "Lead agent", leader,
                                profile.get("leader_model") if leader == lead_default else None)
    leader_effort = select_effort(picker, "Lead agent", leader, leader_model,
                                  profile.get("leader_effort") if leader == lead_default else None)
    follower = picker.choose("Worker agent · runs assignments", agent_options,
                             worker_default if worker_default in installed else None)
    follower_model = select_model(picker, "Worker agent", follower,
                                  profile.get("follower_model") if follower == worker_default else None)
    follower_effort = select_effort(picker, "Worker agent", follower, follower_model,
                                    profile.get("follower_effort") if follower == worker_default else None)
    count = picker.choose("Parallel workers", [(n, f"{n} worker" + ("s" if n > 1 else ""))
                                                for n in range(1, 5)], 2)
    task = picker.text("Task for this workspace")
    if not task:
        raise ValueError("A task is required")
    print("\nRun summary")
    print(f"  Workspace: {workspace}")
    print(f"  Environment: {environment}")
    print(f"  Lead agent: {NAMES[leader]} · {leader_model} · {leader_effort}")
    print(f"  Workers: {count} × {NAMES[follower]} · {follower_model} · {follower_effort}")
    print(f"  Task: {task}")
    if not picker.confirm("Start this handoff?"):
        raise Cancelled()
    return (task, count, environment, workspace, leader, follower, leader_model,
            follower_model, leader_effort, follower_effort)
