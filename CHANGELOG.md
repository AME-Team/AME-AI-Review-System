# Changelog

## 1.1.0

### Added

- 超厳格な静的解析キットを追加した
- 抑制コメント検出、拡張子カバレッジ検証、JSON 厳格検証、資産検証、マニフェスト検証を追加した
- 依存関係監査（pip-audit / npm audit / cargo audit+deny）を追加した
- pre-commit に bandit / shfmt / taplo / hadolint と上記のカスタムフックを追加した
- PR 時 CI で `pre-commit run --all-files` を実行するよう変更した
- 再利用可能ワークフロー `.github/workflows/static-analysis.yml` を追加した
- `.static-analysis.json` で全拡張子と検査フックの対応を明示した

### Changed

- `# pyright: basic` 等の抑制ディレクティブを除去した
- pyright のテスト向け設定を `pyrightconfig.json` の executionEnvironments に集約した
- precommit_hygiene.py から抑制コメント検査を分離し、check_suppression_comments.py に統一した
- 依存パッケージを更新し、npm overrides で脆弱な推移依存を解消した
- mcp を安全版に固定し、semgrep は隔離環境で導入する構成に変更した

## 1.0.6

### Fixed

- `migrate` の `.pre-commit-config.yaml` 整理で `repo: local`
  内の静的解析フックまで削除していた問題を修正
- markdownlint-cli2 / textlint 等の既存フックを保持し、AI レビュー関連フックのみ個別に除去する

## 1.0.5

### Fixed

- 複数ジョブが同時に `opencode serve`
  を起動しようとして失敗する競合を修正（ファイルロックで起動を直列化し、起動待ちを打ち切らない）

## 1.0.4

### Fixed

- 権限のないディレクトリ配下で `ame-ai-reviewer status` 等を実行した際、`paths.project_root()` が
  `PermissionError` で落ちる問題を修正

## 1.0.3

### Added

- Webhook エンドポイントの組み込みレート制限（クライアント IP ごとのトークンバケット、既定 60
  req/min・burst 20、超過時は 429 + Retry-After）

## 1.0.2

### Security

- フォーク PR を既定でスキップ（`auto_review.allow_fork_prs` で許可可能）
- エンジン子プロセスへ GitHub トークン（`REVIEWER_TOKEN` 等）を渡さない
- `/healthz` を公開しても情報が出ないよう、キュー件数のみ返す（リポジトリ名・PR 番号を非表示）

## 1.0.1

### Fixed

- `migrate` がレビューシステム自身のリポジトリ（`pyproject.toml` の name が
  `ame-ai-review-system`）を撤去対象として検出してしまう問題を修正

## 1.0.0

### Breaking changes

- 実行主体を GitHub Actions / pre-commit から常駐サーバへ移行
- 静的解析（Circuit Breaker）と Gate 1（pre-commit AI レビュー）を廃止
- 対象リポジトリの workflow ラッパー・`.ame-review/`・pre-commit レビューフックを廃止
- 一発実行 CLI（`review` / `reply` / `checkout` / `setup` / `sync` / `audit` / `init`）を削除
- `pr_review_require_external_ci`（外部 CI 合否ゲート）を削除

### Added

- 常駐サーバ `ame-ai-reviewer serve`（Webhook 受信・HMAC 検証・SQLite キュー・ワーカープール）
- GitHub App 認証（RS256 JWT + インストールトークンキャッシュ）
- bare mirror + `git worktree` によるジョブ単位ワークスペース
- PR 作成時（draft 除外）の自動レビュー、`/request-review` 再レビュー、スレッド返信
- `doctor` / `status` / `migrate` サブコマンド
- Cloudflare Tunnel 前提のデプロイテンプレート（systemd / cloudflared / Dockerfile）
- v0.x 導入資材を撤去する移行コマンド
