import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { afterEach, describe, expect, it } from "vitest";
import { bundleValueSummaries, updateManifest } from "../scripts/value-summaries.mjs";
import { legendIn, prefecturesIn, summaryPath, valuesPath } from "../src/lib/valueFiles";
import type { SummaryFile } from "../src/lib/types";

const dirs: string[] = [];
afterEach(() => {
  for (const d of dirs.splice(0)) rmSync(d, { recursive: true, force: true });
});

function release(files: Record<string, unknown>): string {
  const dir = mkdtempSync(join(tmpdir(), "value-summaries-"));
  dirs.push(dir);
  for (const [path, body] of Object.entries(files)) {
    mkdirSync(dirname(join(dir, path)), { recursive: true });
    writeFileSync(join(dir, path), JSON.stringify(body));
  }
  return dir;
}

const legend = (id: string, period: string) => ({ indicator_id: id, period, method: "nice", scheme: "blues", levels: {} });
const values = (id: string, period: string, level: string, rows: unknown[]) =>
  ({ indicator_id: id, period, level, unit: "人", boundary_version: "census2020", rows });
const prefRow = { entity_id: "pref-13", value: 100, status: "observed" };

describe("bundleValueSummaries", () => {
  it("凡例と都道府県の値を指標ごとに全時点で1ファイルにまとめ、元のファイルを消す。市区町村・町丁目の値は残す", () => {
    const dir = release({
      "values/pop/2020-10-01/legend.json": legend("pop", "2020-10-01"),
      "values/pop/2020-10-01/prefectures.json": values("pop", "2020-10-01", "prefecture", [prefRow]),
      "values/pop/2020-10-01/municipalities.json": values("pop", "2020-10-01", "municipality", []),
      "values/pop/2020-10-01/13.json": values("pop", "2020-10-01", "small_area", []),
      // 都道府県の値がない時点（市区町村だけの指標・時点）
      "values/pop/2025-10-01/legend.json": legend("pop", "2025-10-01"),
      "values/pop/2025-10-01/municipalities.json": values("pop", "2025-10-01", "municipality", []),
      "values/tax/2024/legend.json": legend("tax", "2024"),
      "values/tax/2024/prefectures.json": values("tax", "2024", "prefecture", [prefRow]),
      "areas.json": { prefectures: [] },
    });
    const { removed, written } = bundleValueSummaries(dir);
    expect(written).toEqual(["values/pop/summary.json", "values/tax/summary.json"]);
    expect(removed).toEqual([
      "values/pop/2020-10-01/legend.json", "values/pop/2020-10-01/prefectures.json",
      "values/pop/2025-10-01/legend.json",
      "values/tax/2024/legend.json", "values/tax/2024/prefectures.json",
    ]);
    for (const path of removed) expect(existsSync(join(dir, path)), path).toBe(false);
    for (const path of ["values/pop/2020-10-01/municipalities.json", "values/pop/2020-10-01/13.json",
      "values/pop/2025-10-01/municipalities.json", "areas.json"]) expect(existsSync(join(dir, path)), path).toBe(true);

    const pop = JSON.parse(readFileSync(join(dir, summaryPath("pop")), "utf8")) as SummaryFile;
    expect(pop.indicator_id).toBe("pop");
    expect(Object.keys(pop.periods)).toEqual(["2020-10-01", "2025-10-01"]);
    expect(legendIn(pop, "2020-10-01")).toEqual(legend("pop", "2020-10-01"));
    expect(prefecturesIn(pop, "2020-10-01")?.rows).toEqual([prefRow]);
    expect(legendIn(pop, "2025-10-01")?.period).toBe("2025-10-01");
    expect(prefecturesIn(pop, "2025-10-01")).toBeNull();
    // ない時点は null
    expect(legendIn(pop, "2015-10-01")).toBeNull();
    expect(prefecturesIn(pop, "2015-10-01")).toBeNull();
  });

  it("values がない公開版では何もしない", () => {
    expect(bundleValueSummaries(release({ "areas.json": {} }))).toEqual({ removed: [], written: [] });
  });
});

describe("updateManifest", () => {
  it("消したファイルを一覧から除き、まとめたファイルを足して、数と容量を数え直す", () => {
    const dir = release({
      "values/pop/2020-10-01/legend.json": legend("pop", "2020-10-01"),
      "values/pop/2020-10-01/municipalities.json": values("pop", "2020-10-01", "municipality", []),
    });
    const file = (path: string, bytes: number) => ({ path, bytes, gzip_bytes: 1, sha256: "x" });
    const manifest = {
      release_id: "r1",
      size: { file_count: 3, total_bytes: 330, total_gzip_bytes: 3, initial_load_gzip_bytes: 9 },
      files: [file("areas.json", 10), file("values/pop/2020-10-01/legend.json", 20), file("values/pop/2020-10-01/municipalities.json", 300)],
    };
    const out = updateManifest(manifest, dir, bundleValueSummaries(dir));
    expect(out.files.map((f: { path: string }) => f.path)).toEqual([
      "areas.json", "values/pop/2020-10-01/municipalities.json", "values/pop/summary.json",
    ]);
    const summary = out.files[2];
    const body = readFileSync(join(dir, "values/pop/summary.json"));
    expect(summary.bytes).toBe(body.length);
    expect(summary.sha256).toMatch(/^[0-9a-f]{64}$/);
    expect(out.size.file_count).toBe(3);
    expect(out.size.total_bytes).toBe(10 + 300 + body.length);
    // 数え直さない項目はそのまま
    expect(out.size.initial_load_gzip_bytes).toBe(9);
    expect(out.release_id).toBe("r1");
  });
});

describe("valuesPath", () => {
  it("市区町村・町丁目の値は時点ごとのファイル", () => {
    expect(valuesPath("pop", "2020-10-01", "municipalities")).toBe("values/pop/2020-10-01/municipalities.json");
    expect(valuesPath("pop", "2020-10-01", "13")).toBe("values/pop/2020-10-01/13.json");
  });
});
