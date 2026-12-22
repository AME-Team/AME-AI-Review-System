# トラブルシューティング

## Webhook が届かない

- GitHub App の Webhook URL が `https://<public-host>/webhooks/github` になっているか
- Cloudflare Tunnel の ingress が `http://127.0.0.1:8790`
  を向いているか（`systemctl status cloudflared`）
- `curl https://<public-host>/healthz` が `{"status":"ok",...}` を返すか
- GitHub App の Recent Deliveries でレスポンスコードを確認（`202` が正常、`401` は署名不一致、`404`
  は app id 不一致）

## 401 invalid signature

- GitHub App の Webhook secret と `webhook_secret_file` の内容が一致しているか
- 末尾の改行・空白が混入していないか（読み込み時に strip しますが、ファイル内容を確認）
- 環境変数 `AME_WEBHOOK_SECRET_<APP_ID>` がファイルより優先される点に注意

## ジョブが queued のまま / 失敗する

```bash
ame-ai-reviewer status --config /etc/ame-ai-review/server.json
cat /var/lib/ame-ai-review/logs/job-<id>.log
```

- 認証エラー: `ame-ai-reviewer doctor --config ... --online` で App 認証を確認
- エンジン失敗: 子プロセスが `exit 1` を返している。ログの `[engine]` / `[review]` 行を確認
- タイムアウト: `workers.job_timeout_sec` を調整するか、`max_diff_lines` を下げる
- リース期限切れ: サーバ再起動時に自動で再キューされる

## レビューが投稿されない

- 同じ `head_sha` が既にレビュー済み（`reviewed-sha` マーカー）ではないか
- `pr_max_reviews` の上限に達していないか（PR に上限通知が投稿されている）
- draft PR は `pull_request.opened` で自動レビューされない。`/request-review` を使うか ready にする
- PR の状態が `open` でない場合はスキップされる

## `pull_request` の push でレビューされない

v1.0 の自動レビューは PR 作成時（`opened`）のみです。push 後の再レビューは `/request-review`
を投稿する（仕様）。

## スレッド返信に反応しない

- 本文に `@ame-ai-reviewer`（または `@ame-ai-reviewer[bot]`）が含まれているか
- 本文が `/` で始まっていないか（コマンドは返信判定の対象外）
- bot アカウントからのコメントは無視される
- PR 本文コメント（`issue_comment`）では返信判定は発火しない

## SQLite のロック・破損

- 状態 DB は `state_dir/state.db`
  である。破損した場合はサーバを停止して削除してかまわない（GitHub 側の `reviewed-sha`
  マーカーから再構築される）
- 実行中のジョブは失われるが、再起動後に新しいイベントで再処理される

## ログ

- systemd: `journalctl -u ame-ai-review -f`
- ジョブごとのログ: `<state_dir>/logs/job-<id>.log`
