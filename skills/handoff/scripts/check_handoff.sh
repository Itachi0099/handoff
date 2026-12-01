#!/usr/bin/env bash
# Quick health check for handoff installation and agent CLI availability

set -e

echo "=== Handoff Environment Health Check ==="

# 1. Check Python
if command -v python3 >/dev/null 2>&1; then
    py_version=$(python3 --version 2>&1)
    echo "✓ Python: $py_version"
else
    echo "✗ Python 3 not found on PATH"
fi

# 2. Check handoff command
if command -v handoff >/dev/null 2>&1; then
    echo "✓ handoff CLI command: available in shell"
elif [ -f "$HOME/.ezsh/codex-antigravity/handoff.py" ]; then
    echo "✓ handoff script: found at ~/.ezsh/codex-antigravity/handoff.py"
elif [ -f "$(dirname "$0")/../../../handoff.py" ]; then
    echo "✓ handoff script: found in workspace"
else
    echo "⚠ handoff command not in PATH; source ~/.ezsh/load.sh or use python3 /path/to/handoff.py"
fi

# 3. Check Agent CLIs
for agent in codex agy claude gemini; do
    if command -v "$agent" >/dev/null 2>&1; then
        version=$("$agent" --version 2>&1 | head -n 1 || echo "unknown")
        echo "✓ Agent '$agent': installed ($version)"
    else
        echo "- Agent '$agent': not found on PATH"
    fi
done

# 4. Check Web UI Dashboard
if curl -s -m 1 http://127.0.0.1:8765/api/runs >/dev/null 2>&1; then
    echo "✓ Handoff Dashboard: running at http://127.0.0.1:8765"
else
    echo "- Handoff Dashboard: not currently running (start with: handoff ui)"
fi

echo "========================================="
