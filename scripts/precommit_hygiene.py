"""Offline, dependency-free repository hygiene checks for pre-commit.

pre-commit はステージ済みファイルのパスを argv で渡す。言語別 linter が拾わない
横断ポリシーを、サードパーティ依存もネットワークも使わず検査する（オフライン環境
制約に合わせる）:

- 改行コード方針: ``*.bat`` / ``*.ps1`` / ``*.cmd`` は CRLF 必須（Windows ランチャ）。
  それ以外のテキストは LF のみ（CR を含めてはならない）。
- マージ衝突マーカー（``<<<<<<<`` / ``>>>>>>>``）を含めない。
- テキストファイルは必ず末尾改行で終わる。
- ソースとして巨大すぎるテキストファイル（既定 5MiB 超）を弾く（誤コミット検出）。

違反があれば該当パスを出力して非ゼロ終了する。ファイルは書き換えない（報告のみ）。
バイナリ（NUL バイトを含む）と既知のバイナリ拡張子はテキスト検査の対象外。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

# CRLF を必須とする拡張子（Windows 用ランチャ）。
CRLF_SUFFIXES = frozenset({".bat", ".ps1", ".cmd"})

# テキスト検査を行わないバイナリ拡張子。
BINARY_SUFFIXES = frozenset(
    {
        ".zip",
        ".wasm",
        ".db",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".ico",
        ".woff",
        ".woff2",
        ".ttf",
        ".pdf",
        ".xlsx",
        ".xls",
    },
)

# テキストソースの最大バイト数（これを超えたら誤コミットを疑い失敗させる）。
MAX_TEXT_BYTES = 5 * 1024 * 1024

# マージ衝突マーカー（行頭一致）。``=======`` は Markdown 等で多用され誤検出するため見ない。
_CONFLICT_RE = re.compile(rb"^(<{7}|>{7})", re.MULTILINE)

# 「\r を伴わない \n（孤立 LF）」と「\n を伴わない \r（孤立 CR）」。
_LONE_LF_RE = re.compile(rb"(?<!\r)\n")
_LONE_CR_RE = re.compile(rb"\r(?!\n)")


def _check(path: Path) -> list[str]:
    """Return a list of human-readable violations for one file (empty if clean)."""
    problems: list[str] = []
    suffix = path.suffix.lower()
    if suffix in BINARY_SUFFIXES:
        return problems
    try:
        data = path.read_bytes()
    except OSError as exc:
        return [f"{path}: 読み込み失敗 ({exc})"]
    if not data:
        return problems  # 空ファイルは検査対象外。
    if b"\x00" in data:
        return problems  # NUL を含む＝バイナリとみなしスキップ。

    if len(data) > MAX_TEXT_BYTES:
        size_mib = len(data) / (1024 * 1024)
        problems.append(
            f"{path}: テキストとしては巨大 ({size_mib:.1f} MiB > "
            f"{MAX_TEXT_BYTES // (1024 * 1024)} MiB)。誤コミットの疑い。",
        )

    if _CONFLICT_RE.search(data):
        problems.append(f"{path}: マージ衝突マーカーが残っている。")

    if suffix in CRLF_SUFFIXES:
        if _LONE_LF_RE.search(data) or _LONE_CR_RE.search(data):
            problems.append(
                f"{path}: CRLF 必須（{suffix}）だが CRLF 以外の改行を含む。",
            )
        if not data.endswith(b"\r\n"):
            problems.append(f"{path}: CRLF 必須だが末尾が CRLF 改行で終わっていない。")
    else:
        if b"\r" in data:
            problems.append(f"{path}: LF のみ許可だが CR を含む（CRLF/CR を混在）。")
        if not data.endswith(b"\n"):
            problems.append(f"{path}: 末尾改行が無い。")

    return problems


def main(argv: list[str]) -> int:
    """Check each path passed by pre-commit; exit non-zero on any violation."""
    problems: list[str] = []
    for arg in argv:
        path = Path(arg)
        if not path.is_file():
            continue
        problems.extend(_check(path))
    if problems:
        print("リポジトリ衛生チェックに失敗しました:")
        for line in problems:
            print(f"  - {line}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
