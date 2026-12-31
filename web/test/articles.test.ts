import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { about, capitalName, isCapital, man, transportName, wardsOf } from "../src/lib/articleData";
import { ARTICLES, articlesAsOf, formatDate, publishedArticles } from "../src/lib/articles";

describe("寄り道の一覧", () => {
  it("slug が重ならず、それぞれの本文がある", () => {
    expect(new Set(ARTICLES.map((a) => a.slug)).size).toBe(ARTICLES.length);
    for (const a of ARTICLES) {
      expect(existsSync(join(__dirname, "../src/articles", `${a.slug}.astro`)), a.slug).toBe(true);
    }
  });

  it("日付は YYYY-MM-DD で、説明文は検索結果で切れにくい長さ", () => {
    for (const a of ARTICLES) {
      expect(a.published).toMatch(/^\d{4}-\d{2}-\d{2}$/);
      expect(a.description.length, a.slug).toBeLessThanOrEqual(120);
    }
  });

  it("公開日が来た記事だけを出す（日付は日本時間で判断する）", () => {
    const first = [...ARTICLES].sort((a, b) => a.published.localeCompare(b.published))[0];
    expect(publishedArticles("2000-01-01")).toEqual([]);
    expect(publishedArticles(first.published).map((a) => a.slug)).toContain(first.slug);
    expect(publishedArticles("2999-12-31")).toEqual(ARTICLES);
    // 2026-10-22 22:30 UTC は日本時間で 2026-10-23 7:30
    const prev = process.env.ARTICLES_AS_OF;
    delete process.env.ARTICLES_AS_OF;
    expect(articlesAsOf(new Date("2026-10-22T22:30:00Z"))).toBe("2026-10-23");
    expect(articlesAsOf(new Date("2026-10-22T14:59:00Z"))).toBe("2026-10-22");
    process.env.ARTICLES_AS_OF = "2026-10-30";
    expect(articlesAsOf(new Date("2026-10-22T14:59:00Z"))).toBe("2026-10-30");
    if (prev === undefined) delete process.env.ARTICLES_AS_OF; else process.env.ARTICLES_AS_OF = prev;
  });

  it("日付を日本語で書く", () => {
    expect(formatDate("2026-10-06")).toBe("2026年10月6日");
  });
});

describe("寄り道の本文の決まり（設計変更記録 #236）", () => {
  const source = (slug: string) => readFileSync(join(__dirname, "../src/articles", `${slug}.astro`), "utf8");

  it("大きな数は「万」「億」で区切って書く", () => {
    expect(man(4575)).toBe("4,575");
    expect(man(66680)).toBe("6万6,680");
    expect(man(1170000)).toBe("117万");
    expect(man(122972528)).toBe("1億2,297万2,528");
    expect(man(null)).toBe("—");
    expect(about(1172345)).toBe("約117万");
    expect(about(19876)).toBe("約1万9,900");
    expect(about(189234, 1000)).toBe("約18万9,000");
    expect(about(null)).toBe("—");
  });

  it("「読むときの注意」は本文のいちばん後ろの見出しにする", () => {
    for (const a of ARTICLES) {
      const headings = [...source(a.slug).matchAll(/<h2[^>]*>(.*?)<\/h2>/g)].map((m) => m[1]);
      const notes = headings.indexOf("読むときの注意");
      if (notes < 0) continue;
      // 後ろに置いてよいのは、広告のリンクの見出しだけ（設計変更記録 #189）
      expect(headings.slice(notes + 1).filter((h) => h !== "返礼品を探す"), a.slug).toEqual([]);
      // 注意の前に、結びの見出しがある
      expect(notes, a.slug).toBeGreaterThanOrEqual(2);
    }
  });

  it("考察の語尾に「かもしれません」を使わない", () => {
    for (const a of ARTICLES) expect(source(a.slug).includes("かもしれません"), a.slug).toBe(false);
  });

  it("ほかの寄り道への案内は、ある記事を指し、自分自身を指さない", () => {
    const slugs = new Set(ARTICLES.map((a) => a.slug));
    for (const a of ARTICLES) {
      for (const m of source(a.slug).matchAll(/<ArticleLink slug="([^"]+)"/g)) {
        expect(slugs.has(m[1]), `${a.slug} → ${m[1]}`).toBe(true);
        expect(m[1], a.slug).not.toBe(a.slug);
      }
    }
  });
});

describe("空港・港の名前（#276）", () => {
  it("空港は「空港」を付け、よく知られた呼び名があれば添える", () => {
    expect(transportName("airport", { name: "新千歳" })).toBe("新千歳空港");
    expect(transportName("airport", { name: "東京国際" })).toBe("東京国際空港（羽田）");
    expect(transportName("airport", { name: "大阪国際" })).toBe("大阪国際空港（伊丹）");
    expect(transportName("airport", { name: "調布飛行場" })).toBe("調布飛行場");
  });
  it("港は「港」を付け、かっこの管理者は後ろに残す", () => {
    expect(transportName("port", { name: "厳島" })).toBe("厳島港");
    expect(transportName("port", { name: "桜島(鹿児島県管理)" })).toBe("桜島港（鹿児島県管理）");
    // 空港の呼び名は港には使わない
    expect(transportName("port", { name: "札幌" })).toBe("札幌港");
    expect(transportName("port", null)).toBe("—");
  });
});

describe("都道府県庁のある市（#277）", () => {
  const m = (id: string, name: string, region: string | null = null) => ({ id, name, prefecture: id.slice(5, 7), region });
  it("政令指定都市は区も、東京都は23区をまとめて数える", () => {
    expect(isCapital(m("muni-10201", "前橋市"))).toBe(true);
    expect(isCapital(m("muni-10202", "高崎市"))).toBe(false);
    expect(isCapital(m("muni-12101", "千葉市中央区", "千葉市"))).toBe(true);
    expect(isCapital(m("muni-13102", "中央区", "区部"))).toBe(true);
    expect(isCapital(m("muni-13201", "八王子市", "多摩"))).toBe(false);
    // 名前が同じ市がほかの県にあっても、その県の県庁所在地だけを数える
    expect(isCapital(m("muni-34202", "山口市"))).toBe(false);
  });
  it("47都道府県すべてに名前がある", () => {
    const names = Array.from({ length: 47 }, (_, i) => capitalName(String(i + 1).padStart(2, "0")));
    expect(names.every((n) => /(市|区)$/.test(n))).toBe(true);
    expect(new Set(names).size).toBe(47);
    expect(capitalName("13")).toBe("東京23区");
  });
});

describe("寄り道で政令指定都市の区を選ぶ", () => {
  it("市の名前で選ぶので、番号の頭が同じ堺市の区は大阪市に混ざらない", () => {
    const list = [
      { id: "muni-27128", name: "大阪市中央区", region: "大阪市" },
      { id: "muni-27141", name: "堺市堺区", region: "堺市" },
      { id: "muni-27201", name: "岸和田市", region: null },
    ];
    expect(wardsOf(list, "大阪市").map((m) => m.id)).toEqual(["muni-27128"]);
    expect(wardsOf(list, "堺市").map((m) => m.id)).toEqual(["muni-27141"]);
  });

  it("本文で、番号の頭3桁で市の区を選んでいない（東京23区の 131 だけは、ほかの市が混ざらない）", () => {
    for (const a of ARTICLES) {
      const src = readFileSync(join(__dirname, "../src/articles", `${a.slug}.astro`), "utf-8");
      const prefixes = [...src.matchAll(/["'`/^]muni-(\d{3})["'`/]/g)].map((m) => m[1]);
      expect(prefixes.filter((x) => x !== "131"), a.slug).toEqual([]);
    }
  });
});
