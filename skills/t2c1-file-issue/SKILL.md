---
name: t2c1-file-issue
description: Use this when the user asks you to create, file, open, or write up an issue. Examples are "create an issue", "file a bug", "open a ticket", and "write this up as an issue".
argument-hint: "<what-the-issue-is-about>"
user-invocable: false
---
# t2c1 File Issue

Run this flow in the main session.
The flow files one tracker issue.
The flow does not start work on that issue.

## 1. Read the project facts

Read the repository `CLAUDE.md`.
Record the tracker and the issue sections.
Use these default sections when `CLAUDE.md` gives none.

- Goal
- Acceptance criteria
- Tests
- Files involved
- Out of scope

Ask the user when `CLAUDE.md` does not name the tracker.

## 2. Check for overlap

Search the open issues for a duplicate.
Search the open issues for an issue that overlaps this one.
Report each duplicate and each overlap to the user.
Then stop until the user tells you how to continue.
Do not file an issue before the user answers.
Go to step 3 when the search finds no duplicate and no overlap.

## 3. Draft

Load the `anbu:t2c1-voice-drafting` skill.
Write one section for each issue section.
Write each acceptance criterion as one result that a test can check.
Name the parent issue when the user gives one, or when the search finds one.
Do not name a person in the issue.

## 4. File

File the issue on the tracker.
Link the parent issue.
Report the issue URL to the user.
Then stop.
Do not start work on the issue.
