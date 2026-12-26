# AME-AI-Review-System

> **常駐サーバが GitHub の Pull
> Request を自動でキャッチし、AI レビューとスレッド返信を行う PR レビュー専用システム（v1.0）。**

v1.0 では実行主体を GitHub Actions / pre-commit から **常駐サーバ 1 台**
へ移しました。対象リポジトリに workflow・pre-commit 設定・`.ame-review/`
を置く必要はありません。GitHub 側に置くのは **GitHub App のインストールと Webhook 1 本だけ** です。

- 対象は **PR 上のレビューのみ**。静的解析と Gate 1（pre-commit AI レビュー）は廃止した。
- **1 レビュアー = 1 GitHub App**。複数レビュアーはアプリを追加するだけである。
- 設定・プロンプト・シークレットはすべてサーバ側（リポジトリ別上書き可）。

## 動作

| イベント                                | 条件                                            | 動作                             |
| --------------------------------------- | ----------------------------------------------- | -------------------------------- |
| `pull_request` `opened`                 | draft でない                                    | 自動レビュー                     |
| `issue_comment` `created`               | PR への `/request-review`（別名 `/review`）     | 即時レビュー（draft でも実行）   |
| `pull_request_review_comment` `created` | 本文に `@<reviewer>` を含む（`/` 始まりは除外） | 該当スレッドへ返信判定           |
| `pull_request` `closed`                 | —                                               | 待機中ジョブを取消し、状態を掃除 |

- `synchronize`（push）での自動レビューは行わない。再レビューは `/request-review` で依頼する。
- レビュアー自身（bot）のコメントは無視し、ループを防ぐ。
- `reviewed-sha`
  マーカーを GitHub のレビュー本文に残すため、サーバの DB を失っても再レビューは発生しません。
- 最大レビュー回数（`pr_max_reviews`、既定 3）と stale-loop 検出は従来どおり働く。

## アーキテクチャ

```text
GitHub (対象 org)
  PR / コメントイベント ──webhook──▶ 常駐サーバ (127.0.0.1:8790)
                                      ├ Receiver: HMAC-SHA256 検証・delivery dedupe → 202
                                      ├ SQLite (WAL): deliveries / jobs / lease
                                      ├ Worker pool → 子プロセスで 1 ジョブ実行
                                      ├ bare mirror + git worktree で PR を取得
                                      └ GitHub API へレビュー投稿・スレッド返信
```

- 受信は即座に `202` を返し、レビュー処理はリクエストスレッドで行いません。
- ジョブは子プロセスで実行するため、エンジン SDK のハングやクラッシュがデーモンを落とさない。
- SQLite のリースで異常終了したジョブを回収し、一時的な失敗は最大 `max_attempts` 回まで再試行する。
- 公開 HTTPS は **Cloudflare Tunnel**（外向き接続のみ、TLS は Cloudflare 終端）を想定する。

## 必要環境

- 常時稼働の Linux（Ubuntu 22.04/24.04 LTS など）、Python 3.10 以上、git
- 外向き HTTPS（github.com / api.github.com / LLM プロバイダ）と Cloudflare Tunnel
- エンジン（Claude Code / OpenCode / Antigravity）の認証情報

## インストール

```bash
# GitHub Release の wheel をインストール（cryptography / typing-extensions を同梱依存として導入）
pip install "ame-ai-review-system @ https://github.com/AME-Team/AME-AI-Review-System/releases/download/v1.0.0/ame_ai_review_system-1.0.0-py3-none-any.whl"
```

デプロイ用テンプレートを同梱する。

- `deploy/systemd/ame-ai-review.service` — systemd unit（`User=ame-review` 等でサンドボックス化）
- `deploy/cloudflared/config.yml.example` — Cloudflare Tunnel の ingress 例
- `deploy/ame-ai-review.env.example` — 環境変数の例
- `deploy/server.json.example` — サーバ設定の例
- `deploy/Dockerfile` — コンテナで動かす場合

## セットアップ

1. **GitHub App を作成**（レビュアーごとに 1 つ）し、対象 org にインストール
   - 権限: `Contents: Read`、`Pull requests: Read & Write`、`Metadata: Read`
   - 購読イベント: `pull_request`、`issue_comment`、`pull_request_review_comment`
   - Webhook URL: `https://<public-host>/webhooks/github`、Secret を設定
2. **Cloudflare Tunnel** を用意（`cloudflared tunnel create` → DNS → `/etc/cloudflared/config.yml`）
3. **サーバ設定** `/etc/ame-ai-review/server.json` を配置（`deploy/server.json.example` を参照）
   - 秘密鍵 `.pem` と Webhook secret は `/etc/ame-ai-review/` に `0600` で配置
   - 環境変数 `AME_WEBHOOK_SECRET_<APP_ID>` / `AME_PRIVATE_KEY_<APP_ID>` でも渡せる
4. **検証と起動**

```bash
ame-ai-reviewer doctor --config /etc/ame-ai-review/server.json --online
sudo systemctl enable --now ame-ai-review
ame-ai-reviewer status --config /etc/ame-ai-review/server.json
```

詳細は [ame_ai_review_system/docs/setup.md](ame_ai_review_system/docs/setup.md) を参照してください。

## サーバ設定（例）

```json
{
  "listen": "127.0.0.1:8790",
  "state_dir": "/var/lib/ame-ai-review",
  "orgs": ["AME-Team"],
  "apps": [
    {
      "app_id": 123456,
      "reviewer": "ame-ai-reviewer",
      "private_key_file": "/etc/ame-ai-review/ame-ai-reviewer.pem",
      "webhook_secret_file": "/etc/ame-ai-review/webhook.secret",
      "prompt_file": "/etc/ame-ai-review/prompts/ame-ai-reviewer.txt"
    }
  ],
  "workers": { "max_jobs": 2, "job_timeout_sec": 1800, "max_attempts": 2 },
  "review": {
    "engine": "claude",
    "reply_model": "haiku",
    "pr_max_reviews": 3,
    "max_diff_lines": 4000,
    "auto_review": { "on_open": true, "skip_draft": true }
  },
  "repos": {
    "AME-Team/example-repo": { "engine": "opencode", "pr_max_reviews": 5 }
  }
}
```

`review` と `repos[...]` には `review_config.py` のキーを書ける。対象は
`engine`、`model`、`review_model`、`reply_model`、`thinking` などです。利用できるキーは
`review_config.py` の `_DEFAULTS` を参照してください。リポジトリ別設定で `enabled: false`
を指定すると、そのリポジトリを対象外にできる。

## CLI

| コマンド                                            | 説明                                                                |
| --------------------------------------------------- | ------------------------------------------------------------------- |
| `ame-ai-reviewer serve --config <path>`             | 常駐サーバを起動（systemd の `ExecStart`）                          |
| `ame-ai-reviewer doctor --config <path> [--online]` | 設定・秘密鍵・state_dir・git を検証（`--online` で App 認証も確認） |
| `ame-ai-reviewer status --config <path>`            | キュー統計と直近ジョブを表示                                        |
| `ame-ai-reviewer migrate --org <org> [--dry-run]`   | v0.x の導入資材を検出し、撤去 PR を作成                             |
| `ame-ai-reviewer check-threads --pr <N>`            | LGTM 未取得のレビュースレッドを検出                                 |

一発実行の `review` / `reply` サブコマンドは v1.0 で削除しました。

## v0.x からの移行

v0.2.x は各リポジトリに workflow ラッパー・`.ame-review/`・pre-commit の AI レビューフックを生成していました。v1.0 では不要になるため、移行コマンドで検出して撤去 PR を作成します。

```bash
export GITHUB_PAT_TOKEN=<repo + workflow scope を持つトークン>
ame-ai-reviewer migrate --org AME-Team --dry-run
ame-ai-reviewer migrate --org AME-Team
```

- 撤去対象: `.ame-review/`、`.claude/skills/review-round/`、vendored `ame_ai_review_system/`
- 撤去対象: `AME-AI-Review-System` を参照する workflow ラッパー、`.pre-commit-config.yaml`
  内の AI レビュー関連フック
- 管理対象外の CI / lint 設定は変更しません
- ローカルのフックは各開発者が `pre-commit uninstall` で除去してください

## ドキュメント

- [セットアップガイド](ame_ai_review_system/docs/setup.md)
- [アーキテクチャ](ame_ai_review_system/docs/architecture.md)
- [カスタマイズ](ame_ai_review_system/docs/customization.md)
- [トラブルシューティング](ame_ai_review_system/docs/troubleshooting.md)
- [AI エージェント向け手順](ame_ai_review_system/docs/instructions.md)
- [超厳格な静的解析](ame_ai_review_system/docs/static-analysis.md)

## 開発

```bash
uv venv .venv --python 3.12 && uv pip install -r requirements-dev.txt
.venv/bin/pytest
.venv/bin/ruff check ame_ai_review_system tests
.venv/bin/mypy ame_ai_review_system tests
.venv/bin/pyright --warnings
```

## ライセンス

MIT License
