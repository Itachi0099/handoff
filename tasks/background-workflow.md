# Background workflow

Request: remove model-driven progress polling and have CLI launch output instruct the invoking AI to persist the handoff workflow in its project agent file.

Implemented: Python wait command, durable completion marker, opt-in detached notifier, direct worker/reviewer waiting guidance, and CLI-provided agent-file workflow block. Preserve stdout run-path parsing and existing local heartbeats. Notifications require an explicit host command; no implicit chat resumption.

Validation: repository suite passed (168 tests, one skipped); targeted completion tests passed, including real CLI callback delivery, duplicate prevention, literal argv transport, timeout isolation and preserved agent-file/stdout behavior. Activity, isolation, process-runner and run-control standalone checks passed; the suite exercised supervisor integration and apply. Skill validation passed. Live model behavior and host-specific resume integrations are not established by fake-agent tests.
