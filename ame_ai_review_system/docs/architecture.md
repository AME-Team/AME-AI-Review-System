# アーキテクチャ

v1.0 は「常駐サーバ + GitHub App +
Webhook」の単一ゲート構成です。対象リポジトリ側に導入資材はありません。

## コンポーネント

| モジュール             | 役割                                                               |
| ---------------------- | ------------------------------------------------------------------ |
| `server/config.py`     | サーバ設定・リポジトリ別上書き・プロンプト解決                     |
| `server/webhook.py`    | HMAC-SHA256 検証、イベント → ジョブ変換                            |
| `server/store.py`      | SQLite（WAL）。delivery 重複排除、ジョブキュー、リース、統計       |
| `server/auth.py`       | GitHub App JWT（RS256）とインストールトークンのキャッシュ          |
| `server/workspaces.py` | bare mirror の維持、ジョブごとの `git worktree` 作成・破棄         |
| `server/worker.py`     | ジョブ実行（子プロセス）、タイムアウト、ログ                       |
| `server/service.py`    | HTTP 受信（`/webhooks/github`, `/healthz`）とワーカープール        |
| `server/migrate.py`    | v0.x 資材の検出と撤去 PR の作成                                    |
| `server/cli.py`        | `serve` / `doctor` / `status` / `migrate`                          |
| `job_runner.py`        | 子プロセス側のエントリポイント。既存のレビュー・返信ロジックを呼ぶ |

## 処理の流れ

1. GitHub が Webhook を POST する。主なヘッダは
   `X-GitHub-Event`、`X-GitHub-Delivery`、`X-Hub-Signature-256`、`X-GitHub-Hook-Installation-Target-ID`
   である。
2. Receiver がアプリを特定し HMAC を検証。`deliveries` テーブルで delivery ID を重複排除
3. イベントをジョブに変換して `jobs` に登録し、即座に `202` を返す
4. ワーカーが `queued` の最古ジョブを `running` に遷移（`attempts` を加算しリースを設定）
5. インストールトークンを取得し、PR の最新情報（head SHA / base ref）を API から解決
6. bare mirror を fetch し、PR head の detached worktree を作成
7. リポジトリ向けにマージした設定を JSON に書き出し、子プロセス
   `python -m ame_ai_review_system.job_runner` を実行
8. 子プロセスは既存の `cmd_review` / 返信処理を呼び、結果を GitHub へ投稿
9. 終了後は worktree を削除し、ジョブを `done` / `failed` / `skipped` に更新

## ジョブのライフサイクル

- **排他**: `(repo, pr_number, kind, reviewer)`
  単位で待機ジョブは 1 件。新しい依頼が来ると古い待機ジョブは `cancelled` になる
- **冪等**: 同一 `head_sha` へのレビューは `reviewed-sha`
  マーカーでスキップ。返信も同じコメント ID の再配信を delivery dedupe で防ぐ
- **リトライ**: 失敗時は `attempts < max_attempts`
  なら再キュー。リース期限切れのジョブは起動時・待機時に回収
- **上限**: `pr_max_reviews` に達した PR はレビューをスキップし、PR へ一度だけ通知
- **終了**: `pull_request.closed` で待機ジョブを取消し

## トリガー

- `pull_request.opened`（draft でない）→ review
- `issue_comment.created` の `/request-review`（`/review`）→ review
- `pull_request_review_comment.created` の `@<reviewer>` → reply
- `pull_request.closed` → 待機ジョブの取消
- `synchronize` は自動トリガーに含めない

## セキュリティ

- Webhook は HMAC-SHA256 を定数時間比較で検証。未登録の app id は 404
- GitHub App 権限は Contents Read / Pull requests Write / Metadata Read のみ（`checks` は不要）
- インストールトークンは git の `http.extraheader`
  環境変数で渡し、URL・`.git/config`・プロセス引数に残さない
- ジョブは子プロセスで実行し、タイムアウト時に強制終了する
- フォーク PR は既定でスキップする（`auto_review.allow_fork_prs: true` で許可）
- エンジン子プロセスには GitHub トークンを渡さない
- `/healthz` はキュー件数のみを返す（リポジトリ名・PR 番号は非表示）
- Webhook はクライアント IP ごとにレート制限する（既定 60 req/min、burst 20、超過時は 429）
- デーモンは `127.0.0.1` で待ち受け、公開は Cloudflare Tunnel に限定する
- 秘密情報はログに出力しない
