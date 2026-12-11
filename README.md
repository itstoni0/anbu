# anbu

## What it is

Inspired by how the AWS team built AWS Emulator, anbu is my agent factory for building software with teams of agents.

## How to install

Run `/plugin marketplace add itstoni0/anbu`.
Run `/plugin install anbu@anbu`.

## How to use

### Flows

`/anbu:resolve-issue` takes one tracker issue from intake to a pull request.
The flow stops until the user approves the plan.
The flow does not merge.
The words "work on issue 218" also start this flow.

`/anbu:file-issue` checks for a duplicate or an overlap, drafts one issue, and files it.
The flow reports each overlap to the user before it files the issue.
The words "file a bug" also start this flow.

### Project setup

Copy `templates/CLAUDE.md` into the project as its `CLAUDE.md`.
Replace each placeholder line with the project fact.
The flows and the agents read the tracker, the branch pattern, and the check commands from that file.

### Terms

An issue is one tracker issue.
A behavior is one thing that the product must do.
A cause is one root cause of one or more failures.

### Agent commands for manual use

`/anbu:write-spec` takes one behavior, writes the specs and tests, runs the tests, and does not change product code.
`/anbu:triage-failures` takes a test command or a failure log, groups failures that share one cause, and does not change code.
`/anbu:fix-cause` takes one cause, fixes only that cause, and then stops.
`/anbu:review-gate` takes a diff or a pull request, runs the four gates, and does not merge.

Follow this order.

1. Send one behavior to `/anbu:write-spec` so the agent writes the specs and tests and runs them.
2. Send the test result to `/anbu:triage-failures` so the agent groups shared causes.
3. Send one cause to `/anbu:fix-cause`.
4. Repeat that command for each other cause.
5. Send the diff to `/anbu:review-gate` so the agent runs the four gates.
6. The human reviewer reviews the change and merges it.

Version 0.2.0 gave the `fix-issue` command the new name `fix-cause`.
Version 0.2.0 gave the `single-issue-fixer` agent the new name `single-cause-fixer`.

### Merge block

A hook denies `gh pr merge` and `hub merge` in every session.
The hook denies each `git merge` from an anbu agent.
In a main session, the hook denies a `git merge` while the current branch is the default branch.
In a main session, the hook allows a `git merge` on a feature branch.
The hook reads the default branch from `origin/HEAD`.
Without that ref, the hook uses `main` and `master`.
The hook denies a `git merge` when it cannot find the target branch.
One example is a command that has `cd` before the merge.
The human reviewer merges outside the session.
The hooks need Python 3.8 or later.
