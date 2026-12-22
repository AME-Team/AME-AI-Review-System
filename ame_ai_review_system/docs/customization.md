# カスタマイズ

## 設定キー

`review` と `repos["owner/name"]` には `review_config.py` のキーを指定できます。

| キー                                              | 既定             | 説明                                             |
| ------------------------------------------------- | ---------------- | ------------------------------------------------ |
| `engine`                                          | `claude`         | `claude` / `opencode` / `antigravity`            |
| `model`                                           | `null`           | 全ロール共通のモデル                             |
| `review_model` / `reply_model`                    | `null` / `haiku` | ロール別モデル                                   |
| `thinking` / `review_thinking` / `reply_thinking` | `low`            | 思考量（`low` / `medium` / `high`）              |
| `review_budget_usd` / `reply_budget_usd`          | `2.0` / `0.2`    | Claude の予算上限                                |
| `pr_max_reviews`                                  | `3`              | PR あたりの総レビュー回数上限                    |
| `max_diff_lines`                                  | `4000`           | プロンプトへ渡す diff の上限                     |
| `review_include_package_dir`                      | `false`          | `ame_ai_review_system/` をレビュー対象に含めるか |
| `show_engine_info_gate2`                          | `true`           | エンジン情報バナーを表示するか                   |

レート制限の設定は次のとおりです。

| キー                             | 既定   | 説明                             |
| -------------------------------- | ------ | -------------------------------- |
| `rate_limit.enabled`             | `true` | 組み込みレート制限を有効にする   |
| `rate_limit.requests_per_minute` | `60`   | クライアント IP ごとの毎分許容数 |
| `rate_limit.burst`               | `20`   | バースト許容量                   |

サーバ専用キーは次のとおりです。

| キー                             | 既定    | 説明                                   |
| -------------------------------- | ------- | -------------------------------------- |
| `auto_review.on_open`            | `true`  | PR 作成時の自動レビュー                |
| `auto_review.skip_draft`         | `true`  | draft PR をスキップ                    |
| `auto_review.allow_fork_prs`     | `false` | フォーク PR をレビュー対象にするか     |
| `enabled`（`repos[...]` 内）     | `true`  | `false` でそのリポジトリを対象外にする |
| `prompt_file`（`repos[...]` 内） | —       | リポジトリ別プロンプト                 |

## 複数レビュアー

レビュアーを増やすには、GitHub App を新しく作成してサーバ設定の `apps` に追加します。

```json
"apps": [
  { "app_id": 111, "reviewer": "ame-ai-reviewer", "private_key_file": "...", "webhook_secret_file": "..." },
  { "app_id": 222, "reviewer": "security-reviewer", "private_key_file": "...", "webhook_secret_file": "..." }
]
```

各 App の Webhook URL は同じ `/webhooks/github` を指します。リクエストヘッダ
`X-GitHub-Hook-Installation-Target-ID`（App ID）でアプリを判別します。プロンプトは
`apps[].prompt_file` または `prompts_dir/<reviewer>.txt` で指定します。

## プロンプト

- `apps[].prompt_file`
- `repos[...].prompt_file`
- `prompts_dir/<reviewer>.txt`
- いずれも未指定ならパッケージ同梱の `review_prompt.txt`

返信判定のプロンプトは `reply.py` 内で組み立てます（外部ファイルでは変更しません）。

## リポジトリ別の上書き例

```json
"repos": {
  "AME-Team/AME-Home": { "engine": "opencode", "pr_max_reviews": 5 },
  "AME-Team/archived-work": { "enabled": false }
}
```

## 環境変数

| 変数                          | 用途                                                 |
| ----------------------------- | ---------------------------------------------------- |
| `AME_SERVER_CONFIG`           | `--config` 省略時の設定ファイルパス                  |
| `AME_LOG_LEVEL`               | ログレベル（既定 `INFO`）                            |
| `AME_WEBHOOK_SECRET_<APP_ID>` | Webhook secret を環境変数で渡す                      |
| `AME_PRIVATE_KEY_<APP_ID>`    | App 秘密鍵（PEM、`\n` エスケープ可）を環境変数で渡す |
