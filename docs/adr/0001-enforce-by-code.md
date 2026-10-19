# ADR 0001: Enforce by code

Status: Accepted

## Enforcement ladder

A rule of a workflow takes the first rung that can enforce it:

1. The CLI enforces a check that is generic to every workflow.
2. A command node enforces a check that is specific to the workflow.
3. Agent instruction applies only when a mechanism is impossible, too costly, or too rigid. The definition says so.

## Plugin independence

A bundled definition names no plugin and no installed skill. A user who wants one shadows the definition.
