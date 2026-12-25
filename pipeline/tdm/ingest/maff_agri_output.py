"""農林水産省「市町村別農業産出額（推計）」の詳細品目別データ（xlsx、1年1ファイル）を取り込む。

形式（令和6年 index-25.xlsx・平成29年 index-14.xlsx を 2026-10-14 に GitHub Actions から取得して確認）:
  1シート（「R6」「平成29年」など）。1行目が見出し「年次, 都道府県コード, 市町村コード, 全国農業地域, 都道府県,
  市町村, 種別, 部門, 品目, 産出額（千万円）, 全国順位, 県内順位」、2行目から1行に1市町村×1品目（約12万行）。
  都道府県コードは "01" のような文字列のことも数値のこともある。市町村コードは3桁の数値（100 は政令指定都市の
  市全体、東京都の 100 は「特別区」＝23区の合計）。値は数値（千万円）か「-」（該当なし）「x」（秘匿）「…」（不詳）。
  都道府県の合計の行はない。

政令指定都市と東京23区は市全体（区部全体）の値しかなく、区に割り振ると元データより細かくなるので、区には値を
入れない（都道府県の合計には含める）。「-」は産出がないので0、「x」は秘匿、「…」は値なし（0にしない）。
都道府県の値は、農林水産省「生産農業所得統計」の都道府県別農業産出額（公表値）を使う（#155。kind
maff_agri_prefecture、ingest_prefectures）。市町村別の推計は都道府県の値を市町村に割り振ったもので、加工農産物などを
含まないため、市町村の合計は公表の都道府県の値と一致しない。都道府県の表がない年だけ、県内の全市町村の合計
（1つでも秘匿・不詳があれば値なし）にする。
指標は definition の agri_item（「品目」の欄の値。例: 農業産出額・米・野菜計・果実計・畜産計）で選ぶ。

生産農業所得統計の都道府県別の表（「都道府県別農業産出額及び生産農業所得 ア 実額」、e-Stat。2017〜2024年の表を
2026-10-22 に取得して確認。2021年以前は旧形式の .xls）:
  1シート。6〜9行目あたりが見出し（「計」「耕種」「畜産」の行、その下に「小計」「米」「野菜」「果実」などの行。
  2021年以前は「耕　　種」「野　菜」のように全角空白が入り、2017年は「耕種（続き）」「畜産（続き）」もある）。
  1列目が都道府県名（「北海道」「青森」…「沖縄」、2021年以前は「北　　海　　道」）、値は億円の整数で、
  産出額と順位の列が交互に並ぶ。「x」は秘匿、「-」は該当なし（0）。年は表の中にないので sources.toml の year を使う。
"""
from __future__ import annotations

import re
import sqlite3
import zipfile
from collections import defaultdict
from pathlib import Path

from ..db import delete_area_observations, insert_observation
from ..regions import PREFECTURES, prefecture_entity_id
from ..xlsx import read_sheet, sheet_names

KIND = "maff_agri_output"
SUPPRESSED = "x"
ZERO = "-"
# 都道府県別の表の列（見出しの文字）→ 市町村別の表の品目（agri_item）
PREFECTURE_ITEMS = {"計": "農業産出額", "米": "米", "野菜": "野菜計", "果実": "果実計", "畜産": "畜産計"}
# 都道府県別の表の都道府県名（「北海道」「青森」…「沖縄」）→ 都道府県コード
PREFECTURE_NAMES = {n if n == "北海道" else re.sub(r"[都府県]$", "", n): c for c, n in PREFECTURES.items()}


def _code(pref, muni) -> str:
    return f"{int(float(pref)):02d}{int(float(muni)):03d}"


def read_table(path: Path) -> tuple[int, dict[str, dict[str, float | str]]]:
    """(年, 市町村コード5桁 → 品目 → 千万円 の数値か「x」「…」)。"""
    rows = read_sheet(path)
    head = [str(c).strip() if c is not None else "" for c in rows[0]]
    col = {name: head.index(name) for name in ("年次", "都道府県コード", "市町村コード", "品目")}
    value_col = next(i for i, h in enumerate(head) if h.startswith("産出額"))
    out: dict[str, dict[str, float | str]] = defaultdict(dict)
    year = None
    for r in rows[1:]:
        if len(r) <= value_col or r[col["市町村コード"]] in (None, ""):
            continue
        year = year or int(float(r[col["年次"]]))
        v = r[value_col]
        if isinstance(v, str):
            v = v.strip()
            v = 0.0 if v == ZERO else (SUPPRESSED if v.lower() == SUPPRESSED else "…")
        out[_code(r[col["都道府県コード"]], r[col["市町村コード"]])][str(r[col["品目"]]).strip()] = v
    return year, out


def ingest(conn: sqlite3.Connection, path: Path, source_id: str, catalog: dict) -> dict:
    year, table = read_table(path)
    targets = {k: d for k, d in catalog.items() if d.get("source_kind") == KIND}
    munis = {r[0] for r in conn.execute("SELECT entity_id FROM entities WHERE entity_type = 'municipality'")}
    prefs = {r[0] for r in conn.execute("SELECT entity_id FROM entities WHERE entity_type = 'prefecture'")}
    period = dict(period_start=f"{year}-01-01", period_end=f"{year}-12-31", period_kind="calendar_year",
                  source_id=source_id)
    result = {"year": year, "rows": len(table), "prefectures": 0,
              "matched": sum(1 for c in table if f"muni-{c}" in munis),
              "city_only": sorted(c for c in table if f"muni-{c}" not in munis)[:30]}   # 政令指定都市・23区の全体
    for indicator_id, d in targets.items():
        item, scale = d["agri_item"], float(d.get("scale", 1))
        base = dict(indicator_id=indicator_id, definition_version=d["definition_version"], **period)
        totals: dict[str, float | None] = {}
        for code, items in table.items():
            v = items.get(item, "…")
            pref = prefecture_entity_id(code[:2])
            if isinstance(v, float):
                if totals.get(pref, 0.0) is not None:
                    totals[pref] = totals.get(pref, 0.0) + v
            else:
                totals[pref] = None
            entity_id = f"muni-{code}"
            if entity_id not in munis:
                continue   # 政令指定都市・東京23区の全体（区には割り振らない）
            if isinstance(v, float):
                insert_observation(conn, entity_id=entity_id, value=v * scale, status="estimated", **base)
            else:
                insert_observation(conn, entity_id=entity_id, value=None,
                                   status="suppressed" if v == SUPPRESSED else "missing",
                                   method_note="秘匿" if v == SUPPRESSED else None, **base)
        official = _prefectures_from_other_sources(conn, indicator_id, period["period_start"], source_id)
        for pref, total in totals.items():
            if pref not in prefs or pref in official:
                continue   # 生産農業所得統計の都道府県の値があるときは、市町村の合計を作らない
            if total is None:
                insert_observation(conn, entity_id=pref, value=None, status="missing",
                                   method_note="県内に秘匿・不詳の市町村があり合計できないため値なし", **base)
            else:
                insert_observation(conn, entity_id=pref, value=total * scale, status="estimated",
                                   method_note="県内の市町村の合計", **base)
                result["prefectures"] += 1
    return result


def _prefectures_from_other_sources(conn: sqlite3.Connection, indicator_id: str, period_start: str,
                                    source_id: str) -> set[str]:
    return {r[0] for r in conn.execute(
        """SELECT entity_id FROM observations WHERE indicator_id = ? AND period_start = ? AND source_id != ?
           AND entity_id LIKE 'pref-%'""", (indicator_id, period_start, source_id))}


def _norm(v) -> str:
    return re.sub(r"\s", "", str(v)) if v is not None else ""


def _workbook_sheets(path: Path) -> list[tuple[str, list[list]]]:
    """[(シート名, 行)]。"""
    if zipfile.is_zipfile(path) and "xl/workbook.xml" in zipfile.ZipFile(path).namelist():
        return [(name, read_sheet(path, i)) for i, name in enumerate(sheet_names(path))]
    import xlrd   # 旧形式の Excel（.xls。2021年以前の表）
    return [(sheet.name, [[None if v == "" else v for v in sheet.row_values(i)] for i in range(sheet.nrows)])
            for sheet in xlrd.open_workbook(str(path)).sheets()]


def _prefecture_code(cell) -> str | None:
    """都道府県名のセル（「北海道」「青森」「青森県」「東　京」）→ 都道府県コード2桁。"""
    name = _norm(cell)
    return PREFECTURE_NAMES.get(name) or PREFECTURE_NAMES.get(re.sub(r"[都府県]$", "", name))


def _prefecture_columns(rows: list[list]) -> tuple[int, int, dict[str, int]] | None:
    """(都道府県の行が始まる行, 都道府県名の列, 見出し → 値の列)。都道府県名か見出しが足りないシートは None。"""
    first = next(((i, j) for i, r in enumerate(rows) for j, c in enumerate(r[:5]) if _prefecture_code(c)), None)
    if first is None:
        return None
    head = [[_norm(c) for c in r] for r in rows[:first[0]]]
    cols: dict[str, int] = {}
    for label in PREFECTURE_ITEMS:
        if label == "畜産":
            # 畜産の小計の列（見出しの行に「畜産」、その下の行に「小計」）
            hit = next((j for r_i, r in enumerate(head[:-1]) for j, c in enumerate(r)
                        if c == "畜産" and j < len(head[r_i + 1]) and head[r_i + 1][j] == "小計"), None)
        else:
            hit = next((j for r in head for j, c in enumerate(r) if c == label), None)
        if hit is None:
            return None
        cols[label] = hit
    return (*first, cols)


def _sheets_hint(sheets: list[tuple[str, list[list]]]) -> str:
    """表の形が思っていたものと違うときに、形を確かめるための抜き出し（取込を止めるときのエラーに付ける）。"""
    lines = []
    for name, rows in sheets[:8]:
        lines.append(f"シート「{name}」（{len(rows)}行）")
        for i, r in enumerate(rows[:22]):
            cells = [f"{j}:{_norm(c)[:14]}" for j, c in enumerate(r) if _norm(c)]
            if cells:
                lines.append(f"  {i + 1}行目 " + " ".join(cells[:34]))
    return "\n".join(lines)


def read_prefecture_table(path: Path) -> dict[str, dict[str, float | str]]:
    """生産農業所得統計の都道府県別の表。都道府県コード2桁 → 品目（agri_item）→ 億円 の数値か「x」「…」。
    速報のように表がいくつものシートに分かれた Excel では、見出しがそろったシートのうち、都道府県の行が最も多いもの
    （同じ数なら前にあるもの。実額は構成割合などより前にある）を読む。農業地域別の表（北海道・東北…沖縄）は行が少ないので選ばれない。"""
    sheets = _workbook_sheets(path)
    usable = [(name, rows, *c) for name, rows in sheets if (c := _prefecture_columns(rows))]
    found = max(usable, key=lambda t: len({_prefecture_code(r[t[3]]) for r in t[1][t[2]:] if len(r) > t[3]} - {None}), default=None)
    if found is None:
        raise ValueError(f"{path.name}: 都道府県別の農業産出額の表が見つかりません。\n{_sheets_hint(sheets)}")
    name, rows, first, c_name, cols = found
    out: dict[str, dict[str, float | str]] = {}
    for r in rows[first:]:
        code = _prefecture_code(r[c_name]) if len(r) > c_name else None
        if code is None:
            continue
        items: dict[str, float | str] = {}
        for label, j in cols.items():
            v = r[j] if j < len(r) else None
            if isinstance(v, (int, float)):
                items[PREFECTURE_ITEMS[label]] = float(v)
            else:
                s = _norm(v)
                items[PREFECTURE_ITEMS[label]] = 0.0 if s == ZERO else (SUPPRESSED if s.lower() == SUPPRESSED else "…")
        total = items["農業産出額"]
        parts = sum(v for k, v in items.items() if k != "農業産出額" and isinstance(v, float))
        # 実額の表でない・年ごとに行がある・列がずれているときは取り込まない（数億円の差は四捨五入）
        if code in out or (isinstance(total, float) and parts > total + 5):
            raise ValueError(f"{path.name}: シート「{name}」の {PREFECTURES[code]} の行が読めません（{items}）。\n"
                             + _sheets_hint([(name, rows)]))
        out[code] = items
    return out


def ingest_prefectures(conn: sqlite3.Connection, path: Path, source_id: str, catalog: dict, year: int) -> dict:
    """生産農業所得統計の都道府県別農業産出額（億円）を都道府県の値にする。市町村の推計の合計で作った値は消す。"""
    table = read_prefecture_table(path)
    targets = {k: d for k, d in catalog.items() if d.get("source_kind") == KIND}
    prefs = {r[0] for r in conn.execute("SELECT entity_id FROM entities WHERE entity_type = 'prefecture'")}
    period = dict(period_start=f"{year}-01-01", period_end=f"{year}-12-31", period_kind="calendar_year",
                  source_id=source_id)
    result = {"year": year, "prefectures": len(table), "suppressed": 0,
              # 公表資料の数字と照らすため、産出額の多い5道府県（億円）をログに残す
              "top": {PREFECTURES[c]: t for t, c in sorted(((v["農業産出額"], c) for c, v in table.items()
                                                           if isinstance(v["農業産出額"], float)), reverse=True)[:5]}}
    for indicator_id, d in targets.items():
        delete_area_observations(conn, indicator_id, period["period_start"], keep_source=source_id, levels=("pref",))
        base = dict(indicator_id=indicator_id, definition_version=d["definition_version"], **period)
        for code, items in table.items():
            entity_id = prefecture_entity_id(code)
            if entity_id not in prefs:
                continue
            v = items[d["agri_item"]]
            if isinstance(v, float):
                insert_observation(conn, entity_id=entity_id, value=v, status="observed", **base)
            else:
                result["suppressed"] += 1
                insert_observation(conn, entity_id=entity_id, value=None,
                                   status="suppressed" if v == SUPPRESSED else "missing",
                                   method_note="秘匿" if v == SUPPRESSED else None, **base)
    return result
