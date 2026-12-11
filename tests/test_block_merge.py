#!/usr/bin/env python3
"""Test the merge block of hooks/block-merge.py.

Each test runs the hook as a subprocess, as Claude Code does.
Each test sends one JSON payload on stdin.
The branch tests use real temporary git repositories.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parents[1] / "hooks" / "block-merge.py"

# The setup git calls do not read the global config or the system config.
GIT_ENV = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}

# The shell does not read these Unicode blank characters as a blank.
UNICODE_BLANKS = ("\u000b", "\u000c", "\u0085", "\u00a0", "\u2003", "\u3000")

# Windows uses the code page cp1252 for a pipe. This variable gives the same
# code page to the standard streams of the hook process.
CP1252_ENV = {**os.environ, "PYTHONIOENCODING": "cp1252"}
# The code page cp1252 cannot decode one UTF-8 byte of each of these characters.
CP1252_BAD_CHARS = ("\u201d", "\u00c1")
# These bytes are not valid UTF-8, and cp1252 cannot decode the first byte.
BAD_UTF8_BYTES = b"\x81\xff"

# This program breaks the lexer and then runs the hook file as the main program.
BROKEN_LEXER_RUN = """
import runpy
import shlex
import sys


def broken_lexer(*args, **kwargs):
    raise RuntimeError("The test broke the lexer.")


shlex.shlex = broken_lexer
runpy.run_path(sys.argv[1], run_name="__main__")
"""

# The agents directory of this repository names these four agents.
ANBU_AGENTS = (
    "spec-test-writer",
    "failure-triager",
    "single-cause-fixer",
    "merge-gate-reviewer",
)


def git(repo: str, *args: str) -> None:
    """Run one setup git command in the repository."""
    subprocess.run(
        ["git", "-C", repo, *args],
        env=GIT_ENV,
        check=True,
        capture_output=True,
    )


def hook_result(arguments: list, raw: bytes, env=None) -> str:
    """Run Python with the arguments and return "deny", "allow", or "error".

    The raw argument has the bytes on stdin.
    The env argument replaces the environment of the process.
    """
    proc = subprocess.run(
        [sys.executable, *arguments],
        input=raw,
        capture_output=True,
        check=False,
        timeout=15,
        env=env,
    )
    if proc.returncode != 0:
        return "error"
    if not proc.stdout.strip():
        return "allow"
    try:
        output = json.loads(proc.stdout)["hookSpecificOutput"]
    except (ValueError, KeyError, TypeError):
        return "error"
    return "deny" if output.get("permissionDecision") == "deny" else "error"


def payload_bytes(command, cwd=None, agent_type=None) -> bytes:
    """Return the JSON payload for one Bash tool call, as Claude Code sends it.

    The payload is UTF-8 and has each character above ASCII as raw bytes.
    The payload has no agent_type for a main session.
    """
    payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash"}
    payload["tool_input"] = {"command": command}
    if cwd is not None:
        payload["cwd"] = cwd
    if agent_type is not None:
        payload["agent_type"] = agent_type
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def run_hook(command=None, cwd=None, agent_type=None, raw=None, env=None) -> str:
    """Run the hook and return "deny", "allow", or "error".

    The raw argument replaces the JSON payload on stdin.
    The env argument replaces the environment of the hook process.
    """
    if raw is None:
        raw = payload_bytes(command, cwd, agent_type)
    return hook_result([str(HOOK)], raw, env)


def run_hook_with_broken_lexer(command: str, cwd: str) -> str:
    """Run the hook with a lexer that raises RuntimeError.

    The replacement of `shlex.shlex` causes an internal error in the hook.
    The hook file does not change.
    """
    return hook_result(["-c", BROKEN_LEXER_RUN, str(HOOK)], payload_bytes(command, cwd))


class BlockMergeTest(unittest.TestCase):
    def make_dir(self) -> str:
        """Make a temporary directory that is not a git repository."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        return os.path.realpath(temp.name)

    def make_repo(self, branch: str, first: str = "main") -> str:
        """Make a repository with one commit and check out the branch.

        The first branch has the name in the first argument.
        The repository also has the branches feature and other-feature.
        The repository has no origin/HEAD ref.
        """
        repo = self.make_dir()
        git(repo, "init", "-b", first)
        git(repo, "config", "user.name", "Test User")
        git(repo, "config", "user.email", "test@example.com")
        git(repo, "commit", "--allow-empty", "-m", "Add the first commit.")
        git(repo, "branch", "feature")
        git(repo, "branch", "other-feature")
        git(repo, "checkout", branch)
        return repo

    def make_trunk_repo(self, branch: str) -> str:
        """Make a repository where origin/HEAD names the branch trunk."""
        repo = self.make_repo("main")
        git(repo, "branch", "trunk")
        git(repo, "update-ref", "refs/remotes/origin/trunk", "HEAD")
        git(
            repo,
            "symbolic-ref",
            "refs/remotes/origin/HEAD",
            "refs/remotes/origin/trunk",
        )
        git(repo, "checkout", branch)
        return repo

    # An anbu agent.

    def test_anbu_agent_git_merge_on_feature_branch_is_denied(self):
        repo = self.make_repo("feature")
        for name in ANBU_AGENTS:
            for agent in (name, f"anbu:{name}"):
                with self.subTest(agent=agent):
                    result = run_hook("git merge main", repo, agent)
                    self.assertEqual(result, "deny")

    def test_anbu_agent_git_merge_between_feature_branches_is_denied(self):
        repo = self.make_repo("feature")
        result = run_hook("git merge other-feature", repo, "anbu:spec-test-writer")
        self.assertEqual(result, "deny")

    def test_anbu_agent_gh_pr_merge_is_denied(self):
        repo = self.make_repo("feature")
        result = run_hook("gh pr merge 1", repo, "anbu:merge-gate-reviewer")
        self.assertEqual(result, "deny")

    def test_anbu_agent_evasion_forms_are_denied(self):
        # The main-session rule allows "git merge main" on a feature branch.
        # Thus a deny here shows the agent rule.
        repo = self.make_repo("feature")
        commands = (
            "pytest && git merge main",
            "(git merge main)",
            'bash -c "git merge main"',
            "git --git-dir=x merge",
            "true && gh pr merge 1",
        )
        for command in commands:
            with self.subTest(command=command):
                result = run_hook(command, repo, "anbu:merge-gate-reviewer")
                self.assertEqual(result, "deny")

    def test_anbu_agent_non_merge_commands_are_allowed(self):
        repo = self.make_repo("main")
        for command in ("git status", "git mergetool", "git merge-base main feature"):
            with self.subTest(command=command):
                result = run_hook(command, repo, "anbu:merge-gate-reviewer")
                self.assertEqual(result, "allow")

    # The gh and hub merge commands in a main session.

    def test_main_session_gh_pr_merge_is_denied(self):
        repo = self.make_repo("feature")
        self.assertEqual(run_hook("gh pr merge 1", repo), "deny")

    def test_main_session_gh_pr_merge_without_cwd_is_denied(self):
        self.assertEqual(run_hook("gh pr merge 1"), "deny")

    def test_main_session_hub_merge_is_denied(self):
        repo = self.make_repo("feature")
        command = "hub merge https://github.com/example/repo/pull/1"
        self.assertEqual(run_hook(command, repo), "deny")

    def test_main_session_gh_pr_merge_after_and_is_denied(self):
        repo = self.make_repo("feature")
        self.assertEqual(run_hook("true && gh pr merge 1", repo), "deny")

    # The git merge command in a main session.

    def test_main_session_git_merge_on_main_is_denied(self):
        repo = self.make_repo("main")
        self.assertEqual(run_hook("git merge feature", repo), "deny")

    def test_main_session_git_merge_main_on_feature_branch_is_allowed(self):
        repo = self.make_repo("feature")
        self.assertEqual(run_hook("git merge main", repo), "allow")

    def test_main_session_git_merge_between_feature_branches_is_allowed(self):
        repo = self.make_repo("feature")
        self.assertEqual(run_hook("git merge other-feature", repo), "allow")

    def test_main_session_git_merge_on_master_without_origin_head_is_denied(self):
        repo = self.make_repo("master", first="master")
        self.assertEqual(run_hook("git merge feature", repo), "deny")

    def test_main_session_git_merge_on_origin_head_branch_is_denied(self):
        repo = self.make_trunk_repo("trunk")
        self.assertEqual(run_hook("git merge feature", repo), "deny")

    def test_main_session_git_merge_on_main_is_allowed_when_origin_head_is_trunk(self):
        repo = self.make_trunk_repo("main")
        self.assertEqual(run_hook("git merge feature", repo), "allow")

    def test_main_session_git_dash_c_to_repo_on_main_is_denied(self):
        on_main = self.make_repo("main")
        on_feature = self.make_repo("feature")
        command = f"git -C {on_main} merge feature"
        self.assertEqual(run_hook(command, on_feature), "deny")

    def test_main_session_git_dash_c_to_repo_on_feature_branch_is_allowed(self):
        on_main = self.make_repo("main")
        on_feature = self.make_repo("feature")
        command = f"git -C {on_feature} merge main"
        self.assertEqual(run_hook(command, on_main), "allow")

    def test_main_session_git_dash_c_relative_path_resolves_against_cwd(self):
        # The parent directory is not a repository.
        # The child directory "repo" is a repository on main.
        parent = self.make_dir()
        repo = os.path.join(parent, "repo")
        os.mkdir(repo)
        git(repo, "init", "-b", "main")
        git(repo, "config", "user.name", "Test User")
        git(repo, "config", "user.email", "test@example.com")
        git(repo, "commit", "--allow-empty", "-m", "Add the first commit.")
        git(repo, "branch", "feature")
        self.assertEqual(run_hook("git -C repo merge feature", parent), "deny")
        git(repo, "checkout", "feature")
        self.assertEqual(run_hook("git -C repo merge main", parent), "allow")

    def test_main_session_git_checkout_then_merge_is_denied(self):
        repo = self.make_repo("feature")
        command = "git checkout main && git merge feature"
        self.assertEqual(run_hook(command, repo), "deny")

    def test_main_session_move_then_merge_is_denied(self):
        repo = self.make_repo("feature")
        commands = (
            "cd x && git merge feature",
            "pushd x && git merge feature",
            "git switch main && git merge feature",
            "git worktree add ../x main && git -C ../x merge feature",
            "git --git-dir=../x/.git merge feature",
            "git --work-tree ../x merge feature",
            "GIT_DIR=../x/.git git merge feature",
        )
        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(run_hook(command, repo), "deny")

    def test_main_session_git_merge_on_detached_head_is_denied(self):
        repo = self.make_repo("feature")
        git(repo, "checkout", "--detach")
        self.assertEqual(run_hook("git merge main", repo), "deny")

    def test_main_session_git_merge_outside_a_repository_is_denied(self):
        directory = self.make_dir()
        self.assertEqual(run_hook("git merge feature", directory), "deny")

    def test_main_session_git_merge_without_cwd_is_denied(self):
        self.assertEqual(run_hook("git merge feature"), "deny")

    def test_main_session_evasion_forms_on_main_are_denied(self):
        repo = self.make_repo("main")
        commands = (
            "pytest && git merge feature",
            "(git merge feature)",
            'bash -c "git merge feature"',
        )
        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(run_hook(command, repo), "deny")

    def test_main_session_non_merge_commands_are_allowed(self):
        repo = self.make_repo("main")
        for command in ("git status", "git mergetool", "git merge-base main feature"):
            with self.subTest(command=command):
                self.assertEqual(run_hook(command, repo), "allow")

    # The command forms that need a token split.

    def make_repo_with_space(self, branch: str) -> str:
        """Make a repository in a directory whose path has a space."""
        repo = os.path.join(self.make_dir(), "a b")
        os.mkdir(repo)
        git(repo, "init", "-b", "main")
        git(repo, "config", "user.name", "Test User")
        git(repo, "config", "user.email", "test@example.com")
        git(repo, "commit", "--allow-empty", "-m", "Add the first commit.")
        git(repo, "branch", "feature")
        git(repo, "checkout", branch)
        return repo

    def test_main_session_quoted_option_value_with_space_on_main_is_denied(self):
        on_main = self.make_repo_with_space("main")
        on_feature = self.make_repo("feature")
        commands = (
            f'git -C "{on_main}" merge feature',
            f"git -C '{on_main}' merge feature",
            f'git -C "{on_main}" -c "user.name=A B" merge feature',
        )
        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(run_hook(command, on_feature), "deny")

    def test_main_session_quoted_dash_c_path_on_feature_branch_is_allowed(self):
        on_main = self.make_repo("main")
        on_feature = self.make_repo_with_space("feature")
        command = f'git -C "{on_feature}" merge main'
        self.assertEqual(run_hook(command, on_main), "allow")

    def test_main_session_quoted_config_value_with_space_on_main_is_denied(self):
        repo = self.make_repo("main")
        command = 'git -c "user.name=A B" merge feature'
        self.assertEqual(run_hook(command, repo), "deny")

    def test_main_session_line_continuation_on_main_is_denied(self):
        repo = self.make_repo("main")
        self.assertEqual(run_hook("git \\\nmerge feature", repo), "deny")

    def test_main_session_merge_after_newline_on_main_is_denied(self):
        repo = self.make_repo("main")
        self.assertEqual(run_hook("git status\ngit merge feature", repo), "deny")

    def test_main_session_redirection_before_merge_on_main_is_denied(self):
        repo = self.make_repo("main")
        commands = (
            "git > log.txt merge feature",
            "git 2>/dev/null merge feature",
            "git 2>&1 merge feature",
        )
        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(run_hook(command, repo), "deny")

    def test_main_session_comment_sign_in_a_word_on_main_is_denied(self):
        repo = self.make_repo("main")
        command = "echo a#b; git merge feature"
        self.assertEqual(run_hook(command, repo), "deny")

    def test_main_session_command_substitution_on_main_is_denied(self):
        repo = self.make_repo("main")
        for command in ("echo `git merge feature`", "echo $(git merge feature)"):
            with self.subTest(command=command):
                self.assertEqual(run_hook(command, repo), "deny")

    def test_main_session_gh_flag_before_merge_is_denied(self):
        repo = self.make_repo("feature")
        command = "gh pr -R owner/repo merge 1"
        self.assertEqual(run_hook(command, repo), "deny")

    def test_main_session_open_quote_with_merge_is_denied(self):
        repo = self.make_repo("feature")
        self.assertEqual(run_hook('git merge "feature', repo), "deny")

    def test_main_session_open_quote_without_merge_is_allowed(self):
        repo = self.make_repo("main")
        self.assertEqual(run_hook('git status "feature', repo), "allow")

    def test_main_session_the_word_merge_in_an_argument_is_allowed(self):
        repo = self.make_repo("main")
        commands = (
            'git commit -m "merge the branches"',
            'git commit -m "Do not merge.\n\nThis is the body, and it\'s long."',
            "git log --merges",
            "git log > merge",
            "gh pr view 1 --json mergeable",
        )
        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(run_hook(command, repo), "allow")

    def test_anbu_agent_token_forms_on_feature_branch_are_denied(self):
        # The main-session rule allows these merges on a feature branch.
        # Thus a deny here shows the agent rule.
        repo = self.make_repo_with_space("feature")
        commands = (
            f'git -C "{repo}" merge main',
            'git -c "user.name=A B" merge main',
            "git \\\nmerge main",
            "git status\ngit merge main",
            "gh pr -R owner/repo merge 1",
        )
        for command in commands:
            with self.subTest(command=command):
                result = run_hook(command, repo, "anbu:single-cause-fixer")
                self.assertEqual(result, "deny")

    # A Unicode blank character that the shell does not read as a blank.

    def test_main_session_unicode_blank_in_a_word_is_allowed(self):
        repo = self.make_repo("main")
        for blank in UNICODE_BLANKS:
            for command in (f"echo a{blank}b", f'git commit -m "a{blank}b"'):
                with self.subTest(command=ascii(command)):
                    self.assertEqual(run_hook(command, repo), "allow")

    def test_main_session_unicode_blank_before_merge_on_main_is_denied(self):
        repo = self.make_repo("main")
        for blank in UNICODE_BLANKS:
            command = f"echo a{blank}b && git merge feature"
            with self.subTest(command=ascii(command)):
                self.assertEqual(run_hook(command, repo), "deny")

    def test_anbu_agent_unicode_blank_before_merge_is_denied(self):
        # The main-session rule allows this merge on a feature branch.
        # Thus a deny here shows the agent rule.
        repo = self.make_repo("feature")
        for blank in UNICODE_BLANKS:
            command = f"echo a{blank}b && git merge main"
            with self.subTest(command=ascii(command)):
                result = run_hook(command, repo, "anbu:single-cause-fixer")
                self.assertEqual(result, "deny")

    # Stdin bytes that the locale code page cannot decode.

    def test_cp1252_locale_merge_on_main_is_denied(self):
        repo = self.make_repo("main")
        for char in CP1252_BAD_CHARS:
            command = f'git merge -m "a{char}b" feature'
            with self.subTest(command=ascii(command)):
                result = run_hook(command, repo, env=CP1252_ENV)
                self.assertEqual(result, "deny")

    def test_cp1252_locale_non_merge_command_is_allowed(self):
        repo = self.make_repo("main")
        for char in CP1252_BAD_CHARS:
            command = f'git commit -m "a{char}b"'
            with self.subTest(command=ascii(command)):
                result = run_hook(command, repo, env=CP1252_ENV)
                self.assertEqual(result, "allow")

    def test_bad_utf8_in_merge_on_main_is_denied(self):
        repo = self.make_repo("main")
        raw = payload_bytes("git merge -m a?b feature", repo)
        raw = raw.replace(b"?", BAD_UTF8_BYTES)
        for env in (None, CP1252_ENV):
            with self.subTest(env=env is not None):
                self.assertEqual(run_hook(raw=raw, env=env), "deny")

    def test_bad_utf8_that_is_not_json_is_allowed(self):
        raw = BAD_UTF8_BYTES + b" is not JSON"
        for env in (None, CP1252_ENV):
            with self.subTest(env=env is not None):
                self.assertEqual(run_hook(raw=raw, env=env), "allow")

    # A git option that takes one argument.

    def test_main_session_attr_source_option_before_merge_on_main_is_denied(self):
        repo = self.make_repo("main")
        command = "git --attr-source HEAD merge feature"
        self.assertEqual(run_hook(command, repo), "deny")

    # An internal error of the hook.

    def test_internal_error_with_merge_is_denied(self):
        # The main-session rule allows this merge on a feature branch.
        # Thus a deny here shows the internal error rule.
        repo = self.make_repo("feature")
        result = run_hook_with_broken_lexer("git merge main", repo)
        self.assertEqual(result, "deny")

    def test_internal_error_without_merge_is_allowed(self):
        repo = self.make_repo("main")
        result = run_hook_with_broken_lexer("git status", repo)
        self.assertEqual(result, "allow")

    # An agent that is not an anbu agent follows the main-session rule.

    def test_other_agent_git_merge_on_main_is_denied(self):
        repo = self.make_repo("main")
        result = run_hook("git merge feature", repo, "general-purpose")
        self.assertEqual(result, "deny")

    def test_other_agent_git_merge_main_on_feature_branch_is_allowed(self):
        repo = self.make_repo("feature")
        result = run_hook("git merge main", repo, "general-purpose")
        self.assertEqual(result, "allow")

    def test_other_agent_gh_pr_merge_is_denied(self):
        repo = self.make_repo("feature")
        result = run_hook("gh pr merge 1", repo, "general-purpose")
        self.assertEqual(result, "deny")

    # Bad input.

    def test_bad_json_is_allowed(self):
        self.assertEqual(run_hook(raw=b"{not json"), "allow")

    def test_empty_stdin_is_allowed(self):
        self.assertEqual(run_hook(raw=b""), "allow")


if __name__ == "__main__":
    unittest.main()
