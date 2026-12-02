"""Provider selection, configuration, HTTP clients and git helpers in git_camus.py."""

import subprocess
from unittest import mock

import httpx
import pytest
from click.testing import CliRunner

import git_camus

MESSAGES = [{"role": "user", "content": "Git Diff: x"}]


def response(payload):
    resp = mock.MagicMock()
    resp.raise_for_status.return_value = None
    resp.json.return_value = payload
    return resp


# --- configuration ------------------------------------------------------------


def test_resolve_provider_from_env(monkeypatch):
    monkeypatch.setenv("GIT_CAMUS_PROVIDER", "OpenAI")
    assert git_camus.resolve_provider() == "openai"


def test_resolve_provider_rejects_unknown(monkeypatch):
    monkeypatch.setenv("GIT_CAMUS_PROVIDER", "nope")
    with pytest.raises(SystemExit):
        git_camus.resolve_provider()


@pytest.mark.parametrize(
    "provider, key_var, host_var, model_var, default_host, default_model",
    [
        (
            "claude",
            "ANTHROPIC_API_KEY",
            "ANTHROPIC_API_HOST",
            "ANTHROPIC_MODEL",
            git_camus.DEFAULT_CLAUDE_HOST,
            git_camus.DEFAULT_CLAUDE_MODEL,
        ),
        (
            "openai",
            "OPENAI_API_KEY",
            "OPENAI_API_HOST",
            "OPENAI_MODEL",
            git_camus.DEFAULT_OPENAI_HOST,
            git_camus.DEFAULT_OPENAI_MODEL,
        ),
    ],
)
def test_api_providers_need_a_key(
    monkeypatch, provider, key_var, host_var, model_var, default_host, default_model
):
    for var in (key_var, host_var, model_var):
        monkeypatch.delenv(var, raising=False)
    with pytest.raises(SystemExit):
        git_camus.get_config_values(provider)

    monkeypatch.setenv(key_var, "secret")
    host, model, prompt, key = git_camus.get_config_values(provider)
    assert (host, model, key) == (default_host, default_model, "secret")
    assert "{diff}" in prompt


def test_prompt_falls_back_to_default_when_settings_fail(monkeypatch):
    class Broken:
        @property
        def run(self):
            raise RuntimeError("no settings")

        ollama = run

    monkeypatch.setattr("core.config.settings", Broken())
    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    monkeypatch.delenv("OLLAMA_MODEL", raising=False)
    host, model, prompt, _ = git_camus.get_config_values("ollama")
    assert prompt == git_camus.DEFAULT_PROMPT
    assert (host, model) == (git_camus.DEFAULT_OLLAMA_HOST, git_camus.DEFAULT_OLLAMA_MODEL)


def test_build_messages_truncates_large_diffs():
    messages = git_camus.build_messages("x" * 9000, "M a", git_camus.DEFAULT_PROMPT)
    assert "... (truncated)" in messages[0]["content"]


# --- HTTP clients ---------------------------------------------------------------


def test_call_openai(monkeypatch):
    post = mock.MagicMock(return_value=response({"choices": [{"message": {"content": " hi "}}]}))
    monkeypatch.setattr(httpx, "post", post)
    assert git_camus.call_openai("https://h/v1", "m", MESSAGES, "k") == "hi"
    args, kwargs = post.call_args
    assert args[0] == "https://h/v1/chat/completions"
    assert kwargs["headers"]["Authorization"] == "Bearer k"


def test_call_openai_without_choices(monkeypatch):
    monkeypatch.setattr(httpx, "post", mock.MagicMock(return_value=response({"choices": []})))
    assert git_camus.call_openai("https://h/v1", "m", MESSAGES, "k") == ""


def test_call_claude(monkeypatch):
    post = mock.MagicMock(return_value=response({"content": [{"text": " hello "}]}))
    monkeypatch.setattr(httpx, "post", post)
    assert git_camus.call_claude("https://a", "m", MESSAGES, "k") == "hello"
    args, kwargs = post.call_args
    assert args[0] == "https://a/v1/messages"
    assert kwargs["headers"]["x-api-key"] == "k"


def test_call_claude_without_content(monkeypatch):
    monkeypatch.setattr(httpx, "post", mock.MagicMock(return_value=response({"content": []})))
    assert git_camus.call_claude("https://a", "m", MESSAGES, "k") == ""


def test_call_ollama_success(monkeypatch):
    post = mock.MagicMock(return_value=response({"message": {"content": " ok "}}))
    monkeypatch.setattr(httpx, "post", post)
    assert git_camus.call_ollama("http://o", "m", MESSAGES) == "ok"


@pytest.mark.parametrize(
    "call",
    [
        lambda: git_camus.call_ollama("http://o", "m", MESSAGES),
        lambda: git_camus.call_openai("https://h", "m", MESSAGES, "k"),
        lambda: git_camus.call_claude("https://a", "m", MESSAGES, "k"),
    ],
)
@pytest.mark.parametrize("error", [httpx.ConnectError("refused"), httpx.HTTPError("boom")])
def test_http_errors_exit(monkeypatch, call, error):
    monkeypatch.setattr(httpx, "post", mock.MagicMock(side_effect=error))
    with pytest.raises(SystemExit) as exc:
        call()
    assert exc.value.code == 1


# --- claude-cli failures -------------------------------------------------------


@pytest.mark.parametrize(
    "side_effect",
    [
        FileNotFoundError("claude"),
        subprocess.TimeoutExpired("claude", 120),
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 2, stdout="", stderr="not logged in"),
    ],
)
def test_claude_cli_failures_exit(monkeypatch, side_effect):
    monkeypatch.setattr(subprocess, "run", mock.MagicMock(side_effect=side_effect))
    with pytest.raises(SystemExit):
        git_camus.call_claude_cli(MESSAGES)


# --- provider dispatch in run_git_camus ----------------------------------------


@pytest.mark.parametrize(
    "provider, function, env",
    [
        ("openai", "call_openai", {"OPENAI_API_KEY": "k"}),
        ("claude", "call_claude", {"ANTHROPIC_API_KEY": "k"}),
        ("claude-cli", "call_claude_cli", {}),
    ],
)
def test_run_git_camus_dispatches_to_provider(monkeypatch, provider, function, env):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("GIT_CAMUS_PROVIDER", provider)
    monkeypatch.setattr(subprocess, "run", mock.MagicMock())
    monkeypatch.setattr(git_camus, "get_git_status", lambda: "M a")
    monkeypatch.setattr(git_camus, "get_git_diff", lambda: "diff")
    monkeypatch.setattr(git_camus, function, mock.MagicMock(return_value="msg"))
    commit = mock.MagicMock()
    monkeypatch.setattr(git_camus, "perform_git_commit", commit)
    git_camus.run_git_camus()
    commit.assert_called_once_with("msg")


# --- git helpers ----------------------------------------------------------------


def test_git_helpers_return_empty_on_failure(monkeypatch):
    error = subprocess.CalledProcessError(128, "git")
    monkeypatch.setattr(subprocess, "check_output", mock.MagicMock(side_effect=error))
    assert git_camus.get_git_diff() == ""
    assert git_camus.get_git_status() == ""


def test_perform_git_commit_failure_exits(monkeypatch):
    error = subprocess.CalledProcessError(1, "git commit")
    monkeypatch.setattr(subprocess, "run", mock.MagicMock(side_effect=error))
    with pytest.raises(SystemExit):
        git_camus.perform_git_commit("m")


# --- rule subcommands: error paths ------------------------------------------------


def test_check_reports_rule_errors():
    from core.commit_rules import Rules

    with mock.patch("core.commit_rules.load_rules", return_value=Rules()):
        result = CliRunner().invoke(git_camus.main, ["check", "no type", "--branch", "main"])
    assert result.exit_code == 1
    assert "needs a type prefix" in result.output


def test_check_reports_long_subjects():
    from core.commit_rules import Rules

    with mock.patch("core.commit_rules.load_rules", return_value=Rules(max_subject=10)):
        result = CliRunner().invoke(git_camus.main, ["check", "feat: a long one", "--branch", "x"])
    assert result.exit_code == 0
    assert "limit 10" in result.output


def test_apply_rules_prints_warnings(tmp_path):
    msg = tmp_path / "MSG"
    msg.write_text("feat: ok\n", encoding="utf-8")
    with mock.patch("core.commit_rules.apply_to_file", return_value=["careful"]):
        result = CliRunner().invoke(git_camus.main, ["apply-rules", str(msg)])
    assert result.exit_code == 0
    assert "warning: careful" in result.output


@pytest.mark.parametrize("command", [["hook", "install"], ["hook", "uninstall"]])
def test_hook_commands_report_errors(command):
    from core import hooks

    error = hooks.HookError("not in a git repository")
    with (
        mock.patch("core.hooks.install", side_effect=error),
        mock.patch("core.hooks.uninstall", side_effect=error),
    ):
        result = CliRunner().invoke(git_camus.main, command)
    assert result.exit_code == 1
    assert "not in a git repository" in result.output


def test_hook_commands_report_success(tmp_path):
    path = tmp_path / "commit-msg"
    with (
        mock.patch("core.hooks.install", return_value=path),
        mock.patch("core.hooks.uninstall", return_value=path),
    ):
        runner = CliRunner()
        assert "Installed" in runner.invoke(git_camus.main, ["hook", "install"]).output
        assert "Removed" in runner.invoke(git_camus.main, ["hook", "uninstall"]).output
