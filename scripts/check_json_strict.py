"""Strict JSON validation: duplicate keys, NaN/Infinity, BOM, trailing data.

Pre-commit's check-json only validates syntax; this hook additionally rejects
duplicate object keys and non-standard numeric constants.
"""

from __future__ import annotations

import json
import pathlib
import sys
from typing import Any


def _reject_constant(value: str) -> Any:
    """Reject non-standard JSON constants such as NaN and Infinity."""
    msg = f"non-standard JSON constant: {value}"
    raise ValueError(msg)


def _reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Build a dict while rejecting duplicate keys."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            msg = f"duplicate key: {key}"
            raise ValueError(msg)
        result[key] = value
    return result


def check_file(raw_path: str) -> list[str]:
    """Validate one JSON file and return error messages."""
    path = pathlib.Path(raw_path)
    errors: list[str] = []
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return [f"{path}: cannot read: {exc}"]
    if raw.startswith(b"\xef\xbb\xbf"):
        errors.append(f"{path}: UTF-8 BOM is not allowed")
        raw = raw[3:]
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        return [*errors, f"{path}: invalid UTF-8: {exc}"]
    try:
        json.loads(
            text,
            object_pairs_hook=_reject_duplicates,
            parse_constant=_reject_constant,
        )
    except (json.JSONDecodeError, ValueError) as exc:
        errors.append(f"{path}: {exc}")
    return errors


def main() -> int:
    """Entry point: validate JSON files passed as argv."""
    errors: list[str] = []
    for raw_path in sys.argv[1:]:
        errors.extend(check_file(raw_path))
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
