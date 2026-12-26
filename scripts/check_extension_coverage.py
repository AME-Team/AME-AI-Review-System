"""Verify that every tracked file type has configured static-analysis coverage.

Reads ``.static-analysis.json`` from the repository root. Every extension (or
extensionless filename) present in ``git ls-files`` must have a non-empty list
of analyzer hook ids, and every referenced hook id must exist in
``.pre-commit-config.yaml``. Fails when an uncovered file type appears.
"""

from __future__ import annotations

import json
import pathlib
import re
import subprocess
import sys

_CONFIG_NAME = ".static-analysis.json"
_PRECOMMIT_NAME = ".pre-commit-config.yaml"
_HOOK_ID_RE = re.compile(r"^\s*-\s+id:\s*([A-Za-z0-9_.-]+)\s*$")
_SPECIAL_FILE_NAMES = frozenset({
    "Makefile",
    "Dockerfile",
    "Containerfile",
    "Justfile",
    "LICENSE",
    "README",
    "CHANGELOG",
    "AUTHORS",
    "NOTICE",
    "CODEOWNERS",
})


def _tracked_files(repo_root: pathlib.Path) -> list[str]:
    """Return tracked file paths relative to repo_root."""
    result = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=repo_root,
        check=True,
        capture_output=True,
    )
    entries = result.stdout.decode("utf-8", errors="replace").split("\0")
    return [entry for entry in entries if entry]


def _file_key(relative_path: str) -> str:
    """Return the coverage key for a tracked path (lowercase suffix or filename)."""
    path = pathlib.PurePosixPath(relative_path)
    suffix = path.suffix.lower()
    return suffix or path.name


def _configured_hooks(repo_root: pathlib.Path) -> set[str]:
    """Return hook ids defined in .pre-commit-config.yaml."""
    config_path = repo_root / _PRECOMMIT_NAME
    if not config_path.is_file():
        return set()
    hooks: set[str] = set()
    for line in config_path.read_text(encoding="utf-8").splitlines():
        match = _HOOK_ID_RE.match(line)
        if match:
            hooks.add(match.group(1))
    return hooks


def main() -> int:
    """Entry point: validate coverage of all tracked file types."""
    repo_root = pathlib.Path.cwd()
    config_path = repo_root / _CONFIG_NAME
    if not config_path.is_file():
        print(f"{_CONFIG_NAME} not found in {repo_root}", file=sys.stderr)
        return 1

    config = json.loads(config_path.read_text(encoding="utf-8"))
    extensions: dict[str, list[str]] = config.get("extensions", {})
    filenames: dict[str, list[str]] = config.get("filenames", {})
    configured_hooks = _configured_hooks(repo_root)

    files = _tracked_files(repo_root)
    missing: dict[str, list[str]] = {}
    referenced_hooks: set[str] = set()
    for hook_ids in extensions.values():
        referenced_hooks.update(hook_ids)
    for hook_ids in filenames.values():
        referenced_hooks.update(hook_ids)

    for relative_path in files:
        key = _file_key(relative_path)
        if key in filenames:
            hook_ids = filenames[key]
        elif key in extensions:
            hook_ids = extensions[key]
        else:
            missing.setdefault(key, []).append(relative_path)
            continue
        if not hook_ids:
            missing.setdefault(f"{key} (no analyzer configured)", []).append(
                relative_path
            )

    errors: list[str] = []
    for key, paths in sorted(missing.items()):
        sample = ", ".join(paths[:5])
        errors.append(f"uncovered file type {key}: {sample}")
    errors.extend(
        f"configured hook id not found in {_PRECOMMIT_NAME}: {hook_id}"
        for hook_id in sorted(referenced_hooks)
        if hook_id not in configured_hooks
    )

    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        print(
            "Add static-analysis coverage for these file types or hooks.",
            file=sys.stderr,
        )
        return 1

    print(f"extension coverage OK ({len(files)} files, {len(extensions)} extensions)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
