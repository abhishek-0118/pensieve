"""Optional git integration for targeted re-index after checkout/revert."""

from __future__ import annotations

import subprocess
from pathlib import Path


def _run_git(cwd: Path, *args: str) -> tuple[int, str, str]:
    try:
        p = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=120,
        )
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return -1, "", str(e)


def git_head(cwd: Path) -> str | None:
    code, out, _ = _run_git(cwd, "rev-parse", "HEAD")
    return out if code == 0 and out else None


def git_ls_files(cwd: Path) -> list[Path]:
    code, out, _ = _run_git(cwd, "ls-files")
    if code != 0 or not out:
        return []
    root = cwd.resolve()
    paths: list[Path] = []
    for line in out.splitlines():
        line = line.strip()
        if line:
            paths.append(root / line)
    return paths


def git_diff_name_only(cwd: Path, old_ref: str, new_ref: str = "HEAD") -> list[Path]:
    code, out, _ = _run_git(cwd, "diff", "--name-only", old_ref, new_ref)
    if code != 0:
        return []
    root = cwd.resolve()
    paths: list[Path] = []
    for line in out.splitlines():
        line = line.strip()
        if line:
            paths.append(root / line)
    return paths
