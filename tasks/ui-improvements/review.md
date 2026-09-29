# Fix UI hierarchy

**User:** Anonymous  
**Created:** 9/30/2026 1:46:44  
**Updated:** 9/30/2026 1:47:30  
**Exported:** 9/30/2026 2:03:44  

## Main issue

The UI has a solid visual language, but the **information hierarchy is inverted**. The task text and configuration consume too much visual attention, while the things users actually need to scan, such as worker status, models, effort, outputs, and failures, are comparatively understated.

### 1. Run detail page

The biggest problem is the gigantic task title. It occupies almost half the visible viewport and pushes the actual orchestration state downward.

I would change the header to something like:

```text
ORCH_POC                                      COMPLETED

Create exactly TWO worker assignments...
5ecab194... · Sep 30, 1:31 AM · 2 workers

[Full task ▾]
```

Clamp the task to **2 lines**, around `48-72ch`, with an expandable "Full task" section. It should probably be `28-32px`, not the current display-heading size.

Then make the workflow itself the dominant element.

### 2. Sequence layout

The current timeline is visually awkward because:

- Worker cards are offset to the right while lead cards are left aligned.
- The dotted vertical connector is subtle but takes significant horizontal space.
- Worker cards are too tall for how little information they contain.
- "View agent activity" is visually competing with actual model/output data.

I would make it a much tighter tree:

```text
Plan                                      Completed
Codex · gpt-5.6-terra · low
│
├─ Worker 01                              Completed
│  Antigravity · gemini-3.8-flash-medium · medium
│  "..."
│
└─ Worker 02                              Completed
   Antigravity · gemini-3.8-flash-medium · medium
   "..."

Review                                    Completed
Codex · gpt-5.6-terra · low
```

Keep all cards on the **same left edge**, then communicate nesting using the connector/indentation only.

Also reduce card vertical padding by roughly 25-30%.

### 3. Summary panel is too raw

This:

```json
{"leader":{"model":"..."},"workers":[...]}
```

should not be the primary human-facing summary.

Render it structurally:

| Agent | Model | Effort |
|---|---|---|
| Leader | `gpt-5.6-terra` | low |
| Worker 01 | `gemini-3.8-flash-medium` | medium |
| Worker 02 | `gemini-3.8-flash-medium` | medium |

Then provide **Raw JSON** as a disclosure/copy action.

That alone would make this page substantially more polished.

### 4. Agent activity

The activity panel currently resembles raw debug output rather than a useful activity feed.

Instead of:

```text
run_command
DONE
{'CommandLine': ...}
```

use:

```text
01:32:36   Command completed
           Read worker state.json

01:32:37   Worker report received
           gemini-3.8-flash-medium · medium

01:33:01   Worker completed
```

Add a `[Raw]` toggle for the current representation.

The green border around the entire log also makes it look like a success alert. I would remove that and reserve green for the status indicator.

---

# New handoff page

This page needs more restructuring than visual restyling.

### 5. Too many giant bordered containers

You currently have:

- Run settings
- Lead agent
- Worker agents

Each in a large card with lots of internal whitespace.

It makes a relatively simple form feel long and administrative.

I would reduce this to **two sections**:

```text
Task
[ textarea ]

Configuration

Lead
[ Codex        ] [ gpt-6.1-sol          ] [ medium ]

Workers
[ Antigravity  ] [ gemini-3.8-flash-high ] [ low    ]

Parallel workers
[ 1 worker ]

Advanced ▾
Workspace directory
...
```

The workspace path is implementation detail. It should be under **Advanced**, unless changing directories is a frequent workflow.

### 6. Put related controls on one row

The current Lead Agent section uses:

```text
Agent       Model
...
Reasoning effort
...
```

which wastes a lot of space.

Desktop layout should be:

```text
Agent             Model                         Effort
[ Codex ▾ ]       [ gpt-6.1-sol          ▾ ]   [ medium ▾ ]
```

Same for workers.

This makes the relationship between those three values much clearer.

### 7. Worker count belongs with Worker agents

"Parallel workers" is currently in Run settings, but conceptually it modifies the worker configuration.

Move it beside the Worker Agents heading:

```text
Worker agents                         Parallel workers
                                      [ 2 workers ▾ ]
```

Or even:

```text
Workers (2)
```

with `− / +` or a select beside it.

### 8. Sidebar needs aggressive truncation

The sidebar is currently showing entire prompts, which turns navigation into a wall of text.

Each history item should instead be:

```text
COMPLETED

Create exactly TWO worker assignments...
2 workers · 1:31 AM
```

Maximum **2 lines for the title**.

The workspace path can become a small section header:

```text
ORCH_POC
```

instead of showing `/Users/neohbz/Workspace/orch_poc`.

Full path can appear on hover or within run details.

### 9. Sidebar width

It is slightly too wide given how content-heavy the main page is.

I would target approximately:

```text
Sidebar: 250-270px
Main: flexible
```

and give the main content a max width around `1180-1280px`.

The run detail screenshot especially feels squeezed because the sidebar plus the two-column main layout consume too much horizontal space.

### 10. Typography hierarchy

The serif works well for product personality, but you're using it too aggressively.

Keep serif for:

- Page titles
- Section headings

Use the sans face for:

- Task text
- Worker assignment names
- Card titles
- Inputs
- Logs
- Metadata

For example, **"Runtime model and reasoning audit A"** would scan much better in semibold sans than serif.

### 11. Status badges

`COMPLETED` is repeated everywhere. That creates visual noise.

Use:

- badge at run level
- small check icon + "Completed" inside individual stages

Instead of identical green pills on every card.

Similarly, failures should be visually stronger than successes. Right now `FAILED` and `COMPLETED` are almost equivalent except color.

### 12. Buttons

On the setup page, the bottom buttons feel detached from the form.

Use a sticky/footer action row aligned with the form:

```text
                                  Cancel   Start handoff
```

`Cancel` should probably be text/ghost rather than a bordered secondary button.

---

## Suggested final structure

For the run page, I would aim for this:

```text
ORCH_POC                                    COMPLETED

Create exactly TWO worker assignments...
Sep 30, 1:31 AM · 2 workers · 1m 40s
View full task

────────────────────────────────────────────────────

Sequence                         Summary
                                Leader
Plan          ✓                 gpt-5.6-terra · low
│
├ Worker 01   ✓                 Workers
│                               01  gemini... · medium
└ Worker 02   ✓                 02  gemini... · medium

Review        ✓                 [Copy result]

────────────────────────────────────────────────────

Activity
01:32:36  Worker 01 started
01:32:58  Worker 01 completed
01:33:01  Worker 02 completed

                                        View raw logs
```

The key changes I would prioritize are: **shrink/collapse the task prompt, compact the setup form into rows, truncate sidebar history, replace raw JSON with a human summary, and simplify the sequence tree**. Those five changes would have much more impact than changing colors, radii, or fonts.



---
