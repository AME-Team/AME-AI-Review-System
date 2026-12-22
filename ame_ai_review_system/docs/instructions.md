# AI エージェント向け PR レビュー手順（v1.0）

v1.0 ではレビューは常駐サーバが実行します。エージェントは PR の作成・修正・返信を行います。

## フロー

1. 作業ブランチを作成し、PR を `main` ベースで作成する
   - PR が draft でない場合、サーバが `pull_request.opened` で自動レビューを投稿する
   - draft の場合は ready にするか、PR コメントに `/request-review` を投稿してレビューを依頼する
2. `ame-ai-reviewer[bot]` のインラインコメントを確認する（`GET /repos/{repo}/pulls/{pr}/comments`）
3. CRITICAL / HIGH / MIDDLE / LOW の指摘に対応してコードを修正し、コミット・プッシュする
   - 自動レビューは `synchronize` では走らない。再レビューが必要なら `/request-review` を投稿する
4. 各スレッドに `@ame-ai-reviewer[bot]` メンション付きで対応内容を返信する
5. レビュアーが LGTM 返信を投稿したらスレッドを Resolve する
6. 未解決スレッドが残っていれば 3 に戻る
7. 全スレッドが Resolve されたら `/request-review` で再レビューし、新たな指摘がなければ完了

## マージ前チェック

`ame-ai-reviewer check-threads --pr <N>`
で、LGTM 未取得のスレッドが無いことを確認できます（Resolve 済みでも LGTM が無ければ失敗します）。

## 認証

- サーバ側のレビュアートークンは GitHub App のインストールトークン（サーバが自動発行）である
- エージェントがコメント投稿・返信・Resolve を行う場合は、実行者（ユーザーまたは bot）のトークンを使う

## 禁止事項

- `gh pr create` の `--base` を省略しない（既定は `main`）
- レビュアーの bot コメントを編集・削除しない
