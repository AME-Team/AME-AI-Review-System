"""Run gitleaks over repository files passed by pre-commit.

Only the files selected by pre-commit (tracked files in CI, staged files locally)
are scanned, so installed dependencies and build caches are never scanned.
"""

from __future__ import annotations

import pathlib
import shutil
import subprocess
import sys
import tempfile

_SKIP_NAMES = frozenset({"package-lock.json", "uv.lock", "Cargo.lock"})


def main() -> int:
    """Scan the given files with gitleaks in a temporary directory."""
    files = [raw for raw in sys.argv[1:] if pathlib.Path(raw).is_file()]
    if not files:
        return 0
    with tempfile.TemporaryDirectory(prefix="ame-gitleaks-") as temp_dir:
        root = pathlib.Path(temp_dir)
        for raw in files:
            source = pathlib.Path(raw)
            if source.name in _SKIP_NAMES:
                continue
            destination = root / raw
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
        result = subprocess.run(
            [
                "gitleaks",
                "detect",
                "--source",
                str(root),
                "--no-git",
                "--redact",
                "--exit-code",
                "1",
                "--config",
                ".gitleaks.toml",
            ],
            check=False,
        )
        return result.returncode


if __name__ == "__main__":
    sys.exit(main())
