# セットアップガイド

## 1. 前提

- 常時稼働の Linux ホスト（Python 3.10 以上、git）
- 外向き HTTPS（`github.com` / `api.github.com` / LLM プロバイダ）
- GitHub App を作成できる権限と、対象 org へのインストール権限
- Cloudflare アカウント（Cloudflare Tunnel で公開 HTTPS を用意するため）

## 2. GitHub App の作成（1 レビュアー = 1 App）

1. GitHub の Settings → Developer settings → GitHub Apps → New GitHub App
2. Webhook URL: `https://<public-host>/webhooks/github`、Webhook secret を設定
3. Repository permissions:
   - Contents: Read（clone）
   - Pull requests: Read & Write（レビュー・返信の投稿）
   - Metadata: Read
4. Subscribe to events: `pull_request`、`issue_comment`、`pull_request_review_comment`
5. 作成後に Private key をダウンロードし、サーバの `/etc/ame-ai-review/<reviewer>.pem` に配置
6. Install App から対象 org にインストール（全リポジトリ、または対象リポジトリを選択）

## 3. Cloudflare Tunnel

```bash
cloudflared tunnel login
cloudflared tunnel create ame-ai-review
cloudflared tunnel route dns ame-ai-review review.example.com
```

`deploy/cloudflared/config.yml.example` を `/etc/cloudflared/config.yml` にコピーする。
`<TUNNEL_UUID>` と `<PUBLIC_HOST>` を置き換える。

```yaml
tunnel: <TUNNEL_UUID>
credentials-file: /etc/cloudflared/<TUNNEL_UUID>.json
ingress:
  - hostname: <PUBLIC_HOST>
    service: http://127.0.0.1:8790
  - service: http_status:404
```

`systemctl enable --now cloudflared` で常駐させます。デーモンは `127.0.0.1:8790`
のみ listen するため、TLS 終端と公開はトンネル側の責務です。

## 4. サーバのインストール

```bash
sudo useradd --system --home /var/lib/ame-ai-review --shell /usr/sbin/nologin ame-review
sudo mkdir -p /opt/ame-ai-review /etc/ame-ai-review /var/lib/ame-ai-review
sudo python3 -m venv /opt/ame-ai-review/venv
sudo /opt/ame-ai-review/venv/bin/pip install "<wheel URL or path>"
```

エンジンを使う場合は追加で導入します。

- Claude: `claude-agent-sdk`（または Claude Code CLI）
- OpenCode: `opencode-ai` と `ame_ai_review_system/engines/ts/` の npm install
- Antigravity: `google-antigravity`

エンジンの認証情報は `/etc/ame-ai-review/env`（`0600`、`ame-review`
のみ読み取り可）に置き、systemd の `EnvironmentFile`
から渡します。`deploy/ame-ai-review.env.example` を参照してください。

## 5. 設定ファイル

`deploy/server.json.example` を `/etc/ame-ai-review/server.json` にコピーして編集します。

- `apps[].private_key_file` / `webhook_secret_file`: `0600` で配置（または環境変数
  `AME_PRIVATE_KEY_<APP_ID>` / `AME_WEBHOOK_SECRET_<APP_ID>`）
- `orgs`: 対象 org の allowlist（空なら全 org）
- `repos["owner/name"]`: リポジトリ別の上書き（`enabled: false` で除外）
- `prompts_dir` または `apps[].prompt_file`: レビュープロンプト（未指定時はパッケージ同梱）

## 6. systemd と検証

```bash
sudo cp deploy/systemd/ame-ai-review.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo -u ame-review /opt/ame-ai-review/venv/bin/ame-ai-reviewer doctor \
  --config /etc/ame-ai-review/server.json --online
sudo systemctl enable --now ame-ai-review
journalctl -u ame-ai-review -f
```

`doctor --online` は GitHub App の JWT を使って `GET /app` を呼び、秘密鍵が有効か確認します。

## 7. 動作確認

1. 対象リポジトリで draft でない PR を作成 → 自動レビューが投稿される
2. PR コメントに `/request-review` を投稿 → 再レビューが走る
3. インラインコメントへ `@ame-ai-reviewer 修正しました` と返信 → スレッドに返答が付く

## 8. v0.x からの移行

1. 先に新サーバを起動し、Webhook が届くことを確認
2. 移行コマンドで各リポジトリの導入資材を撤去（`--dry-run` で確認してから実行）
3. 旧 GitHub Actions の secrets / variables と、レビュー専用のセルフホストランナーを撤去
4. 各開発者はローカルで `pre-commit uninstall` を実行

## 9. アップデート

```bash
sudo /opt/ame-ai-review/venv/bin/pip install --upgrade "<new wheel URL>"
sudo systemctl restart ame-ai-review
```

DB スキーマは `state_dir/state.db` にあり、再起動時に自動で初期化されます。
