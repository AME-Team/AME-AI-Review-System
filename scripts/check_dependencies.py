"""Run dependency vulnerability and consistency audits for every ecosystem present.

Python: pip-audit against uv.lock export / requirements files.
Node:    npm audit (any severity, including info) and npm ls --all.
Rust:    cargo audit, cargo deny check, cargo metadata --locked.
"""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys
import tempfile
from typing import Any, cast


def _run(cmd: list[str], cwd: pathlib.Path) -> subprocess.CompletedProcess[str]:
    """Run a command capturing text output."""
    return subprocess.run(cmd, cwd=cwd, check=False, capture_output=True, text=True)


def _tail(text: str, lines: int = 12) -> str:
    """Return the last few lines of text."""
    return "\n".join(text.strip().splitlines()[-lines:])


def _audit_python(root: pathlib.Path) -> list[str]:
    """Audit Python dependencies with pip-audit."""
    errors: list[str] = []
    pyproject = root / "pyproject.toml"
    uv_lock = root / "uv.lock"
    requirements = [
        p
        for p in (root / "requirements-dev.txt", root / "requirements.txt")
        if p.is_file()
    ]
    if not pyproject.is_file() and not requirements:
        return errors
    targets: list[pathlib.Path] = []
    temp_path: pathlib.Path | None = None
    if uv_lock.is_file():
        temp_path = (
            pathlib.Path(tempfile.gettempdir()) / "ame-pip-audit-requirements.txt"
        )
        export = _run(
            [
                "uv",
                "export",
                "--frozen",
                "--no-hashes",
                "--no-emit-project",
                "--all-groups",
                "--output-file",
                str(temp_path),
            ],
            root,
        )
        if export.returncode != 0:
            return [
                f"python: uv export failed:\n{_tail(export.stderr or export.stdout)}"
            ]
        targets = [temp_path]
    elif requirements:
        targets = requirements
    elif pyproject.is_file():
        temp_path = (
            pathlib.Path(tempfile.gettempdir()) / "ame-pip-audit-requirements.txt"
        )
        compile_result = _run(
            [
                "uv",
                "pip",
                "compile",
                "pyproject.toml",
                "--all-extras",
                "-o",
                str(temp_path),
            ],
            root,
        )
        if compile_result.returncode != 0:
            return [
                f"python: uv pip compile failed:\n{_tail(compile_result.stderr or compile_result.stdout)}"
            ]
        targets = [temp_path]

    for target in targets:
        audit = _run(["pip-audit", "-r", str(target), "--strict"], root)
        if audit.returncode != 0:
            errors.append(
                f"python: pip-audit failed for {target}:\n{_tail(audit.stdout + audit.stderr)}"
            )
    return errors


def _audit_node(root: pathlib.Path) -> list[str]:
    """Audit Node dependencies with npm audit and npm ls."""
    errors: list[str] = []
    if not (root / "package.json").is_file():
        return errors
    if (root / "package-lock.json").is_file():
        audit = _run(["npm", "audit", "--json"], root)
        try:
            payload: dict[str, Any] = json.loads(audit.stdout)
        except json.JSONDecodeError:
            errors.append(
                f"node: npm audit produced invalid JSON:\n{_tail(audit.stderr or audit.stdout)}"
            )
        else:
            metadata_raw = payload.get("metadata")
            metadata = (
                cast("dict[str, Any]", metadata_raw)
                if isinstance(metadata_raw, dict)
                else {}
            )
            vulnerabilities = metadata.get("vulnerabilities")
            if isinstance(vulnerabilities, dict):
                vuln_map = cast("dict[str, Any]", vulnerabilities)
                total = sum(
                    value
                    for key, value in vuln_map.items()
                    if key != "total" and isinstance(value, int)
                )
                reported_total = vuln_map.get("total", 0)
                if total > 0 or (
                    isinstance(reported_total, int) and reported_total > 0
                ):
                    errors.append(
                        f"node: npm audit found vulnerabilities: {json.dumps(vuln_map, sort_keys=True)}"
                    )
            elif audit.returncode != 0:
                errors.append(
                    f"node: npm audit failed:\n{_tail(audit.stderr or audit.stdout)}"
                )
        ls_result = _run(["npm", "ls", "--all", "--json"], root)
        if ls_result.returncode != 0:
            errors.append(
                f"node: npm ls --all failed (run npm ci?):\n{_tail(ls_result.stderr or ls_result.stdout)}"
            )
    return errors


def _audit_rust(root: pathlib.Path) -> list[str]:
    """Audit Rust dependencies with cargo audit/deny and metadata."""
    errors: list[str] = []
    if not (root / "Cargo.toml").is_file():
        return errors
    metadata = _run(["cargo", "metadata", "--locked", "--format-version", "1"], root)
    if metadata.returncode != 0:
        errors.append(
            f"rust: cargo metadata --locked failed:\n{_tail(metadata.stderr or metadata.stdout)}"
        )
    audit = _run(["cargo", "audit"], root)
    if audit.returncode != 0:
        errors.append(
            f"rust: cargo audit failed:\n{_tail(audit.stdout + audit.stderr)}"
        )
    if (root / "deny.toml").is_file():
        deny = _run(["cargo", "deny", "check"], root)
        if deny.returncode != 0:
            errors.append(
                f"rust: cargo deny check failed:\n{_tail(deny.stdout + deny.stderr)}"
            )
    else:
        errors.append("rust: deny.toml is missing")
    return errors


def main() -> int:
    """Entry point: audit dependencies for all ecosystems in the repository."""
    root = pathlib.Path.cwd()
    errors: list[str] = []
    errors.extend(_audit_python(root))
    errors.extend(_audit_node(root))
    errors.extend(_audit_rust(root))
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
