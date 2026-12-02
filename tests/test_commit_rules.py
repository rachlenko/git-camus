"""Commit message rules and the commit-msg hook."""

import subprocess

import pytest
from click.testing import CliRunner

import git_camus
from core import commit_rules, hooks
from core.commit_rules import RuleError, Rules, load_rules, rewrite_message, rewrite_subject

REFS = Rules(template="(refs: #{ticket}) {type}: {subject}", default_ticket="without_ticket")
LOWER = Rules(template=REFS.template, default_ticket="without_ticket", lowercase=True)


@pytest.mark.parametrize(
    "subject, branch, expected",
    [
        ("feat: add upgrade command", "main", "(refs: #without_ticket) feat: add upgrade command"),
        ("fix: Handle empty token.", "main", "(refs: #without_ticket) fix: Handle empty token"),
        ("fix(web): crash", "feature/4321-web", "(refs: #4321) fix(web): crash"),
        ("feat!: drop py38", "main", "(refs: #without_ticket) feat!: drop py38"),
        ("docs: API notes", "main", "(refs: #without_ticket) docs: API notes"),
        # Already compliant: kept, the ticket in the message wins over the branch.
        ("(refs: #77) chore: bump", "feature/12-x", "(refs: #77) chore: bump"),
        (
            "(refs: #without_ticket) chore: bump version to 1.3.1",
            "main",
            "(refs: #without_ticket) chore: bump version to 1.3.1",
        ),
        ("Merge branch 'x' into main", "main", "Merge branch 'x' into main"),
        ("fixup! feat: a", "main", "fixup! feat: a"),
    ],
)
def test_rewrite_subject(subject, branch, expected):
    assert rewrite_subject(subject, REFS, branch) == expected


def test_default_template_is_plain_conventional():
    assert rewrite_subject("feat: Add x", Rules()) == "feat: Add x"


def test_lowercase_is_opt_in_and_spares_acronyms():
    assert (
        rewrite_subject("fix: Handle x", LOWER, "main") == "(refs: #without_ticket) fix: handle x"
    )
    assert rewrite_subject("fix: API x", LOWER, "main") == "(refs: #without_ticket) fix: API x"


def test_missing_type_is_rejected_with_a_hint():
    with pytest.raises(RuleError, match="fix: Add things"):
        rewrite_subject("Add things", REFS, "main")


def test_missing_type_uses_default_type():
    rules = Rules(template=REFS.template, default_ticket="t", default_type="chore")
    assert rewrite_subject("Add things", rules) == "(refs: #t) chore: Add things"


def test_unknown_type_is_rejected():
    with pytest.raises(RuleError, match="unknown commit type 'feature'"):
        rewrite_subject("feature: x", REFS, "main")


def test_ticket_required_without_default():
    rules = Rules(template=REFS.template)
    with pytest.raises(RuleError, match="no ticket"):
        rewrite_subject("feat: x", rules, "main")
    assert rewrite_subject("feat: x", rules, "bug-55") == "(refs: #55) feat: x"


def test_message_body_comments_and_crlf_are_kept():
    message = "# comment\nfeat: Add a\r\n\r\nBody line.\r\n"
    out, warnings = rewrite_message(message, REFS, "main")
    assert out == "# comment\n(refs: #without_ticket) feat: Add a\r\n\r\nBody line.\r\n"
    assert warnings == []


def test_long_subject_is_reported_not_truncated():
    out, warnings = rewrite_message("feat: " + "x" * 80, REFS, "main")
    assert out.endswith("x" * 80)
    assert warnings and "limit 72" in warnings[0]


def test_load_rules_from_git_config():
    config = {
        "camus.template": ["(refs: #{ticket}) {type}: {subject}"],
        "camus.types": ["feat, fix"],
        "camus.defaultTicket": ["without_ticket"],
        "camus.maxSubject": ["100"],
        "camus.lowercase": ["false"],
        "camus.trailer": ["Reviewed-by: A", "Signed-off-by: B"],
    }
    rules = load_rules(lambda key: config.get(key, []))
    assert rules.template == REFS.template
    assert rules.types == ("feat", "fix")
    assert rules.default_ticket == "without_ticket"
    assert rules.max_subject == 100 and rules.lowercase is False
    assert rules.trailers == ["Reviewed-by: A", "Signed-off-by: B"]


# --- against a real repository ----------------------------------------------


def git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout


@pytest.fixture
def repo(tmp_path, monkeypatch):
    git(tmp_path, "init", "-q", "-b", "feature/901-hooks")
    git(tmp_path, "config", "user.email", "t@example.com")
    git(tmp_path, "config", "user.name", "T")
    git(tmp_path, "config", "camus.template", REFS.template)
    git(tmp_path, "config", "camus.defaultTicket", "without_ticket")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_apply_to_file_reads_git_config_and_branch(repo):
    git(repo, "config", "--add", "camus.trailer", "Reviewed-by: Someone <s@example.com>")
    msg = repo / "MSG"
    msg.write_text("feat: Add hooks\n\nWhy it matters.\n", encoding="utf-8")
    assert commit_rules.apply_to_file(str(msg)) == []
    assert msg.read_text(encoding="utf-8") == (
        "(refs: #901) feat: Add hooks\n\nWhy it matters.\n\n"
        "Reviewed-by: Someone <s@example.com>\n"
    )


def test_cli_check_and_apply_rules(repo):
    runner = CliRunner()
    result = runner.invoke(git_camus.main, ["check", "fix: Thing", "--branch", "main"])
    assert result.exit_code == 0
    assert result.output.strip() == "(refs: #without_ticket) fix: Thing"

    msg = repo / "MSG"
    msg.write_text("no type here\n", encoding="utf-8")
    result = runner.invoke(git_camus.main, ["apply-rules", str(msg)])
    assert result.exit_code == 1
    assert "needs a type prefix" in result.output


def test_hook_install_is_safe_and_reversible(repo):
    path = hooks.install()
    assert path == (repo / ".git" / "hooks" / "commit-msg").resolve()
    assert "git-camus apply-rules" in path.read_text(encoding="utf-8")
    assert hooks.install() == path  # reinstall over our own hook is fine

    path.write_text("#!/bin/sh\necho mine\n", encoding="utf-8")
    with pytest.raises(hooks.HookError, match="not a git-camus hook"):
        hooks.install()
    with pytest.raises(hooks.HookError):
        hooks.uninstall()
    hooks.install(force=True)
    hooks.uninstall()
    assert not path.exists()


def test_hook_rewrites_a_real_commit(repo, monkeypatch):
    """The installed hook calls the git-camus on PATH; point it at this checkout."""
    import os
    import sys

    shim_dir = repo.parent / "bin"
    shim_dir.mkdir()
    entry = os.path.abspath(git_camus.__file__)
    (shim_dir / "git-camus").write_bytes(
        f'#!/bin/sh\nexec "{sys.executable}" "{entry}" "$@"\n'.replace("\\", "/").encode()
    )
    os.chmod(shim_dir / "git-camus", 0o755)
    monkeypatch.setenv("PATH", str(shim_dir) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("PYTHONPATH", os.path.dirname(entry))
    # pytest-cov would measure the hook's Python too and mix incompatible data.
    for var in list(os.environ):
        if var.startswith(("COV_CORE_", "COVERAGE_")):
            monkeypatch.delenv(var)

    hooks.install()
    (repo / "a.txt").write_text("a", encoding="utf-8")
    git(repo, "add", "a.txt")
    git(repo, "commit", "-q", "-m", "feat: Add a")
    assert git(repo, "log", "-1", "--format=%s").strip() == "(refs: #901) feat: Add a"

    (repo / "b.txt").write_text("b", encoding="utf-8")
    git(repo, "add", "b.txt")
    with pytest.raises(subprocess.CalledProcessError) as exc:
        git(repo, "commit", "-q", "-m", "just b")
    assert "needs a type prefix" in exc.value.stderr
