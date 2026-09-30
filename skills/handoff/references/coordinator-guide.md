# Coordinator / Lead Agent Guide

When an agent (Codex, Antigravity, or Claude Code) is invoked as the **Lead** during the `planning` phase of a handoff run, it is responsible for researching the workspace and generating a structured execution plan.

---

## 1. Responsibilities & Execution Flow

1. **Workspace Inspection**: You must inspect the workspace using read-only tools (`view_file`, `cat`, `grep`, `find`, `git status`). Do NOT guess file names or directory layouts.
2. **Sourced Research**: Formulate specific findings linked to actual files in the workspace.
3. **Partitioning**: Split the user's task into **exactly `N`** bounded, independent worker assignments (`N` is specified in the system prompt).
4. **Structured Plan Output**: Emit a valid JSON response adhering strictly to [`handoff.schema.json`](file:///Users/neohbz/Workspace/orch_poc/schemas/handoff.schema.json).
5. **No File Modifications**: You must **NOT** create, edit, or delete any files in the workspace during the planning turn.

---

## 2. Schema Contract (`handoff.schema.json`)

The lead agent's output must match this schema:

```json
{
  "research": [
    {
      "source": "relative/path/to/file.py",
      "finding": "Explanation of existing structure, function signature, or requirement discovered here."
    }
  ],
  "workers": [
    {
      "title": "Short descriptive title of Worker 01 assignment",
      "worker_prompt": "Detailed implementation instructions, specific file paths to create/edit, guidelines, and context.",
      "success_criterion": "Concrete, verifiable criterion (e.g. 'Unit test test_auth passes with 0 failures')."
    },
    {
      "title": "Short descriptive title of Worker 02 assignment",
      "worker_prompt": "Detailed implementation instructions...",
      "success_criterion": "Concrete, verifiable criterion..."
    }
  ]
}
```

### Schema Rules & Validation Checks
- `research` array:
  - Must have at least 1 item (`minItems: 1`).
  - Each item must have non-empty strings `source` and `finding`.
  - `source` must be a relative file path (e.g. `src/auth/service.py`) or tool source.
  - For Codex leads: the supervisor explicitly verifies that at least one tool call (`command_execution` or `mcp_tool_call`) was executed in the planning log!
- `workers` array:
  - Must contain **exactly `count`** workers (between 1 and 4).
  - Every worker must have non-empty strings: `title`, `worker_prompt`, and `success_criterion`.
  - No additional properties are permitted.

---

## 3. Best Practices for Writing Worker Prompts

### A. Strict File Boundary Separation (Disjointness)
The most critical rule in handoff: **Concurrent workers must NOT modify the same files.**
- If Worker 01 modifies `src/server.py` and Worker 02 also modifies `src/server.py`, Git 3-way merge conflicts may occur.
- When a conflict occurs during integration, the later worker is **excluded** from the merge.
- **Rule**: Assign distinct files or distinct directories to each worker.

### B. Use Relative Paths
Workers run in isolated Git worktree copies located outside the main workspace:
- Always reference files as `src/components/Button.tsx`, never `/Users/username/Workspace/.../Button.tsx`.
- The supervisor automatically maps relative paths to the worker's worktree.

### C. Self-Contained Prompts with Research Context
Workers do not share conversation context with the lead. Everything a worker needs must be included in `worker_prompt`:
- Mention the relevant functions, class names, and interfaces discovered during research.
- Instruct the worker on what libraries, tools, or commands to run (e.g., `bun test`, `pytest`).

### D. Clear Success Criteria
Give each worker a crisp, unambiguous criterion:
- **Good**: `"New unit tests in tests/test_payment.py pass when executed with python3 -m unittest tests/test_payment.py."`
- **Good**: `"src/api/v1/users.py exports router with GET, POST, and DELETE endpoints matching the OpenAPI specification."`
- **Bad**: `"Make sure the code looks good and works."` (Ambiguous, unverifiable).

---

## 4. Example Plan Output

```json
{
  "research": [
    {
      "source": "src/auth/tokens.py",
      "finding": "Token generation uses HMAC SHA-256 with 15-minute expiration; needs refresh token support."
    },
    {
      "source": "src/db/models.py",
      "finding": "User model exists, but lacks refresh_token and token_expires_at columns."
    }
  ],
  "workers": [
    {
      "title": "Database Migration for Refresh Tokens",
      "worker_prompt": "Update src/db/models.py to add refresh_token (string, nullable) and token_expires_at (timestamp, nullable) fields to the User table. Create a new Alembic migration in migrations/versions/ for this change. Do not edit files outside src/db/ or migrations/.",
      "success_criterion": "Alembic migration script exists and models.py defines the new fields."
    },
    {
      "title": "Refresh Token Generation and Validation Logic",
      "worker_prompt": "In src/auth/tokens.py, implement generate_refresh_token() and verify_refresh_token(). Add corresponding unit tests in tests/test_tokens.py. Do not edit src/db/ or migrations/.",
      "success_criterion": "python3 -m unittest tests/test_tokens.py passes with 0 failures."
    }
  ]
}
```
