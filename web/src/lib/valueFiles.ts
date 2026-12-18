// 値のファイルの場所（設計変更記録 #272）。
// 凡例と都道府県の値は、指標ごとに全時点を values/<指標>/summary.json の1ファイルにまとめてある
// （Web のビルドの前に scripts/value-summaries.mjs が作る）。市区町村の値と、町丁・字等の値（都道府県ごと）は
// 今までどおり時点ごとのファイル。地図（ブラウザ）とページの生成（lib/data.ts）の両方で使う
import type { LegendFile, SummaryFile, ValuesFile } from "./types";

export const summaryPath = (indicatorId: string) => `values/${indicatorId}/summary.json`;

/** 時点ごとの値のファイル。chunk は "municipalities" か町丁・字等の都道府県コード（"prefectures" は summary.json の中） */
export const valuesPath = (indicatorId: string, period: string, chunk: string) =>
  `values/${indicatorId}/${period}/${chunk}.json`;

/** その時点の凡例。ないときは null */
export const legendIn = (summary: SummaryFile, period: string): LegendFile | null =>
  summary.periods[period]?.legend ?? null;

/** その時点の都道府県の値。ないときは null */
export const prefecturesIn = (summary: SummaryFile, period: string): ValuesFile | null =>
  summary.periods[period]?.prefectures ?? null;
