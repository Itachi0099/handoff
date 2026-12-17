# Handoff Mission Control

The board answers which runs need attention. Overview explains the execution path and measured gates. Activity and Changes keep raw evidence one tab away.

| Role | Dark | Light |
| --- | --- | --- |
| Background | #090A0D | #F7F8FB |
| Surface | #101216 | #FFFFFF |
| Elevated | #171A20 | #F1F3F8 |
| Divider | #262A33 | #D9DDE7 |
| Text | #F2F3F5 | #191B24 |
| Secondary | #9299A8 | #5F6576 |
| Accent | #8B7CFF | #6045DB |
| Success | #43C994 | #107450 |
| Warning | #E6B85C | #905A03 |
| Error | #F16D78 | #B33146 |

Use semantic variables in web/assets/mission.css. System sans-serif supports dense controls. Monospace distinguishes code and status metadata. Thin dividers separate groups. Text labels accompany color. Animations respect reduced motion. Light, dark and operating-system preferences retain the existing storage keys.

## Interaction conventions

- Open Commands with Cmd/Ctrl+K. Arrow keys move, Enter selects and Escape dismisses. Commands navigate or change appearance. They cannot apply, discard, approve or launch a run.
- Switch workspaces by full path. The form starts with the selected workspace. History searches project, branch, worktree, workspace, task and ID.
- Select a graph node to inspect evidence. View activity opens the matching stage. Zoom controls, horizontal scrolling and mouse dragging support narrow screens. Timeline lists reported moments only.
- Use arrow keys on run tabs. File summaries toggle individual patches. Check Changes and Dry-Run before applying. Apply requires confirmation.
- Below 721 CSS pixels the sidebar starts collapsed. The desktop board stacks below the existing 900-pixel breakpoint. Keep the graph scrollable to preserve readable node labels.

[Dark overview](docs/mission-control/after-run.png) · [Light inspection](docs/mission-control/after-light.png) · [Mobile](docs/mission-control/after-mobile.png)
