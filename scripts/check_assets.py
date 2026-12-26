"""Validate binary assets (magic bytes, SVG XML, size limits).

Every image/font tracked in the repository is validated so corrupted or
unexpected binaries fail static analysis. Size limits can be tuned with
``max_asset_bytes`` in ``.static-analysis.json``.
"""

from __future__ import annotations

import json
import pathlib
import sys

from defusedxml import ElementTree

_MAGIC: dict[str, tuple[bytes, ...]] = {
    ".png": (b"\x89PNG\r\n\x1a\n",),
    ".jpg": (b"\xff\xd8\xff",),
    ".jpeg": (b"\xff\xd8\xff",),
    ".gif": (b"GIF87a", b"GIF89a"),
    ".ico": (b"\x00\x00\x01\x00",),
    ".woff": (b"wOFF",),
    ".woff2": (b"wOF2",),
    ".ttf": (b"\x00\x01\x00\x00", b"true"),
    ".otf": (b"OTTO",),
}
_DEFAULT_MAX_BYTES = 16 * 1024 * 1024
_WEBP_HEADER_SIZE = 12


def _check_webp(data: bytes) -> bool:
    """Return True when data looks like a WebP container."""
    return (
        len(data) >= _WEBP_HEADER_SIZE
        and data[:4] == b"RIFF"
        and data[8:_WEBP_HEADER_SIZE] == b"WEBP"
    )


def _check_svg(path: pathlib.Path) -> str | None:
    """Validate SVG XML and return an error message on failure."""
    try:
        tree = ElementTree.parse(path)
    except (ElementTree.ParseError, OSError) as exc:
        return f"{path}: invalid SVG XML: {exc}"
    root = tree.getroot()
    if root is None:
        return f"{path}: invalid SVG XML: empty document"
    local_name = root.tag.rsplit("}", 1)[-1].lower()
    if local_name != "svg":
        return f"{path}: root element is not <svg>"
    return None


def _check_binary(path: pathlib.Path, data: bytes) -> str | None:
    """Validate binary magic bytes and return an error message on failure."""
    suffix = path.suffix.lower()
    if suffix == ".webp":
        return None if _check_webp(data) else f"{path}: invalid WebP header"
    magics = _MAGIC.get(suffix, ())
    if magics and not data.startswith(magics):
        return f"{path}: magic bytes do not match {suffix}"
    return None


def main() -> int:
    """Entry point: validate asset files passed as argv."""
    repo_root = pathlib.Path.cwd()
    max_bytes = _DEFAULT_MAX_BYTES
    config_path = repo_root / ".static-analysis.json"
    if config_path.is_file():
        config = json.loads(config_path.read_text(encoding="utf-8"))
        max_bytes = int(config.get("max_asset_bytes", _DEFAULT_MAX_BYTES))

    errors: list[str] = []
    for raw_path in sys.argv[1:]:
        path = pathlib.Path(raw_path)
        if not path.is_file():
            continue
        size = path.stat().st_size
        if size > max_bytes:
            errors.append(f"{path}: asset too large ({size} > {max_bytes} bytes)")
            continue
        if path.suffix.lower() == ".svg":
            error = _check_svg(path)
            if error:
                errors.append(error)
            continue
        error = _check_binary(path, path.read_bytes())
        if error:
            errors.append(error)

    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
