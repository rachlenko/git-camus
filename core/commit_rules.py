"""Rewrite commit messages to follow the repository's configured rules.

The rules live in git config (``camus.*`` keys), so they can be set per
repository or globally with plain ``git config``:

``camus.template``       Subject template. Placeholders: ``{ticket}``,
                         ``{type}`` (with optional ``(scope)`` and ``!``) and
                         ``{subject}``. Default: ``{type}: {subject}``.
``camus.types``          Allowed conventional-commit types, comma separated.
``camus.defaultType``    Type used when the message has none. When unset, a
                         message without a type is rejected.
``camus.ticketPattern``  Regex applied to the branch name; group 1 (or the
                         whole match) is the ticket. Default: ``(\\d+)``.
``camus.defaultTicket``  Ticket used when the branch has none.
``camus.maxSubject``     Subject length limit; longer subjects are reported,
                         not truncated. Default: 72.
``camus.lowercase``      Lower-case the first letter of the description
                         (off by default: it would also lower proper nouns).
``camus.trailer``        Trailer to add (``Key: value``); may be repeated.

Merge, revert, fixup!/squash!/amend! messages are left untouched.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from typing import Callable

DEFAULT_TEMPLATE = "{type}: {subject}"
DEFAULT_TYPES = (
    "feat",
    "fix",
    "chore",
    "docs",
    "refactor",
    "test",
    "perf",
    "build",
    "ci",
    "style",
    "revert",
)
DEFAULT_TICKET_PATTERN = r"(\d+)"
DEFAULT_MAX_SUBJECT = 72

SKIP_PREFIXES = ("Merge ", "Revert ", "fixup! ", "squash! ", "amend! ")

_CONVENTIONAL = re.compile(
    r"^(?P<type>[a-z]+)(?:\((?P<scope>[^)]*)\))?(?P<bang>!)?:\s*(?P<subject>.+)$"
)

GitConfig = Callable[[str], list[str]]


class RuleError(Exception):
    """The message cannot be brought in line with the rules."""


@dataclass
class Rules:
    template: str = DEFAULT_TEMPLATE
    types: tuple[str, ...] = DEFAULT_TYPES
    default_type: str | None = None
    ticket_pattern: str = DEFAULT_TICKET_PATTERN
    default_ticket: str | None = None
    max_subject: int = DEFAULT_MAX_SUBJECT
    lowercase: bool = False
    trailers: list[str] = field(default_factory=list)


def git_config_values(key: str) -> list[str]:
    """All values of a git config key (empty when unset)."""
    result = subprocess.run(
        ["git", "config", "--get-all", key], capture_output=True, text=True, encoding="utf-8"
    )
    return [v for v in result.stdout.splitlines() if v.strip()] if result.returncode == 0 else []


def current_branch() -> str:
    result = subprocess.run(
        ["git", "symbolic-ref", "--quiet", "--short", "HEAD"],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return result.stdout.strip() if result.returncode == 0 else ""


def load_rules(get: GitConfig = git_config_values) -> Rules:
    def one(key: str) -> str | None:
        values = get(f"camus.{key}")
        return values[-1].strip() if values else None

    rules = Rules()
    rules.template = one("template") or rules.template
    types = one("types")
    if types:
        rules.types = tuple(t.strip() for t in types.split(",") if t.strip())
    rules.default_type = one("defaultType") or None
    rules.ticket_pattern = one("ticketPattern") or rules.ticket_pattern
    rules.default_ticket = one("defaultTicket") or None
    max_subject = one("maxSubject")
    if max_subject:
        rules.max_subject = int(max_subject)
    lowercase = one("lowercase")
    if lowercase is not None:
        rules.lowercase = lowercase.lower() not in ("false", "no", "off", "0")
    rules.trailers = [t.strip() for t in get("camus.trailer")]
    return rules


def _template_regex(template: str) -> re.Pattern[str]:
    pattern = re.escape(template)
    pattern = pattern.replace(re.escape("{ticket}"), r"(?P<ticket>[^\s)\]]+)")
    pattern = pattern.replace(
        re.escape("{type}"), r"(?P<type>[a-z]+)(?:\((?P<scope>[^)]*)\))?(?P<bang>!)?"
    )
    pattern = pattern.replace(re.escape("{subject}"), r"(?P<subject>.+)")
    return re.compile(f"^{pattern}$")


def ticket_from_branch(branch: str, rules: Rules) -> str | None:
    match = re.search(rules.ticket_pattern, branch) if branch else None
    if not match:
        return None
    return match.group(1) if match.groups() else match.group(0)


def _clean_subject(subject: str, rules: Rules) -> str:
    subject = subject.strip().rstrip(".").strip()
    if rules.lowercase and len(subject) > 1 and subject[0].isupper() and not subject[1].isupper():
        subject = subject[0].lower() + subject[1:]
    return subject


def rewrite_subject(subject: str, rules: Rules, branch: str = "") -> str:
    """Return the subject line rewritten to match ``rules.template``."""
    subject = subject.strip()
    if not subject or subject.startswith(SKIP_PREFIXES):
        return subject

    needs_ticket = "{ticket}" in rules.template
    ticket: str | None = None
    parsed = _template_regex(rules.template).match(subject)
    if parsed:
        groups = parsed.groupdict()
        ticket = groups.get("ticket")
    else:
        parsed = _CONVENTIONAL.match(subject)
        groups = parsed.groupdict() if parsed else {"subject": subject}

    ctype = groups.get("type")
    if not ctype:
        if not rules.default_type:
            raise RuleError(
                f"commit subject needs a type prefix ({', '.join(rules.types)}), "
                f"e.g. 'fix: {_clean_subject(subject, rules)}'"
            )
        ctype = rules.default_type
    if ctype not in rules.types:
        raise RuleError(f"unknown commit type '{ctype}'; allowed: {', '.join(rules.types)}")
    full_type = (
        ctype
        + (f"({groups['scope']})" if groups.get("scope") else "")
        + ("!" if groups.get("bang") else "")
    )

    if needs_ticket and not ticket:
        ticket = ticket_from_branch(branch, rules) or rules.default_ticket
        if not ticket:
            raise RuleError(
                "no ticket: name the branch after it (camus.ticketPattern) "
                "or set camus.defaultTicket"
            )

    description = _clean_subject(groups.get("subject") or "", rules)
    if not description:
        raise RuleError("commit subject has no description")
    return rules.template.format(ticket=ticket or "", type=full_type, subject=description)


def rewrite_message(message: str, rules: Rules, branch: str = "") -> tuple[str, list[str]]:
    """Rewrite the subject line of a full message; returns (message, warnings).

    Comment lines (``#``) and the body are kept as they are.
    """
    lines = message.split("\n")
    warnings: list[str] = []
    for i, line in enumerate(lines):
        if line.strip() and not line.startswith("#"):
            eol = "\r" if line.endswith("\r") else ""
            lines[i] = rewrite_subject(line, rules, branch) + eol
            length = len(lines[i]) - len(eol)
            if length > rules.max_subject:
                warnings.append(f"subject is {length} characters (limit {rules.max_subject})")
            break
    else:
        return message, warnings  # empty message: git aborts the commit itself
    return "\n".join(lines), warnings


def add_trailers(path: str, trailers: list[str]) -> None:
    if not trailers:
        return
    cmd = ["git", "interpret-trailers", "--in-place", "--if-exists", "addIfDifferent"]
    for trailer in trailers:
        cmd += ["--trailer", trailer]
    subprocess.run(cmd + [path], check=True)


def apply_to_file(path: str, rules: Rules | None = None, branch: str | None = None) -> list[str]:
    """Rewrite the commit message file in place (the commit-msg hook entry point)."""
    rules = rules or load_rules()
    branch = current_branch() if branch is None else branch
    with open(path, encoding="utf-8") as f:
        original = f.read()
    if original.split("\n", 1)[0].startswith(SKIP_PREFIXES):
        return []
    message, warnings = rewrite_message(original, rules, branch)
    if message != original:
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(message)
    add_trailers(path, rules.trailers)
    return warnings
