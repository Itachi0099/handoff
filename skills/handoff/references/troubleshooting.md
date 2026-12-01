# Troubleshooting & Recovery

This guide covers common error conditions, recovery procedures, and log locations for `handoff`.

---

## 1. Cancelling an Active or Hung Run

If a run is stuck or taking too long:

```sh
# Cancel the latest active run in the current workspace
handoff cancel

# Cancel a specific run by ID or path
handoff cancel <run-id>
```

### Stale Supervisors & Force Cancellation
If the supervisor process crashed or terminated unexpectedly:
```sh
# Force cancellation to terminate orphaned processes and mark run failed
handoff cancel <run-id> --force
```
Once cancelled, the run can be safely cleaned up with:
```sh
handoff discard <run-id>
```

---

## 2. Inspecting Failure Logs

When a run fails, all diagnostic data is preserved in `.handoff/runs/<run-id>/`:

| Artifact | Purpose | What to Look For |
| :--- | :--- | :--- |
| `state.json` | Overall run state | Top-level `"error"` or `"status"` (`failed`, `cancelled`). |
| `runner.stderr.txt` | Supervisor error stream | Python exceptions, worktree preparation errors, merge failures. |
| `runner.stdout.txt` | Supervisor output stream | Lifecycle phase transitions and timing. |
| `plan.jsonl` | Lead planning streaming log | Why planning failed, schema validation issues, tool calls. |
| `workers/<id>/events.stderr.txt` | Worker subprocess stderr | CLI authorization errors, syntax errors, missing packages. |
| `workers/<id>/events.jsonl` | Worker tool stream | Worker tool calls, unexpected exceptions. |
| `~/.local/state/codex-antigravity/dashboard.log` | Web UI daemon log | Port conflicts or web server issues. |

---

## 3. Resolving Common Issues

### Issue A: "Select models with --leader-model and --follower-model"
- **Cause**: The chosen agent CLI was not able to automatically discover models, or model cache is empty/stale.
- **Solution**:
  1. Check available models:
     ```sh
     handoff models <agent> --refresh
     ```
  2. Clear cache if stale:
     ```sh
     handoff cache clear <agent>
     ```
  3. Explicitly pass model names:
     ```sh
     handoff start "Task" --lead claude --lead-model opus --worker-agent agy --worker-model gemini-2.5-pro
     ```

### Issue B: "Worker inspected another worker's run artifacts"
- **Cause**: A worker process attempted to read files or directory paths belonging to another concurrent worker (`.handoff/.../workers/<other_id>`).
- **Solution**: Ensure your task prompt explicitly tells workers to focus only on their own assigned directory. Ensure workers do not search globally across `.handoff/`.

### Issue C: Integration Conflicts (`conflicts` in `aggregate.json`)
- **Cause**: Two workers modified overlapping lines in the same file.
- **Solution**:
  - The supervisor skips the conflicting worker to preserve merge stability.
  - Review `cat .handoff/runs/<run-id>/final.txt` to see which worker was excluded.
  - Adjust task partitioning in future runs so that each worker touches completely separate files or directories.

### Issue D: Missing API Keys or Authentication Errors
- **Codex**: Requires `OPENAI_API_KEY` or authenticated `codex login`.
- **Antigravity (`agy`)**: Requires `GOOGLE_API_KEY` or `GEMINI_API_KEY`.
- **Claude Code**: Requires `ANTHROPIC_API_KEY` or authenticated `claude login`.
- **Gemini CLI**: Uses `security.auth.selectedType` in `~/.gemini/settings.json`. With `vertex-ai` it needs `GOOGLE_CLOUD_PROJECT` and `GOOGLE_CLOUD_LOCATION` (environment, `~/.gemini/.env`, `--gemini-project` / `--gemini-location`, or the project `.env`, from which handoff reads only these two names) plus Application Default Credentials (`gcloud auth application-default login`) or `GOOGLE_APPLICATION_CREDENTIALS`.
- **Custom Environment Variables**: If your workers require additional environment variables, declare them using:
  ```sh
  export HANDOFF_PASSTHROUGH_ENV="MY_CUSTOM_VAR,ANOTHER_VAR"
  ```

### Issue E: Port 8765 Conflict (Web Dashboard)
- If port 8765 is already in use by another application:
  ```sh
  handoff ui --port 9000
  ```
