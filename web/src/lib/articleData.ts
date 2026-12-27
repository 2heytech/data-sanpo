// 寄り道の本文で使う数値・地域名（ビルド時だけ）。本文に数値を手で書かず、公開データから出すためのもの。
// 実データで、本文が前提にしている値・地域が見つからないときは例外を投げてビルドを止める
// （データを差し替えたあとに、本文と表が食い違ったまま公開しないため。設計変更記録 #126）。
// 開発用の架空データ（fixture）や都道府県を絞ったプレビューでは地域も値も足りないので、止めずに「—」を出す。
import {
  loadAreas, loadFacilityPoints, loadIndicators, loadLandPoints, loadPlace, loadSmallAreaRows, loadSmallAreas, loadStations, loadValues, RELEASE,
} from "./data";
import { formatNumber, formatValue, ranked } from "./format";
import type {
  FacilityPoint, Indicator, LandPoint, LandPriceFile, Station, TransportFile, TransportPoint, ValueRow, WeatherElement, WeatherFile, WeatherStation,
} from "./types";

/** small_area は町丁・字等（全国。compareRanking で町丁目の人口の増え方を並べるときなど） */
export type ArticleLevel = "municipality" | "prefecture" | "small_area";

const CHUNK: Record<Exclude<ArticleLevel, "small_area">, string> = { municipality: "municipalities", prefecture: "prefectures" };
export const LEVEL_NAME: Record<ArticleLevel, string> = { municipality: "市区町村", prefecture: "都道府県", small_area: "町丁・字等" };

export class ArticleDataError extends Error {}

/** 本文の前提が崩れたとき。全国の実データなら止め、架空データ・絞ったプレビューなら null を返す */
function fail(message: string): null {
  if (RELEASE.is_fixture || RELEASE.is_partial) return null;
  throw new ArticleDataError(`寄り道: ${message}（本文を実データに合わせて直してください）`);
}

export function indicator(id: string): Indicator | null {
  return loadIndicators().find((i) => i.id === id) ?? fail(`指標 ${id} がありません`);
}

/**
 * 指標・時点・粒度の値の行（市区町村は地図にある市区町村だけ）。ないときは空。
 * 町丁・字等は都道府県ごとのファイルを全国分読み、値のある行だけを返す（大きいので、とっておかずに読むたびに捨てる）
 */
export function rows(id: string, period: string, level: ArticleLevel): ValueRow[] {
  if (level === "small_area") {
    const list = loadSmallAreaRows(id, period, loadAreas().prefectures.map((p) => p.code));
    if (list.length === 0) fail(`${id} の ${period} の町丁・字等の値がありません`);
    return list;
  }
  const file = loadValues(id, period, CHUNK[level]);
  if (!file) {
    fail(`${id} の ${period} の${LEVEL_NAME[level]}の値がありません`);
    return [];
  }
  if (level === "prefecture") return file.rows;
  const known = new Set(loadAreas().municipalities.map((m) => m.id));
  return file.rows.filter((r) => known.has(r.entity_id));
}

/** 地域名。市区町村は「〇〇町（〇〇県）」の形（with_pref=false で県名なし）。町丁・字等は名前だけ */
export function areaName(entityId: string, withPref = true): string {
  const areas = loadAreas();
  if (entityId.startsWith("area-")) {
    return loadSmallAreas(entityId.slice(5, 10))?.find((a) => a.id === entityId)?.name ?? fail(`地域 ${entityId} がありません`) ?? "—";
  }
  if (entityId.startsWith("pref-")) {
    return areas.prefectures.find((p) => p.id === entityId)?.name ?? fail(`地域 ${entityId} がありません`) ?? "—";
  }
  const m = areas.municipalities.find((x) => x.id === entityId);
  if (!m) return fail(`地域 ${entityId} がありません`) ?? "—";
  const pref = areas.prefectures.find((p) => p.code === m.prefecture)?.name ?? "";
  return withPref ? `${m.name}（${pref}）` : m.name;
}

/** 地域の値を、本文に書く形（単位つき。「64件」のように数と単位を詰める）で。値がない・地域がないときは実データなら止める。町丁・字等（area-）も使える */
export function value(id: string, period: string, entityId: string): string {
  const ind = indicator(id);
  if (!ind) return "—";
  const row = rowOf(id, period, entityId);
  if (!row || row.value === null) return fail(`${id} の ${period} に ${entityId} の値がありません`) ?? "—";
  return formatValue(row, ind, { inText: true });
}

/** 地域の行。町丁・字等（area-）は、その都道府県のファイルから */
function rowOf(id: string, period: string, entityId: string): ValueRow | undefined {
  return entityId.startsWith("area-")
    ? loadValues(id, period, entityId.slice(5, 7))?.rows.find((r) => r.entity_id === entityId)
    : rows(id, period, entityId.startsWith("pref-") ? "prefecture" : "municipality").find((r) => r.entity_id === entityId);
}

/**
 * 全国の値。率は都道府県の分子・分母の合計から計算し（率の平均にしない）、数は都道府県の値の合計。
 * 値のない都道府県が1つでもあれば全国の値は出さない（欠けた合計を全国の値として書かない）。
 */
export function nationalValue(id: string, period: string): string {
  const ind = indicator(id);
  const v = nationalRaw(id, period);
  if (!ind || v === null) return "—";
  return formatValue({ value: v, status: "derived" }, ind, { inText: true });
}

/** 全国の値そのもの（nationalValue と同じ計算。本文で単位を変えて書くとき）。出せないときは実データなら止める */
export function nationalRaw(id: string, period: string): number | null {
  const ind = indicator(id);
  if (!ind) return null;
  const prefs = rows(id, period, "prefecture");
  if (prefs.length === 0 || prefs.some((r) => r.value === null)) return fail(`${id} の ${period} に値のない都道府県があります`);
  if (ind.kind === "count") return prefs.reduce((s, r) => s + (r.value as number), 0);
  if (prefs.some((r) => r.numerator === undefined || r.denominator === undefined)) {
    return fail(`${id} の ${period} の都道府県に分子・分母がありません`);
  }
  const num = prefs.reduce((s, r) => s + r.numerator!, 0);
  const den = prefs.reduce((s, r) => s + r.denominator!, 0);
  return (num / den) * (ind.scale ?? 1);
}

/** 値のある地域の数と、条件に当てはまる地域の数（prefCode を渡すと、その都道府県の市区町村だけで数える） */
export function count(id: string, period: string, level: ArticleLevel, test: (v: number) => boolean = () => true, prefCode?: string): string {
  const vals = rows(id, period, level).filter((r) => r.value !== null && (!prefCode || r.entity_id.startsWith(`muni-${prefCode}`)))
    .map((r) => r.value as number);
  if (vals.length === 0) return fail(`${id} の ${period} に値がありません`) ?? "—";
  return formatNumber(vals.filter(test).length, 0);
}

export interface ArticleRankRow extends ValueRow {
  rank: number;
}

/** 市区町村の種類（名前の最後の字）。政令指定都市の区・東京都の特別区は「区」 */
export type MuniKind = "市" | "町" | "村" | "区";

/**
 * 順位の表の行。order="high" は大きい順、"low" は小さい順（順位も小さい方から数える）。
 * expect に挙げた地域が上から n 件に入っていなければ、実データでは止める（本文でその地域を挙げているため）。
 * kind を渡すと、その種類の市区町村（市だけ・村だけなど）の中で数える。atLeast を渡すと、その値以上だけを並べる
 */
export function ranking(id: string, period: string, level: ArticleLevel, order: "high" | "low", n: number, expect: string[] = [],
  opts: { kind?: MuniKind; atLeast?: number } = {}): ArticleRankRow[] {
  const names = opts.kind ? new Map(loadAreas().municipalities.map((m) => [m.id, m.name])) : null;
  const all = rows(id, period, level).filter((r) => (!names || names.get(r.entity_id)?.endsWith(opts.kind!))
    && (opts.atLeast === undefined || (r.value !== null && r.value >= opts.atLeast)));
  const list = order === "high"
    ? ranked(all)
    : ranked(all.map((r) => ({ ...r, value: r.value === null ? null : -r.value }))).map((r) => ({ ...r, value: r.value === null ? null : -r.value }));
  const top = list.slice(0, n);
  const missing = expect.filter((e) => !top.some((r) => r.entity_id === e));
  if (missing.length) fail(`${id} の ${period} の${order === "high" ? "上位" : "下位"}${n}に ${missing.join("・")} が入っていません`);
  return top;
}

/** 順位（大きい方から。同じ値は同じ順位）と、値のある地域の数 */
export function rankOf(id: string, period: string, entityId: string): string {
  const level: ArticleLevel = entityId.startsWith("pref-") ? "prefecture" : "municipality";
  const list = ranked(rows(id, period, level));
  const r = list.find((x) => x.entity_id === entityId);
  if (!r) return fail(`${id} の ${period} に ${entityId} の順位がありません`) ?? "—";
  return `${formatNumber(list.length, 0)}${level === "prefecture" ? "都道府県" : "市区町村"}中${formatNumber(r.rank, 0)}位`;
}

/** 地域の値そのもの（本文で単位を変えて書くとき。例: 百万円 → 億円）。値がないときは実データなら止める。町丁・字等（area-）も使える */
export function raw(id: string, period: string, entityId: string): number | null {
  const row = rowOf(id, period, entityId);
  if (!row || row.value === null) return fail(`${id} の ${period} に ${entityId} の値がありません`);
  return row.value;
}

/** 百万円の値を「約230億円」の形に（1億円未満は百万円のまま） */
export function oku(millionYen: number | null): string {
  if (millionYen === null) return "—";
  return millionYen >= 100 ? `約${formatNumber(Math.round(millionYen / 100), 0)}億円` : `${formatNumber(millionYen, 0)}百万円`;
}

/** 円の値を「約1,810万円」の形に（本文で読みやすく書くため。表は元の値のまま） */
export function manYen(yen: number | null): string {
  if (yen === null) return "—";
  return `約${formatNumber(Math.round(yen / 10000), 0)}万円`;
}

/** 数を「6万6,680」「1億2,297万」の形に（1万未満は「4,575」のまま）。本文で人数や戸数を書くとき */
export function man(n: number | null): string {
  if (n === null) return "—";
  const r = Math.round(n);
  if (r < 10000) return formatNumber(r, 0);
  const oku = Math.floor(r / 1e8);
  const man = Math.floor((r % 1e8) / 10000);
  const rest = r % 10000;
  return `${oku ? `${formatNumber(oku, 0)}億` : ""}${man ? `${formatNumber(man, 0)}万` : ""}${rest ? formatNumber(rest, 0) : ""}`;
}

/** 数を「約117万」「約1万4,700」「約5,800」の形に丸める（10万以上は万、千以上は百の位まで）。step を渡すと、その位で丸める（1000 なら「約18万9,000」） */
export function about(n: number | null, step?: number): string {
  if (n === null) return "—";
  const unit = step ?? (n >= 100000 ? 10000 : n >= 1000 ? 100 : 1);
  return `約${man(Math.round(n / unit) * unit)}`;
}

/** 率の分子・分母（例: 空き家率の空き家の数と住宅の数）。ないときは実データなら止める */
export function parts(id: string, period: string, entityId: string): { numerator: number | null; denominator: number | null } {
  const row = rows(id, period, entityId.startsWith("pref-") ? "prefecture" : "municipality").find((r) => r.entity_id === entityId);
  if (!row || row.numerator === undefined || row.denominator === undefined) {
    fail(`${id} の ${period} に ${entityId} の分子・分母がありません`);
    return { numerator: null, denominator: null };
  }
  return { numerator: row.numerator, denominator: row.denominator };
}

/** 順位の数（大きい方から。同じ値は同じ順位）。順位がないときは実データなら止める */
export function rankNumber(id: string, period: string, entityId: string): number | null {
  const level: ArticleLevel = entityId.startsWith("pref-") ? "prefecture" : "municipality";
  const r = ranked(rows(id, period, level)).find((x) => x.entity_id === entityId);
  if (!r || r.value === null) return fail(`${id} の ${period} に ${entityId} の順位がありません`);
  return r.rank;
}

/** 本文の前提（「AはBより広い」など）を確かめる。崩れていれば実データでは止める */
export function check(condition: boolean, message: string): void {
  if (!condition) fail(message);
}

/**
 * 時点を追うごとに続けて増えた地域と、最初の時点から最後の時点までの増加率（%、2つの時点の値から計算）。
 * どれかの時点に値のない地域は除き（0 にしない）、total はすべての時点に値のある地域の数
 */
export function steadyGrowth(id: string, periods: string[], level: ArticleLevel): { rows: ArticleRankRow[]; total: number } {
  const byPeriod = periods.map((p) => new Map(rows(id, p, level).map((r) => [r.entity_id, r.value])));
  const grew: ValueRow[] = [];
  let total = 0;
  for (const entity of byPeriod[0].keys()) {
    const vals = byPeriod.map((m) => m.get(entity) ?? null);
    if (vals.some((v) => v === null)) continue;
    total++;
    const v = vals as number[];
    if (v[0] > 0 && v.every((x, i) => i === 0 || x > v[i - 1])) {
      grew.push({ entity_id: entity, value: (v[v.length - 1] / v[0] - 1) * 100, status: "derived",
        numerator: v[v.length - 1] - v[0], denominator: v[0] });
    }
  }
  if (total === 0) fail(`${id} の ${periods.join("・")} に値がありません`);
  return { rows: ranked(grew), total };
}

export interface ArticleCompareRow {
  entity_id: string;
  rank: number;
  from: ValueRow;
  to: ValueRow;
  /** 後の値 ÷ 前の値（前の値が 0 以下のときは NaN。by: "difference" のときだけ起きる） */
  ratio: number;
  /** 後の値 − 前の値 */
  difference: number;
}

/**
 * 2つの時点の値を地域ごとに並べ、後の値÷前の値（倍率）の順に並べる。時点ごとに指標が違ってもよい
 * （例: 1920年は「人口（1920年からの推移）」、2025年は「人口」）。どちらかの値がない地域は除き（0 にしない）、
 * expect に挙げた地域が上から n 件に入っていなければ実データでは止める（ranking と同じ）。
 * 2つの指標の割合（例: 宿泊業で働く人÷働く人）にも使う。minFrom を渡すと、前の値がそれ未満の地域を除く（小さな数の割合が極端になるため）。
 * by: "difference" では、後の値 − 前の値（割合の指標なら何ポイント増えたか）の順に並べる（#251）
 */
export function compareRanking(from: { id: string; period: string }, to: { id: string; period: string }, level: ArticleLevel,
  order: "high" | "low", n: number, expect: string[] = [],
  opts: { minFrom?: number; by?: "ratio" | "difference" } = {}): ArticleCompareRow[] {
  const by = opts.by ?? "ratio";
  const before = new Map(rows(from.id, from.period, level).map((r) => [r.entity_id, r]));
  const pairs = rows(to.id, to.period, level).flatMap((r) => {
    const b = before.get(r.entity_id);
    if (!b || b.value === null || r.value === null) return [];
    // 倍率は前の値が 0 以下だと求められない。差（to − from、割合の指標なら何ポイント増えたか）は 0 でも求められる
    if (by === "ratio" && b.value <= 0) return [];
    if (opts.minFrom !== undefined && b.value < opts.minFrom) return [];
    return [{ entity_id: r.entity_id, from: b, to: r, ratio: b.value > 0 ? r.value / b.value : Number.NaN, difference: r.value - b.value }];
  });
  if (pairs.length === 0) fail(`${from.id} の ${from.period} と ${to.id} の ${to.period} に、両方の値のある地域がありません`);
  const key = (p: (typeof pairs)[number]) => (by === "ratio" ? p.ratio : p.difference);
  const sign = order === "high" ? -1 : 1;
  const sorted = pairs.sort((a, b) => sign * (key(a) - key(b)));
  let rank = 0;
  const list = sorted.map((p, i) => {
    if (i === 0 || key(p) !== key(sorted[i - 1])) rank = i + 1;
    return { ...p, rank };
  });
  const top = list.slice(0, n);
  const missing = expect.filter((e) => !top.some((r) => r.entity_id === e));
  if (missing.length) {
    fail(`${from.id}→${to.id} の${by === "ratio" ? "倍率" : "差"}の${order === "high" ? "上位" : "下位"}${n}に ${missing.join("・")} が入っていません`);
  }
  return top;
}

/** 地域の値がいちばん大きかった時点（複数の指標・時点をまとめて見る。同じ値なら新しい方）。値のない時点は飛ばす */
export function peakPeriod(series: { id: string; period: string }[], entityId: string): { period: string; value: number } | null {
  let best: { period: string; value: number } | null = null;
  const level: ArticleLevel = entityId.startsWith("pref-") ? "prefecture" : "municipality";
  for (const s of series) {
    const v = rows(s.id, s.period, level).find((r) => r.entity_id === entityId)?.value ?? null;
    if (v !== null && (!best || v >= best.value)) best = { period: s.period, value: v };
  }
  if (!best) fail(`${entityId} の値がどの時点にもありません`);
  return best;
}

/** 市区町村の一覧から、その政令指定都市の区だけを選ぶ（municipality の region が市の名前） */
export function wardsOf<T extends { name: string; region?: string | null }>(municipalities: T[], city: string): T[] {
  return municipalities.filter((m) => m.region === city && m.name.startsWith(city));
}

/**
 * 政令指定都市の区の id。番号の頭（muni-271…）で選ぶと、大阪市に堺市の区が混ざる（川崎市と相模原市なども同じ）ので、名前で選ぶ。
 * wards は区の数で、合わないときは実データなら止める
 */
export function cityWards(city: string, wards: number): Set<string> {
  const ids = new Set(wardsOf(loadAreas().municipalities, city).map((m) => m.id));
  if (ids.size !== wards) fail(`${city} の区が ${wards} ではなく ${ids.size} です`);
  return ids;
}

/**
 * 政令指定都市ごとの、区の値の合計（区ごとの値しかない指標で、市全体と比べるため）。
 * 値のない区が1つでもある市は value を null にする（欠けた合計を市の値にしない）。大きい順
 */
export function cityTotals(id: string, period: string): { city: string; value: number | null; wards: number }[] {
  const byId = new Map(rows(id, period, "municipality").map((r) => [r.entity_id, r.value]));
  const cities = new Map<string, (number | null)[]>();
  for (const m of loadAreas().municipalities) {
    if (!m.region?.endsWith("市") || !m.name.startsWith(m.region)) continue;
    cities.set(m.region, [...(cities.get(m.region) ?? []), byId.get(m.id) ?? null]);
  }
  return [...cities].map(([city, vals]) => ({
    city, wards: vals.length, value: vals.some((v) => v === null) ? null : vals.reduce<number>((s, v) => s + v!, 0),
  })).sort((a, b) => (b.value ?? -Infinity) - (a.value ?? -Infinity));
}

/** 政令指定都市の区の値の合計（cityTotals の1市分）。値がない・市がないときは実データなら止める */
export function cityTotal(id: string, period: string, city: string): number | null {
  const hit = cityTotals(id, period).find((c) => c.city === city);
  if (!hit || hit.value === null) return fail(`${id} の ${period} に ${city} の区の合計がありません`);
  return hit.value;
}

/** 駅（名前と事業者で探す。地図に重ねる「駅」の点）。見つからないときは実データなら止める */
export function station(name: string, operator: string): Station | null {
  return loadStations().stations.find((s) => s.name === name && s.operator === operator)
    ?? fail(`駅 ${name}（${operator}）がありません`);
}

/** 駅の年度の乗降客数（年度は "2019-04-01" の形）。値がないときは実データなら止める */
export function stationCount(s: Station | null, period: string): number | null {
  const i = loadStations().periods.indexOf(period);
  const v = s && i >= 0 ? s.values[i] : null;
  if (v === null || v === undefined) return fail(`駅 ${s?.name ?? "?"} の ${period} の乗降客数がありません`);
  return v;
}

export interface StationChangeRow {
  station: Station;
  rank: number;
  from: number;
  to: number;
  /** 後の年度 ÷ 前の年度 */
  ratio: number;
}

/**
 * 2つの年度の乗降客数を駅ごとに比べる（同じ事業者の値どうし。事業者の違う値は足さない）。
 * 比べる駅は、since から from までの毎年度と to に値があり、from の値が min 以上 max 未満の駅
 * （開業して間もない駅の伸びや、数え方の違いで値が大きく動く大きな駅を除くため）。倍率の大きい順
 */
export function stationChanges(from: string, to: string, opts: { since: string; min: number; max: number }): StationChangeRow[] {
  const { periods, stations } = loadStations();
  const [s0, f, t] = [periods.indexOf(opts.since), periods.indexOf(from), periods.indexOf(to)];
  if (s0 < 0 || f < 0 || t < 0) {
    fail(`駅の乗降客数に ${opts.since}・${from}・${to} の年度がありません`);
    return [];
  }
  const pairs = stations.flatMap((s) => {
    const a = s.values[f], b = s.values[t];
    if (a === null || b === null || a < opts.min || a >= opts.max) return [];
    if (s.values.slice(s0, f + 1).some((v) => v === null)) return [];
    return [{ station: s, from: a, to: b, ratio: b / a }];
  });
  if (pairs.length === 0) fail(`駅の乗降客数に ${from} と ${to} の両方の値がある駅がありません`);
  const sorted = pairs.sort((a, b) => b.ratio - a.ratio || a.station.id.localeCompare(b.station.id));
  let rank = 0;
  return sorted.map((p, i) => {
    if (i === 0 || p.ratio !== sorted[i - 1].ratio) rank = i + 1;
    return { ...p, rank };
  });
}

/** stationChanges の上から n 駅。expect に挙げた駅（ID）が入っていなければ実データでは止める */
export function stationRanking(from: string, to: string, opts: { since: string; min: number; max: number }, n: number,
  expect: (Station | null)[] = []): StationChangeRow[] {
  const top = stationChanges(from, to, opts).slice(0, n);
  const missing = expect.filter((e) => !e || !top.some((r) => r.station.id === e.id));
  if (missing.length) fail(`駅の乗降客数の伸びの上位${n}に ${missing.map((e) => e?.name ?? "?").join("・")} が入っていません`);
  return top;
}

/** 国指定文化財などの点（都道府県ごとのファイルを全国分）のうち、条件に当てはまるものの数 */
export function facilityCount(name: string, test: (p: FacilityPoint) => boolean): number | null {
  const points = loadFacilityPoints(name);
  if (points.length === 0) return fail(`点のデータ ${name} がありません`);
  return points.filter(test).length;
}

/** 天気（気象庁の平年値）の観測所と指標（places/weather_normals.json）。公開版にないときは null */
function weatherFile(): WeatherFile | null {
  return loadPlace("weather_normals") as WeatherFile | null;
}

/** 天気の指標（降雪量など）。ないときは実データなら止める */
export function weatherElement(id: string): WeatherElement | null {
  return weatherFile()?.elements.find((e) => e.id === id) ?? fail(`天気の指標 ${id} がありません`);
}

/** 気象庁の観測所（ID と名前で探す。地図に重ねる「天気」の点）。見つからないときは実データなら止める */
export function weatherStation(id: string, name: string): WeatherStation | null {
  return weatherFile()?.stations.find((s) => s.id === id && s.name === name) ?? fail(`観測所 ${name}（${id}）がありません`);
}

/** 観測所の平年値（値のない指標は null。0 にしない） */
export function weatherValue(s: WeatherStation | null, element: string): number | null {
  const v = s?.values[element];
  return v === undefined ? null : v;
}

export interface WeatherRankRow {
  station: WeatherStation;
  rank: number;
  value: number;
}

/** 観測所の月ごとの平年値（month は 1〜12。値のない月は null。0 にしない） */
export function weatherMonthValue(s: WeatherStation | null, element: string, month: number): number | null {
  const v = s?.monthly[element]?.[month - 1];
  return v === undefined ? null : v;
}

export interface WeatherRankOptions {
  /** 1〜12 を渡すと、年の値でなくその月の平年値で並べる（#273） */
  month?: number;
  /** "low" で値の小さい順（既定は大きい順） */
  order?: "high" | "low";
}

/**
 * 天気の指標の値の大きい順（同じ値は同じ順位）。値のない観測所は除く（0 にしない）。
 * opts.month で月の値、opts.order で小さい順にもできる。
 * expect に挙げた観測所が上から n 件に入っていなければ、実データでは止める（ranking と同じ）
 */
export function weatherRanking(element: string, n: number, expect: (WeatherStation | null)[] = [], opts: WeatherRankOptions = {}): WeatherRankRow[] {
  const { month, order = "high" } = opts;
  const sign = order === "low" ? -1 : 1;
  const stations = weatherFile()?.stations ?? [];
  const pick = (s: WeatherStation): number | null => (month ? weatherMonthValue(s, element, month) : weatherValue(s, element));
  const list = stations.flatMap((s) => {
    const v = pick(s);
    return v === null ? [] : [{ station: s, value: v }];
  }).sort((a, b) => sign * (b.value - a.value) || a.station.id.localeCompare(b.station.id));
  if (list.length === 0) fail(`天気の指標 ${element}${month ? `（${month}月）` : ""} の値がありません`);
  let rank = 0;
  const rows = list.map((r, i) => {
    if (i === 0 || r.value !== list[i - 1].value) rank = i + 1;
    return { ...r, rank };
  });
  const top = rows.slice(0, n);
  const missing = expect.filter((e) => !e || !top.some((r) => r.station.id === e.id));
  if (missing.length) fail(`天気の指標 ${element}${month ? `（${month}月）` : ""} の${order === "low" ? "下位" : "上位"}${n}に ${missing.map((e) => e?.name ?? "?").join("・")} が入っていません`);
  return top;
}

/** 地図に重ねる「空港」「港」の点の、年ごとの乗り降りの人数（places/airport_passengers.json・port_passengers.json） */
export type TransportKind = "airport" | "port";
const TRANSPORT = {
  airport: { file: "airport_passengers", place: "空港", total: "空港の乗降客数" },
  port: { file: "port_passengers", place: "港", total: "港の乗降人員" },
} as const;

/** 公開版にないときは null */
function transportFile(kind: TransportKind): TransportFile | null {
  return loadPlace(TRANSPORT[kind].file) as TransportFile | null;
}

/** 時点（「2024-01-01」など）の位置。ないときは実データなら止める */
function transportIndex(kind: TransportKind, period: string): number {
  const i = transportFile(kind)?.periods.findIndex((p) => p.period === period) ?? -1;
  if (i < 0) fail(`${TRANSPORT[kind].total}に ${period} の値がありません`);
  return i;
}

/** 時点の表示（「2024年」など） */
export function transportPeriodLabel(kind: TransportKind, period: string): string {
  return transportFile(kind)?.periods.find((p) => p.period === period)?.label ?? fail(`${TRANSPORT[kind].total}に ${period} の値がありません`) ?? "—";
}

/** ID と名前で探す。見つからないときは実データなら止める */
function transportPoint(kind: TransportKind, id: string, name: string): TransportPoint | null {
  return transportFile(kind)?.points.find((p) => p.id === id && p.name === name) ?? fail(`${TRANSPORT[kind].place} ${name}（${id}）がありません`);
}
export const port = (id: string, name: string) => transportPoint("port", id, name);
export const airport = (id: string, name: string) => transportPoint("airport", id, name);

// 国の表の名前より、ふだんの呼び名のほうが知られている空港
const AIRPORT_NICKNAMES: Record<string, string> = { 東京国際: "羽田", 大阪国際: "伊丹", 札幌: "丘珠" };

/** 空港・港の名前（「厳島港」。「桜島(鹿児島県管理)」は「桜島港（鹿児島県管理）」、「東京国際」は「東京国際空港（羽田）」） */
export function transportName(kind: TransportKind, p: Pick<TransportPoint, "name"> | null): string {
  if (!p) return "—";
  const m = p.name.match(/^(.*?)[(（](.+)[)）]$/);
  const base = m ? m[1] : p.name;
  const note = m?.[2] ?? (kind === "airport" ? AIRPORT_NICKNAMES[base] : undefined);
  const bare = kind === "airport" ? /(空港|飛行場|ヘリポート)$/ : /港$/;
  const full = bare.test(base) ? base : `${base}${TRANSPORT[kind].place}`;
  return note ? `${full}（${note}）` : full;
}

/** 並べる値（values は合計、domestic は国内線・国内航路、international は国際線・外国航路） */
export type TransportKey = "values" | "domestic" | "international";

/** 乗り降りの人数。値のない年は null（0 にしない） */
function transportValueAt(kind: TransportKind, p: TransportPoint | null, period: string, key: TransportKey = "values"): number | null {
  if (!p) return null;
  const v = p[key][transportIndex(kind, period)];
  return v === undefined ? null : v;
}
export const portValue = (p: TransportPoint | null, period: string, key?: TransportKey) => transportValueAt("port", p, period, key);
export const airportValue = (p: TransportPoint | null, period: string, key?: TransportKey) => transportValueAt("airport", p, period, key);

export interface TransportRankRow {
  point: TransportPoint;
  rank: number;
  value: number;
}

/**
 * 乗り降りの多い順（同じ値は同じ順位）。その年の値のない所と 0 の所は除く。
 * expect に挙げた所が上から n 件に入っていなければ、実データでは止める（ranking と同じ）
 */
export function transportRanking(kind: TransportKind, period: string, n: number, expect: (TransportPoint | null)[] = [], key: TransportKey = "values"): TransportRankRow[] {
  const i = transportIndex(kind, period);
  const list = (transportFile(kind)?.points ?? []).flatMap((p) => {
    const v = p[key][i];
    return v === null || v === undefined || v <= 0 ? [] : [{ point: p, value: v }];
  }).sort((a, b) => b.value - a.value || a.point.id.localeCompare(b.point.id));
  if (list.length === 0) fail(`${TRANSPORT[kind].total}の ${period} の値がありません`);
  let rank = 0;
  const rows = list.map((r, k) => {
    if (k === 0 || r.value !== list[k - 1].value) rank = k + 1;
    return { ...r, rank };
  });
  const top = rows.slice(0, n);
  const missing = expect.filter((e) => !e || !top.some((r) => r.point.id === e.id));
  if (missing.length) fail(`${TRANSPORT[kind].total}の上位${n}に ${missing.map((e) => transportName(kind, e)).join("・")} が入っていません`);
  return top;
}

/** 順位（その年の値のある所の中で。同じ値は同じ順位）。ないときは実データなら止める */
export function transportRank(kind: TransportKind, p: TransportPoint | null, period: string, key: TransportKey = "values"): number | null {
  if (!p) return null;
  return transportRanking(kind, period, Infinity, [], key).find((r) => r.point.id === p.id)?.rank
    ?? fail(`${transportName(kind, p)} の ${period} の順位がありません`);
}

// 地価公示の地点（places/land_price）。同じ地点の2つの年の価格を比べる（地点の入れ替わりの影響を受けない）
let landPointCache: LandPoint[] | undefined;
function landPoints(): LandPoint[] {
  landPointCache ??= loadLandPoints("land_price");
  return landPointCache;
}

function landFile(): LandPriceFile | null {
  return loadPlace("land_price") as LandPriceFile | null;
}

/** 地価公示の年（「2026-01-01」など）の位置。ないときは実データなら止める */
function landIndex(period: string): number {
  const i = landFile()?.periods.findIndex((p) => p.period === period) ?? -1;
  if (i < 0) fail(`地価公示に ${period} の価格がありません`);
  return i;
}

/** 地価公示の年の表示（「2026年」） */
export function landYear(period: string): string {
  const label = landFile()?.periods.find((p) => p.period === period)?.label;
  return label ? label.replace(/\d+月\d+日.*$/, "") : (fail(`地価公示に ${period} の価格がありません`) ?? "—");
}

/** 地価公示の標準地（ID と標準地の番号「千歳5-4」で探す）。見つからないときは実データなら止める */
export function landPoint(id: string, name: string): LandPoint | null {
  return landPoints().find((p) => p.id === id && p.name === name) ?? fail(`地価公示の標準地 ${name}（${id}）がありません`);
}

/** 標準地の価格（円/㎡）。その年の価格がないときは null（0 にしない） */
export function landValue(p: LandPoint | null, period: string): number | null {
  if (!p) return null;
  const i = landIndex(period);
  const v = i < 0 ? undefined : p.values[i];
  return v === undefined || v === null || v <= 0 ? null : v;
}

/** 標準地の所在地（都道府県名を除き、数字は半角に。「千歳市幸町3丁目19番2」） */
export function landAddress(p: LandPoint | null): string {
  if (!p?.address) return p?.name ?? "—";
  return p.address.replace(/^\S+\s+/, "").normalize("NFKC");
}

export interface LandChangeRow {
  point: LandPoint;
  rank: number;
  from: number;
  to: number;
  /** to ÷ from（何倍になったか） */
  ratio: number;
}

/**
 * 用途（"000" 住宅地・"005" 商業地など）ごとに、2つの年の両方に価格のある標準地を、何倍になったかの大きい順に並べる
 * （同じ倍率は同じ順位）。どちらかの年に価格のない地点は除く（0 にしない）
 */
export function landChanges(use: string, from: string, to: string): LandChangeRow[] {
  const a = landIndex(from);
  const b = landIndex(to);
  if (a < 0 || b < 0) return [];
  const list = landPoints().flatMap((p) => {
    const x = p.values[a];
    const y = p.values[b];
    return p.use !== use || !x || !y || x <= 0 || y <= 0 ? [] : [{ point: p, from: x, to: y, ratio: y / x }];
  }).sort((s, t) => t.ratio - s.ratio || s.point.id.localeCompare(t.point.id));
  if (list.length === 0) fail(`地価公示の ${from}・${to} に、用途 ${use} の価格のある地点がありません`);
  let rank = 0;
  return list.map((r, k) => {
    if (k === 0 || r.ratio !== list[k - 1].ratio) rank = k + 1;
    return { ...r, rank };
  });
}

/** landChanges の上から n 件。expect に挙げた標準地が入っていなければ、実データでは止める（ranking と同じ） */
export function landChangeRanking(use: string, from: string, to: string, n: number, expect: (LandPoint | null)[] = []): LandChangeRow[] {
  const top = landChanges(use, from, to).slice(0, n);
  const missing = expect.filter((e) => !e || !top.some((r) => r.point.id === e.id));
  if (missing.length) fail(`地価公示の上昇率の上位${n}に ${missing.map((e) => e?.name ?? "（見つからない地点）").join("・")} が入っていません`);
  return top;
}

// 都道府県庁のある市。東京都は、国土交通省の「都道府県庁所在地の商業地『最高』価格」と同じく23区をまとめて1つと見る
const CAPITAL_CITY: Record<string, string> = {
  "01": "札幌市", "02": "青森市", "03": "盛岡市", "04": "仙台市", "05": "秋田市", "06": "山形市", "07": "福島市", "08": "水戸市",
  "09": "宇都宮市", "10": "前橋市", "11": "さいたま市", "12": "千葉市", "14": "横浜市", "15": "新潟市", "16": "富山市", "17": "金沢市",
  "18": "福井市", "19": "甲府市", "20": "長野市", "21": "岐阜市", "22": "静岡市", "23": "名古屋市", "24": "津市", "25": "大津市",
  "26": "京都市", "27": "大阪市", "28": "神戸市", "29": "奈良市", "30": "和歌山市", "31": "鳥取市", "32": "松江市", "33": "岡山市",
  "34": "広島市", "35": "山口市", "36": "徳島市", "37": "高松市", "38": "松山市", "39": "高知市", "40": "福岡市", "41": "佐賀市",
  "42": "長崎市", "43": "熊本市", "44": "大分市", "45": "宮崎市", "46": "鹿児島市", "47": "那覇市",
};

/** 都道府県庁のある市の名前（東京都は「東京23区」） */
export function capitalName(prefecture: string): string {
  return prefecture === "13" ? "東京23区" : CAPITAL_CITY[prefecture] ?? "—";
}

/** 都道府県庁のある市（政令指定都市は区も、東京都は23区）か */
export function isCapital(m: { id: string; name: string; prefecture: string; region?: string | null }): boolean {
  if (m.prefecture === "13") return m.name.endsWith("区");
  return m.name === CAPITAL_CITY[m.prefecture] || m.region === CAPITAL_CITY[m.prefecture];
}

export interface LandTopRow {
  /** 都道府県のコード */
  prefecture: string;
  rank: number;
  value: number;
  /** いちばん高い標準地（同じ価格なら全部） */
  points: LandPoint[];
  /** 都道府県庁のある市の中にあるか */
  inCapital: boolean;
}

/** 都道府県ごとに、その年の地価公示の価格がいちばん高い標準地（用途を問わない）を、価格の高い順に並べる */
export function landTops(period: string): LandTopRow[] {
  const munis = new Map(loadAreas().municipalities.map((m) => [m.id, m]));
  const best = new Map<string, { value: number; points: LandPoint[] }>();
  for (const p of landPoints()) {
    const code = munis.get(p.municipality_id)?.prefecture;
    const v = landValue(p, period);
    if (!code || v === null) continue;
    const b = best.get(code);
    if (!b || v > b.value) best.set(code, { value: v, points: [p] });
    else if (v === b.value) b.points.push(p);
  }
  if (best.size !== 47) fail(`地価公示の ${period} に、価格のある都道府県が47ありません（${best.size}）`);
  const list = [...best].map(([prefecture, b]) => ({ prefecture, ...b, inCapital: b.points.some((p) => isCapital(munis.get(p.municipality_id)!)) }))
    .sort((a, b) => b.value - a.value || a.prefecture.localeCompare(b.prefecture));
  return list.map((r) => ({ ...r, rank: list.findIndex((x) => x.value === r.value) + 1 }));
}

export interface LandAboveCapitalRow {
  point: LandPoint;
  value: number;
  prefecture: string;
  /** 都道府県庁のある市でいちばん高い標準地の価格 */
  capital: number;
  /** value ÷ capital */
  ratio: number;
}

/**
 * 都道府県庁のある市のどの標準地よりも価格の高い標準地がある市区町村ごとに、いちばん高い標準地を1つずつ、倍率の大きい順に並べる
 */
export function landAboveCapital(period: string): LandAboveCapitalRow[] {
  const munis = new Map(loadAreas().municipalities.map((m) => [m.id, m]));
  const priced = landPoints().flatMap((point) => {
    const m = munis.get(point.municipality_id);
    const v = landValue(point, period);
    return m && v !== null ? [{ point, m, v }] : [];
  });
  const capital = new Map<string, number>();
  for (const { m, v } of priced) if (isCapital(m)) capital.set(m.prefecture, Math.max(v, capital.get(m.prefecture) ?? 0));
  if (capital.size !== 47) fail(`地価公示の ${period} に、都道府県庁のある市の価格が47ありません（${capital.size}）`);
  const best = new Map<string, LandAboveCapitalRow>();
  for (const { point, m, v } of priced) {
    const c = capital.get(m.prefecture);
    if (c === undefined || v <= c || v <= (best.get(m.id)?.value ?? 0)) continue;
    best.set(m.id, { point, value: v, prefecture: m.prefecture, capital: c, ratio: v / c });
  }
  return [...best.values()].sort((a, b) => b.ratio - a.ratio || a.point.id.localeCompare(b.point.id));
}
