# pyright: basic
"""Unit tests for the Circuit Breaker static pre-check (Issue #177)."""

from __future__ import annotations

import shutil
import subprocess
from types import SimpleNamespace
from typing import Any

import pytest
from ame_ai_review_system import static_precheck

# `language: system` のフックがランナーに無いときの pre-commit 出力 (Issue #177 の実例)。
_GITLEAKS_MISSING = """\
gitleaks (secret scanner)........................................Failed
- hook id: gitleaks
- exit code: 1

Executable `gitleaks` not found
"""

_MYPY_FAILURE = """\
mypy.............................................................Failed
- hook id: mypy
- exit code: 1

tests/sample.py:3: error: Incompatible return value type
"""


def _result(returncode: int, output: str) -> SimpleNamespace:
    return SimpleNamespace(returncode=returncode, stdout=output, stderr="")


# --- output parsing ---------------------------------------------------------


def test_missing_executables_extracts_tool_name() -> None:
    assert static_precheck.missing_executables(_GITLEAKS_MISSING) == ("gitleaks",)


def test_missing_executables_dedupes_and_keeps_order() -> None:
    output = (
        "Executable `hadolint` not found\n"
        "Executable `hadolint` not found\n"
        "Executable `trivy` not found\n"
    )
    assert static_precheck.missing_executables(output) == ("hadolint", "trivy")


def test_missing_executables_empty_for_real_findings() -> None:
    assert static_precheck.missing_executables(_MYPY_FAILURE) == ()


def test_missing_hook_ids_maps_failure_to_hook() -> None:
    assert static_precheck.missing_hook_ids(_GITLEAKS_MISSING) == ("gitleaks",)


def test_missing_hook_ids_empty_for_real_findings() -> None:
    assert static_precheck.missing_hook_ids(_MYPY_FAILURE) == ()


# --- run_precheck -----------------------------------------------------------


def test_run_precheck_retries_with_skip_and_reports_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 不在ツールのフックだけを SKIP して再実行し、残りが通れば ok とする。
    commands: list[list[str]] = []
    skips: list[str] = []

    def _fake_run(cmd: list[str], **kwargs: Any) -> SimpleNamespace:
        commands.append(cmd)
        skips.append(str(kwargs.get("env", {}).get("SKIP", "")))
        if len(commands) == 1:
            return _result(1, _GITLEAKS_MISSING)
        return _result(0, "")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    result = static_precheck.run_precheck(["x.py"], "/repo")

    assert result.ok is True
    assert result.missing_tools == ("gitleaks",)
    assert result.skipped_hooks == ("gitleaks",)
    assert commands == [
        ["pre-commit", "run", "--files", "x.py"],
        ["pre-commit", "run", "--files", "x.py"],
    ]
    assert not skips[0]
    assert skips[1] == "gitleaks"


def test_run_precheck_reports_real_findings_after_skip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 環境要因を外した後に出た指摘は、従来どおり Circuit Breaker の失敗として扱う。
    commands: list[list[str]] = []

    def _fake_run(cmd: list[str], **_kw: Any) -> SimpleNamespace:
        commands.append(cmd)
        if len(commands) == 1:
            return _result(1, _GITLEAKS_MISSING)
        return _result(1, _MYPY_FAILURE)

    monkeypatch.setattr(subprocess, "run", _fake_run)
    result = static_precheck.run_precheck(["x.py"], "/repo")

    assert result.ok is False
    assert "Incompatible return value type" in result.detail
    assert result.missing_tools == ("gitleaks",)
    assert result.skipped_hooks == ("gitleaks",)


def test_run_precheck_fails_without_missing_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commands: list[list[str]] = []

    def _fake_run(cmd: list[str], **_kw: Any) -> SimpleNamespace:
        commands.append(cmd)
        return _result(1, _MYPY_FAILURE)

    monkeypatch.setattr(subprocess, "run", _fake_run)
    result = static_precheck.run_precheck(["x.py"], "/repo")

    assert result.ok is False
    assert result.missing_tools == ()
    # 環境要因ではないので再実行しない。
    assert len(commands) == 1


def test_run_precheck_treats_unparsable_missing_as_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # hook id が読めない不在報告はスキップ対象を作れないため、環境要因として続行する。
    commands: list[list[str]] = []

    def _fake_run(cmd: list[str], **_kw: Any) -> SimpleNamespace:
        commands.append(cmd)
        return _result(1, "Executable `gitleaks` not found\n")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    result = static_precheck.run_precheck(["x.py"], "/repo")

    assert result.ok is True
    assert result.missing_tools == ("gitleaks",)
    assert len(commands) == 1


def test_run_precheck_fails_when_real_failure_mixes_with_missing_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # hook id が無くても、不在以外の失敗兆候が混ざるなら環境要因と決めつけない。
    def _fake_run(_cmd: list[str], **_kw: Any) -> SimpleNamespace:
        return _result(
            1,
            "Executable `gitleaks` not found\ntests/sample.py:3: error: boom\n",
        )

    monkeypatch.setattr(subprocess, "run", _fake_run)
    result = static_precheck.run_precheck(["x.py"], "/repo")

    assert result.ok is False
    assert "boom" in result.detail


def test_run_precheck_tolerates_metadata_lines_in_missing_block(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # pre-commit が `- duration:` 等のメタ行を増やしても、不在ブロックは環境要因のまま。
    output = (
        "gitleaks (secret scanner)........................................Failed\n"
        "- hook id: gitleaks\n"
        "- exit code: 1\n"
        "- duration: 0.05s\n"
        "\n"
        "Executable `gitleaks` not found\n"
    )

    def _fake_run(_cmd: list[str], **_kw: Any) -> SimpleNamespace:
        return _result(1, output)

    monkeypatch.setattr(subprocess, "run", _fake_run)
    result = static_precheck.run_precheck(["x.py"], "/repo")

    assert result.ok is True
    assert result.missing_tools == ("gitleaks",)


def test_run_precheck_reports_missing_pre_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # pre-commit 本体の不在も、何も検査していないのに合格扱いにしない。
    def _no_which(_name: str) -> None:
        return None

    monkeypatch.setattr(shutil, "which", _no_which)
    result = static_precheck.run_precheck(["x.py"], "/repo")

    assert result.ok is True
    assert result.missing_tools == ("pre-commit",)


# --- exit codes -------------------------------------------------------------


def test_main_passes_when_no_missing_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        static_precheck,
        "run_precheck",
        lambda *_a: static_precheck.PrecheckResult(ok=True),
    )
    assert static_precheck.main(["--files", "x.py"]) == 0


def test_main_fails_on_findings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        static_precheck,
        "run_precheck",
        lambda *_a: static_precheck.PrecheckResult(ok=False, detail="mypy: boom"),
    )
    assert static_precheck.main(["--files", "x.py"]) == 1


def test_main_reports_environment_exit_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 0 (合格) とも 1 (指摘あり) とも区別できる終了コードを返す。
    monkeypatch.setattr(
        static_precheck,
        "run_precheck",
        lambda *_a: static_precheck.PrecheckResult(
            ok=True,
            detail=_GITLEAKS_MISSING,
            missing_tools=("gitleaks",),
            skipped_hooks=("gitleaks",),
        ),
    )
    code = static_precheck.main(["--files", "x.py"])
    assert code == static_precheck.ENV_MISSING_EXIT_CODE
    assert code == 2
