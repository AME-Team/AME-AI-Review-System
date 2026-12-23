"""Prohibit error-suppression directives in source and config files.

The checker is language-aware: it only looks for directives that are valid
comments in each file type, so documentation that quotes a directive as an
example is not flagged. Exits with code 1 when any directive is found.
"""

from __future__ import annotations

import pathlib
import re
import sys

_CODE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    # Python
    ("# type: ignore", re.compile(r"#\s*type:\s*ignore")),
    ("# noqa", re.compile(r"#\s*noqa")),
    ("# pylint: disable", re.compile(r"#\s*pylint:\s*disable")),
    ("# mypy: directive", re.compile(r"#\s*mypy:\s*\w")),
    ("# pyright: directive", re.compile(r"#\s*pyright:\s*\w")),
    ("# ruff: noqa", re.compile(r"#\s*ruff:\s*noqa")),
    ("# flake8: noqa", re.compile(r"#\s*flake8:\s*noqa")),
    ("# nosec", re.compile(r"#\s*nosec\b")),
    ("# bandit: skip", re.compile(r"#\s*bandit:\s*(?:skip|disable)")),
    ("# fmt: off/skip", re.compile(r"#\s*fmt:\s*(?:off|skip)")),
    ("# isort: skip", re.compile(r"#\s*isort:\s*skip")),
    ("# pragma: no cover/mutate", re.compile(r"#\s*pragma:\s*no\s+(?:cover|mutate)")),
    ("# noinspection", re.compile(r"#\s*noinspection\b")),
    ("# codespell:ignore", re.compile(r"#\s*codespell:\s*ignore")),
    ("# vulture: ignore", re.compile(r"#\s*vulture:\s*ignore")),
    # JavaScript / TypeScript
    ("@ts-ignore", re.compile(r"//\s*@ts-ignore")),
    ("@ts-nocheck", re.compile(r"//\s*@ts-nocheck")),
    ("@ts-expect-error", re.compile(r"//\s*@ts-expect-error")),
    ("eslint-disable", re.compile(r"(?://|/\*)\s*eslint-disable")),
    ("prettier-ignore", re.compile(r"(?://|/\*)\s*prettier-ignore")),
    ("biome-ignore", re.compile(r"(?://|/\*)\s*biome-ignore")),
    ("oxlint-disable", re.compile(r"(?://|/\*)\s*oxlint-disable")),
    ("istanbul ignore", re.compile(r"(?://|/\*)\s*istanbul\s+ignore")),
    ("c8 ignore", re.compile(r"(?://|/\*)\s*c8\s+ignore")),
    ("v8 ignore", re.compile(r"(?://|/\*)\s*v8\s+ignore")),
    ("@vite-ignore", re.compile(r"(?://|/\*)\s*@vite-ignore")),
    # Rust
    ("#[allow(...)]", re.compile(r"#!?\[\s*allow\s*\(")),
    ("#[expect(...)]", re.compile(r"#!?\[\s*expect\s*\(")),
    ("// nolint", re.compile(r"//\s*nolint")),
    # Shell / SQL
    ("# shellcheck disable", re.compile(r"#\s*shellcheck\s+disable")),
    ("-- noqa", re.compile(r"--\s*noqa")),
    ("/* noqa */", re.compile(r"/\*\s*noqa\s*\*/")),
    # CSS
    ("stylelint-disable", re.compile(r"/\*\s*stylelint-disable")),
    # Generic inline directives
    ("nosemgrep", re.compile(r"nosemgrep\b")),
    ("semgrep-ignore", re.compile(r"semgrep-ignore\b")),
    ("gitleaks:allow", re.compile(r"gitleaks:\s*(?:allow|ignore)")),
    ("trivy:ignore", re.compile(r"trivy:\s*ignore")),
    ("hadolint ignore", re.compile(r"hadolint\s+ignore")),
    ("checkov:skip", re.compile(r"checkov:skip")),
    ("pragma: whitelist secret", re.compile(r"pragma:\s*whitelist\s+secret")),
    ("pre-commit: skip", re.compile(r"pre-commit:\s*skip")),
)

_MARKDOWN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "<!-- markdownlint-disable -->",
        re.compile(r"^\s*<!--\s*markdownlint-(?:disable|configure-file)"),
    ),
    ("<!-- textlint-disable -->", re.compile(r"^\s*<!--\s*textlint-disable")),
    ("<!-- prettier-ignore -->", re.compile(r"^\s*<!--\s*prettier-ignore")),
    ("<!-- eslint-disable -->", re.compile(r"^\s*<!--\s*eslint-disable")),
    (
        "<!-- ts-ignore -->",
        re.compile(r"^\s*<!--\s*@?ts-(?:ignore|nocheck|expect-error)"),
    ),
)

_CONFIG_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("yamllint disable", re.compile(r"#\s*yamllint\s+disable")),
    ("textlint-disable", re.compile(r"#\s*textlint-disable")),
    ("prettier-ignore", re.compile(r"#\s*prettier-ignore")),
    ("editorconfig-checker-disable", re.compile(r"#\s*editorconfig-checker-disable")),
    ("codespell:ignore", re.compile(r"#\s*codespell:\s*ignore")),
    ("gitleaks allow", re.compile(r"#\s*gitleaks:\s*(?:allow|ignore)")),
    ("nosemgrep", re.compile(r"#\s*nosemgrep\b")),
    ("trivy:ignore", re.compile(r"#\s*trivy:\s*ignore")),
    ("hadolint ignore", re.compile(r"#\s*hadolint\s+ignore")),
    ("secretlint-disable", re.compile(r"#\s*secretlint-disable")),
    ("pre-commit: skip", re.compile(r"#?\s*pre-commit:\s*skip")),
)

_CODE_SUFFIXES = frozenset({
    ".py",
    ".pyi",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".vue",
    ".rs",
    ".sh",
    ".bash",
    ".zsh",
    ".sql",
    ".css",
    ".scss",
    ".html",
    ".htm",
    ".bat",
    ".cmd",
    ".ps1",
})
_MARKDOWN_SUFFIXES = frozenset({".md", ".mdx", ".markdown"})
_CONFIG_SUFFIXES = frozenset({
    ".yml",
    ".yaml",
    ".toml",
    ".json",
    ".jsonc",
    ".rc",
    ".cfg",
    ".ini",
    ".conf",
    ".txt",
})
_SPECIAL_NAMES = frozenset({
    "Dockerfile",
    "Containerfile",
    "Makefile",
    "Justfile",
    ".editorconfig",
    ".gitignore",
    ".gitattributes",
    ".dockerignore",
    ".prettierignore",
    ".markdownlintignore",
    ".semgrepignore",
    ".shellcheckrc",
    ".yamllint",
    ".textlintrc",
})
_SKIP_NAMES = frozenset({
    "package-lock.json",
    "Cargo.lock",
    "uv.lock",
    "pnpm-lock.yaml",
})
_SELF_NAME = "check_suppression_comments.py"


def _patterns_for(path: pathlib.Path) -> tuple[tuple[str, re.Pattern[str]], ...] | None:
    """Return the directive patterns that apply to path, or None to skip it."""
    if path.name == _SELF_NAME or path.name in _SKIP_NAMES:
        return None
    suffix = path.suffix.lower()
    if suffix in _MARKDOWN_SUFFIXES:
        return _MARKDOWN_PATTERNS
    if suffix in _CODE_SUFFIXES:
        return _CODE_PATTERNS
    if suffix in _CONFIG_SUFFIXES or path.name in _SPECIAL_NAMES:
        return _CONFIG_PATTERNS
    return None


def check_file(path: str) -> list[str]:
    """Return a list of violation strings (file:line: label) for suppression comments."""
    file_path = pathlib.Path(path)
    patterns = _patterns_for(file_path)
    if patterns is None:
        return []
    violations: list[str] = []
    in_code_fence = False
    is_markdown = file_path.suffix.lower() in _MARKDOWN_SUFFIXES
    try:
        with file_path.open(encoding="utf-8", errors="replace") as fh:
            for lineno, line in enumerate(fh, 1):
                if is_markdown and line.lstrip().startswith(("```", "~~~")):
                    in_code_fence = not in_code_fence
                    continue
                if is_markdown and in_code_fence:
                    continue
                for label, pattern in patterns:
                    if pattern.search(line):
                        violations.append(f"{path}:{lineno}: {label}")
    except OSError:
        return []
    return violations


def main() -> int:
    """Entry point: scan files given as argv and exit 1 if any violations are found."""
    files = sys.argv[1:]
    if not files:
        return 0

    all_violations: list[str] = []
    for path in files:
        all_violations.extend(check_file(path))

    if all_violations:
        for violation in all_violations:
            print(violation, file=sys.stderr)
        print(
            "\nError-suppression directives are prohibited. Fix the underlying issue instead.",
            file=sys.stderr,
        )
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
