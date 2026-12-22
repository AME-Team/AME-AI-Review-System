import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import App from "./App";

describe("App Component", () => {
  it("renders the Japanese title and version badge", () => {
    render(<App />);
    expect(screen.getByRole("heading", { name: "AME-AI-Review-System" })).toBeInTheDocument();
    expect(screen.getByText(/v1\.0\.0/)).toBeInTheDocument();
  });

  it("describes the server-resident PR review design", () => {
    render(<App />);
    expect(screen.getByText(/常駐サーバが Pull Request を自動でキャッチ/)).toBeInTheDocument();
    expect(screen.getAllByText("アーキテクチャ").length).toBeGreaterThan(0);
    expect(screen.getByText(/静的解析と Gate 1/)).toBeInTheDocument();
  });

  it("lists the documentation sections", () => {
    render(<App />);
    for (const label of [
      "概要",
      "クイックスタート",
      "サーバ設定",
      "v0.x からの移行",
      "トラブルシューティング",
    ]) {
      expect(screen.getAllByText(label).length).toBeGreaterThan(0);
    }
  });

  it("links to the GitHub repository", () => {
    render(<App />);
    const link = screen.getByRole("link", {
      name: "GitHub: AME-Team/AME-AI-Review-System",
    });
    expect(link).toHaveAttribute("href", "https://github.com/AME-Team/AME-AI-Review-System");
  });
});
