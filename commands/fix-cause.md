---
description: Send one cause to the single-cause fixer.
argument-hint: "<one-cause>"
---
# Fix one cause

A cause is one root cause of one or more failures.
One triage group has one cause.
One tracker issue can have more than one cause.
Use `/anbu:resolve-issue` for a tracker issue.

Dispatch the `anbu:single-cause-fixer` agent on this task.
Do not fix a second cause in the main session.
Pass one cause below as the task input.
Ask for the cause, the files, and the test result.

Stop when the agent stops.
Do not merge.

$ARGUMENTS
