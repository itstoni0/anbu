#!/usr/bin/env python3
"""Block a merge command that an agent must not run.

The hook denies `gh pr merge` and `hub merge` in every session.
The hook denies each `git merge` from an anbu agent.
For a main session or a different agent, the hook denies a `git merge`
into the default branch.
The hook also denies a `git merge` when it cannot read the current branch.
The hook also denies a command that it cannot read, when the command text
names a merge.
The hook cannot read a command with an open quote.
The hook also cannot read a command when the hook has an internal error.
"""

import json
import os
import shlex
import subprocess
import sys
from typing import Optional

AGENTS = {
    "spec-test-writer",
    "failure-triager",
    "single-cause-fixer",
    "merge-gate-reviewer",
}

# The hook timeout is 15 seconds. One git call must stay far below it.
GIT_TIMEOUT_SECONDS = 3

FALLBACK_DEFAULT_BRANCHES = {"main", "master"}
ORIGIN_PREFIX = "refs/remotes/origin/"

REASON_PULL_REQUEST = (
    "The human reviewer merges. An agent does not merge a pull request."
)
REASON_ANBU_AGENT = "An anbu agent does not merge. The human reviewer merges."
REASON_MOVE = (
    "Run the merge as a separate command. The hook cannot find the target branch."
)
REASON_NO_BRANCH = (
    "The hook cannot read the current branch. Run the merge on a named branch "
    "in a git repository."
)
REASON_DEFAULT_BRANCH = (
    "An agent does not merge into the default branch. The human reviewer merges."
)
REASON_UNREADABLE = (
    "The hook cannot read a command that names a merge. "
    "Run the merge as a plain command."
)

# The lexer makes a separate token from each sequence of these characters.
OPERATOR_CHARS = "();<>|&\n"
# The lexer splits the text into tokens at these characters.
# A newline is not in this set, because a newline is a command separator.
BLANK_CHARS = " \t\r"
# An operator with one of these ends sends input or output to a target.
REDIRECTION_ENDS = ("<", ">", "<&", ">&", ">|")
# These characters can stand around a command name in a substitution.
WRAP_CHARS = "`$(){}"

# The git options that take one argument.
GIT_SHORT_VALUE_OPTIONS = {"-C", "-c"}
# The git options that take `=value` or one argument.
GIT_LONG_VALUE_OPTIONS = {
    "--git-dir",
    "--work-tree",
    "--namespace",
    "--super-prefix",
    "--config-env",
    "--exec-path",
    "--attr-source",
}
# The git options and the variables that set the repository or the work tree.
GIT_REPOSITORY_OPTIONS = {"--git-dir", "--work-tree"}
GIT_REPOSITORY_VARIABLES = ("GIT_DIR=", "GIT_WORK_TREE=")
# The git subcommands that can change the branch or the work tree.
GIT_MOVE_SUBCOMMANDS = {"checkout", "switch", "worktree"}
# The commands that change the directory.
MOVE_COMMANDS = {"cd", "pushd", "popd", "chdir", "set-location", "sl"}
# The programs that can merge.
MERGE_PROGRAMS = {"git", "gh", "hub"}


def join_continued_lines(text: str) -> str:
    """Remove each backslash-newline pair that continues a line.

    The pair continues a line when no backslash escapes its backslash.
    Thus an even number of backslashes must come before the pair.
    """
    pieces = text.split("\\\n")
    joined = pieces[0]
    for piece in pieces[1:]:
        backslashes = len(joined) - len(joined.rstrip("\\"))
        joined += piece if backslashes % 2 == 0 else "\\\n" + piece
    return joined


def split_tokens(text: str) -> list:
    """Split the text into shell tokens.

    A quoted string is one token. Each operator is a separate token.
    Raise ValueError when the text has an open quote.
    """
    lexer = shlex.shlex(
        join_continued_lines(text), posix=True, punctuation_chars=OPERATOR_CHARS
    )
    lexer.whitespace = BLANK_CHARS
    lexer.whitespace_split = True
    # The lexer can start a comment in the middle of a word. The shell cannot.
    # Thus the hook reads each comment as command text.
    lexer.commenters = ""
    return list(lexer)


def is_operator(token: str) -> bool:
    return token != "" and all(char in OPERATOR_CHARS for char in token)


def is_redirection(token: str) -> bool:
    return is_operator(token) and token.endswith(REDIRECTION_ENDS)


def can_hold_command(token: str, text: str) -> bool:
    """Tell whether the lexer can split the token of the text into a command.

    The lexer splits a token only at a blank character or at an operator.
    A token that is equal to the text gives the same token again.
    Thus the hook does not read such a token as a command.
    """
    return token != text and any(
        char in BLANK_CHARS or char in OPERATOR_CHARS for char in token
    )


def drop_redirections(tokens: list) -> list:
    """Remove each redirection from the tokens of one simple command.

    A redirection is an operator and its target.
    A file descriptor number can come before the operator.
    """
    kept = []
    is_target = False
    for token in tokens:
        if is_redirection(token):
            if kept and kept[-1].isdigit():
                kept.pop()
            is_target = True
        elif is_target:
            is_target = False
        else:
            kept.append(token)
    return kept


def names_a_merge(text: str) -> bool:
    """Tell whether the text has the word merge and the name of a merge program."""
    letters = "".join(char if char.isalnum() else " " for char in text.lower())
    words = set(letters.split())
    return "merge" in words and not words.isdisjoint(MERGE_PROGRAMS)


def simple_commands(text: str) -> list:
    """Return the tokens of each simple command in the text.

    A token with a blank character or an operator can hold a command.
    An example is the last token of `bash -c "git merge main"`.
    The result also has the simple commands of each such token.
    Thus `git commit -m "git merge main"` gets a deny. That deny is acceptable.
    Raise ValueError when the lexer cannot read a text that names a merge.
    """
    try:
        tokens = split_tokens(text)
    except ValueError:
        if names_a_merge(text):
            raise
        return []
    commands = []
    current = []
    for token in tokens:
        if is_operator(token) and not is_redirection(token):
            commands.append(current)
            current = []
            continue
        current.append(token)
        if can_hold_command(token, text):
            commands.extend(simple_commands(token))
    commands.append(current)
    return [drop_redirections(command) for command in commands if command]


def word(token: str) -> str:
    """Return the token in lower case without the substitution characters."""
    return token.strip(WRAP_CHARS).lower()


def program(token: str) -> str:
    """Return the program name of the token, without the path."""
    name = os.path.basename(word(token))
    return name[: -len(".exe")] if name.endswith(".exe") else name


def read_git_call(arguments: list) -> dict:
    """Read the tokens after `git`, up to the subcommand.

    The key "subcommand" has the subcommand, or None.
    The key "paths" has each `-C` path, in order.
    The key "sets_repository" tells whether an option sets the repository.
    """
    call = {"subcommand": None, "paths": [], "sets_repository": False}
    position = 0
    while position < len(arguments):
        token = arguments[position]
        if not token.startswith("-"):
            call["subcommand"] = word(token)
            break
        if token.split("=", 1)[0] in GIT_REPOSITORY_OPTIONS:
            call["sets_repository"] = True
        if token == "-C" and position + 1 < len(arguments):
            call["paths"].append(arguments[position + 1])
        takes_argument = (
            token in GIT_SHORT_VALUE_OPTIONS or token in GIT_LONG_VALUE_OPTIONS
        )
        position += 2 if takes_argument else 1
    return call


def git_calls(commands: list) -> list:
    """Return each git call in the simple commands.

    The token `git` need not be the first token, as in `sudo git`.
    """
    return [
        read_git_call(tokens[index + 1 :])
        for tokens in commands
        for index, token in enumerate(tokens)
        if program(token) == "git"
    ]


def is_pull_request_merge(tokens: list) -> bool:
    """Tell whether the simple command is `gh pr merge` or `hub merge`.

    A flag can stand between the words, as in `gh pr -R owner/repo merge 1`.
    """
    for index, token in enumerate(tokens):
        later = {word(later_token) for later_token in tokens[index + 1 :]}
        if program(token) == "gh" and {"pr", "merge"} <= later:
            return True
        if program(token) == "hub" and "merge" in later:
            return True
    return False


def can_move(commands: list, calls: list) -> bool:
    """Tell whether the command can change the directory, the repository, or the branch.

    The check reads each token, not only the command name.
    Thus `builtin cd x` is a move, and `git merge cd` is also a move.
    """
    for tokens in commands:
        for token in tokens:
            if word(token) in MOVE_COMMANDS:
                return True
            if token.startswith(GIT_REPOSITORY_VARIABLES):
                return True
    return any(
        call["subcommand"] in GIT_MOVE_SUBCOMMANDS or call["sets_repository"]
        for call in calls
    )


def git_output(directory: str, *args: str) -> Optional[str]:
    """Run one git command in the directory and return its output.

    Return None when git fails, when git is absent, or when the timeout ends.
    """
    try:
        proc = subprocess.run(
            ["git", "-C", directory, *args],
            capture_output=True,
            text=True,
            check=False,
            timeout=GIT_TIMEOUT_SECONDS,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.strip() or None


def merge_directory(cwd: str, paths: list) -> str:
    """Apply each `-C <path>` of the git merge command to the cwd."""
    directory = cwd
    for path in paths:
        directory = os.path.join(directory, path)
    return directory


def default_branches(directory: str) -> set:
    """Return the branch that origin/HEAD names, or the fallback names."""
    ref = git_output(directory, "symbolic-ref", "refs/remotes/origin/HEAD")
    if ref and ref.startswith(ORIGIN_PREFIX):
        return {ref[len(ORIGIN_PREFIX) :]}
    return FALLBACK_DEFAULT_BRANCHES


def branch_deny_reason(directory: str) -> Optional[str]:
    """Return the reason to deny a git merge in the directory, or None."""
    current = git_output(directory, "symbolic-ref", "--short", "HEAD")
    if current is None:
        return REASON_NO_BRANCH
    if current in default_branches(directory):
        return REASON_DEFAULT_BRANCH
    return None


def command_text(data: dict) -> Optional[str]:
    """Return the command text of the tool call, or None when it has none."""
    tool_input = data.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    return command if isinstance(command, str) else None


def deny_reason(data: dict) -> Optional[str]:
    """Return the reason to deny the tool call, or None to allow it."""
    command = command_text(data)
    if command is None:
        return None
    try:
        commands = simple_commands(command)
    except ValueError:
        return REASON_UNREADABLE
    if any(is_pull_request_merge(tokens) for tokens in commands):
        return REASON_PULL_REQUEST
    calls = git_calls(commands)
    git_merges = [call for call in calls if call["subcommand"] == "merge"]
    if not git_merges:
        return None
    agent = str(data.get("agent_type") or "")
    if agent.split(":")[-1] in AGENTS:
        return REASON_ANBU_AGENT
    if can_move(commands, calls):
        return REASON_MOVE
    cwd = data.get("cwd")
    if not isinstance(cwd, str) or not cwd:
        return REASON_NO_BRANCH
    for git_merge in git_merges:
        reason = branch_deny_reason(merge_directory(cwd, git_merge["paths"]))
        if reason:
            return reason
    return None


def safe_deny_reason(data: dict) -> Optional[str]:
    """Return the reason to deny the tool call, also after an internal error.

    An exit code that is not 0 lets Claude Code run the tool call.
    Thus an internal error must not stop the hook.
    After an internal error, the hook denies a command text that names a merge.
    """
    try:
        return deny_reason(data)
    except Exception:
        if names_a_merge(command_text(data) or ""):
            return REASON_UNREADABLE
        return None


def main() -> int:
    # Claude Code sends UTF-8. The locale code page can be different.
    # The hook replaces each bad byte, thus the read cannot raise an error.
    raw = sys.stdin.buffer.read().decode("utf-8", errors="replace")
    try:
        data = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        return 0
    if not isinstance(data, dict):
        return 0
    reason = safe_deny_reason(data)
    if reason is None:
        return 0
    json.dump(
        {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }
        },
        sys.stdout,
    )
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
