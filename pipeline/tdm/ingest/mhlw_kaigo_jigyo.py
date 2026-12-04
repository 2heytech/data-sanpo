"""厚生労働省「介護保険事業状況報告」年報の保険者別の表（e-Stat の Excel）から、要介護（要支援）認定率を取り込む
（docs/design-changes.md #265）。

形式（令和6年度 年報の 02h・04-1-1h を 2026-12-04 に GitHub Actions から取得して確認）:
  第2表「保険者別 第1号被保険者数（年度末現在）」（シート 02h）: 4行目の見出し「都道府県」「保険者」「計」、
  6行目が「全　国」、7行目から1保険者1行（['北海道', '札幌市', 560617, …]）。
  第4-1-1表「保険者別 要介護（要支援）認定者数 男女計 －総数－（年度末現在）」のシート「04-1-1h②」（その2）:
  5行目の見出し「（再掲）第１号被保険者」、6行目に「要支援１」…「要介護５」「合計」、7行目が「全　国」、8行目から1保険者1行。
  保険者は市町村か、市町村がまとまった広域連合・一部事務組合（日高中部広域連合・福岡県介護保険広域連合など）。
  政令指定都市は市全体（「札幌市」）、東京都の23区は区ごと。市町村のコードはないので、都道府県の中の名前で地図の
  市区町村に合わせる（「金ヶ崎町」と「金ケ崎町」のような書き方の違いはそろえる）。
認定率 = 第1号被保険者（65歳以上）の要介護・要支援の認定者数 ÷ 第1号被保険者数 × 100。
政令指定都市は市全体の値しかないので、区には値を入れず注記を付ける（元データより細かく割り振らない）。広域連合・一部事務組合に
入っている市町村も、その市町村だけの値がないので値なし（理由を書く）。都道府県の値は、県内の保険者（広域連合などを含む）の
分子・分母を合計して計算する。
"""
from __future__ import annotations

import re
import sqlite3
import unicodedata
from pathlib import Path

from ..db import insert_observation
from ..regions import PREFECTURES, map_municipalities
from .isj_geocode import normalize_municipality

KIND = "mhlw_kaigo_jigyo"
INSURED_SHEET = "02h"
CERTIFIED_SHEET = "04-1-1h②"
PREF_CODE = {name: code for code, name in PREFECTURES.items()}
WARD_NOTE = "政令指定都市は市全体の値だけが公表されているため、区の値はありません"
UNION_NOTE = "介護保険を近くの市町村といっしょに広域連合・一部事務組合で運営しているため、市町村ごとの値はありません"
PREF_NOTE = "保険者（広域連合などを含む）の分子・分母を合計して計算"
UNION = re.compile(r"(広域連合|組合)$")


def _label(cell) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(cell))) if cell is not None else ""


def _read(path: Path, sheet: str, heading: str, column: str) -> dict[tuple[str, str], float]:
    """(都道府県コード, 保険者名) → 値。heading は見出しの行の3列目、column はその列の下の項目（"" なら3列目）。"""
    from ..xlsx import read_sheet
    rows = read_sheet(path, sheet)
    at = next((i for i, r in enumerate(rows[:12]) if len(r) > 2 and _label(r[0]) == "都道府県"
               and _label(r[1]) == "保険者" and heading in _label(r[2])), None)
    if at is None:
        raise ValueError(f"{path.name}: シート {sheet} に見出し「都道府県・保険者・{heading}」がありません")
    col = 2
    if column:
        sub = [_label(c) for c in rows[at + 1]]
        if column not in sub:
            raise ValueError(f"{path.name}: シート {sheet} に「{column}」の列がありません（{sub}）")
        col = sub.index(column)
    out: dict[tuple[str, str], float] = {}
    for r in rows[at + 1:]:
        pref, name = (_label(r[0]) if r else ""), (_label(r[1]) if len(r) > 1 else "")
        if pref not in PREF_CODE or not name:
            continue   # 全国・見出し・空の行
        value = r[col] if len(r) > col else None
        if not isinstance(value, float):
            raise ValueError(f"{path.name}: シート {sheet} の {pref}{name} の値が数値ではありません: {value!r}")
        key = (PREF_CODE[pref], name)
        if key in out:
            raise ValueError(f"{path.name}: シート {sheet} に {pref}{name} の行が2つあります")
        out[key] = value
    if not out:
        raise ValueError(f"{path.name}: シート {sheet} の保険者の行が読めません（{len(out)} 行）")
    return out


def read_tables(insured: Path, certified: Path) -> dict[tuple[str, str], tuple[float, float]]:
    """(都道府県コード, 保険者名) → (第1号被保険者の認定者数, 第1号被保険者数)。"""
    people = _read(insured, INSURED_SHEET, "計", "")
    cert = _read(certified, CERTIFIED_SHEET, "第1号被保険者", "合計")
    if people.keys() != cert.keys():
        diff = sorted(people.keys() ^ cert.keys())[:10]
        raise ValueError(f"保険者が第2表と第4-1-1表で違います: {diff}")
    return {k: (cert[k], people[k]) for k in people}


def _municipalities(conn: sqlite3.Connection) -> tuple[dict, dict, set]:
    """((都道府県コード, 市区町村名) → 地域ID, (都道府県コード, 政令指定都市名) → 区の地域ID, 名前が重なる組)。
    東京都の23区は保険者なので区の名前で合わせる。"""
    names: dict[tuple[str, str], str] = {}
    twice: set[tuple[str, str]] = set()
    wards: dict[tuple[str, str], list[str]] = {}
    for r in map_municipalities(conn):
        pref = r["entity_id"][5:7]
        key = (pref, normalize_municipality(r["name"]))
        if key in names:
            twice.add(key)
        names[key] = r["entity_id"]
        if r["region"] and pref != "13":
            wards.setdefault((pref, normalize_municipality(r["region"])), []).append(r["entity_id"])
    return names, wards, twice


def ingest(conn: sqlite3.Connection, files: list[Path], source_id: str, catalog: dict,
           period: tuple[str, str, str]) -> dict:
    by_name = {f.name: f for f in files}
    insured = next((f for n, f in by_name.items() if n.startswith("02h")), None)
    certified = next((f for n, f in by_name.items() if n.startswith("04-1-1h")), None)
    if insured is None or certified is None:
        raise ValueError(f"第2表（02h）と第4-1-1表（04-1-1h）のファイルが必要です: {sorted(by_name)}")
    targets = {k: d for k, d in catalog.items() if d.get("source_kind") == KIND}
    table = read_tables(insured, certified)
    names, wards, twice = _municipalities(conn)
    known = {r[0] for r in conn.execute("SELECT entity_id FROM entities")}
    base = dict(period_start=period[0], period_end=period[1], period_kind=period[2], source_id=source_id)
    result = {"municipalities": 0, "designated_cities": 0, "unions": 0, "union_members": 0, "prefectures": 0,
              "unmatched": []}
    done: set[str] = set()
    totals: dict[str, list[float]] = {}

    def write(entity_id: str, num: float | None, den: float | None, note: str | None = None) -> None:
        for indicator_id, d in targets.items():
            obs = dict(entity_id=entity_id, indicator_id=indicator_id, definition_version=d["definition_version"],
                       method_note=note, **base)
            if num is None or den is None:
                insert_observation(conn, value=None, status="not_applicable", **obs)
            elif den < float(d.get("min_denominator", 0)) or den == 0:
                insert_observation(conn, value=None, status="withheld", numerator=num, denominator=den, **obs)
            else:
                insert_observation(conn, value=num / den * d.get("scale", 1), status="derived", numerator=num,
                                   denominator=den, denominator_source_id=source_id, **obs)
        done.add(entity_id)

    for (pref, name), (num, den) in sorted(table.items()):
        t = totals.setdefault(pref, [0.0, 0.0])
        t[0] += num
        t[1] += den
        key = (pref, normalize_municipality(name))
        if key in twice:
            raise ValueError(f"{PREFECTURES[pref]}に同じ名前の市区町村が2つあり、保険者「{name}」を合わせられません")
        if key in names:
            write(names[key], num, den)
            result["municipalities"] += 1
        elif key in wards:
            for ward in wards[key]:
                write(ward, None, None, WARD_NOTE)
            result["designated_cities"] += 1
        elif UNION.search(name):
            result["unions"] += 1
        elif f"pref-{pref}" in known:
            result["unmatched"].append(f"{PREFECTURES[pref]}{name}")
    # 保険者の行がない市町村は、広域連合・一部事務組合に入っている（どの連合かは表からは分からない）
    prefs_in_table = set(totals)
    for (pref, _), entity_id in sorted(names.items()):
        if entity_id not in done and pref in prefs_in_table:
            write(entity_id, None, None, UNION_NOTE)
            result["union_members"] += 1
    for pref, (num, den) in sorted(totals.items()):
        if f"pref-{pref}" in known:
            write(f"pref-{pref}", num, den, PREF_NOTE)
            result["prefectures"] += 1
    return result
