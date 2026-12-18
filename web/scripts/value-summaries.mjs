// 公開版の凡例（values/<指標>/<時点>/legend.json）と都道府県の値（同 prefectures.json）を、指標ごとに全時点で
// 1ファイル（values/<指標>/summary.json）にまとめ、元のファイルを消す（設計変更記録 #272）。
// Cloudflare Workers の無料枠は1版の静的ファイルが2万までで、この2種類だけで指標×時点ごとに約2,700あった。
// どちらも小さく（凡例は約0.4KB、都道府県の値は約4KB）、地図は指標を開くたびに両方を読むので、まとめても読む量はほとんど
// 変わらない（まとめた後は圧縮して中央値約1.5KB、最大約13KB）。市区町村・町丁・字等の値は時点ごとのまま。
// prepare-data.mjs が public/data/<公開版>/ にコピーした後に呼ぶ（pipeline の書き出しは変えない。site_only でも公開できる）
import { createHash } from "node:crypto";
import { existsSync, readdirSync, readFileSync, rmSync, statSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { gzipSync } from "node:zlib";

const PARTS = [
  ["legend", "legend.json"],
  ["prefectures", "prefectures.json"],
];

/**
 * releaseDir の values/ の下をまとめる。返り値は消したファイルと書いたファイル（releaseDir からの相対パス、/ 区切り）
 * @param {string} releaseDir
 * @returns {{ removed: string[], written: string[] }}
 */
export function bundleValueSummaries(releaseDir) {
  const valuesDir = join(releaseDir, "values");
  const removed = [];
  const written = [];
  if (!existsSync(valuesDir)) return { removed, written };
  for (const indicatorId of readdirSync(valuesDir).sort()) {
    const indicatorDir = join(valuesDir, indicatorId);
    if (!statSync(indicatorDir).isDirectory()) continue;
    const periods = {};
    for (const period of readdirSync(indicatorDir).sort()) {
      const periodDir = join(indicatorDir, period);
      if (!statSync(periodDir).isDirectory()) continue;
      for (const [key, name] of PARTS) {
        const file = join(periodDir, name);
        if (!existsSync(file)) continue;
        (periods[period] ??= {})[key] = JSON.parse(readFileSync(file, "utf8"));
        rmSync(file);
        removed.push(`values/${indicatorId}/${period}/${name}`);
      }
    }
    if (!Object.keys(periods).length) continue;
    writeFileSync(join(indicatorDir, "summary.json"), JSON.stringify({ indicator_id: indicatorId, periods }));
    written.push(`values/${indicatorId}/summary.json`);
  }
  return { removed, written };
}

/**
 * 公開版の manifest.json のファイルの一覧と数・容量を、まとめた後のファイルに合わせる
 * @param {any} manifest
 * @param {string} releaseDir
 * @param {{ removed: string[], written: string[] }} changes
 */
export function updateManifest(manifest, releaseDir, { removed, written }) {
  const gone = new Set(removed);
  const files = (manifest.files ?? []).filter((f) => !gone.has(f.path));
  for (const path of written) {
    const body = readFileSync(join(releaseDir, path));
    files.push({
      path,
      bytes: body.length,
      gzip_bytes: gzipSync(body, { level: 6 }).length,
      sha256: createHash("sha256").update(body).digest("hex"),
    });
  }
  files.sort((a, b) => (a.path < b.path ? -1 : a.path > b.path ? 1 : 0));
  const size = manifest.size && {
    ...manifest.size,
    file_count: files.length,
    total_bytes: files.reduce((n, f) => n + f.bytes, 0),
    total_gzip_bytes: files.reduce((n, f) => n + f.gzip_bytes, 0),
  };
  return { ...manifest, ...(size ? { size } : {}), files };
}
