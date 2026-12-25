"""こども家庭庁「こどもに係る医療費の助成についての調査」の別紙3（全国の市区町村の実施状況、PDF）から、
子どもの医療費の助成の対象年齢を取り込む（docs/design-changes.md #212）。

形式（令和7年度（2025年4月1日時点）の PDF（32ページ）を 2026-11-07 に GitHub Actions から取得し、
pdftotext -layout で確認）: 1行が1市区町村（全国1,741。政令指定都市は市全体の行だけ、東京都の23区は区ごと）で、
「北海道 1 札幌市 18歳年度末 18歳年度末 有 有 有 有」のように、都道府県名・番号・市区町村名・対象年齢（通院・入院）・
所得制限（通院・入院）・一部自己負担（通院・入院）。対象年齢は「◯歳年度末」か「就学前」（6歳の年度末まで）。
ページごとに見出しの行がくり返される（ページの境目で同じ番号の同じ行がくり返されることもある）。
名前に「※」が付く市町村は、18歳の年度末より後は大学などに通う人だけが対象（注記）。令和8年度の表では「※１」〜「※３」に
分かれ（所得制限・居住要件の違い）、「豊田市 ※２」のように名前との間に空白が入る行もある（#275）。条件は表の下の注記の
文から読む。番号は表の通し番号で、市区町村コードではないので、都道府県の中の名前で地図の市区町村に合わせる。
都道府県名と番号で始まるのに読めない行があれば、値なしにせず取込を止める。
PDF は pdftotext（poppler-utils）でテキストにしてから読む。テストの見本は同じ形のテキスト（.txt）を使う。
政令指定都市の助成は市全体の制度なので、区にも市の値を入れ、そのことを注記に書く（制度の内容で、数を割り振る
ものではない）。都道府県の値は作らない。
指標（definition の child_medical）: outpatient（通院の対象年齢）・inpatient（入院の対象年齢）。
"""
from __future__ import annotations

import re
import sqlite3
import unicodedata
from pathlib import Path

from ..db import insert_observation
from ..regions import PREFECTURES, map_municipalities
from .isj_geocode import normalize_municipality
from .mext_school_aid import pdf_text

KIND = "cfa_child_medical"
ROW = re.compile(r"^\s*(\S+?[都道府県])\s+\d+\s+([^\s※]+)\s*(※[0-9０-９]*)?\s+(\S+)\s+(\S+)"
                 r"\s+([有無])\s+([有無])\s+([有無])\s+([有無])\s*$")
ROW_START = re.compile(r"^\s*\S+?[都道府県]\s+\d+\s")   # 市区町村の行の始まり（読めない行を見落とさないため）
# 表の下の注記（空白を除いて NFKC にした文）: ※の番号・「対象は大学等」か「対象の大学等」・かっこの中の条件
MARK_NOTE = re.compile(r"※(\d*)18歳年度末以降は学生医療として実施しており、対象([はの])大学等に通う者に限る。(?:\((.+?)。?\))?")
PREF_CODE = {name: code for code, name in PREFECTURES.items()}
ZEN = str.maketrans("０１２３４５６７８９", "0123456789")
# 表と地図で字が違う市町村（表 → 地図。令和7年度の表は「鯵ケ沢町」「飯館村」）
NAME_FIXES = {"鯵ケ沢町": "鰺ヶ沢町", "飯館村": "飯舘村"}
# 表に行のない地図の市町村（令和7年度の表には奈良県吉野町の行がない）は値なしにして理由を書く
NOT_LISTED_NOTE = "調査の表にこの市町村の行がないため値なし"


def _age(s: str) -> tuple[float, str | None]:
    s = unicodedata.normalize("NFKC", s)
    if s == "就学前":
        return 6.0, "小学校に入る前（6歳の年度末）まで"
    if m := re.fullmatch(r"(\d+)歳年度末", s):
        return float(m.group(1)), None
    raise ValueError(f"対象年齢が読めません: {s}")


def _mark_notes(text: str) -> dict[str, str]:
    """表の下の注記 → {※の番号（番号のない※は空文字）: 地域の注記に書く文}。"""
    flat = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))
    return {m.group(1): f"18歳の年度末より後は、{'対象の' if m.group(2) == 'の' else ''}大学などに通う人だけが対象"
                        + (f"（{m.group(3)}）" if m.group(3) else "")
            for m in MARK_NOTE.finditer(flat)}


def _period(text: str) -> str:
    m = re.search(r"令和(\d+|元)年(\d+)月(\d+)日時点", unicodedata.normalize("NFKC", text[:2000]).translate(ZEN))
    if not m:
        raise ValueError("「令和◯年◯月◯日時点」が読めません")
    year = 2018 + (1 if m.group(1) == "元" else int(m.group(1)))
    return f"{year:04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"


def read_table(path: Path) -> tuple[str, dict[tuple[str, str], dict]]:
    """(時点, (都道府県コード, 市区町村名) → {"outpatient", "inpatient", "notes"})。"""
    text = pdf_text(path)
    out: dict[tuple[str, str], dict] = {}
    seen: dict[tuple[str, str], list[str]] = {}
    mark_notes = _mark_notes(text)
    unread = [line.strip() for line in text.splitlines() if ROW_START.match(line) and not ROW.match(line)]
    if unread:
        raise ValueError(f"{path.name}: 読めない行が {len(unread)} 行あります: {unread[:20]}")
    for line in text.splitlines():
        m = ROW.match(line)
        if not m:
            continue
        pref = PREF_CODE.get(m.group(1))
        if pref is None:
            raise ValueError(f"{path.name}: 都道府県名が読めません: {line}")
        name = m.group(2)
        (outpatient, out_note), (inpatient, in_note) = _age(m.group(4)), _age(m.group(5))
        income = _pair("所得制限", m.group(6), m.group(7))
        copay = _pair("一部自己負担", m.group(8), m.group(9))
        notes = [income, copay] + (["通院は" + out_note] if out_note else []) + (["入院は" + in_note] if in_note else [])
        if m.group(3):
            mark = unicodedata.normalize("NFKC", m.group(3))[1:]
            if mark not in mark_notes:
                raise ValueError(f"{path.name}: {name} の「{m.group(3)}」の注記が読めません（読めた注記: {mark_notes}）")
            notes.append(mark_notes[mark])
        key = (pref, NAME_FIXES.get(name, name))
        if key in out:
            if seen[key] == line.split():
                continue   # ページの境目でくり返された同じ番号の同じ行（令和7年度の奈良県安堵町）
            raise ValueError(f"{path.name}: {m.group(1)}{key[1]} の行が2つあります")
        out[key] = {"outpatient": outpatient, "inpatient": inpatient, "notes": notes}
        seen[key] = line.split()
    if not out:
        raise ValueError(f"{path.name}: 市区町村の行が読めません")
    return _period(text), out


def _pair(label: str, outpatient: str, inpatient: str) -> str:
    word = {"有": "あり", "無": "なし"}
    if outpatient == inpatient:
        return f"{label}{word[outpatient]}"
    return f"{label}は通院{word[outpatient]}・入院{word[inpatient]}"


def _municipalities(conn: sqlite3.Connection) -> tuple[dict, dict]:
    """((都道府県コード, 市区町村名) → 地域ID, (都道府県コード, 政令指定都市名) → 区の地域ID)。"""
    names, wards = {}, {}
    for r in map_municipalities(conn):
        pref = r["entity_id"][5:7]
        names[(pref, normalize_municipality(r["name"]))] = r["entity_id"]
        if r["region"] and pref != "13":
            wards.setdefault((pref, normalize_municipality(r["region"])), []).append(r["entity_id"])
    return names, wards


def ingest(conn: sqlite3.Connection, path: Path, source_id: str, catalog: dict, period: str) -> dict:
    got, data = read_table(path)
    if got != period:
        raise ValueError(f"{path.name}: {got} 時点の表です（設定は {period}）")
    targets = {k: d for k, d in catalog.items() if d.get("source_kind") == KIND}
    names, wards = _municipalities(conn)
    base = dict(period_start=period, period_end=period, period_kind="point", source_id=source_id)
    result = {"municipalities": 0, "designated_cities": 0, "unmatched": [], "not_listed": []}
    written: set[str] = set()
    for (pref, name), values in sorted(data.items()):
        key = (pref, normalize_municipality(name))
        if key in names:
            entities, extra = [names[key]], []
            result["municipalities"] += 1
        elif key in wards:
            entities, extra = wards[key], [f"{name}全体の制度"]
            result["designated_cities"] += 1
        else:
            result["unmatched"].append(f"{PREFECTURES[pref]}{name}")
            continue
        note = "。".join(extra + values["notes"])
        written.update(entities)
        for entity_id in entities:
            for indicator_id, d in targets.items():
                insert_observation(conn, entity_id=entity_id, indicator_id=indicator_id,
                                   definition_version=d["definition_version"], value=values[d["child_medical"]],
                                   status="observed", method_note=note, **base)
    for entity_id in sorted(set(names.values()) - written):
        for indicator_id, d in targets.items():
            insert_observation(conn, entity_id=entity_id, indicator_id=indicator_id,
                               definition_version=d["definition_version"], value=None,
                               status="missing", method_note=NOT_LISTED_NOTE, **base)
        result["not_listed"].append(entity_id)
    return result
