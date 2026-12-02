"""Install the git-camus commit-msg hook into a repository."""

from __future__ import annotations

import subprocess
from pathlib import Path

MARKER = "# git-camus commit-msg hook"
HOOK = f"""#!/bin/sh
{MARKER}: rewrites the message by the camus.* rules in git config.
exec git-camus apply-rules "$1"
"""


class HookError(Exception):
    pass


def hooks_dir() -> Path:
    """The repository's hooks directory (honours core.hooksPath)."""
    result = subprocess.run(
        ["git", "rev-parse", "--git-path", "hooks"], capture_output=True, text=True
    )
    if result.returncode != 0:
        raise HookError("not in a git repository")
    return Path(result.stdout.strip()).resolve()


def hook_path() -> Path:
    return hooks_dir() / "commit-msg"


def is_ours(path: Path) -> bool:
    return path.is_file() and MARKER in path.read_text(encoding="utf-8", errors="replace")


def install(force: bool = False) -> Path:
    path = hook_path()
    if path.exists() and not is_ours(path) and not force:
        raise HookError(f"{path} already exists and is not a git-camus hook (use --force)")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(HOOK.encode("utf-8"))  # bytes keep LF line endings on Windows (sh)
    path.chmod(0o755)
    return path


def uninstall() -> Path:
    path = hook_path()
    if not path.exists():
        raise HookError(f"{path} does not exist")
    if not is_ours(path):
        raise HookError(f"{path} is not a git-camus hook; left as is")
    path.unlink()
    return path
