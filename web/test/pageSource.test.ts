import { readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

// 公開する HTML に開発用のメモを残さない（設計変更記録 #143・#147）。
// .astro の <!-- --> と is:inline のスクリプト・スタイルの中のコメントは、そのままページに出る。
// メモは {/* */}（ビルドで消える）か、フロントマターに書く。ビルドの最後にも src/integrations/publicHtml.ts で確かめる
const SRC = join(__dirname, "../src");

function astroFiles(dir: string, exts = [".astro"]): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((e) => {
    const p = join(dir, e.name);
    if (e.isDirectory()) return astroFiles(p, exts);
    return exts.some((x) => e.name.endsWith(x)) ? [p] : [];
  });
}

describe("ページに出るソース", () => {
  const files = astroFiles(SRC);

  it(".astro を見つけられる", () => {
    expect(files.length).toBeGreaterThan(10);
  });

  it("HTML のコメント（<!-- -->）を使わない", () => {
    for (const f of files) {
      expect(readFileSync(f, "utf-8"), f).not.toContain("<!--");
    }
  });

  it("is:inline のスクリプト・スタイルにコメントを書かない", () => {
    for (const f of files) {
      for (const m of readFileSync(f, "utf-8").matchAll(/<(script|style)\b[^>]*\bis:inline\b[^>]*>([\s\S]*?)<\/\1>/g)) {
        expect(m[2], f).not.toMatch(/(^|\s)\/\/|\/\*/);
      }
    }
  });

  it("リンクの先読みは HTML を読むだけにする（設計変更記録 #229）", () => {
    // prerender（画面の組み立てまで進める）を使うと、開いていないページがアクセス数に数えられる
    const base = readFileSync(join(SRC, "layouts/Base.astro"), "utf-8");
    expect(base).toContain('type="speculationrules"');
    expect(base).toMatch(/prefetch:\s*\[/);
    expect(base).not.toMatch(/prerender:\s*\[/);
  });

  it("運営者のアカウント名を載せない", () => {
    for (const f of files) {
      expect(readFileSync(f, "utf-8"), f).not.toContain("2heytech");
    }
  });
});

describe("広告のリンク", () => {
  it("楽天ふるさと納税（広告）のリンクは rel を sponsored nofollow noopener にする（設計変更記録 #267）", () => {
    // ボタン・上位のまちの一覧・ページ最後の帯・地図の欄・返礼品の画像。後から差し込むリンク（.ts）も見る
    const found: string[] = [];
    for (const f of astroFiles(SRC, [".astro", ".ts"])) {
      for (const m of readFileSync(f, "utf-8").matchAll(/\brel\s*=\s*["'`]([^"'`]*sponsored[^"'`]*)["'`]/g)) {
        found.push(f);
        expect(m[1], f).toBe("sponsored nofollow noopener");
      }
    }
    expect(found.length).toBeGreaterThanOrEqual(6);
  });
});
