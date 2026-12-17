# Dashboard audit

Baseline `c168f7c` on origin/main. Screenshots use a disposable Git project named fixture-atlas. All task names, usage numbers, timestamps and reviews in the images are test data.

[Original board](docs/mission-control/before-board.png) · [Original overview](docs/mission-control/before-run.png)

## Data and trust boundaries

The Python entry point starts a loopback HTTP server. The wheel ships HTML, logos and schemas through setuptools data files. Handler serves explicit assets. Host checks and action validation stay in Python. The browser treats task text, agent output, commands and file paths as untrusted text. No new remote scripts, fonts, storage services or analytics are required.

| Route under /api | Contract and UI |
| --- | --- |
| GET health | Local availability |
| GET options, models | CLI discovery, workspace suggestions, provider models and effort. Missing account data cannot verify authentication. |
| GET runs | Cached registry and Workspace scan, Git project/worktree grouping, lane and review summaries. Browser refreshes every five seconds. |
| GET runs/{id} | State, assignments, worker results, summary, usage, activity and final text |
| GET runs/{id}/stream | EventSource snapshot events rebuild the selected run. Changing view closes the previous stream. |
| GET runs/{id}/diff | Combined patch or worker patch via worker query or trailing worker ID |
| POST runs | Task, workspace, provider, model, effort, worker count, optional plan document, reviewer, repair limits, verification and safety settings |
| POST runs/{id}/workers/{worker}/{retry,resume} | Retry or continue a worker through existing server validation |
| POST runs/{id}/resume | Resume run when the server permits |
| POST runs/{id}/{apply,discard,cancel} | Explicit run operations. Dry-run uses apply with dry_run enabled. |

## Rendering and risks

The original 1,979-line web/index.html contains theme initialization, CSS, DOM, application state and browser logic. Existing tests extract portions of its JavaScript directly. Keep those interfaces stable during incremental migration. The original board groups Needs you, Working and Done. Completed execution can still require human attention. Overview contains measured verification, verdict, patch state, repair counts, commands and usage. Activity has readable/raw events, a stage picker and retry history. Changes parses unified patches into files and line types.

handoff_app/webui.py joins state.json, plan.json, worker results, aggregate, final text and completion.summary. It reads plan, worker and resume event streams, retaining up to 80 normalized events per stage in detail. Missing event timestamps preclude a reliable total ordering. Worker repairs contribute to worker usage. Prior reviews and run repairs have separate accounting. Missing costs stay unknown. A reported sum may cover only some agents.

## Findings addressed

Installed agents previously appeared signed in without identity evidence. The plan section could override its hidden attribute. Applying a patch lacked a second confirmation. Board refresh could lose keyboard focus. The sequential activity list obscured parallel work. See [progress](FRONTEND_PROGRESS.md) for integration and [review](GPT_REVIEW_REPORT.md) for residual risks.
