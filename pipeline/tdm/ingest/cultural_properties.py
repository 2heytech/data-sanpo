"""文化庁「国指定文化財等データベース」の一覧（pipeline/tdm/prepare/cultural_properties.py が分けて取得してまとめた CSV）から、
国指定文化財の点と、市区町村ごとの種類別の件数を取り込む（docs/design-changes.md #149）。

形式（2026-10-18 に取得して確認）: CSV（UTF-8、gzip）。列は 台帳ID, 管理対象ID, 名称, 棟名, 文化財種類, 種別1, 種別2, 国, 時代,
重文指定年月日（分類によって指定・登録・選定の年月日）, 国宝指定年月日, 都道府県, 所在地, 保管施設の名称, 緯度, 経度, 取得日。
台帳ID が分類: 102 国宝・重要文化財（建造物）、101 登録有形文化財（建造物）、401 史跡名勝天然記念物、103 重要伝統的建造物群
保存地区。年月日は「19890519」。所在地は都道府県名から書くもの（建造物）と、市区町村から書くもの（史跡など）がある。
都道府県は「２県以上」「地域を定めない」や壊れた値（"98" など）のこともある。

まとめ方:
  - 国宝・重要文化財（建造物）は棟ごとの行なので、名称・都道府県・所在地の市区町村が同じ行を1件にまとめる
    （データベースの件の番号は CSV にない）。点は最初の棟の位置、国宝の棟が1つでもあれば国宝とする。
  - ほかの分類は1行が1件。史跡名勝天然記念物は種別1・種別2の両方の種類に数える（「史跡及び名勝」は史跡にも名勝にも1件）。
    特別史跡・特別名勝・特別天然記念物は、それぞれ史跡・名勝・天然記念物に含める。
  - 「地域を定めない」天然記念物（動物の種など）は場所がないので入れない。
位置: 緯度・経度があり、その点が行の都道府県の中（または近く）にあればそれを使う。ないものは所在地から位置参照情報で求める
（pipeline/tdm/ingest/isj_geocode.py。町丁目・大字の代表点になったものは、おおよその位置と注記する）。
市区町村: 点のある市区町村（政令指定都市は区）。位置が分からなければ所在地の市区町村名。2つ以上の市区町村にまたがる
史跡などは点のある市区町村だけで数える。どちらでも決まらないもの、所属未定地（鳥島など）にあるものは、都道府県の件数にだけ入れる。
補い: データベースにまだない重要伝統的建造物群保存地区（新しく選定された地区）は、文化庁の一覧から手で書いた表
（pipeline/config/cultural_properties_supplement.toml）で補う（#269）。データベースに同じ地区が載ったら表の行は使わない。
"""
from __future__ import annotations

import csv
import gzip
import json
import re
import sqlite3
import tomllib
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from shapely.geometry import Point

from ..db import insert_observation, upsert_entity
from ..progress import progress
from ..regions import PREFECTURES
from .estat_boundary import unaffiliated_prefecture
from .isj_geocode import MUNICIPALITY_VARIANTS, PREFECTURE_PREFIX, Gazetteer, normalize, normalize_municipality
from .mlit_stations import _municipality_index

ENTITY_TYPE = "cultural_property"
PREF_BY_NAME = {name: code for code, name in PREFECTURES.items()}
NEAR_DEGREES = 0.05   # 約5km。島・海岸の文化財で、点がわずかに市区町村の形の外にあるもの
# 分類（台帳ID）→ 地図に出す分類の名前と、年月日の意味
CATEGORIES = {
    "102": ("重要文化財（建造物）", "指定"),
    "101": ("登録有形文化財（建造物）", "登録"),
    "401": ("史跡名勝天然記念物", "指定"),
    "103": ("重要伝統的建造物群保存地区", "選定"),
}
# 指標の種類（indicators.toml の cultural_type）
KINDS_401 = ("史跡", "名勝", "天然記念物")
NO_AREA = "地域を定めない"
# データベースにまだない重要伝統的建造物群保存地区を補う表（#269）と、その出典（sources.json に載せる）
SUPPLEMENT = Path(__file__).resolve().parents[2] / "config" / "cultural_properties_supplement.toml"
SUPPLEMENT_SOURCE = {
    "title": "重要伝統的建造物群保存地区一覧", "provider": "文化庁",
    "url": "https://www.bunka.go.jp/seisaku/bunkazai/shokai/hozonchiku/judenken_ichiran.html",
    "license": "公共データ利用規約（第1.0版）（PDL1.0）準拠（文部科学省ウェブサイト利用規約）",
    "license_url": "https://www.mext.go.jp/b_menu/1351168.htm",
    "attribution": "出典：文化庁「重要伝統的建造物群保存地区一覧」",
    "modification_note": "国指定文化財等データベースにまだない地区の名称・種別・選定年月日を一覧から書き写し、位置は所在地から求めて作成",
    "redistributable": True,
}
SUPPLEMENT_ID = "補い"   # 補いの行の印（CSV にない列）


@dataclass
class Item:
    cat: str
    rows: list[dict]
    pref: str | None = None
    muni: str | None = None
    point: tuple[float, float] | None = None
    loc_note: str = ""
    types: list[str] = field(default_factory=list)

    @property
    def first(self) -> dict:
        return self.rows[0]


def _date(s: str) -> str | None:
    m = re.fullmatch(r"(\d{4})(\d{2})(\d{2})", (s or "").strip())
    return f"{int(m.group(1))}年{int(m.group(2))}月{int(m.group(3))}日" if m else None


def _coord(r: dict) -> tuple[float, float] | None:
    try:
        lon, lat = float(r["経度"]), float(r["緯度"])
    except (TypeError, ValueError):
        return None
    return (lon, lat) if 20 <= lat <= 46 and 122 <= lon <= 154 else None


def display_name(s: str) -> str:
    """名称の改行をまとめる。字下げした行は前の名称の内訳（「松前氏城跡\n　福山城跡\n　館城跡」→「松前氏城跡（福山城跡・館城跡）」）、
    字下げのない行は並ぶ名称（「五色塚（千壺）古墳\n小壺古墳」→「五色塚（千壺）古墳・小壺古墳」）。"""
    lines = [x for x in (s or "").splitlines() if x.strip()]
    if not lines:
        return ""
    head, rest = lines[0].strip(), [x.strip() for x in lines[1:]]
    if any(x[:1].isspace() for x in lines[1:]):
        return f"{head}（{'・'.join(rest)}）"
    return "・".join([head, *rest])


def address(r: dict) -> str:
    """所在地（複数行は「、」でつなぐ）。都道府県の欄が壊れて列がずれた行（所在地が都道府県名だけで、保管施設の名称の
    欄に所在地が入っている）は、保管施設の名称の欄を使う。"""
    a, place = r["所在地"].strip(), r["保管施設の名称"].strip()
    if a in PREF_BY_NAME and r["都道府県"].strip() not in PREF_BY_NAME and place.startswith(a):
        a = place
    return "、".join(x.strip() for x in a.splitlines() if x.strip())


def read_rows(path: Path) -> list[dict]:
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def read_supplement(path: Path = SUPPLEMENT) -> list[dict]:
    """補いの表を、まとめた CSV と同じ列の行にする（緯度・経度は書かず、所在地から位置を求める）。"""
    if not path.exists():
        return []
    with path.open("rb") as f:
        table = tomllib.load(f).get("districts", {})
    rows = []
    for key, d in table.items():
        rows.append({
            "台帳ID": "103", "管理対象ID": f"add-{key}", "名称": d["name"], "棟名": "", "文化財種類": "重要伝統的建造物群保存地区",
            "種別1": d["type"], "種別2": "", "国": "", "時代": "", "重文指定年月日": d["selected"].replace("-", ""),
            "国宝指定年月日": "", "都道府県": d["prefecture"], "所在地": d["address"], "保管施設の名称": "",
            "緯度": "", "経度": "", "取得日": "", SUPPLEMENT_ID: "1"})
    return rows


def new_supplement_rows(rows: list[dict], supplement: list[dict]) -> tuple[list[dict], list[str]]:
    """補いの行のうち、データベースの行にまだないもの（と、もう載っていて使わない名称）。名称が同じか、都道府県・
    選定年月日が同じで所在地の市区町村が同じ（名称の書き方が違うとき）なら載っているとみなす。"""
    have = [r for r in rows if r["台帳ID"].strip() == "103"]
    names = {normalize(display_name(r["名称"])) for r in have}
    new, known = [], []
    for s in supplement:
        same = normalize(display_name(s["名称"])) in names or any(
            r["都道府県"].strip() == s["都道府県"] and r["重文指定年月日"].strip() == s["重文指定年月日"]
            and r["所在地"].strip() and s["所在地"].startswith(r["所在地"].strip()) for r in have)
        if same:
            known.append(s["名称"])
        else:
            new.append(s)
    return new, known


def is_supplement(item: Item) -> bool:
    return bool(item.first.get(SUPPLEMENT_ID))


def types_of(cat: str, r: dict) -> list[str]:
    """件を数える指標の種類。"""
    if cat == "401":
        kinds = {r["種別1"].strip(), r["種別2"].strip()}
        return [k for k in KINDS_401 if k in kinds or "特別" + k in kinds]
    return [{"102": "重要文化財（建造物）", "101": "登録有形文化財（建造物）", "103": "重要伝統的建造物群保存地区"}[cat]]


class Municipalities:
    """所在地の文字から市区町村を決める（都道府県ごとの名前 → 地域ID。政令指定都市の区は「横浜市中区」でも引ける）。"""

    def __init__(self, conn: sqlite3.Connection):
        self.names: dict[str, dict[str, str]] = defaultdict(dict)
        self.full: dict[str, str] = {}   # 地域ID → 位置参照情報と同じ書き方の名前（政令指定都市の区は「横浜市中区」）
        for r in conn.execute("SELECT entity_id, name, region FROM entities WHERE entity_type = 'municipality'"):
            pref = r["entity_id"][5:7]
            name = normalize_municipality(r["name"])
            self.names[pref][name] = r["entity_id"]
            self.full[r["entity_id"]] = name
            if r["region"] and pref != "13" and not name.startswith(normalize(r["region"])):
                self.names[pref][normalize(r["region"]) + name] = r["entity_id"]
                self.full[r["entity_id"]] = normalize(r["region"]) + name

    def find(self, pref: str, address: str) -> tuple[str, str] | None:
        """(地域ID, 市区町村より後の所在地)。所在地の頭に合う最も長い名前（郡名は除いても見る）。"""
        a = normalize(PREFECTURE_PREFIX.sub("", address.strip())).translate(MUNICIPALITY_VARIANTS)
        for text in (a, re.sub(r"^.+?郡", "", a)):
            hit = max((n for n in self.names[pref] if text.startswith(n)), key=len, default=None)
            if hit:
                return self.names[pref][hit], text[len(hit):]
        return None


def group_items(rows: list[dict], munis: Municipalities) -> tuple[list[Item], int]:
    """行 → 件（建造物の棟をまとめる）。「地域を定めない」の行は除き、その数も返す。"""
    items: list[Item] = []
    buildings: dict[tuple, Item] = {}
    skipped = 0
    for r in rows:
        cat = r["台帳ID"].strip()
        if cat not in CATEGORIES:
            continue
        if NO_AREA in (r["都道府県"].strip(), r["所在地"].strip()):
            skipped += 1
            continue
        pref = PREF_BY_NAME.get(r["都道府県"].strip())
        if cat == "102":
            found = munis.find(pref, address(r)) if pref else None
            key = (display_name(r["名称"]), pref, found[0] if found else address(r))
            if key in buildings:
                buildings[key].rows.append(r)
                continue
            buildings[key] = item = Item(cat, [r], pref)
        else:
            item = Item(cat, [r], pref)
        item.types = types_of(cat, r)
        items.append(item)
    return items, skipped


def _locate(item: Item, munis: Municipalities, index) -> str | None:
    """緯度・経度から位置と市区町村を決める。点がなければ所在地の市区町村を決め、位置を求めるための残りの所在地を返す。"""
    ids, geoms, tree = index
    for r in item.rows:
        if (pt := _coord(r)) is None:
            continue
        p = Point(*pt)
        hits = list(tree.query(p, predicate="intersects")) or \
            sorted(tree.query(p.buffer(NEAR_DEGREES), predicate="intersects"), key=lambda i: geoms[i].distance(p))
        muni = ids[hits[0]] if hits else None
        # 行の都道府県と違う所の点（緯度・経度の誤り）は使わない。「２県以上」などは点の都道府県にする
        if muni and (item.pref is None or muni[5:7] == item.pref):
            item.point, item.muni, item.pref = pt, muni, muni[5:7]
            return None
        # 所属未定地（鳥島など）の点は、位置は使い、市区町村は決めない（都道府県の件数にだけ入れる。#260）
        if not hits and (pref := unaffiliated_prefecture(*pt)) and item.pref in (None, pref):
            item.point, item.pref = pt, pref
            return None
    if item.pref is None:
        item.pref = next((c for name, c in PREF_BY_NAME.items() if address(item.first).startswith(name)), None)
    found = munis.find(item.pref, address(item.first)) if item.pref else None
    if not found:
        return None
    item.muni, rest = found
    return rest or None


def _geocode(items: list[tuple[Item, str]], munis: Municipalities, gazetteers: dict) -> None:
    """点のない件の位置を所在地から求める（位置参照情報は都道府県ごとに読み、読み終えたら手放す）。"""
    by_pref: dict[str, list[tuple[Item, str]]] = defaultdict(list)
    for item, rest in items:
        by_pref[item.pref].append((item, rest))
    for pref, lst in sorted(by_pref.items()):
        gz = gazetteers.get(pref)
        if not gz:
            continue
        gaz = Gazetteer.read(gz["block"][0] if "block" in gz else None, gz["oaza"][0] if "oaza" in gz else None)
        for item, rest in lst:
            hit = gaz.locate(munis.full[item.muni], rest)
            if hit:
                item.point = (hit.lon, hit.lat)
                item.loc_note = ("所在地から求めた位置" if hit.precision == "街区"
                                 else "所在地の町丁目・大字の代表点で、おおよその位置")


def _attrs(item: Item, source_id: str, as_of: str, supplement_src: str | None = None) -> dict:
    r = item.first
    label, verb = CATEGORIES[item.cat]
    if item.cat == "102":
        treasure = sorted(d for x in item.rows if (d := x["国宝指定年月日"].strip()))
        kind = "国宝（建造物）" if any(x["種別1"].strip() == "国宝" for x in item.rows) else label
        dates = sorted(d for x in item.rows if (d := x["重文指定年月日"].strip()))
        when = _date(dates[0]) if dates else None
    else:
        treasure = []
        # 史跡・名勝・天然記念物の順にそろえる（元の種別1・種別2の順はまちまち）
        kinds = sorted((k for k in (r["種別1"].strip(), r["種別2"].strip()) if k),
                       key=lambda k: next((i for i, b in enumerate(KINDS_401) if k.endswith(b)), len(KINDS_401)))
        kind = "・".join(kinds) if item.cat == "401" else label
        when = _date(r["重文指定年月日"])
    return {
        "prefecture": item.pref, "kind": kind, "types": item.types,
        # 建造物の種類（「近代／文化施設」「住宅」）・町並みの種類（「港町」）
        # 登録有形の「その他工作」は「その他工作物」の書き違い
        "subtype": ("・".join(k for k in (r["種別1"].strip(), re.sub(r"^その他工作$", "その他工作物", r["種別2"].strip())) if k)
                    if item.cat == "101"
                    else (r["種別2"].strip() if item.cat == "102" else r["種別1"].strip() if item.cat == "103" else "")) or None,
        "era": r["時代"].strip() or None,
        "date": f"{when}{verb}" if when else None,
        "treasure": f"{_date(treasure[0])}国宝に指定" if treasure and _date(treasure[0]) else None,
        "buildings": [b for x in item.rows if (b := x["棟名"].strip())] or None,
        "address": address(r) or None,
        # 補いの行はデータベースにないので、データベースへのリンクを付けない
        "db": None if is_supplement(item) else f"{item.cat}/{r['管理対象ID'].strip()}",
        "location_note": item.loc_note or None,
        "source_id": supplement_src if is_supplement(item) else source_id, "as_of": as_of,
    }


def ingest(conn: sqlite3.Connection, path: Path, source_id: str, catalog: dict, boundary_version: str,
           prefs: list[str], gazetteers: dict, supplement: list[dict] | None = None,
           supplement_src: str | None = None) -> dict:
    rows = read_rows(path)
    # 時点はデータベースを取得した日（補いの表は、その日までに選定された地区だけを書く）
    as_of = max((r.get("取得日") or "" for r in rows), default="") or None
    if not as_of:
        raise ValueError(f"{path.name}: 取得日の列がありません")
    extra, known = new_supplement_rows(rows, supplement or []) if supplement_src else ([], [])
    for name in known:
        progress(f"補いの表の {name} はデータベースに載ったので使いません（表から消してよい）")
    munis = Municipalities(conn)
    index = _municipality_index(conn, boundary_version, prefs)
    items, skipped = group_items(rows + extra, munis)
    result = {"rows": len(rows), "no_area": skipped, "items": 0, "located": 0, "geocoded": 0,
              "no_location": 0, "no_municipality": 0, "supplement": 0}
    kept: list[Item] = []
    todo: list[tuple[Item, str]] = []
    for item in items:
        rest = _locate(item, munis, index)
        if item.pref in prefs:
            kept.append(item)
            if rest:
                todo.append((item, rest))
    _geocode(todo, munis, gazetteers)
    for item in kept:
        result["items"] += 1
        if is_supplement(item):
            result["supplement"] += 1
            progress(f"補いの表の {item.first['名称']}: {item.muni or '市区町村なし'} "
                     f"{item.point or '位置なし'} {item.loc_note}")
        if item.point and not item.loc_note:
            result["located"] += 1
        elif item.point:
            result["geocoded"] += 1
        else:
            result["no_location"] += 1
        if not item.muni:
            result["no_municipality"] += 1
            progress(f"国指定文化財の市区町村が決まりません: {display_name(item.first['名称'])}（{address(item.first)}）")

    for item in kept:
        r = item.first
        eid = f"cp-{item.cat}-{r['管理対象ID'].strip()}"
        upsert_entity(conn, eid, ENTITY_TYPE, display_name(r["名称"]), parent_id=item.muni or f"pref-{item.pref}")
        if item.point:
            conn.execute(
                """INSERT INTO locations (location_id, entity_id, role, lon, lat, source_id)
                   VALUES (?, ?, 'main', ?, ?, ?)
                   ON CONFLICT(location_id) DO UPDATE SET lon = excluded.lon, lat = excluded.lat,
                     source_id = excluded.source_id""",
                (f"{eid}:main", eid, round(item.point[0], 6), round(item.point[1], 6), source_id))
        conn.execute(
            """INSERT INTO entity_attributes (entity_id, attributes) VALUES (?, ?)
               ON CONFLICT(entity_id) DO UPDATE SET attributes = excluded.attributes""",
            (eid, json.dumps(_attrs(item, source_id, as_of, supplement_src), ensure_ascii=False)))

    # 市区町村・都道府県の種類別の件数（文化財のない市区町村は0）
    for indicator_id, d in catalog.items():
        if d.get("source_kind") != "kunishitei_cultural_properties":
            continue
        kind = d["cultural_type"]
        by_muni: dict[str, int] = defaultdict(int)
        by_pref: dict[str, int] = defaultdict(int)
        for item in kept:
            if kind in item.types:
                by_pref[item.pref] += 1
                if item.muni:
                    by_muni[item.muni] += 1
        base = dict(indicator_id=indicator_id, definition_version=d["definition_version"], period_start=as_of,
                    period_end=as_of, period_kind="point", source_id=source_id, status="observed")
        if any(is_supplement(item) and kind in item.types for item in kept):
            # 補いの表も数に使ったので、その出典も指標の出典に載せる（件数の指標に分母はないので、2つ目の出典の欄に入れる）
            base["denominator_source_id"] = supplement_src
        for muni in index[0]:
            insert_observation(conn, entity_id=muni, value=float(by_muni.get(muni, 0)), **base)
        for pref in sorted({m[5:7] for m in index[0]}):
            insert_observation(conn, entity_id=f"pref-{pref}", value=float(by_pref.get(pref, 0)), **base)
        result[indicator_id] = sum(by_pref.values())
    return result
