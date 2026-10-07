# Handoff macOS app: screen design context

## Product context

Handoff is a local developer tool that coordinates coding agent CLIs across a selected project. A lead agent researches the task and creates assignments, 1–4 workers execute in parallel, their changes are integrated, and a fresh lead invocation reviews the result. The user then inspects and applies or discards the changes.

Supported agent choices are Codex, Antigravity, and Claude Code. The application uses their installed, authenticated CLIs. Model choices are discovered locally and can also be entered manually. Do not present static model lists as permanently available.

The main user is a developer managing work across local repositories. Their recurring questions are: What is running? What is each worker doing? What failed? What changed? Can I apply it?

This document proposes a native macOS interface around the existing backend. It is a screen specification, not an implemented app or a visual design. Existing behavior is grounded in README.md, handoff_app/webui.py, handoff_app/handoff.py, web/index.html, and the plan and worker schemas.

## Capability boundaries

- Existing: create runs, select workspace/agents/models/effort/worker count, discover models, inspect run history, receive live activity, inspect combined and individual worker diffs, dry-run application, apply, discard, and cancel.
- Existing backend capabilities to expose more clearly: sourced planning research, assignment prompts and success criteria, worker reports, verification diagnostics, isolation metadata, keep-worktrees option, model refresh, and force cancellation for stale owners.
- Proposed native app work: onboarding, folder picker, workspace management, filters, preferences, notification settings, Finder/editor actions, log export, and keyboard shortcuts.
- Future backend work: resume after a crash, retry an individual worker, mixed configurations per worker, dependency-aware assignments, and structured review verdicts per task criterion. Do not show these as working controls in the initial app.
- All workers currently share the selected worker agent/model/effort configuration. The lead uses its configuration for both planning and final review.
- Default isolation produces reviewable changes outside the original workspace. In-place mode modifies the workspace directly and needs distinct copy and action availability.
- Completion reports lifecycle status. It does not prove that every requested task criterion was met. Token counts may be unavailable or partial; dollar costs are not currently calculated.

## Navigation and window structure

Use one primary window with a resizable sidebar and a flexible detail area. An optional inspector shows metadata without crowding the main workflow.

Suggested starting canvas: 1280 × 820. Test a compact 1000 × 700 layout. These are design targets, not platform requirements.

Sidebar:

- New Handoff action.
- Search by task or workspace.
- Proposed filters: All Runs, Active, Needs Attention.
- Workspace groups with nested run rows, preserving the existing workspace-grouped history.
- A run row shows a two-line task excerpt, status, worker count, and timestamp. Show the full task and path in the detail view.
- Settings opens a separate preferences window.

Run detail tabs: **Overview | Activity | Changes**. These are the existing dashboard tab names. Keep Plan, Verification, and Result as Overview sections or drill-downs initially. They can become tabs later if their content warrants it.

Toolbar: sidebar toggle, workspace/run context, New Handoff, search, inspector toggle, and context-dependent actions. Cancel Run is available during active work; apply actions are available only when a patch is pending and the run is inactive.

Primary journey: choose workspace → describe task → configure agents → start → monitor → inspect result and verification → review diff → check application → apply or discard.

## Screen 1: Welcome and environment setup

**Proposed native screen around existing CLI discovery.** Appears on first launch or when no usable agent is available.

- Brief explanation of the lead/worker workflow.
- Agent rows for Codex, Antigravity, and Claude Code, with detected installation and CLI version where available.
- Installation readiness and model-discovery status. Distinguish installation from authentication; do not infer account health merely from a binary being present.
- Choose Workspace action using a native directory picker.
- Refresh Detection and Continue actions.
- Provide CLI-specific setup guidance rather than inventing an in-app provider login flow.

Design states: detecting, one usable CLI, missing CLI, model lookup failure, inaccessible workspace. Let the same installed CLI serve as both lead and worker.

## Screen 2: Workspace and run browser

**Existing history with proposed native management and filters.** This is the main navigation surface.

- Workspace name and full path on inspection.
- Grouped run list with task excerpt, lifecycle status, start time, worker count, and patch disposition where available.
- Proposed filters by workspace and status, plus a newest-first order.
- Select a run to open its details; New Handoff carries the selected workspace into setup.
- Proposed actions: add workspace, reveal workspace in Finder, remove a workspace from app navigation. Removing a navigation entry must be distinct from deleting its files or run artifacts.

Design states: no workspaces, workspace with no runs, search with no matches, loading history, missing/moved directory, unreadable run data. Avoid a decorative metrics dashboard when history is the useful starting point.

## Screen 3: New Handoff

**Existing setup form adapted to macOS.** Use a dedicated detail view with an aligned footer action row.

Fields:

- Workspace name, path disclosure, and proposed Change Folder action. Keep workspace identity visible because it determines where work happens.
- Task: expanding multiline text field; describe both the work and expected result. Existing web input allows up to 20,000 characters.
- Lead row: Agent, Model, Reasoning Effort.
- Worker row: Agent, Model, Reasoning Effort.
- Parallel Workers: 1–4, default 3.
- Model picker: searchable discovered choices, manual model ID, refresh action.
- Effort picker: choices supported by the selected CLI plus CLI Default.
- Advanced options proposed for the native UI: isolated worktrees/in-place execution and verification command, both already available through the CLI.
- Explain that all workers share this configuration and that the lead returns for review after workers finish.

Actions: Cancel and Start Handoff. Disable start for missing required fields or no installed agent. Keep typed values after a launch error.

Design states: model loading, empty discovery results, manual model input, unavailable agent, invalid workspace, starting, launch failure. A model-discovery failure should not remove the manual-entry fallback.

## Screen 4: Run Detail / Overview

**Existing summary expanded into a useful overview.** Default landing screen after opening a historical run; active runs may open Activity.

Header shared by all run tabs:

- Workspace name, two-line task excerpt, Show Full Task disclosure.
- Lifecycle status, start time, elapsed duration, worker count.
- Secondary run ID and full path.
- Patch disposition separately from lifecycle status: no changes, pending apply, applied, needs resolution, discarded.
- Contextual cancel/apply/discard actions and action feedback.

Overview content:

- Compact workflow: Lead Planning → Parallel Workers → Integration → Verification → Lead Review. Integration and verification are backend phases even though the current activity tree primarily shows the agent stages.
- Worker completion/failure counts.
- Final result summary and full review output disclosure.
- Agent/model/effort table.
- Reported worker, lead planning, and lead review token counts with missing/partial labels.
- Errors and unresolved integration conflicts, with links to relevant activity or file changes.
- Plan and verification sections opening Screens 5 and 7.
- Copy Result and raw-output disclosure.

Design states: launching, planning, assignments pending, active workers, integration, review, completed, completed with errors, failed, cancelled. A finished run can still require user review before applying changes.

## Screen 5: Plan and assignment inspector

**Existing plan data, proposed drill-down presentation.** Open from Overview rather than making it a mandatory top-level tab.

- Lead research list: source and finding.
- Exactly the requested number of assignments when the plan is available.
- Each assignment: worker ID, title, full prompt, and success criterion.
- Assignment-to-worker links opening Activity or the worker inspector.
- Read-only plan with raw JSON disclosure and copy action.

Design states: planning underway, plan ready, invalid/failed plan, missing artifact. The current orchestration proceeds after planning; do not imply a user approval or editable-plan pause exists.

## Screen 6: Run Detail / Activity

**Existing live workflow and scoped activity feed.** This is the primary monitoring surface.

- Left pane: compact stage tree with Lead Planning, Worker 01–04, and Lead Review.
- Every agent row shows role/assignment, state, agent, model, effort, token count if reported, and concise output or error.
- Right pane: activity feed for the selected agent stage.
- Selector for lead planning, an individual worker, or lead review.
- Readable / Raw Events toggle.
- Readable entries identify actions, commands, responses, results, and failures; show timestamps only where recorded.
- Live/reconnecting/completed indicator separate from worker success or failure.
- Proposed controls: follow newest activity, pause autoscroll, copy an entry, and find in displayed activity.

Design states: no activity yet, receiving events, waiting for a stage, reconnecting, failed stage, completed stage, cancelled stage. The dashboard currently returns a bounded recent event set, so a full searchable/exportable history needs additional backend support.

Worker selection can open a reusable inspector containing assignment prompt, success criterion, summary, findings, examined files, recommended changes, unresolved questions, verification result, error, and available worktree metadata. Absent data should have an explicit unavailable state.

## Screen 7: Verification detail

**Existing verification artifacts with proposed structured UI.** Open from Overview or a worker inspector.

- Scope selector: Integration or individual worker.
- Command, execution directory where recorded, result, exit code, duration when recorded, and captured output.
- Clear Passed, Failed, Skipped, and Unavailable presentations.
- Explain skipped verification and show its recorded reason.
- Link a failed worker check back to that worker and a failed integration check back to combined changes.
- Lead review remains visible as a separate assessment, not a replacement for mechanical checks.

Design states: not started, running if tracked, passed, failed, skipped, missing output. Do not show per-success-criterion pass/fail verdicts until structured verdicts are implemented.

## Screen 8: Run Detail / Changes

**Existing combined and worker patch views.** This is the review-before-apply surface.

- Scope selector: Combined Patch or Worker 01–04.
- Changed-file list with file paths, change type, and additions/deletions derived from the diff.
- Selected-file diff with hunk headers and line numbers.
- Proposed Unified / Side-by-Side display, copy patch, and reveal artifact actions.
- Identify workers excluded during integration. An individual worker patch may contain changes absent from the combined patch.
- State clearly that Apply Changes applies the combined patch. Selecting a file or worker is a viewing filter, not a partial-apply selection.
- Toolbar: Check Apply, Apply Changes, Discard.

Design states: patch not ready, loading, no changes, diff error, file added/deleted/renamed, binary/unrenderable content, integration conflict, already applied, discarded. The first version applies the whole combined patch; do not add staging checkboxes without backend support.

## Screen 9: Check and apply sheet

**Existing dry-run/apply operations, proposed native sheet.** Open from Changes.

- Destination workspace and combined patch summary.
- Check Apply runs the existing dry-run operation.
- Display clean result, conflict paths, or application error.
- Keep Worktrees After Apply toggle backed by the existing keep option.
- Apply Changes action and progress/result feedback.
- Explain that workspace edits made after the check can change the application result; check success is not a permanent guarantee.

Design states: checking, clean, conflicts predicted, check failed, applying, applied cleanly, applied with conflicts, application failed. Successful application normally cleans up worktrees; the patch artifact remains available.

## Screen 10: Conflict and recovery detail

**Existing error/conflict data, proposed focused presentation.** Open when integration, verification, ownership, or application needs attention.

- Identify the phase and what failed.
- Integration conflicts: skipped/excluded worker, files where recorded, and impact on the combined patch.
- Apply conflicts: affected files and the needs_resolution disposition; explain that manual Git resolution is required.
- Stale owner: recorded supervisor state, last recorded activity where available, and supported cancellation/cleanup actions.
- Proposed Open Workspace, Reveal Worktree, Copy Diagnostics, and View Activity actions.
- Preserve the difference between a disconnected UI and a dead supervisor. UI disconnection alone does not establish run failure.

No Retry Worker or Resume Run controls in the initial app. The current backend retains inspectable artifacts but does not implement automatic restart or retries.

## Screen 11: Cancel and discard confirmations

**Existing actions presented as native sheets.** Keep these as two distinct variants.

Cancel Run:

- Identify the active run and workspace.
- Explain that active agent processes will stop and retained worktrees can be inspected afterward.
- Keep Running and Cancel Run actions.
- Cancellation requested and cancellation failed feedback.
- A separate force-cleanup variant only for backend-reported stale/unknown supervisor cases.

Discard:

- Identify the finished run and retained worktrees/branches.
- Explain that discard removes those worktrees and branches; the final patch is retained.
- Keep Changes and Discard Worktrees actions.
- Cleanup progress, success, and failure states.

Do not describe discard as deleting all history or reversing changes already applied to the original workspace.

## Screen 12: Settings and diagnostics window

**Proposed native preferences.** Use a separate window with these panes:

| Pane | Design content |
| --- | --- |
| General | System/light/dark appearance; proposed default workspace and launch preferences |
| Agents | Detected CLI paths/versions, installation status, discovered models, refresh models/cache; proposed default lead and worker configuration |
| Execution | Proposed saved defaults for worker count, isolation mode, verification command, and keep-worktrees behavior |
| Notifications | Proposed alerts for completion, failure, and changes ready to inspect |
| Storage & Diagnostics | Run/worktree locations, service health, redacted error details, reveal logs; proposed export diagnostics |

Keep CLI authentication in its existing workflow. Do not add API-key billing, subscription management, automatic retention deletion, or configurable process deadlines without implementing their backing behavior.

## macOS interaction proposals

- Native title bar, resizable split views, menu commands, context menus, and sheets.
- Proposed shortcuts: Cmd+N for New Handoff, Cmd+F for search in the focused view, Cmd+, for Settings, and Cmd+1/2/3 for run tabs.
- Escape dismisses a sheet; dismissing it does not cancel a run.
- Selectable paths, results, and diagnostics; use monospace for code/diffs/log payloads and a readable UI font for navigation and tasks.
- Light and dark appearances with native focus and keyboard selection behavior.
- Text/icon status cues in addition to color. Failures should be easy to locate without turning every successful stage into a prominent badge.
- Preserve selection, scroll position, and expanded disclosures during live updates.
- Specify window-close behavior explicitly: the existing supervisor is detached, so closing the UI should not silently imply that work has stopped.

## State and terminology mapping

| Backend lifecycle | Suggested user-facing label |
| --- | --- |
| launching | Starting |
| planning | Planning |
| delegated | Assignments Ready |
| preparing | Preparing Workspaces |
| workers_running | Workers Running |
| merging | Integrating Changes |
| resuming | Lead Reviewing |
| completed | Completed |
| completed_with_errors | Completed with Errors |
| failed | Failed |
| cancelled | Cancelled |

Render verification progress from verification records, not by assuming resuming means every moment is lead review. Render patch disposition independently using changes.state.

## Minimum design frame checklist

1. Welcome with missing CLI.
2. Workspace browser with no runs.
3. Workspace browser with mixed active and completed runs.
4. New Handoff with configured agents.
5. New Handoff with model lookup error and manual entry.
6. Overview during planning.
7. Activity with several parallel workers.
8. Activity with one failed worker.
9. Completed Overview with result and verification.
10. Plan inspector with research and assignments.
11. Verification detail with failure output.
12. Changes with selected file and combined patch.
13. Changes with no patch.
14. Apply sheet with clean dry-run.
15. Apply result with merge conflicts.
16. Cancel confirmation.
17. Discard confirmation.
18. Settings / Agents.
19. Settings / General.
20. Reconnecting or stale-supervisor diagnostics.

## Paste-ready design prompt

Design a native macOS developer application named Handoff. It orchestrates installed Codex, Antigravity, and Claude Code CLIs over local project workspaces. A lead plans, 1–4 workers execute in parallel, changes are integrated and verified, and a fresh lead reviews. Users monitor activity, inspect results and combined/worker diffs, then dry-run and apply or discard the combined patch. Use a resizable sidebar grouping runs by workspace and a run detail area with Overview, Activity, and Changes tabs. Keep run status, worker failures, final results, verification, and patch disposition visually prominent. Use compact task headings with full-task disclosure, agent/model/effort rows, readable activity with optional raw events, and a file list plus diff viewer. Include first-run setup, New Handoff, plan and worker inspectors, verification detail, apply/cancel/discard sheets, conflict diagnostics, and a separate Settings window. Include empty, loading, reconnecting, partial-data, failed, cancelled, applied, discarded, and conflict states. All workers share one worker configuration. Do not imply completed means task correctness, unknown tokens mean zero, selected-file viewing means partial application, or retry/resume functionality exists. Native preferences, notifications, folder pickers, editor actions, and side-by-side diffs are proposed UI work. Keep the interface suited to scanning real local run data rather than a marketing dashboard.
