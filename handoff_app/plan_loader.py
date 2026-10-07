"""Loader and validator for pre-existing plan documents to skip planning."""

from __future__ import annotations

import json
from pathlib import Path
import re


def parse_markdown_plan(text: str, default_count: int | None = None) -> list[dict]:
    """Extract worker assignments from a markdown or text plan document.
    Looks for section headings such as:
      ## Worker 1: Title
      ## Assignment 1: Title
      ## Task 1: Title
      ## Title
    """
    lines = text.splitlines()
    sections: list[dict] = []
    current_title = ""
    current_lines: list[str] = []

    # Regex matching headings like ## Worker 1: Auth, ## Task 2 - Backend, ### Worker 3, etc.
    worker_heading_re = re.compile(
        r"^#{2,4}\s+(?:Worker|Assignment|Task)?\s*(?:\d+)?[:\-\s]*(.+)$",
        re.IGNORECASE,
    )
    # Generic heading regex
    heading_re = re.compile(r"^#{1,3}\s+(.+)$")

    found_first_worker = False
    for line in lines:
        m = worker_heading_re.match(line)
        if m and any(prefix in line.lower() for prefix in ("worker", "assignment", "task")):
            if found_first_worker and (current_title or current_lines):
                sections.append({
                    "title": current_title or f"Worker {len(sections) + 1}",
                    "body": "\n".join(current_lines).strip(),
                })
                current_lines = []
            current_title = m.group(1).strip()
            current_lines = []
            found_first_worker = True
        elif found_first_worker:
            current_lines.append(line)

    if found_first_worker and (current_title or current_lines):
        sections.append({
            "title": current_title or f"Worker {len(sections) + 1}",
            "body": "\n".join(current_lines).strip(),
        })

    # If no worker-specific headings were detected, try splitting by ## headings
    if len(sections) == 0 and (default_count or 1) > 1:
        sections = []
        current_title = ""
        current_lines = []
        for line in lines:
            m = heading_re.match(line)
            if m:
                if current_title or current_lines:
                    sections.append({
                        "title": current_title or f"Worker {len(sections) + 1}",
                        "body": "\n".join(current_lines).strip(),
                    })
                    current_lines = []
                current_title = m.group(1).strip()
            else:
                current_lines.append(line)
        if current_title or current_lines:
            sections.append({
                "title": current_title or f"Worker {len(sections) + 1}",
                "body": "\n".join(current_lines).strip(),
            })

    # If still 0 or 1 section, use the full text as single assignment or split evenly
    if not sections or (len(sections) == 1 and not sections[0]["body"] and not sections[0]["title"]):
        sections = [{"title": "Implementation", "body": text.strip()}]

    workers = []
    criterion_re = re.compile(r"(?:###?\s*)?(?:Success criterion|Criterion|Verification):\s*(.+)$", re.IGNORECASE | re.MULTILINE)

    for i, sec in enumerate(sections, 1):
        body = sec.get("body", "").strip() or sec.get("title", f"Worker {i}")
        title = sec.get("title", f"Worker {i}")
        if not title or title.lower() in ("worker", "assignment", "task"):
            title = f"Worker {i} assignment"

        crit_match = criterion_re.search(body)
        if crit_match:
            criterion = crit_match.group(1).strip()
        else:
            criterion = f"Complete implementation for {title} according to specifications."

        workers.append({
            "title": title[:100],
            "worker_prompt": body,
            "success_criterion": criterion[:300],
        })

    return workers


def load_plan(source: str | Path | dict, workspace: Path | None = None,
              default_count: int | None = None) -> dict:
    """Load and normalize a plan from a file path, raw string (JSON/markdown), or dict.
    Returns a dict with 'research' and 'workers' conforming to schemas/handoff.schema.json.
    """
    source_name = "provided plan document"
    content = ""

    if isinstance(source, dict):
        plan_dict = dict(source)
    else:
        text_or_path = str(source).strip()
        candidate_path = None
        if "\n" not in text_or_path and not text_or_path.startswith(("{", "[")) and len(text_or_path) < 1000:
            if workspace and not Path(text_or_path).is_absolute():
                cand = (workspace / text_or_path).resolve()
                if cand.is_file():
                    candidate_path = cand
            if not candidate_path:
                try:
                    p = Path(text_or_path).expanduser().resolve()
                    if p.is_file():
                        candidate_path = p
                except (OSError, ValueError):
                    pass

        if candidate_path:
            source_name = str(candidate_path)
            content = candidate_path.read_text(errors="replace")
        else:
            content = text_or_path

        # Try parsing as JSON first
        plan_dict = None
        if content.startswith("{") or content.startswith("["):
            try:
                parsed = json.loads(content)
                if isinstance(parsed, dict):
                    plan_dict = parsed
                elif isinstance(parsed, list):
                    plan_dict = {"workers": parsed}
            except json.JSONDecodeError:
                plan_dict = None

    if plan_dict and "workers" in plan_dict:
        raw_workers = plan_dict.get("workers", [])
        if not isinstance(raw_workers, list) or not raw_workers:
            raise ValueError("Plan JSON must contain a non-empty 'workers' list")

        workers = []
        for i, w in enumerate(raw_workers, 1):
            if not isinstance(w, dict):
                raise ValueError(f"Worker entry #{i} must be an object")
            title = str(w.get("title") or f"Worker {i}").strip()
            prompt = str(w.get("worker_prompt") or w.get("prompt") or w.get("task") or "").strip()
            if not prompt:
                raise ValueError(f"Worker entry #{i} ({title}) has an empty prompt")
            crit = str(w.get("success_criterion") or w.get("criterion") or "Complete worker assignment").strip()
            workers.append({
                "title": title[:100],
                "worker_prompt": prompt,
                "success_criterion": crit[:300],
            })

        raw_research = plan_dict.get("research")
        if isinstance(raw_research, list) and raw_research:
            research = []
            for item in raw_research:
                if isinstance(item, dict) and item.get("source") and item.get("finding"):
                    research.append({"source": str(item["source"]), "finding": str(item["finding"])})
            if not research:
                research = [{"source": source_name, "finding": "Plan loaded from pre-existing document."}]
        else:
            research = [{"source": source_name, "finding": "Plan loaded from pre-existing document."}]
    else:
        # Markdown / plain text document
        workers = parse_markdown_plan(content, default_count=default_count)
        research = [{"source": source_name, "finding": f"Plan loaded from pre-existing document ({len(workers)} worker(s))."}]

    if not (1 <= len(workers) <= 4):
        if len(workers) > 4:
            workers = workers[:4]
        else:
            raise ValueError("Plan must define between 1 and 4 worker assignments")

    return {
        "research": research,
        "workers": workers,
    }
