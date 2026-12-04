"""環境省「一般廃棄物処理実態調査」の市町村集計（Excel）の「ごみ処理概要」シートから、1人1日あたりのごみの排出量と
リサイクル率を取り込む（docs/design-changes.md #264）。

形式（令和6年度調査結果の data/shori/total/01.xlsx を 2026-12-04 に GitHub Actions から取得して確認）:
  シート「ごみ処理概要」。上の6行が題名と見出し（グループの見出し・その下の項目・単位の3段で、つながったセルは左端にだけ
  文字がある）、7行目から1市町村1行。列は 0 都道府県名、1 地方公共団体コード（5桁の文字列）、2 市区町村名、3 総人口、
  7〜10 ごみ総排出量（計画収集量・直接搬入量・集団回収量・合計、t）、11 1人1日当たりの排出量（g/人日）、
  16〜27 ごみ処理量（直接焼却量…直接資源化量・合計）、29〜36 中間処理後再生利用量（…合計）、37 リサイクル率 R（%）。
  1,743行: 1,741市町村と「東京都23区」（13100）と「合計」（48000、全国）。政令指定都市は市全体の行だけ。
  東京都の23区は区ごとの行（13101〜13123）に人口はあるが、ごみの量は0で、23区全体の量は 13100 の行にある
  （13100 の人口は23区の人口の合計）。
率は分子・分母から計算する（表の率は確かめにだけ使う）:
  1人1日あたりの排出量 = ごみ総排出量 × 10^6 ÷ 総人口 ÷ 365（g/人日。表の式と同じ）
  リサイクル率 = （直接資源化量 + 中間処理後再生利用量 + 集団回収量）÷（ごみ処理量 + 集団回収量）× 100
政令指定都市・東京都の23区は全体の値しかないので、区には値を入れず注記を付ける（元データより細かく割り振らない）。
都道府県の値は、県内の市町村（政令指定都市は市全体、東京都の23区は 13100 の行）の分子・分母を合計して計算する。
"""
from __future__ import annotations

import re
import sqlite3
import unicodedata
from pathlib import Path

from ..db import insert_observation
from ..regions import designated_city_wards

KIND = "env_waste"
SHEET = "ごみ処理概要"
FIRST_ROW = 6
# 列の番号 → 見出しに含まれるはずの言葉（グループの見出しは左端の列にだけある）
COLUMNS = {"code": 1, "population": 3, "discharge_group": 7, "group_collection": 9, "discharge": 10,
           "per_person": 11, "treated_group": 16, "direct_recycled": 26, "treated": 27,
           "reused_group": 29, "reused": 36, "recycling_rate": 37}
HEADINGS = {"code": "地方公共団体コード", "population": "総人口", "discharge_group": "ごみ総排出量",
            "group_collection": "集団回収量", "discharge": "合計", "per_person": "1人1日当たりの排出量",
            "treated_group": "ごみ処理量", "direct_recycled": "直接資源化量", "treated": "合計",
            "reused_group": "中間処理後再生利用量", "reused": "合計", "recycling_rate": "リサイクル率R"}
TOKYO_23 = "13100"
NATIONAL = "48000"
WARD_NOTE = "政令指定都市は市全体の値だけが公表されているため、区の値はありません"
TOKYO_WARDS_NOTE = "東京都の23区は23区全体の値だけが公表されているため、区ごとの値はありません"
ZERO_NOTE = "表のごみの量が0のため値なし"
PREF_NOTE = "市区町村の分子・分母を合計して計算"
DAYS = 365


def _label(cell) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(cell))) if cell is not None else ""


def _number(cell, where: str) -> float:
    if isinstance(cell, float):
        return cell
    if cell is None or _label(cell) in ("", "-"):
        return 0.0
    try:
        return float(_label(cell).replace(",", ""))
    except ValueError:
        raise ValueError(f"{where}: 数値ではありません: {cell!r}") from None


def read_table(path: Path) -> dict[str, dict[str, float]]:
    """5桁の地方公共団体コード → 人口・ごみの量（t）と表の率。"""
    from ..xlsx import read_sheet
    rows = read_sheet(path, SHEET)
    head = rows[:FIRST_ROW]
    labels = {k: "/".join(_label(r[i]) for r in head if len(r) > i and _label(r[i])) for k, i in COLUMNS.items()}
    wrong = {k: labels[k] for k, word in HEADINGS.items() if word not in labels[k]}
    if wrong:
        raise ValueError(f"{path.name}: 「{SHEET}」の見出しが想定と違います: {wrong}")
    out: dict[str, dict[str, float]] = {}
    for r in rows[FIRST_ROW:]:
        code = _label(r[COLUMNS["code"]]) if len(r) > COLUMNS["code"] else ""
        code = code.removesuffix(".0")
        if not re.fullmatch(r"\d{4,5}", code):
            continue
        code = code.zfill(5)
        if code in out:
            raise ValueError(f"{path.name}: {code} の行が2つあります")
        out[code] = {k: _number(r[i] if len(r) > i else None, f"{path.name} {code} {HEADINGS[k]}")
                     for k, i in COLUMNS.items() if k not in ("code",) and not k.endswith("_group")}
    if NATIONAL not in out or len(out) < 2:
        raise ValueError(f"{path.name}: 市町村の行が読めません（{len(out)} 行、全国の行 {NATIONAL in out}）")
    return out


def _tokyo_ward(code: str) -> bool:
    """東京都の区（13101〜13123。地域区分の「区部」と同じ範囲で見る）。13100 は23区全体の行。"""
    return code[:2] == "13" and 100 < int(code[2:]) < 200


def _fractions(v: dict[str, float]) -> dict[str, tuple[float, float]]:
    """指標の種類 → (分子, 分母)。1人1日あたりは t と 人日（scale 10^6 で g/人日）、リサイクル率は t と t。"""
    return {"per_person_day": (v["discharge"], v["population"] * DAYS),
            "recycling": (v["direct_recycled"] + v["reused"] + v["group_collection"], v["treated"] + v["group_collection"])}


def ingest(conn: sqlite3.Connection, path: Path, source_id: str, catalog: dict,
           period: tuple[str, str, str]) -> dict:
    targets = {k: d for k, d in catalog.items() if d.get("source_kind") == KIND}
    table = read_table(path)
    base = dict(period_start=period[0], period_end=period[1], period_kind=period[2], source_id=source_id)
    known = {r[0] for r in conn.execute("SELECT entity_id FROM entities")}
    result = {"municipalities": 0, "designated_cities": 0, "prefectures": 0, "zero": [], "unmatched": [],
              "rate_differs": []}
    totals: dict[str, dict[str, list[float]]] = {}
    national = {k: [0.0, 0.0] for k in ("per_person_day", "recycling")}
    for code, v in sorted(table.items()):
        if code == NATIONAL:
            continue
        fractions = _fractions(v)
        _check_published(code, v, fractions, result)
        if not _tokyo_ward(code):   # 23区の量は 13100 の行にある（区の行の人口と重ねて数えない）
            t = totals.setdefault(code[:2], {k: [0.0, 0.0] for k in fractions})
            for k, (num, den) in fractions.items():
                t[k][0] += num
                t[k][1] += den
                national[k][0] += num
                national[k][1] += den
        entity_id = f"muni-{code}"
        if _tokyo_ward(code):
            if entity_id in known:
                _not_applicable(conn, entity_id, TOKYO_WARDS_NOTE, targets, base)
            continue
        if code == TOKYO_23:
            result["designated_cities"] += 1
            continue
        if entity_id in known:
            if not _insert(conn, entity_id, fractions, targets, base):
                result["zero"].append(code)
            result["municipalities"] += 1
        elif wards := designated_city_wards(conn, code):
            for ward in wards:
                _not_applicable(conn, ward, WARD_NOTE, targets, base)
            result["designated_cities"] += 1
        elif f"pref-{code[:2]}" in known:
            result["unmatched"].append(code)
    # 全国の行（48000）と市町村の合計が合うか（23区を重ねて数えていないか）を確かめる
    for k, (num, den) in national.items():
        pub = _fractions(table[NATIONAL])[k]
        if any(abs(a - b) > max(1.0, abs(b) * 0.001) for a, b in zip((num, den), pub)):
            raise ValueError(f"{path.name}: 市町村の合計 {num:,.0f}/{den:,.0f} が全国の行 {pub[0]:,.0f}/{pub[1]:,.0f} と合いません（{k}）")
    for pref, fractions in sorted(totals.items()):
        if f"pref-{pref}" in known:
            _insert(conn, f"pref-{pref}", {k: tuple(v) for k, v in fractions.items()}, targets, base, PREF_NOTE)
            result["prefectures"] += 1
    if not result["zero"]:
        del result["zero"]
    if not result["rate_differs"]:
        del result["rate_differs"]
    return result


def _check_published(code: str, v: dict[str, float], fractions: dict, result: dict) -> None:
    """表の率（1人1日当たりの排出量・リサイクル率 R）と、分子・分母から計算した値がほぼ同じかを確かめる（列の取り違えの検出）。"""
    num, den = fractions["per_person_day"]
    if den and num and abs(num * 1e6 / den - v["per_person"]) > 1.0:
        result["rate_differs"].append(f"{code} 排出量 {num * 1e6 / den:.1f}≠{v['per_person']:.1f}")
    num, den = fractions["recycling"]
    if den and num and abs(num / den * 100 - v["recycling_rate"]) > 0.15:
        result["rate_differs"].append(f"{code} リサイクル率 {num / den * 100:.2f}≠{v['recycling_rate']:.2f}")


def _not_applicable(conn: sqlite3.Connection, entity_id: str, note: str, targets: dict, base: dict) -> None:
    for indicator_id, d in targets.items():
        insert_observation(conn, entity_id=entity_id, indicator_id=indicator_id,
                           definition_version=d["definition_version"], value=None,
                           status="not_applicable", method_note=note, **base)


def _insert(conn: sqlite3.Connection, entity_id: str, fractions: dict, targets: dict, base: dict,
            note: str | None = None) -> bool:
    """分子・分母から率を書く。ごみの量が0（表に量がない）なら値なし（0 にしない）にして False を返す。
    リサイクル率は、ごみの量があって資源化した量が0なら 0%（表の率も0）。"""
    ok = True
    for indicator_id, d in targets.items():
        measure = d["waste_measure"]
        num, den = fractions[measure]
        obs = dict(entity_id=entity_id, indicator_id=indicator_id, definition_version=d["definition_version"],
                   method_note=note, **base)
        if not den or (not num and measure == "per_person_day"):
            insert_observation(conn, value=None, status="missing", **{**obs, "method_note": ZERO_NOTE})
            ok = False
        else:
            insert_observation(conn, value=num / den * d.get("scale", 1), status="derived", numerator=num,
                               denominator=den, denominator_source_id=base["source_id"], **obs)
    return ok
