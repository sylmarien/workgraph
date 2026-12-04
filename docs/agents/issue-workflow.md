# Issue workflow

Automations work the issues of this repository. They rely on the labels and
the Project fields below. They read the stage and the priority of each issue
from the Project "Workgraph Kanban", number 2 of the owner `sylmarien`. They
read the kind of work from the labels. `AGENTS.md` states how an agent creates
an issue.

## Labels

Labels state the kind of work and where the issue came from. They hold no
stage.

| Label | Meaning |
| --- | --- |
| `implement` | The work is a change of workgraph. |
| `investigate` | The work is a check whose result decides the change. |
| `refine` | The work is a decision that only the human can make. |
| `wayfinder:map`, `wayfinder:research`, `wayfinder:prototype`, `wayfinder:grilling`, `wayfinder:task` | The labels of the `wayfinder` skill. No automation takes a `wayfinder:` issue. |
| `harness:<name>`, such as `harness:claude-code` | The issue came from the harness track of that harness. |
| `harness-tracking` | The tracking issue of one harness. No automation takes it. |
| `manual` | The human keeps the issue. No automation takes it. |

## Project fields

| Field | Values | Meaning |
| --- | --- | --- |
| Status | `Backlog`, `Ready`, `In progress`, `Waiting on you`, `In review`, `Done` | The stage of the issue. |
| Priority | `P0`, `P1`, `P2` | The pick order. An automation picks every `P0` before any `P1`, and an issue with no priority last. |
| Agent | `triage`, `investigate`, `implement`, `refine` | The automation that holds the issue. Its limit of sessions counts by this field. |

## Status moves

```mermaid
flowchart LR
  Backlog -->|triage, after the sign-off| Ready
  Ready -->|claim| InProgress["In progress"]
  InProgress -->|the agent needs the human| Waiting["Waiting on you"]
  Waiting -->|the human replies| InProgress
  InProgress -->|pull request linked| InReview["In review"]
  InReview -->|closed| Done
```

| Status | Who sets it |
| --- | --- |
| `Backlog`, or no Status | The Project workflow "Auto-add to project", for every new issue. |
| `Ready` | Triage after the sign-off of the human, the harness follow-up, investigate for the issue of a chosen fix or of a decision, and refine for the issues of its decisions. |
| `In progress` | The automation at its claim, with Agent set to its name. A workgraph run of this repository at its `claim` node, with Agent empty. |
| `Waiting on you` | The agent that needs the human. It sets `In progress` again when the human replies. |
| `In review` | The Project workflow "Pull request linked to issue". |
| `Done` | The Project workflows, when the issue closes. |

An automation that hands an issue on sets the new Status, clears Agent, and
removes its assignment.
