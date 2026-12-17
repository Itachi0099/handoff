# Implementation log

Work stayed on feat/mission-control-ui from c168f7c. The existing checkout, upstream history and isolated .venv were reused. No global Python changes or new shell aliases were needed.

1. Inspected the installed UI and captured a baseline. Established explicit MIME mappings and package data for four browser assets in ceb886f.
2. Three workers covered the theme and shell, the orchestration graph, and offline regression coverage. Integration stayed in web/index.html. The feature commit is 130ad98.
3. Added regression checks for accessible filter names, unique shell IDs, asset contents, MIME types and path traversal in b4817be.
4. Reinstalled the wheel, exercised the loopback server and captured the same fixture from the baseline revision and installed branch.

## Interfaces

graph.js exposes missionGraph(data, inspect). It returns a section and passes plan, worker:{id} or resume to the existing activity view. Native buttons overlay an SVG. Selected node, zoom, scroll and timeline visibility are held per visible run across snapshots. Repair appears as an annotation when a count is available. Graph links show workflow stages, never inferred task dependencies.

commands.js runs after the shell and reuses existing board, run, form and theme handlers. mission.css supplies semantic tokens and graph.css scopes diagram geometry. The existing HTML retains the form, API calls, board, activity, changes and themes. No mandatory Node build, new runtime dependency or change to JSON contracts.

## Chromium captures

All captures use labelled local fixtures. No actual provider output or charges are depicted.

| View | Baseline | Branch |
| --- | --- | --- |
| Board | [Before](docs/mission-control/before-board.png) | [After](docs/mission-control/after-board.png) |
| Run | [Before](docs/mission-control/before-run.png) | [After](docs/mission-control/after-run.png) |

[Activity](docs/mission-control/after-activity.png) · [Changes](docs/mission-control/after-changes.png) · [Task form](docs/mission-control/after-form.png) · [Light](docs/mission-control/after-light.png) · [Mobile](docs/mission-control/after-mobile.png)
