import type { JSX } from "react";

const REPO_URL = "https://github.com/AME-Team/AME-AI-Review-System";

interface Section {
  id: string;
  title: string;
  body: JSX.Element;
}

const SECTIONS: Section[] = [
  {
    id: "overview",
    title: "概要",
    body: (
      <>
        <p>
          AME-AI-Review-System v1.0 は、<strong>常駐サーバ</strong>が GitHub の Pull Request
          を自動でレビューするシステムです。 各リポジトリに workflow や pre-commit
          設定を置く必要はありません。GitHub App をインストールし、Webhook
          をサーバへ向けるだけで動作します。
        </p>
        <ul>
          <li>PR 作成時（draft を除く）に自動レビュー</li>
          <li>
            PR コメント <code>/request-review</code>（別名 <code>/review</code>
            ）で再レビュー
          </li>
          <li>
            スレッドへの <code>@&lt;reviewer&gt;</code> 返信で LGTM / 追加指摘を判定
          </li>
          <li>静的解析と Gate 1（pre-commit AI レビュー）は v1.0 で廃止し、PR レビューに特化</li>
        </ul>
      </>
    ),
  },
  {
    id: "architecture",
    title: "アーキテクチャ",
    body: (
      <>
        <pre>{`GitHub (AME-Team)
  PR / コメントイベント ──webhook──▶ 常駐サーバ
                                      ├ Receiver: HMAC検証・delivery dedupe → 202
                                      ├ SQLite (WAL): deliveries / jobs / lease
                                      ├ Worker pool → 子プロセスでジョブ実行
                                      ├ bare mirror + git worktree でコード取得
                                      └ GitHub API へレビュー投稿・スレッド返信`}</pre>
        <p>
          受信した Webhook は即座に 202 を返して SQLite
          に積み、ワーカーが子プロセスでレビューを実行します。GitHub 上の <code>reviewed-sha</code>{" "}
          マーカーを耐久状態として使うため、サーバの DB を失っても再レビューは発生しません。
        </p>
      </>
    ),
  },
  {
    id: "quickstart",
    title: "クイックスタート",
    body: (
      <>
        <ol>
          <li>
            GitHub App を作成し、対象 org にインストール（イベント: <code>pull_request</code>,{" "}
            <code>issue_comment</code>, <code>pull_request_review_comment</code>）
          </li>
          <li>
            Cloudflare Tunnel で公開 HTTPS を用意し、Webhook URL を{" "}
            <code>https://&lt;host&gt;/webhooks/github</code> に設定
          </li>
          <li>
            Linux サーバに wheel をインストールし、
            <code>/etc/ame-ai-review/server.json</code> を配置
          </li>
          <li>
            <code>ame-ai-reviewer doctor</code> で設定を検証し、
            <code>systemctl enable --now ame-ai-review</code> で常駐起動
          </li>
        </ol>
        <pre>{`ame-ai-reviewer serve --config /etc/ame-ai-review/server.json
ame-ai-reviewer doctor --config /etc/ame-ai-review/server.json
ame-ai-reviewer status --config /etc/ame-ai-review/server.json`}</pre>
      </>
    ),
  },
  {
    id: "config",
    title: "サーバ設定",
    body: (
      <>
        <p>
          設定・プロンプト・シークレットはすべてサーバ側に置きます。リポジトリ別の上書きは{" "}
          <code>repos["owner/name"]</code> で行います。
        </p>
        <pre>{`{
  "listen": "127.0.0.1:8790",
  "state_dir": "/var/lib/ame-ai-review",
  "orgs": ["AME-Team"],
  "apps": [{ "app_id": 123456, "reviewer": "ame-ai-reviewer",
             "private_key_file": "/etc/ame-ai-review/app.pem",
             "webhook_secret_file": "/etc/ame-ai-review/webhook.secret" }],
  "review": { "engine": "claude", "pr_max_reviews": 3,
              "auto_review": { "on_open": true, "skip_draft": true } },
  "repos": { "AME-Team/example": { "engine": "opencode" } }
}`}</pre>
      </>
    ),
  },
  {
    id: "migration",
    title: "v0.x からの移行",
    body: (
      <>
        <p>
          v0.2.x で各リポジトリに導入した workflow ラッパー・
          <code>.ame-review/</code>・pre-commit の AI レビューフックは不要になります。
          移行コマンドが管理対象を検出し、リポジトリごとに撤去 PR を作成します。
        </p>
        <pre>{`ame-ai-reviewer migrate --org AME-Team --dry-run
ame-ai-reviewer migrate --org AME-Team`}</pre>
        <p>リポジトリ独自の CI や lint 設定（管理対象外の内容）は削除しません。</p>
      </>
    ),
  },
  {
    id: "troubleshooting",
    title: "トラブルシューティング",
    body: (
      <>
        <ul>
          <li>
            Webhook が届かない: Cloudflare Tunnel の ingress が <code>http://127.0.0.1:8790</code>{" "}
            を向いているか、公開ホスト名が GitHub App の Webhook URL と一致するか確認
          </li>
          <li>
            署名エラー (401): GitHub App の Webhook secret と <code>webhook_secret_file</code>{" "}
            の内容を確認
          </li>
          <li>
            ジョブが失敗する: <code>ame-ai-reviewer status</code> と{" "}
            <code>/var/lib/ame-ai-review/logs/job-&lt;id&gt;.log</code> を確認
          </li>
          <li>
            認証エラー: <code>ame-ai-reviewer doctor --online</code> で App 認証を確認
          </li>
        </ul>
      </>
    ),
  },
];

export default function App(): JSX.Element {
  return (
    <div className="min-h-screen bg-white text-slate-900 dark:bg-slate-950 dark:text-slate-100">
      <header className="border-b border-slate-200 px-6 py-10 dark:border-slate-800">
        <div className="mx-auto max-w-4xl">
          <p className="mb-2 text-sm font-medium text-sky-700 dark:text-sky-400">
            v1.0.0 ・ サーバ常駐型
          </p>
          <h1 className="mb-3 text-4xl font-black tracking-tight">AME-AI-Review-System</h1>
          <p className="mb-4 text-lg text-slate-600 dark:text-slate-300">
            常駐サーバが Pull Request を自動でキャッチし、AI レビューとスレッド返信を行う PR
            レビュー専用システム。
          </p>
          <a
            className="text-sm font-semibold text-sky-700 underline dark:text-sky-400"
            href={REPO_URL}
            rel="noreferrer"
            target="_blank"
          >
            GitHub: AME-Team/AME-AI-Review-System
          </a>
        </div>
      </header>

      <div className="mx-auto flex max-w-4xl flex-col gap-8 px-6 py-10 md:flex-row">
        <nav aria-label="ドキュメント" className="md:w-52 md:shrink-0">
          <h2 className="mb-3 text-sm font-bold uppercase tracking-wide text-slate-500">
            ドキュメント
          </h2>
          <ul className="space-y-2 text-sm">
            {SECTIONS.map((section) => (
              <li key={section.id}>
                <a
                  className="text-sky-700 hover:underline dark:text-sky-400"
                  href={`#${section.id}`}
                >
                  {section.title}
                </a>
              </li>
            ))}
          </ul>
        </nav>

        <main className="flex-1 space-y-12">
          {SECTIONS.map((section) => (
            <section id={section.id} key={section.id}>
              <h2 className="mb-4 text-2xl font-bold">{section.title}</h2>
              <div className="space-y-3 text-base leading-relaxed text-slate-700 dark:text-slate-300 [&_code]:rounded [&_code]:bg-slate-100 [&_code]:px-1 [&_ol]:list-decimal [&_ol]:space-y-2 [&_ol]:pl-6 [&_pre]:overflow-x-auto [&_pre]:rounded-lg [&_pre]:bg-slate-900 [&_pre]:p-4 [&_pre]:text-xs [&_pre]:text-slate-100 [&_ul]:list-disc [&_ul]:space-y-2 [&_ul]:pl-6 dark:[&_code]:bg-slate-800">
                {section.body}
              </div>
            </section>
          ))}
        </main>
      </div>
    </div>
  );
}
