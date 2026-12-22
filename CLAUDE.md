# Claude Code ルール — AME-AI-Review-System

## ブランチ・PR ポリシー（必須）

```text
feature/* | bug/* | chore/*  ──►  main
         作業ブランチ              リリース
```

- AI Agent が PR を作成する際のデフォルト base は `main`
  とする（`gh pr create --base main --head <branch>`）
- `gh pr create` の `--base` を省略しない

## レビューシステムの構成（v1.0）

- レビューは常駐サーバ（`ame-ai-reviewer serve`）が実行する。GitHub
  Actions の review ワークフローと pre-commit の AI レビュー（Gate 1）は廃止済み
- 対象リポジトリに workflow / `.ame-review/` / pre-commit のレビュー設定を置かない
- 自動レビューは `pull_request.opened`（draft を除く）のみ。push 後の再レビューは `/request-review`
- スレッドへの `@ame-ai-reviewer[bot]` 返信で LGTM / 追加指摘が判定される

## PR レビュー対応フロー

1. PR を作成する（draft なら ready にするか `/request-review` を投稿する）
2. `ame-ai-reviewer[bot]` のインラインコメントを取得する（`GET /repos/{repo}/pulls/{pr}/comments`）
3. 指摘を修正してコミット・プッシュし、`/request-review` で再レビューを依頼する
4. 各スレッドに `@ame-ai-reviewer[bot]` メンション付きで対応内容を返信する
5. LGTM 返信が来たスレッドを Resolve する（GraphQL `resolveReviewThread`）
6. 未解決スレッドがゼロになるまで繰り返す。完了前に `ame-ai-reviewer check-threads --pr <N>`
   で確認する

> **【絶対ルール】未解決スレッドがゼロになるまで作業を止めない。**
> ユーザーから「止めていい」と明示的に言われない限りループを継続する。

## 開発コマンド

```bash
.venv/bin/pytest
.venv/bin/ruff check ame_ai_review_system tests
.venv/bin/mypy ame_ai_review_system tests
.venv/bin/pyright --warnings
```

## コーディング規約（レビューでよく指摘される点）

- コメントは **WHY のみ**。WHAT を説明するコメント・docstring は不要（公開 API の docstring は除く）
- `except Exception:` は禁止（ワーカー境界など、意図がある場合は理由をコメントする）
- `kill -15 $pids` は禁止。`echo "$pids" | xargs -r kill -15` を使う
- 一時ファイルは必ず `cleanup()` + `trap cleanup EXIT` で管理する
- シェルで外部入力を扱う場合は `printf '%s\n'` または stdin 渡しを使う

## サーバ実装の不変条件

- Webhook は HMAC-SHA256 を定数時間比較で検証し、delivery ID で重複排除する
- デーモンは `127.0.0.1` のみ listen する（公開は Cloudflare Tunnel）
- トークンを URL・`.git/config`・プロセス引数・ログへ書かない
- ジョブは子プロセスで実行し、worktree を必ず後始末する
