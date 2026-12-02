"""Tests for the git-camus command line."""

from unittest.mock import patch

import pytest
from click.testing import CliRunner

import git_camus
from git_camus import main, run_git_camus

STATUS = "M  file.txt"
DIFF = "diff --git a/file.txt b/file.txt\n+hello\n"


@pytest.fixture
def repo_state():
    """A git repository with staged changes; no real git calls are made."""
    with (
        patch("git_camus.subprocess.run") as run,
        patch("git_camus.get_git_status", return_value=STATUS),
        patch("git_camus.get_git_diff", return_value=DIFF),
    ):
        yield run


class TestRunGitCamus:
    """run_git_camus picks the provider and commits or shows the message."""

    def test_commits_the_generated_message(self, repo_state):
        with (
            patch("git_camus.call_ollama", return_value="Absurd, yet committed") as call,
            patch("git_camus.perform_git_commit") as commit,
        ):
            run_git_camus(provider="ollama")
        commit.assert_called_once_with("Absurd, yet committed")
        _, _, messages = call.call_args.args
        assert DIFF in messages[0]["content"] and STATUS in messages[0]["content"]

    def test_show_prints_instead_of_committing(self, repo_state):
        with (
            patch("git_camus.call_ollama", return_value="Shown"),
            patch("git_camus.perform_git_commit") as commit,
            patch("click.echo") as echo,
        ):
            run_git_camus(show=True, provider="ollama")
        commit.assert_not_called()
        echo.assert_called_with("Shown")

    def test_no_staged_changes_exits_cleanly(self, repo_state):
        with patch("git_camus.get_git_status", return_value=""):
            with pytest.raises(SystemExit) as exc:
                run_git_camus(provider="ollama")
        assert exc.value.code == 0

    def test_empty_response_is_an_error(self, repo_state):
        with patch("git_camus.call_ollama", return_value=""), patch("click.echo") as echo:
            with pytest.raises(SystemExit) as exc:
                run_git_camus(provider="ollama")
        assert exc.value.code == 1
        echo.assert_called_with("Error: No commit message generated", err=True)

    def test_context_message_is_passed_to_the_model(self, repo_state):
        with (
            patch("git_camus.call_ollama", return_value="ok") as call,
            patch("git_camus.perform_git_commit"),
        ):
            run_git_camus(message="fix auth expiry", provider="ollama")
        _, _, messages = call.call_args.args
        assert "fix auth expiry" in messages[1]["content"]


class TestCliCommands:
    """The click entry point forwards options to run_git_camus."""

    def setup_method(self):
        self.runner = CliRunner()

    @pytest.mark.parametrize(
        "args, expected",
        [
            ([], {"show": False, "message": None, "provider": None}),
            (["--show"], {"show": True, "message": None, "provider": None}),
            (["--message", "m"], {"show": False, "message": "m", "provider": None}),
            (
                ["-s", "-m", "m", "-p", "claude-cli"],
                {"show": True, "message": "m", "provider": "claude-cli"},
            ),
        ],
    )
    def test_main_forwards_options(self, args, expected):
        with patch("git_camus.run_git_camus") as run:
            result = self.runner.invoke(main, args)
        assert result.exit_code == 0, result.output
        run.assert_called_once_with(**expected)

    def test_subcommand_does_not_generate_a_message(self):
        with patch("git_camus.run_git_camus") as run:
            result = self.runner.invoke(main, ["hook", "--help"])
        assert result.exit_code == 0
        run.assert_not_called()

    def test_unknown_provider_is_rejected(self):
        result = self.runner.invoke(main, ["-p", "nope"])
        assert result.exit_code != 0
        assert git_camus.PROVIDERS[0] in result.output
