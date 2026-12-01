# Worker / Follower Agent Guide

When an agent (Codex, Antigravity, or Claude Code) is invoked as a **Worker** during the execution phase (`workers_running`), it operates in a dedicated, isolated Git worktree.

---

## 1. Execution Environment & Worktree Isolation

- **Directory Isolation**: You are placed in an isolated copy of the workspace located under:
  `~/.local/state/codex-antigravity/worktrees/<run-id>/w<worker-id>/`
- **File Edits**: You are free to edit, create, or delete files inside this directory to satisfy your assignment.
- **Automatic Commits**: When your process terminates, the supervisor runs `isolation.commit_worker()`, which captures all modified and untracked files into a clean Git commit on branch `w<worker-id>`.

---

## 2. Strict Invariants & Prohibitions

### Prohibited Git Commands
You must **NEVER** run the following Git commands:
- `git commit`
- `git checkout` / `git switch`
- `git reset`
- `git stash`
- `git merge`
- `git rebase`

Running these commands disrupts the supervisor's branch tracking and diff capture. Simply write the files to disk; the supervisor commits them automatically.

### Strict Artifact Isolation (Cross-Worker Jail)
- **Do NOT inspect other workers**: Never read files in `.handoff/runs/<run-id>/workers/<other-worker-id>/`.
- The supervisor inspects all tool parameters and command executions in `events.jsonl`.
- If any tool parameter or shell command references another worker's directory or artifacts, the supervisor will immediately mark your worker status as **`failed`**:
  `"Worker inspected another worker's run artifacts: 02"`

---

## 3. Schema Contract (`worker.schema.json`)

Your final output must be a concise JSON response adhering to this schema:

```json
{
  "summary": "High-level summary of what was completed.",
  "findings": [
    "Key architectural or code discovery made during implementation."
  ],
  "files_examined": [
    "relative/path/to/examined_file_1.py",
    "relative/path/to/examined_file_2.py"
  ],
  "recommended_changes": [
    "src/service.py: Implemented retry logic with exponential backoff",
    "tests/test_service.py: Added test_exponential_backoff covering network drop"
  ],
  "unresolved_questions": [
    "Any edge case or follow-up question that could not be resolved."
  ]
}
```

### Field Requirements
- All 5 fields are required: `summary`, `findings`, `files_examined`, `recommended_changes`, `unresolved_questions`.
- For fields that do not apply, return an empty array `[]`.
- `recommended_changes` should list the file paths changed and a concise description of what was done.

---

## 4. Best Practices for Workers

Wait for your own required commands to finish before validation and returning the structured result. Prefer a command-completion notification or one blocking tool wait. If the tool yields without notifications, use its longest practical wait; avoid short repeated status calls, log reads, or download-size checks. Required work must not remain detached when you report success. Do not monitor the supervisor or other workers.

1. **Verify Your Work**: Before returning your final JSON response, run verification commands (e.g. `bun test`, `python3 -m unittest`, or a linter) within your worktree to ensure your implementation compiles and passes tests.
2. **Respect Assigned Scope**: Focus exclusively on the files assigned in your prompt. Avoid editing global or shared configuration files (like `package.json`, root `README.md`, or top-level `__init__.py`) unless explicitly instructed, as these frequently cause merge conflicts with other concurrent workers.
3. **Handle Missing Dependencies**: If a required directory does not exist, create it. If you need environment variables, check the local `.env` (the supervisor copies the project `.env` into your worktree, except in a run that uses Gemini without `--copy-env`).
