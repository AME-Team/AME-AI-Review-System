# 超厳格な静的解析

本リポジトリでは、静的解析で可能なものをすべて機械的に検査します。対象は全拡張子です。pre-commit と PR 時 CI の両方で同じ検査を実施します。

## 検査項目

- 抑制コメント検出: `scripts/check_suppression_comments.py`
  を使う。言語別のコメント構文を理解する。`# noqa` / `# type: ignore` / `@ts-ignore`
  等を検出したら失敗する。`#[allow(...)]` / `<!-- markdownlint-disable -->` 等も検出する。
- 拡張子カバレッジ: `scripts/check_extension_coverage.py` を使う。`git ls-files` の全拡張子が
  `.static-analysis.json` で検査フックへ対応付いていることを検証する。
- JSON 厳格検査: `scripts/check_json_strict.py` を使う。重複キー、NaN/Infinity、BOM を拒否する。
- 資産検証: `scripts/check_assets.py`
  を使う。PNG/JPEG/GIF/WebP/ICO/WOFF/WOFF2/TTF/OTF のマジックバイトを検証する。SVG は XML とサイズ上限も検証する。
- マニフェスト検証: `scripts/check_package_manifests.py` を使う。package.json / package-lock.json /
  pyproject.toml を検証する。uv.lock / Cargo.toml / Cargo.lock / systemd unit も検証する。
- 依存関係監査: `scripts/check_dependencies.py` を使う。pip-audit と npm
  audit（info を含む全 severity）を実行する。あわせて `npm ls --all` と cargo audit / cargo deny /
  `cargo metadata --locked` も実行する。
- 言語別検査: ruff（ALL + preview）/ ruff format / mypy strict / pyright strict を実行する。bandit /
  semgrep / eslint / tsc / prettier / stylelint も実行する。markdownlint-cli2 / textlint / yamllint
  / actionlint / shellcheck / shfmt も対象である。taplo / hadolint / codespell /
  gitleaks も対象である。
- 汎用衛生検査: pre-commit-hooks と `scripts/precommit_hygiene.py`
  を使う。改行、末尾改行、衝突マーカー、大容量ファイル、秘密鍵を検査する。

## ローカル実行

```bash
uv venv .venv --python 3.12
uv pip install -r requirements-dev.txt
UV_TOOL_BIN_DIR="$HOME/.local/bin" uv tool install semgrep==1.190.0
npm ci
```

`shfmt` / `taplo` / `hadolint`
は別途インストールし、PATH に置きます。その後、次のコマンドで全ファイルを検査できます。

```bash
pre-commit run --all-files
```

## CI

`.github/workflows/ci.yml` が PR と main push で `pre-commit run --all-files`
を実行します。他リポジトリは `.github/workflows/static-analysis.yml`
を再利用可能ワークフローとして呼び出せます。

## 抑制コメントの扱い

エラー抑制コメントは禁止します。ツール側の誤検出はコメントで抑制しません。設定ファイルまたはコードの根本原因を修正して対応します。`scripts/check_suppression_comments.py`
自体と `.bandit.yaml` のルール除外は、検査ツールの定義ファイルとして例外的に扱います。
