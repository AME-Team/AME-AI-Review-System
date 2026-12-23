"""Validate package manifests and lockfiles across supported ecosystems.

Checks package.json / package-lock.json, pyproject.toml, uv.lock, Cargo.toml,
Cargo.lock and systemd unit files. Fails on missing required metadata, stale
lockfile metadata, or malformed manifests.
"""

from __future__ import annotations

import configparser
import json
import pathlib
import sys
import tomllib
from typing import Any, cast


def _load_json(path: pathlib.Path) -> Any:
    """Load a JSON file."""
    return json.loads(path.read_text(encoding="utf-8"))


def _check_package_json(root: pathlib.Path) -> list[str]:
    """Validate package.json and package-lock.json."""
    errors: list[str] = []
    pkg_path = root / "package.json"
    if not pkg_path.is_file():
        return errors
    pkg_raw = _load_json(pkg_path)
    if not isinstance(pkg_raw, dict):
        return ["package.json: root must be an object"]
    pkg = cast("dict[str, Any]", pkg_raw)
    deps: dict[str, Any] = {}
    for section in (
        "dependencies",
        "devDependencies",
        "optionalDependencies",
        "peerDependencies",
    ):
        section_deps = pkg.get(section)
        if isinstance(section_deps, dict):
            deps.update(cast("dict[str, Any]", section_deps))
    for name, version in deps.items():
        if not isinstance(version, str) or version.strip() in {"*", "latest", ""}:
            errors.append(
                f"package.json: dependency {name} has non-pinned version {version!r}"
            )
    lock_path = root / "package-lock.json"
    if lock_path.is_file():
        lock_raw = _load_json(lock_path)
        if not isinstance(lock_raw, dict):
            errors.append("package-lock.json: root must be an object")
        else:
            lock = cast("dict[str, Any]", lock_raw)
            lock_version = lock.get("lockfileVersion")
            min_lockfile_version = 2
            if not isinstance(lock_version, int) or lock_version < min_lockfile_version:
                errors.append(
                    f"package-lock.json: lockfileVersion must be >= 2, got {lock_version!r}"
                )
            packages = lock.get("packages")
            if not isinstance(packages, dict):
                errors.append("package-lock.json: missing packages map")
            pkg_name = pkg.get("name")
            if isinstance(pkg_name, str) and pkg_name and isinstance(packages, dict):
                root_pkg = cast("dict[str, Any]", packages).get("")
                if isinstance(root_pkg, dict):
                    root_pkg_dict = cast("dict[str, Any]", root_pkg)
                    if root_pkg_dict.get("name") not in {pkg_name, None}:
                        errors.append(
                            "package-lock.json: root package name does not match package.json"
                        )
    return errors


def _check_pyproject(root: pathlib.Path) -> list[str]:
    """Validate pyproject.toml and uv.lock."""
    errors: list[str] = []
    pyproject_path = root / "pyproject.toml"
    if not pyproject_path.is_file():
        return errors
    data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    project = data.get("project")
    if isinstance(project, dict):
        project_dict = cast("dict[str, Any]", project)
        if not project_dict.get("name"):
            errors.append("pyproject.toml: [project].name is required")
        dynamic = project_dict.get("dynamic", [])
        if not project_dict.get("version") and (
            not isinstance(dynamic, list) or "version" not in dynamic
        ):
            errors.append(
                "pyproject.toml: [project].version or dynamic version is required"
            )
    build_system = data.get("build-system")
    if isinstance(build_system, dict):
        build_dict = cast("dict[str, Any]", build_system)
        if not build_dict.get("requires") or not build_dict.get("build-backend"):
            errors.append(
                "pyproject.toml: [build-system] requires requires and build-backend"
            )
    uv_lock_path = root / "uv.lock"
    if uv_lock_path.is_file():
        lock_data = tomllib.loads(uv_lock_path.read_text(encoding="utf-8"))
        if "version" not in lock_data or "package" not in lock_data:
            errors.append("uv.lock: missing version or package entries")
    return errors


def _check_cargo(root: pathlib.Path) -> list[str]:
    """Validate Cargo.toml and Cargo.lock."""
    errors: list[str] = []
    cargo_path = root / "Cargo.toml"
    if not cargo_path.is_file():
        return errors
    data = tomllib.loads(cargo_path.read_text(encoding="utf-8"))
    if "package" not in data and "workspace" not in data:
        errors.append("Cargo.toml: [package] or [workspace] is required")
    lock_path = root / "Cargo.lock"
    if not lock_path.is_file():
        errors.append("Cargo.toml exists but Cargo.lock is missing")
    else:
        lock_data = tomllib.loads(lock_path.read_text(encoding="utf-8"))
        if lock_data.get("version") not in {3, 4}:
            errors.append(
                f"Cargo.lock: unsupported lock version {lock_data.get('version')!r}"
            )
    if not (root / "deny.toml").is_file():
        errors.append("Cargo.toml exists but deny.toml is missing")
    return errors


def _check_systemd_units(root: pathlib.Path) -> list[str]:
    """Validate tracked systemd .service unit files."""
    errors: list[str] = []
    for unit in sorted(root.rglob("*.service")):
        if any(part in {".git", "node_modules", ".venv"} for part in unit.parts):
            continue
        parser = configparser.ConfigParser(interpolation=None, strict=False)
        try:
            parser.read(unit, encoding="utf-8")
        except configparser.Error as exc:
            errors.append(f"{unit}: invalid INI syntax: {exc}")
            continue
        if "Service" not in parser or not parser["Service"].get("ExecStart"):
            errors.append(f"{unit}: [Service].ExecStart is required")
    return errors


def main() -> int:
    """Entry point: validate manifests in the repository root."""
    root = pathlib.Path.cwd()
    errors: list[str] = []
    errors.extend(_check_package_json(root))
    errors.extend(_check_pyproject(root))
    errors.extend(_check_cargo(root))
    errors.extend(_check_systemd_units(root))
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
