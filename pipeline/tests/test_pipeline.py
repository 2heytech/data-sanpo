import json
import re
import sqlite3
from pathlib import Path

import pytest

from tdm import fixture
from tdm.cli import cmd_build
from tdm.config import Paths, load_censuses, load_indicators
from tdm.db import connect, init_schema, insert_observation, upsert_entity, upsert_indicators
from tdm.ingest.estat_small_area import normalize_label, parse_cell
from tdm.regions import designated_city_wards, region_of


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    paths = Paths(tmp_path_factory.mktemp("data"))
    fixture.write(paths.raw)
    assert cmd_build(paths, "test", overrides=fixture.FIXTURE_SOURCE, prefs=["13", "14"]) == 0
    return paths


def load(paths, rel):
    """公開ファイルを読む。values/…/<区市町村5桁>.json は都道府県のファイルからその区市町村の行だけを返す。"""
    m = re.fullmatch(r"(values/.+)/(\d{5})\.json", rel)
    if m:
        data = load(paths, f"{m[1]}/{m[2][:2]}.json")
        return {**data, "rows": [r for r in data["rows"] if r["entity_id"][5:10] == m[2]]}
    data = json.loads((paths.releases / "test" / rel).read_text(encoding="utf-8"))
    m = re.fullmatch(r"places/([^/]+)\.json", rel)
    if m and "prefectures" in data:
        # 点の一覧は都道府県ごとのファイルに分かれている。テストでは全都道府県分をまとめて返す
        for pref in data["prefectures"]:
            part = load(paths, f"places/{m[1]}/{pref}.json")
            key = next(k for k in ("stations", "schools", "points") if k in part)
            data.setdefault(key, []).extend(part[key])
    return data


def test_parse_cell_marks():
    assert parse_cell("1,234").value == 1234
    assert parse_cell("-").value == 0  # e-Stat の「-」は該当なし＝0
    assert parse_cell("X").status == "suppressed" and parse_cell("X").value is None
    assert parse_cell("").status == "missing"


def test_normalize_label():
    assert normalize_label("年齢「不詳」") == "年齢不詳"
    assert normalize_label("総数１５～６４歳") == normalize_label("総数15〜64歳") == "総数15~64歳"
    assert normalize_label(" 人口 総数 ") == "人口総数"


@pytest.mark.parametrize("code,region", [("13101", "区部"), ("13123", "区部"), ("13201", "多摩"),
                                         ("13308", "多摩"), ("13361", "島しょ"),
                                         ("13421", "島しょ")])
def test_region_of(code, region):
    assert region_of(code) == region


def test_missing_values_are_not_zero():
    conn = connect(":memory:")
    init_schema(conn)
    upsert_indicators(conn, load_indicators())
    conn.execute("INSERT INTO entities VALUES ('x', 'municipality', 'x', NULL, NULL, NULL, NULL, NULL)")
    conn.execute("""INSERT INTO sources (source_id, dataset_key, title, provider, license,
                    attribution, retrieved_at, file_sha256) VALUES ('s','s','s','s','s','s','t','h')""")
    with pytest.raises(sqlite3.IntegrityError):
        insert_observation(conn, entity_id="x", indicator_id="population_total",
                           definition_version="1", period_start="2020-10-01",
                           period_end="2020-10-01", period_kind="point", value=0.0,
                           status="suppressed", source_id="s")


def test_validate_finds_observations_without_references():
    # 観測値は番号で持ち外部キーの制約がないので、参照先がないことは検証で見つける
    from tdm.validate import validate
    conn = connect(":memory:")
    init_schema(conn)
    catalog = load_indicators()
    upsert_indicators(conn, catalog)
    insert_observation(conn, entity_id="nowhere", indicator_id="population_total",
                       definition_version="9", period_start="2020-10-01", period_end="2020-10-01",
                       period_kind="point", value=1.0, status="observed", source_id="unknown")
    errors = validate(conn, catalog).errors
    assert "外部キー違反: obs.entity_k = nowhere" in errors
    assert "外部キー違反: obs.source_k = unknown" in errors
    assert any("指標の定義がない観測値 population_total 9" in e for e in errors)


def test_manifest_lists_every_file_with_hash(built):
    manifest = load(built, "manifest.json")
    paths = {f["path"] for f in manifest["files"]}
    on_disk = {p.relative_to(built.releases / "test").as_posix()
               for p in (built.releases / "test").rglob("*") if p.is_file()} - {"manifest.json"}
    assert paths == on_disk
    assert all(len(f["sha256"]) == 64 for f in manifest["files"])


def test_secret_rows_point_to_merge_target(built):
    rows = {r["entity_id"]: r for r in
            load(built, "values/population_total/2020-10-01/13199.json")["rows"]}
    secret = [r for r in rows.values() if r["status"] == "suppressed"]
    assert len(secret) == 1 and "13199002003" in secret[0]["note"]
    assert "近隣地域（1地域）" in rows["area-13199002003"]["note"]


def test_suppressed_and_withheld_rows_are_kept(built):
    rows = load(built, "values/aged_65_plus_share/2020-10-01/13199.json")["rows"]
    statuses = {r["status"] for r in rows}
    assert {"derived", "suppressed", "withheld"} <= statuses
    for r in rows:
        if r["status"] != "derived":
            assert r["value"] is None and "numerator" not in r


def test_small_area_counts_add_up_to_municipality(built):
    munis = {r["entity_id"]: r["value"] for r in
             load(built, "values/population_total/2020-10-01/municipalities.json")["rows"]}
    for muni_id, total in munis.items():
        rows = load(built, f"values/population_total/2020-10-01/{muni_id[5:]}.json")["rows"]
        assert sum(r["value"] or 0 for r in rows) == total


def test_nine_digit_town_codes_match_boundaries(built):
    rows = load(built, "values/population_total/2020-10-01/13199.json")["rows"]
    assert any(r["entity_id"] == "area-13199090000" and r["value"] for r in rows)


def test_water_polygons_are_excluded(built):
    gj = load(built, "boundaries/census2020/13199.geojson")
    assert len(gj["features"]) == fixture.GRID ** 2
    assert all("999999" not in f["properties"]["id"] for f in gj["features"])


def test_same_name_small_areas_are_merged(built):
    """同じ名前で別の KEY_CODE に分かれた町丁目（長崎市の大手二丁目など）は1つの地域にまとめる（#183）。"""
    gj = load(built, "boundaries/census2020/14199.geojson")
    ids = [f["properties"]["id"] for f in gj["features"]]
    assert len(ids) == fixture.GRID ** 2 and f"area-{fixture.SPLIT_KEY}" not in ids and "area-14" not in ids
    main = next(f["properties"] for f in gj["features"] if f["properties"]["id"] == "area-14199001001")
    assert main["bbox"][1] == pytest.approx(35.45 - fixture.CELL / 3, abs=1e-5)   # 南に接する区域を含む
    towns = load(built, "search-index/14.json")["entries"]
    assert len({e[1] for e in towns}) == len(towns) and all(len(e[0]) > len("area-14") for e in towns)
    # 人口の表（区域の行は「-」）は合計、年齢の表（区域は最初の町丁目に合算された秘匿地域）は合算の印を外す
    for period in ("2010-10-01", "2015-10-01", "2020-10-01"):
        pop = {r["entity_id"]: r for r in load(built, f"values/population_total/{period}/14.json")["rows"]}
        assert pop["area-14199001001"]["status"] == "observed" and pop["area-14199001001"]["value"] > 0
        aged = {r["entity_id"]: r for r in load(built, f"values/aged_65_plus_share/{period}/14.json")["rows"]}
        assert aged["area-14199001001"]["status"] == "derived" and "note" not in aged["area-14199001001"]
    # 面積は合わせた区域の合計。過去の時点も同じようにまとめるので、増減率も出る
    density = {r["entity_id"]: r for r in load(built, "values/population_density/2020-10-01/14.json")["rows"]}
    assert density["area-14199001001"]["denominator"] == pytest.approx(
        density["area-14199001002"]["denominator"] * 4 / 3, rel=1e-3)
    change = {r["entity_id"]: r for r in load(built, "values/population_change_rate/2020-10-01/14.json")["rows"]}
    assert change["area-14199001001"]["status"] == "derived"
    # 名前も町丁・字等のコードもない地物（KEY_CODE「14」）は町丁・字等にせず、市区町村界にだけ入れる
    from shapely.geometry import Point, shape
    outline = shape(load(built, "boundaries/census2020/municipalities/14.geojson")["features"][0]["geometry"])
    assert outline.contains(Point(139.60 + fixture.GRID * fixture.CELL + 0.001, 35.451))


def _boundary_shapefile(path, records):
    """(KEY_CODE, S_NAME, 西, 南, 東, 北) の長方形の小地域境界（東京都 13101）。"""
    import shapefile
    w = shapefile.Writer(str(path), shapeType=shapefile.POLYGON, encoding="cp932")
    for name, kind, size, dec in [("KEY_CODE", "C", 11, 0), ("PREF", "C", 2, 0), ("CITY", "C", 3, 0),
                                  ("S_AREA", "C", 6, 0), ("CITY_NAME", "C", 30, 0), ("S_NAME", "C", 60, 0),
                                  ("HCODE", "N", 4, 0), ("AREA", "N", 16, 3)]:
        w.field(name, kind, size, dec)
    for key, name, x0, y0, x1, y1 in records:
        w.record(key, "13", key[2:5] if len(key) >= 5 else "101", key[5:] if len(key) > 5 else "000000", "見本区",
                 name, 8101, 100.0)
        w.poly([[(x0, y0), (x0, y1), (x1, y1), (x1, y0), (x0, y0)]])
    w.close()
    return path.with_suffix(".shp")


def test_same_name_grouping_rules(tmp_path):
    """同じ名前の町丁・字等は、同じ町・大字のコードか隣り合うものだけまとめる。離れた別の町の同じ地名や、
    名前のない地域はまとめない（#183）。"""
    from tdm.ingest import estat_boundary
    conn = connect(":memory:")
    init_schema(conn)
    conn.execute("PRAGMA foreign_keys = OFF")
    shp = _boundary_shapefile(tmp_path / "b", [
        ("13101001001", "甲町一丁目", 0.00, 0.00, 0.01, 0.01),
        ("13101001101", "甲町一丁目", 0.00, -0.004, 0.01, 0.00),     # 町のコードは違うが隣り合う
        ("13101002001", "乙", 0.10, 0.00, 0.11, 0.01),
        ("13101002002", "乙", 0.20, 0.00, 0.21, 0.01),              # 同じ町のコードの飛び地
        ("131010030", "丙", 0.30, 0.00, 0.31, 0.01),
        ("131010040", "丙", 0.40, 0.00, 0.41, 0.01),                # 町のコードが違って離れている（別の地名）
        ("131010060", "丁", 0.60, 0.00, 0.61, 0.01),
        ("131010070", "丁", 0.6103, 0.00, 0.62, 0.01),              # 約30mのすき間（島の間の橋など）
        ("13101005001", "", 0.50, 0.00, 0.51, 0.01),
        ("13101005002", "", 0.51, 0.00, 0.52, 0.01),                # 名前がない（市区町村名で代用）
        ("13", "", 0.01, 0.00, 0.02, 0.01),                         # 名前も町丁・字等のコードもない
    ])
    r = estat_boundary.ingest(conn, shp, "s", "v", "2020-10-01", pref_code="13")
    areas = {e: n for e, n in conn.execute("SELECT entity_id, name FROM entities WHERE entity_type = 'small_area'")}
    assert sorted(areas) == ["area-13101001001", "area-13101002001", "area-131010030", "area-131010040",
                             "area-13101005001", "area-13101005002", "area-131010060"]
    assert r["small_areas"] == 7 and r["merged_same_name"] == 3
    keys = estat_boundary.area_keys(conn, "v")
    assert keys["13101001101"] == keys["13101001001"] == "area-13101001001"
    assert keys["13101002002"] == "area-13101002001" and "13" not in keys
    area = {e: a for e, a in conn.execute("SELECT entity_id, area_m2 FROM boundaries WHERE boundary_version = 'v'")}
    assert area["area-13101001001"] == 200.0 and area["muni-13101"] == 1100.0   # 町丁・字等にしない地物も市区町村に入る
    assert estat_boundary.area_keys(conn, "other") == {}
    # 過去の時点には最新の境界のまとめ方を当てる（過去の名前ではまとめない。最新の地図の地域と区域を合わせる）
    old = _boundary_shapefile(tmp_path / "old", [
        ("13101001001", "甲町１丁目", 0.00, 0.00, 0.01, 0.01),
        ("13101001101", "甲町", 0.00, -0.004, 0.01, 0.00),         # 当時は別の名前でも、最新の地図に合わせてまとめる
        ("131010030", "丙", 0.30, 0.00, 0.31, 0.01),
        ("131010031", "丙", 0.31, 0.00, 0.32, 0.01),               # 当時だけ同じ名前で隣り合う（最新の地図では別）
    ])
    alias = estat_boundary.same_name_alias(shp, "13")
    assert alias == {"13101001101": "13101001001", "13101002002": "13101002001", "131010070": "131010060"}
    estat_boundary.ingest(conn, old, "s-old", "old", "2015-10-01", pref_code="13", alias=alias)
    old_keys = estat_boundary.area_keys(conn, "old")
    assert old_keys == {"13101001001": "area-13101001001", "13101001101": "area-13101001001",
                        "131010030": "area-131010030", "131010031": "area-131010031"}


def test_unaffiliated_islands_are_left_out_of_municipalities(tmp_path):
    """所属未定地（鳥島・須美寿島・ベヨネース列岩・孀婦岩）は、境界データで青ヶ島村の地物になっていても、町丁・字等にも
    市区町村界にも入れない。その範囲の点は市区町村を決めず、都道府県だけにする（#260）。"""
    from tdm.ingest import estat_boundary
    conn = connect(":memory:")
    init_schema(conn)
    conn.execute("PRAGMA foreign_keys = OFF")
    shp = _boundary_shapefile(tmp_path / "b", [
        ("13101001001", "甲", 139.754, 32.443, 139.781, 32.474),     # 青ヶ島の位置
        ("131010020", "", 140.286, 30.473, 140.315, 30.496),         # 鳥島の位置（名前のない小地域）
        ("13", "", 140.341, 29.794, 140.343, 29.795),                # 孀婦岩の位置（KEY_CODE が都道府県コードだけ）
    ])
    r = estat_boundary.ingest(conn, shp, "s", "v", "2020-10-01", pref_code="13")
    assert r["small_areas"] == 1 and r["skipped_unaffiliated"] == 2
    assert [e for (e,) in conn.execute("SELECT entity_id FROM entities WHERE entity_type = 'small_area'")] == \
        ["area-13101001001"]
    muni = conn.execute("SELECT area_m2, bbox_south FROM boundaries WHERE entity_id = 'muni-13101'").fetchone()
    assert muni["area_m2"] == 100.0 and muni["bbox_south"] > 32.4
    assert estat_boundary.unaffiliated_prefecture(140.30114, 30.48446) == "13"   # 鳥島
    assert estat_boundary.unaffiliated_prefecture(139.7697, 32.4581) is None     # 青ヶ島
    assert estat_boundary.unaffiliated_prefecture(142.15, 27.7) is None          # 小笠原村の聟島


def test_enclosed_municipality_is_not_filled(tmp_path):
    """市区町村の形の穴は埋めるが、穴の中にほかの市区町村があれば（柏崎市に囲まれた刈羽村など）その分は埋めない（#260）。"""
    from shapely.geometry import Point
    from tdm.db import load_geometry
    from tdm.ingest import estat_boundary
    conn = connect(":memory:")
    init_schema(conn)
    conn.execute("PRAGMA foreign_keys = OFF")
    ring = lambda city, x, y: [   # noqa: E731  (x, y) を左下にした、真ん中の空いた口の字
        (f"13{city}001001", "下", x, y, x + 0.03, y + 0.01), (f"13{city}001002", "上", x, y + 0.02, x + 0.03, y + 0.03),
        (f"13{city}001003", "左", x, y + 0.01, x + 0.01, y + 0.02), (f"13{city}001004", "右", x + 0.02, y + 0.01, x + 0.03, y + 0.02)]
    shp = _boundary_shapefile(tmp_path / "b", [
        *ring("101", 0.0, 0.0), ("13102001001", "中", 0.01, 0.01, 0.02, 0.02),   # 13102 は 13101 に囲まれる
        *ring("103", 0.1, 0.0),                                                  # 13103 の穴には何もない
    ])
    estat_boundary.ingest(conn, shp, "s", "v", "2020-10-01", pref_code="13")
    shape = {e: load_geometry(g) for e, g in conn.execute("SELECT entity_id, geometry FROM boundaries WHERE entity_id LIKE 'muni-%'")}
    assert not shape["muni-13101"].contains(Point(0.015, 0.015)) and shape["muni-13102"].contains(Point(0.015, 0.015))
    assert shape["muni-13101"].intersection(shape["muni-13102"]).area < 1e-9
    assert shape["muni-13103"].contains(Point(0.115, 0.015))   # 何もない穴は埋める


def test_merged_small_area_rows_are_combined():
    """まとめた地域にあたる国勢調査の表の行を1行に合わせる（#183）: 数は足し、秘匿の合算先が地域の中なら数えず、
    外なら地域全体を秘匿にする。丁目がすべて地域の中の町・字は、丁目の行の代わりに町・字の行（合計）を使う。"""
    from tdm.ingest.estat_small_area import Table, ingest_counts, match_rows
    conn = connect(":memory:")
    init_schema(conn)
    conn.execute("PRAGMA foreign_keys = OFF")
    labels = ["KEY_CODE", "HTKSYORI", "HTKSAKI", "GASSAN", "NAME", "人口"]

    def row(key, flag="0", saki="", gassan="", name="", value="0"):
        return dict(zip(labels, [key, flag, saki, gassan, name, value]))

    keys = {"13101001001": "area-A", "13101001101": "area-A",                       # 足すだけ
            "13101002001": "area-B", "13101002101": "area-B",                       # 中に合算された秘匿
            "13101003001": "area-C", "13101003101": "area-C",                       # 外に合算された秘匿
            "13101004001": "area-D", "13101004002": "area-D", "13101004101": "area-D",  # 町の行を使う
            "13101009001": "area-E", "13101009101": "area-E"}                       # 空欄・X
    table = Table(labels, [
        row("13101001001", value="10", name="甲"), row("13101001101", value="-"),
        row("13101002001", "1", gassan="002101", value="7"), row("13101002101", "2", "002001", value="X"),
        row("13101003001", value="5"), row("13101003101", "2", "008001", value="X"),
        row("131010040", "1", gassan="004002", value="9"),
        row("13101004001", value="6"), row("13101004002", "2", "0040", value="X"), row("13101004101", value="2"),
        row("13101009001", value="3"), row("13101009101", value=""),
    ])
    matched, unmatched = match_rows(conn, table, keys)
    got = dict(matched)
    assert unmatched == [] and len(matched) == 5
    assert got["area-A"]["人口"] == "10.0" and got["area-A"]["NAME"] == "甲"
    assert got["area-B"]["人口"] == "7.0" and got["area-B"]["HTKSYORI"] == "0"         # 合算の印を外す
    assert got["area-C"]["HTKSYORI"] == "2" and got["area-C"]["人口"] == "X"
    assert got["area-D"]["人口"] == "11.0"   # 町の行 9（秘匿の丁目を含む）＋町のコードが違う区域 2
    assert got["area-E"]["人口"] == ""
    ingest_counts(conn, table, "s", "population_total", {"definition_version": "1", "column": ["人口"]},
                  ("2020-10-01", "2020-10-01", "point"), keys)
    obs = {e: (v, st, note) for e, v, st, note in conn.execute(
        "SELECT entity_id, value, status, coverage_note FROM observations")}
    assert obs["area-A"] == (10, "observed", None) and obs["area-B"] == (7, "observed", None)
    assert obs["area-C"][:2] == (None, "suppressed") and "13101008001" in obs["area-C"][2]
    assert obs["area-D"] == (11, "observed", None) and obs["area-E"] == (None, "missing", None)


def test_derived_towns_add_up_merged_keys(tmp_path):
    """町丁・字等ごとの集計（標高・マスの数）は、まとめた地域の KEY_CODE の行を足し合わせる（#183）。"""
    from tdm.ingest import derived_towns
    conn = connect(":memory:")
    init_schema(conn)
    conn.execute("PRAGMA foreign_keys = OFF")
    for eid, kind, parent in [("muni-13101", "municipality", None), ("area-13101001001", "small_area", "muni-13101"),
                              ("area-13101002001", "small_area", "muni-13101")]:
        conn.execute("INSERT INTO entities (entity_id, entity_type, name, parent_id) VALUES (?, ?, ?, ?)",
                     (eid, kind, eid, parent))
    keys = {"13101001001": "area-13101001001", "13101001101": "area-13101001001",
            "13101002001": "area-13101002001"}
    elev = tmp_path / "elevation.csv"
    elev.write_text("KEY_CODE,点の数,標高の合計,最低,最高\n13101001001,4,40,5,15\n13101001101,2,60,25,35\n"
                    "13101002001,0,,,\n13101099999,1,1,1,1\n", encoding="utf-8")
    catalog = {k: d for k, d in load_indicators().items() if d.get("source_kind") == "town_elevation"}
    r = derived_towns.ingest_elevation(conn, elev, "s", catalog, {"period": "2026-10-01"}, ["13"], keys)
    assert r["unmatched"] == ["13101099999"]
    got = {(e, i): (v, note) for e, i, v, note in conn.execute(
        "SELECT entity_id, indicator_id, value, method_note FROM observations")}
    assert got[("area-13101001001", "elevation_mean")][0] == pytest.approx(100 / 6)
    assert got[("area-13101001001", "elevation_range")][0] == pytest.approx(30)   # 35 − 5（区域をまたいだ最高・最低）
    cells = tmp_path / "land.csv"
    cells.write_text("KEY_CODE,年度,田,建物用地,データなし\n13101001001,2021,10,30,0\n13101001101,2021,5,5,0\n"
                     "13101002001,2021,0,40,0\n", encoding="utf-8")
    catalog = {"land_use_paddy_share": {"source_kind": "land_use_cells", "definition_version": "1",
                                        "numerator_columns": ["田"], "denominator_columns": "*", "scale": 100}}
    derived_towns.ingest_cells(conn, cells, "s", catalog, {"kind": "land_use_cells", "gap_column": "データなし"},
                               ["13"], keys)
    rows = {e: (n, d) for e, n, d in conn.execute(
        "SELECT entity_id, numerator, denominator FROM observations WHERE indicator_id = 'land_use_paddy_share'")}
    assert rows["area-13101001001"] == (15, 50) and rows["muni-13101"] == (15, 90)


def test_small_area_names_are_in_boundary_file(built):
    # 町丁・字等の名前・範囲・代表点は境界ファイルに入れ、別のファイル（areas/）は作らない（ファイル数の節約）
    gj = load(built, "boundaries/census2020/13199.geojson")
    assert gj["municipality_id"] == "muni-13199"
    props = gj["features"][0]["properties"]
    assert set(props) == {"id", "name", "bbox", "center"}
    w, s, e, n = props["bbox"]
    assert w <= props["center"][0] <= e and s <= props["center"][1] <= n
    assert not (built.releases / "test" / "areas").exists()


def test_density_uses_boundary_area(built):
    rows = load(built, "values/population_density/2020-10-01/13199.json")["rows"]
    r = next(r for r in rows if r["status"] == "derived")
    assert r["value"] == pytest.approx(r["numerator"] / r["denominator"], rel=1e-3)


def test_small_area_values_are_split_by_prefecture(built):
    base = built.releases / "test" / "values/population_total/2020-10-01"
    assert sorted(p.name for p in base.iterdir()) == ["13.json", "14.json", "legend.json", "municipalities.json", "prefectures.json"]
    rows = load(built, "values/population_total/2020-10-01/14.json")["rows"]
    assert rows and all(r["entity_id"].startswith("area-14199") for r in rows)


def test_prefectures_and_designated_city_wards(built):
    areas = load(built, "areas.json")
    prefs = {p["code"]: p for p in areas["prefectures"]}
    assert prefs["13"]["name"] == "東京都" and prefs["14"]["name"] == "神奈川県"
    assert prefs["13"]["municipality_count"] == 3
    munis = {m["id"]: m for m in areas["municipalities"]}
    # 境界の CITY_NAME が区名だけでも、政令指定都市の名前を補う
    assert munis["muni-14199"]["name"] == "みほん市中区"
    assert munis["muni-14199"]["region"] == "みほん市" and munis["muni-14199"]["prefecture"] == "14"
    nation = load(built, "boundaries/census2020/municipalities.geojson")
    assert {f["properties"]["id"] for f in nation["features"]} == set(munis)
    fine = load(built, "boundaries/census2020/municipalities/14.geojson")
    assert [f["properties"]["id"] for f in fine["features"]] == ["muni-14199"]


def test_search_index_is_split_by_prefecture(built):
    index = load(built, "search-index.json")
    assert {e[3] for e in index["entries"]} == {"prefecture", "municipality"}
    assert ["muni-14199", "みほん市中区", "神奈川県 みほん市", "municipality"] in index["entries"]
    assert ["muni-13199", "サンプル区", "東京都 区部", "municipality"] in index["entries"]
    towns = load(built, "search-index/14.json")["entries"]
    assert towns and all(e[0].startswith("area-14199") and e[2] == "みほん市中区" for e in towns)


def test_tokyo_only_indicators_list_their_prefectures(built):
    inds = {i["id"]: i for i in load(built, "indicators.json")["indicators"]}
    assert inds["population_total"]["prefectures"] == ["13", "14"]
    assert inds["crime_total"]["prefectures"] == ["13"]
    assert inds["university_graduate_share"]["prefectures"] == ["13"]


def test_neighbors_and_regions(built):
    munis = {m["id"]: m for m in load(built, "areas.json")["municipalities"]}
    assert munis["muni-13199"]["neighbors"] == ["muni-13299"]
    assert munis["muni-13499"]["region"] == "島しょ"
    assert munis["muni-13499"]["neighbors"] == []


def test_release_is_never_overwritten(built):
    conn = connect(built.db)
    from tdm.export import export_release
    with pytest.raises(FileExistsError):
        export_release(conn, load_indicators(), built.releases, "test", load_censuses())


def test_manifest_has_size_report(built):
    size = load(built, "manifest.json")["size"]
    assert size["errors"] == [] and size["warnings"] == []
    assert 0 < size["initial_load_gzip_bytes"] < size["total_gzip_bytes"]
    assert size["largest_area_load"]["municipality_code"] in {"13199", "13299", "13499"}


def test_size_report_flags_oversized_files():
    from tdm.export import size_report
    files = [{"path": "boundaries/v/13101.geojson", "bytes": 30 * 1024 * 1024,
              "gzip_bytes": 4 * 1024 * 1024}]
    rep = size_report(files, "v", None)
    assert rep["errors"] and rep["warnings"]


def test_size_report_counts_bundled_summaries(monkeypatch):
    """ファイル数の上限は、凡例と都道府県の値を指標ごとにまとめた後（#272）の数で確かめる（#275）。"""
    from tdm import export
    paths = [f"values/{i}/{p}/{n}.json" for i in ("a", "b") for p in ("2024-01-01", "2025-01-01")
             for n in ("legend", "prefectures", "municipalities")]
    assert export.deployed_file_count(paths) == 4 + 2                # 市区町村の値4つと、指標ごとのまとめ2つ
    monkeypatch.setattr(export, "FILE_COUNT_LIMIT", 6)
    rep = export.size_report([{"path": p, "bytes": 1, "gzip_bytes": 1} for p in paths], "v", None)
    assert rep["errors"] == []


def test_fetch_rejects_html_and_extracts_zip(tmp_path):
    import io
    import zipfile
    from tdm.fetch import FetchError, fetch_source
    cfg = {"url": "https://example.invalid/page", "download_url": "https://example.invalid/d?x=1"}
    with pytest.raises(FetchError):
        fetch_source("k", cfg, tmp_path / "a", downloader=lambda u: b"<!DOCTYPE html><html>")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("sub/data.txt", "x")
    files = fetch_source("k", cfg, tmp_path / "b", downloader=lambda u: buf.getvalue())
    assert [f.name for f in files] == ["data.txt"]
    assert (tmp_path / "b" / "_fetch.json").exists()
    bad = io.BytesIO()
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("../evil.txt", "x")
    with pytest.raises(FetchError):
        fetch_source("k", cfg, tmp_path / "c", downloader=lambda u: bad.getvalue())


def test_fetch_falls_back_to_previous_download(tmp_path):
    """配布元が 403 などで拒んだときは、前回の取得分があればそれを使い、なければ失敗にする。"""
    import urllib.error
    from tdm.fetch import fetch_source

    def refuse(u):
        raise urllib.error.HTTPError(u, 403, "Forbidden", None, None)
    cfg = {"url": "https://example.invalid/page", "download_url": "https://example.invalid/a.csv"}
    first = fetch_source("k", cfg, tmp_path / "a", downloader=lambda u: b"x,y\n1,2\n")
    assert fetch_source("k", cfg, tmp_path / "a", downloader=refuse) == first
    with pytest.raises(OSError):
        fetch_source("k", cfg, tmp_path / "new", downloader=refuse)
    multi = {"url": "https://example.invalid/page",
             "download_files": {"a.csv": "https://example.invalid/a.csv", "b.csv": "https://example.invalid/b.csv"}}
    first = fetch_source("m", multi, tmp_path / "m", downloader=lambda u: b"x,y\n1,2\n")
    assert fetch_source("m", multi, tmp_path / "m", downloader=refuse) == first


def test_refetch_since_downloads_corrected_files(tmp_path):
    """refetch_since より前に取得したファイルは、URL が同じでも取り直す（配布元が中身だけ直した出典。#275）。"""
    from tdm.fetch import fetch_source
    base = {"url": "https://example.invalid/page", "download_url": "https://example.invalid/{pref}.csv",
            "download_filename": "a.csv", "per_prefecture": True}
    got = []

    def dl(u):
        got.append(u)
        return b"x\n1\n"
    fetch_source("k", base, tmp_path, downloader=dl, prefs=["13"])
    meta = tmp_path / "13" / "_fetch.json"
    info = json.loads(meta.read_text(encoding="utf-8"))
    meta.write_text(json.dumps({**info, "retrieved_at": "2026-11-20T23:30:00+00:00"}), encoding="utf-8")
    fetch_source("k", base, tmp_path, downloader=dl, prefs=["13"])
    assert len(got) == 1                                             # 指定がなければ取得済みを使う
    cfg = {**base, "refetch_since": "2026-12-01"}
    fetch_source("k", cfg, tmp_path, downloader=dl, prefs=["13"])
    assert len(got) == 2                                             # 前に取得したものは取り直す
    fetch_source("k", cfg, tmp_path, downloader=dl, prefs=["13"])
    assert len(got) == 2                                             # 取り直した後はまた使う


def test_download_retries_incomplete_read(monkeypatch):
    """転送が途中で切れたら（IncompleteRead）やり直し、続けば OSError にする（前回の取得分を使えるように）。"""
    import http.client
    from tdm import fetch

    class Res:
        def __init__(self, cut):
            self.cut = cut
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def read(self):
            if self.cut:
                raise http.client.IncompleteRead(b"x" * 10, 90)
            return b"ok"

    calls = []
    monkeypatch.setattr(fetch.time, "sleep", lambda s: None)
    monkeypatch.setattr(fetch.urllib.request, "urlopen", lambda *a, **k: calls.append(1) or Res(len(calls) == 1))
    assert fetch.download("https://example.invalid/a.csv") == b"ok" and len(calls) == 2
    monkeypatch.setattr(fetch.urllib.request, "urlopen", lambda *a, **k: Res(True))
    with pytest.raises(OSError):
        fetch.download("https://example.invalid/a.csv")


def test_past_census_is_overlaid_on_latest_boundaries(built):
    catalog = load(built, "indicators.json")
    pop = next(i for i in catalog["indicators"] if i["id"] == "population_total")
    assert [p["period"] for p in pop["periods"]] == ["2010-10-01", "2015-10-01", "2020-10-01", "2025-10-01"]
    assert pop["default_period"] == "2025-10-01"   # 2025年も町丁・字等まである（#263）
    cells = list(fixture._cells("13199", "見本町", 139.70, 35.66))
    changed = "area-" + cells[fixture.CHANGED_CELL][0]
    new = "area-" + cells[fixture.NEW_CELL][0]
    for year in ("2010", "2015"):
        rows = {r["entity_id"]: r for r in load(built, f"values/population_total/{year}-10-01/13199.json")["rows"]}
        # 面積が変わった地域は過去の値を出さず、理由を添える
        assert rows[changed]["value"] is None and rows[changed]["status"] == "not_applicable"
        assert f"{year}年から境界が変わった" in rows[changed]["note"]
        # 2020年に新設された地域には過去の行がない
        assert new not in rows
        # それ以外は値がある
        assert rows["area-" + cells[0][0]]["value"] is not None
        # 過去の地図に使う境界は出力しない（最新の境界だけ）
        assert not (built.releases / "test" / "boundaries" / f"census{year}").exists()


def test_legend_breaks_are_shared_across_periods(built):
    a = load(built, "values/aged_65_plus_share/2010-10-01/legend.json")
    b = load(built, "values/aged_65_plus_share/2020-10-01/legend.json")
    assert a["levels"]["small_area"]["breaks"] == b["levels"]["small_area"]["breaks"]
    assert a["pooled_periods"] == 4   # 2010・2015・2020・2025年
    # 市区町村の区切りも全国で1つ（都道府県ごとには区切らない。#145）
    assert a["levels"]["municipality"]["breaks"] == b["levels"]["municipality"]["breaks"]
    assert all("by_prefecture" not in lv and "zero_prefectures" not in lv for lv in a["levels"].values())


def test_density_uses_area_of_the_same_census(built):
    cells = list(fixture._cells("13199", "見本町", 139.70, 35.66))
    key = "area-" + cells[0][0]
    for period in ("2010-10-01", "2015-10-01", "2020-10-01"):
        pop = {r["entity_id"]: r for r in load(built, f"values/population_total/{period}/13199.json")["rows"]}
        den = {r["entity_id"]: r for r in load(built, f"values/population_density/{period}/13199.json")["rows"]}
        assert den[key]["numerator"] == pop[key]["value"]


def test_population_change_rate_uses_previous_census(built):
    catalog = load(built, "indicators.json")
    ind = next(i for i in catalog["indicators"] if i["id"] == "population_change_rate")
    # 最も古い時点は前回がないので時点に含めない
    assert [p["period"] for p in ind["periods"]] == ["2015-10-01", "2020-10-01", "2025-10-01"]   # 2025年は速報
    cells = list(fixture._cells("13199", "見本町", 139.70, 35.66))
    key = "area-" + cells[0][0]
    for prev, cur in (("2010-10-01", "2015-10-01"), ("2015-10-01", "2020-10-01")):
        pop_prev = {r["entity_id"]: r for r in load(built, f"values/population_total/{prev}/13199.json")["rows"]}
        pop_cur = {r["entity_id"]: r for r in load(built, f"values/population_total/{cur}/13199.json")["rows"]}
        rate = {r["entity_id"]: r for r in load(built, f"values/population_change_rate/{cur}/13199.json")["rows"]}
        # 率は分子（増減）・分母（前回の人口）から計算する
        assert rate[key]["denominator"] == pop_prev[key]["value"]
        assert rate[key]["numerator"] == pop_cur[key]["value"] - pop_prev[key]["value"]
        expected = (pop_cur[key]["value"] - pop_prev[key]["value"]) / pop_prev[key]["value"] * 100
        assert abs(rate[key]["value"] - expected) < 0.01
        # 境界が変わった地域は比べない
        changed = rate["area-" + cells[fixture.CHANGED_CELL][0]]
        assert changed["value"] is None and changed["status"] == "not_applicable"
        # 2020年に新設された地域は前回がないので行がない
        assert "area-" + cells[fixture.NEW_CELL][0] not in rate
    munis = {r["entity_id"]: r for r in load(built, "values/population_change_rate/2020-10-01/municipalities.json")["rows"]}
    assert munis["muni-13199"]["value"] is not None
    # 凡例は0（増減なし）を境に区切る
    legend = load(built, "values/population_change_rate/2020-10-01/legend.json")
    assert 0 in legend["levels"]["municipality"]["breaks"] or 0.0 in legend["levels"]["small_area"]["breaks"]



def _regroup_db():
    """組み替え（#125）の試験用 DB。2010年と2020年の市区町村の境界（経度・緯度の長方形）と2010年の値。"""
    import json as _json
    from shapely.geometry import box, mapping
    conn = connect(":memory:")
    init_schema(conn)
    conn.execute("PRAGMA foreign_keys = OFF")
    shapes = {
        "census2010": {
            "11203": ("川口市", box(0, 0, 2, 1)), "11225": ("鳩ヶ谷市", box(2, 0, 3, 1)),   # 編入
            "03366": ("岩手郡滝沢村", box(10, 0, 11, 1)),                                  # 村が市になりコードが変わる
            "43100": ("熊本市", box(20, 0, 22, 1)),                                       # のちに区に分かれる
            "13108": ("江東区", box(29, 0, 30, 1)), "13199": ("", box(30, 0, 31, 1)),        # 人口のない区域が分かれる
            "13111": ("大田区", box(31, 0, 32, 1)),
            "01001": ("甲町", box(40, 0, 41, 1)), "01002": ("乙村", box(41, 0, 42, 1)),     # 編入後に区域が広がる
            "09203": ("栃木市", box(50, 0, 51, 1)), "09341": ("西方町", box(51, 0, 52, 1)),   # 編入した町の値が一部ない
        },
        "census2020": {
            "11203": ("川口市", box(0, 0, 3, 1)),
            "03216": ("滝沢市", box(10, 0, 11, 1)),
            "43101": ("熊本市中央区", box(20, 0, 21, 1)), "43102": ("熊本市東区", box(21, 0, 22, 1)),
            "13108": ("江東区", box(29, 0, 30.5, 1)), "13111": ("大田区", box(30.5, 0, 32, 1)),
            "01001": ("甲町", box(40, 0, 42, 1.2)),
            "09203": ("栃木市", box(50, 0, 52, 1)),
        },
    }
    for version, munis in shapes.items():
        for code, (name, g) in munis.items():
            eid = f"muni-{code}"
            upsert_entity(conn, eid, "municipality", name)
            conn.execute("INSERT INTO boundaries VALUES (?, ?, ?, '2010-10-01', 's', ?, ?, 'computed', ?, ?, ?, ?)",
                         (f"{version}:{eid}", version, eid, _json.dumps(mapping(g)), g.area * 1e6, *g.bounds))
    period = dict(period_start="2010-10-01", period_end="2010-10-01", period_kind="point", source_id="s",
                  definition_version="1")

    def put(indicator_id, code, value=None, status="observed", **kw):
        insert_observation(conn, entity_id=f"muni-{code}", indicator_id=indicator_id, value=value,
                           status=status, **period, **kw)

    for code, pop, hh in (("11203", 500000, 200000), ("11225", 61506, 24000), ("03366", 53857, 19000),
                          ("43100", 734474, 300000), ("13108", 460819, 230000), ("13111", 693373, 340000),
                          ("01001", 1000, 400), ("01002", 500, 200), ("09203", 82000, 30000), ("09341", 6000, 2000)):
        put("population_total", code, pop)
        put("households_total", code, hh)
        put("persons_per_household", code, pop / hh, "derived", numerator=pop, denominator=hh)
    put("population_total", "13199", 0)
    put("population_total", "43101", 1)   # 試験のため、分かれた先にも当時の行がある場合
    put("daytime_population", "09203", 90000)
    put("daytime_population", "09341", status="missing")
    # 分母が小さい割合は、足すと分母が足りて値が出る
    put("small_share", "11203", status="withheld", numerator=1, denominator=6)
    put("small_share", "11225", status="withheld", numerator=2, denominator=6)
    put("small_share", "09203", status="suppressed")
    put("small_share", "09341", 50, "derived", numerator=1, denominator=2)
    catalog = {"population_total": {"kind": "count"}, "households_total": {"kind": "count"},
               "daytime_population": {"kind": "count"},
               "persons_per_household": {"kind": "ratio", "scale": 1, "min_denominator": 10},
               "small_share": {"kind": "ratio", "scale": 100, "min_denominator": 10}}
    census = {"period": "2010-10-01", "label": "2010年", "boundary_version": "census2010"}
    return conn, catalog, census


def test_regroup_lineage_of_merged_municipalities():
    from tdm.regroup import municipality_lineage
    conn, _, _ = _regroup_db()
    lineage = municipality_lineage(conn, "census2010", "census2020", "2010-10-01")
    assert lineage.members == {"muni-11203": ["muni-11203", "muni-11225"], "muni-03216": ["muni-03366"],
                               "muni-09203": ["muni-09203", "muni-09341"]}
    # 分かれた熊本市の区と、編入後に区域が5%を超えて広がった甲町は値なし。人口のない区域が分かれても
    # 江東区・大田区はそのまま
    assert lineage.broken == {"muni-43101", "muni-43102", "muni-01001"}


def test_regroup_adds_merged_municipalities_from_numerator_and_denominator():
    from tdm.regroup import regroup_municipalities
    conn, catalog, census = _regroup_db()
    result = regroup_municipalities(conn, catalog, census, "census2020")
    assert result["組み替えた市区町村"] == 3 and result["値なしにした市区町村"] == 3

    def get(indicator_id, code):
        return conn.execute("""SELECT value, status, numerator, denominator, method_note FROM observations
                               WHERE indicator_id = ? AND entity_id = ? AND period_start = '2010-10-01'""",
                            (indicator_id, f"muni-{code}")).fetchone()

    kawaguchi = get("population_total", "11203")
    assert (kawaguchi["value"], kawaguchi["status"]) == (561506, "derived")
    assert kawaguchi["method_note"] == "2010年の値を今の区域に組み替え（川口市・鳩ヶ谷市の合計）"
    # 割合は分子・分母をそれぞれ足して計算する
    pph = get("persons_per_household", "11203")
    assert (pph["numerator"], pph["denominator"]) == (561506, 224000)
    assert abs(pph["value"] - 561506 / 224000) < 1e-9
    share = get("small_share", "11203")
    assert (share["status"], share["numerator"], share["denominator"]) == ("derived", 3, 12)
    assert abs(share["value"] - 25) < 1e-9
    # コードが変わった市は、当時の村の値をそのまま使う
    takizawa = get("population_total", "03216")
    assert (takizawa["value"], takizawa["method_note"]) == (53857, "2010年の岩手郡滝沢村の値（今の区域と同じ）")
    # 編入した町の値がなければ値なし（0 にしない）。秘匿があれば秘匿
    assert tuple(get("daytime_population", "09203"))[:2] == (None, "missing")
    assert tuple(get("small_share", "09203"))[:2] == (None, "suppressed")
    assert get("population_total", "09203")["value"] == 88000
    # 分かれた区域・広がった区域は値なしにし、細かく割り振らない
    assert tuple(get("population_total", "43101"))[:2] == (None, "missing")
    assert get("population_total", "43102") is None
    assert tuple(get("population_total", "01001"))[:2] == (None, "missing")
    # 区域が変わらない市区町村はそのまま
    assert tuple(get("population_total", "13108"))[:3] == (460819, "observed", None)
    assert get("population_total", "11225")["value"] == 61506   # 当時の市の行は消さない（地図には出ない）


def test_change_rate_uses_regrouped_previous_census():
    from tdm.derive import derive_change
    from tdm.regroup import regroup_municipalities
    conn, catalog, census = _regroup_db()
    regroup_municipalities(conn, catalog, census, "census2020")
    insert_observation(conn, entity_id="muni-11203", indicator_id="population_total", definition_version="1",
                       period_start="2015-10-01", period_end="2015-10-01", period_kind="point",
                       value=578112, status="observed", source_id="s")
    d = {"kind": "change", "base": "population_total", "definition_version": "1", "scale": 100,
         "min_denominator": 50}
    derive_change(conn, "population_change_rate", d, {"definition_version": "1"},
                  [census, {"period": "2015-10-01", "label": "2015年", "boundary_version": "census2015"}], {})
    rate = conn.execute("""SELECT value, numerator, denominator FROM observations
                           WHERE indicator_id = 'population_change_rate' AND entity_id = 'muni-11203'""").fetchone()
    # 編入した鳩ヶ谷市の分を含めた2010年の人口と比べる（含めないと +15.6%）
    assert (rate["numerator"], rate["denominator"]) == (16606, 561506)
    assert abs(rate["value"] - 16606 / 561506 * 100) < 1e-9


def test_municipality_outline_has_no_holes(built):
    gj = load(built, "boundaries/census2020/municipalities.geojson")
    for f in gj["features"]:
        g = f["geometry"]
        polys = [g["coordinates"]] if g["type"] == "Polygon" else g["coordinates"]
        assert all(len(p) == 1 for p in polys), f["properties"]["id"]
        # 隣り合う町丁・字等は1つの形にまとまる（内側に線が出ない）
        assert g["type"] == "Polygon", f["properties"]["id"]


def test_persons_per_household_is_population_over_households(built):
    catalog = load(built, "indicators.json")
    ind = next(i for i in catalog["indicators"] if i["id"] == "persons_per_household")
    assert ind["fraction_units"] == ["人", "世帯"]
    for period in ("2010-10-01", "2020-10-01"):
        pop = {r["entity_id"]: r for r in load(built, f"values/population_total/{period}/municipalities.json")["rows"]}
        hh = {r["entity_id"]: r for r in load(built, f"values/households_total/{period}/municipalities.json")["rows"]}
        pph = {r["entity_id"]: r for r in load(built, f"values/persons_per_household/{period}/municipalities.json")["rows"]}
        row = pph["muni-13199"]
        assert row["numerator"] == pop["muni-13199"]["value"]
        assert row["denominator"] == hh["muni-13199"]["value"]
        assert abs(row["value"] - row["numerator"] / row["denominator"]) < 0.001
    # 秘匿された地域は値を出さない（0 にしない）
    rows = load(built, "values/persons_per_household/2020-10-01/13199.json")["rows"]
    assert any(r["status"] == "suppressed" and r["value"] is None for r in rows)


def test_files_csv_is_read_as_gis_table(built):
    from tdm.ingest.estat_small_area import read_files_table
    path = next((built.raw / "census2020_small_area_education" / "13").glob("*.csv"))
    table = read_files_table(path)
    keys = [r["KEY_CODE"] for r in table.rows]
    assert "13199" in keys and len(keys) == len(set(keys))  # 「総数」の行だけ（男・女の行は使わない）
    assert any(len(k) == 9 for k in keys)  # 丁目のない町は4桁の町丁字コード → 9桁
    secret = next(r for r in table.rows if r["HTKSYORI"] == "2")
    assert secret["HTKSAKI"] and secret["卒業者"] == "X"
    assert any(r["HTKSYORI"] == "1" and r["GASSAN"] for r in table.rows)


def test_university_graduate_share_excludes_unknown(built):
    catalog = load(built, "indicators.json")
    ind = next(i for i in catalog["indicators"] if i["id"] == "university_graduate_share")
    assert [p["period"] for p in ind["periods"]] == ["2020-10-01"]  # 2020年のみ
    from tdm.ingest.estat_small_area import read_files_table
    path = next((built.raw / "census2020_small_area_education" / "13").glob("*.csv"))
    src = next(r for r in read_files_table(path).rows if r["KEY_CODE"] == "13199")
    known = sum(int(src[c]) for c in ["（卒業者）小学校", "（卒業者）中学校", "（卒業者）高校・旧中",
                                      "（卒業者）短大・高専", "（卒業者）大学", "（卒業者）大学院"])
    assert known == int(src["卒業者"]) - int(src["（卒業者）不詳"])
    row = {r["entity_id"]: r for r in load(
        built, "values/university_graduate_share/2020-10-01/municipalities.json")["rows"]}["muni-13199"]
    assert row["numerator"] == int(src["（卒業者）大学"]) + int(src["（卒業者）大学院"])
    assert row["denominator"] == known
    unknown = {r["entity_id"]: r for r in load(
        built, "values/education_unknown_share/2020-10-01/municipalities.json")["rows"]}["muni-13199"]
    assert unknown["denominator"] == int(src["卒業者"])
    rows = load(built, "values/university_graduate_share/2020-10-01/13199.json")["rows"]
    assert any(r["status"] == "suppressed" and r["value"] is None for r in rows)


def test_household_indicators_for_three_censuses(built):
    catalog = load(built, "indicators.json")
    by = {i["id"]: i for i in catalog["indicators"]}
    for ind in ["single_person_household_share", "households_with_children_share", "owner_occupied_share",
                "private_rented_share", "high_rise_household_share"]:
        assert by[ind]["category"] == "暮らし方"
        # 2025年もある。住宅の3つは #247 から、町丁・字等は #263 から
        assert [p["period"] for p in by[ind]["periods"]] == ["2010-10-01", "2015-10-01", "2020-10-01", "2025-10-01"]
        assert by[ind]["periods"][-1]["levels"] == ["municipality", "prefecture", "small_area"]
    from tdm.ingest.estat_small_area import read_table
    path = next((built.raw / "census2015_small_area_household_size" / "13").glob("*.txt"))
    src = next(r for r in read_table(path).rows if r["KEY_CODE"] == "13199")
    row = {r["entity_id"]: r for r in load(
        built, "values/single_person_household_share/2015-10-01/municipalities.json")["rows"]}["muni-13199"]
    # 2015年の列名の先頭の全角空白は読み込み時に除く
    assert row["numerator"] == int(src["世帯人員１人"])
    assert row["denominator"] == int(src["一般世帯数（世帯人員６人以上含む）"])
    rows = load(built, "values/high_rise_household_share/2020-10-01/13199.json")["rows"]
    assert any(r["status"] == "suppressed" and r["value"] is None for r in rows)
    assert any(r["status"] == "withheld" for r in rows)   # 主世帯が50未満


def test_work_indicators_exclude_unknown(built):
    catalog = load(built, "indicators.json")
    by = {i["id"]: i for i in catalog["indicators"]}
    for ind in ["self_employed_share", "professional_share", "manager_share"]:
        assert by[ind]["category"] == "働き方"
        assert [p["period"] for p in by[ind]["periods"]] == ["2015-10-01", "2020-10-01"]
    from tdm.ingest.estat_small_area import read_table
    path = next((built.raw / "census2020_small_area_occupation" / "13").glob("*.txt"))
    src = next(r for r in read_table(path).rows if r["KEY_CODE"] == "13199")
    row = {r["entity_id"]: r for r in load(
        built, "values/professional_share/2020-10-01/municipalities.json")["rows"]}["muni-13199"]
    assert row["numerator"] == int(src["Ｂ専門的・技術的職業従事者"])
    assert row["denominator"] == int(src["総数"]) - int(src["Ｌ分類不能の職業"])   # 分類不能を除く
    path = next((built.raw / "census2015_small_area_industry_status" / "13").glob("*.txt"))
    src = next(r for r in read_table(path).rows if r["KEY_CODE"] == "13199")
    row = {r["entity_id"]: r for r in load(
        built, "values/self_employed_share/2015-10-01/municipalities.json")["rows"]}["muni-13199"]
    known = sum(int(src[c]) for c in ["雇用者（役員を含む）", "自営業主（家庭内職者を含む）", "家族従業者"])
    assert row["denominator"] == known < int(src["総数"])   # 従業上の地位「不詳」を除く


def test_foreign_residents(built):
    catalog = load(built, "indicators.json")
    by = {i["id"]: i for i in catalog["indicators"]}
    share = by["foreign_resident_share"]
    assert share["category"] == "外国人住民" and share["family"] == "census_foreign"
    assert [p["period"] for p in share["periods"]] == ["2010-10-01", "2015-10-01", "2020-10-01", "2025-10-01"]
    from tdm.ingest.estat_small_area import read_files_table
    path = next((built.raw / "census2020_small_area_foreign" / "13").glob("*.csv"))
    table = read_files_table(path)
    assert "外国人人口" in table.labels and "世帯数" in table.labels   # 列名「-」は1行上の分類名
    src = next(r for r in table.rows if r["KEY_CODE"] == "13199")
    # 2020年の市区町村は統計局の不詳補完値の表（人口等基本集計 表44-1）の値で、小地域の表の市区町村の行（原数値）は
    # 使わない。町丁・字等は小地域の表のまま（#154）
    v2020 = fixture.census_foreign_values(2020)["13199"]
    row = {r["entity_id"]: r for r in load(
        built, "values/foreign_resident_share/2020-10-01/municipalities.json")["rows"]}["muni-13199"]
    assert row["numerator"] == v2020["外国人人口"] != int(src["外国人人口"])
    assert row["denominator"] == v2020["総数"]
    rows = load(built, "values/foreign_resident_share/2020-10-01/13199.json")["rows"]
    assert any(r["status"] == "suppressed" for r in rows)
    small = next(r for r in table.rows if len(r["KEY_CODE"]) > 5 and r["外国人人口"].isdigit())
    area = {r["entity_id"]: r for r in rows}[f"area-{small['KEY_CODE']}"]
    assert area["numerator"] == int(small["外国人人口"])
    # 住民基本台帳の外国人住民（区市町村・国籍別、各年1月1日）
    total = by["foreign_residents"]
    assert total["family"] == "foreign" and total["facets"] == {"type": "総数", "basis": "人数"}
    # 総数は2021年以降は全国の住民基本台帳、2020年以前は東京都の表（東京都だけ）
    assert [p["period"] for p in total["periods"]] == ["2020-01-01", "2025-01-01", "2026-01-01"]
    assert by["foreign_residents_korea"]["facets"]["type"] == "韓国"
    assert [p["period"] for p in by["foreign_residents_korea"]["periods"]] == ["2020-01-01", "2026-01-01"]
    juki = fixture.juki_foreign_values(2026)
    munis = {r["entity_id"]: r for r in load(
        built, "values/foreign_residents/2026-01-01/municipalities.json")["rows"]}
    assert munis["muni-13199"]["value"] == juki["13199"] and munis["muni-14199"]["value"] == juki["14199"]
    assert munis["muni-13499"]["value"] == juki["13499"]   # 全国の表には島しょの町村もある
    assert "muni-14190" not in munis   # 政令指定都市の市全体の行は地図の単位ではない
    prefs = {r["entity_id"]: r for r in load(
        built, "values/foreign_residents/2026-01-01/prefectures.json")["rows"]}
    tokyo = sum(v for c, v in juki.items() if c[:2] == "13")
    assert prefs["pref-13"]["value"] == tokyo + 7   # 出典の都道府県の行を使う
    # 外国人住民の割合: 分母は同じ調査の【総計】の人口（分母の人口も #238 から「人口・世帯」の指標として公開する）
    share = by["foreign_residents_share"]
    assert share["facets"] == {"type": "総数", "basis": "割合"} and share["family"] == "foreign"
    assert [p["period"] for p in share["periods"]] == ["2025-01-01", "2026-01-01"]   # 2020年以前は分母がない
    assert by["juki_population"]["category"] == "人口・世帯"
    tot = fixture.juki_total_values(2026)
    srows = {r["entity_id"]: r for r in load(
        built, "values/foreign_residents_share/2026-01-01/municipalities.json")["rows"]}
    assert srows["muni-13199"]["numerator"] == juki["13199"] and srows["muni-13199"]["denominator"] == tot["13199"]
    assert srows["muni-13199"]["value"] == pytest.approx(juki["13199"] / tot["13199"] * 100, abs=1e-4)
    assert srows["muni-13499"]["value"] is None and srows["muni-13499"]["status"] == "withheld"   # 分母が50人未満
    sprefs = {r["entity_id"]: r for r in load(
        built, "values/foreign_residents_share/2026-01-01/prefectures.json")["rows"]}
    assert sprefs["pref-13"]["denominator"] == sum(v for c, v in tot.items() if c[:2] == "13") + 7
    china = {r["entity_id"]: r for r in load(
        built, "values/foreign_residents_china/2026-01-01/municipalities.json")["rows"]}
    assert china["muni-13199"]["value"] > 0 and "muni-14199" not in china   # 国籍別は東京都だけ
    old = {r["entity_id"]: r for r in load(
        built, "values/foreign_residents/2020-01-01/municipalities.json")["rows"]}
    assert old["muni-13199"]["value"] > 0 and "muni-14199" not in old
    # 2020年の東京都の表では、島しょ（支庁単位でしか公表されない町村）は値なし。0 にしない
    assert old.get("muni-13499") is None or old["muni-13499"]["value"] is None


def test_juki_migration(built):
    """転入率・転出率・転出入人口比率（住民基本台帳の人口動態。#202）。"""
    by = {i["id"]: i for i in load(built, "indicators.json")["indicators"]}
    assert "juki_moved_in" not in by and "juki_moved_out" not in by   # 分子・分母の人数は公開しない
    # 令和8年1月1日のファイルの転入者数は2025年の値。分母はその年の1月1日（2025年のファイル）の人口
    assert [p["period"] for p in by["in_migration_rate"]["periods"]] == ["2025-01-01"]
    assert [p["period"] for p in by["migration_in_out_ratio"]["periods"]] == ["2024-01-01", "2025-01-01"]
    moves, pop = fixture.juki_moves(2026), fixture.juki_total_values(2025)
    rate = {r["entity_id"]: r for r in load(built, "values/in_migration_rate/2025-01-01/municipalities.json")["rows"]}
    assert rate["muni-13199"]["numerator"] == moves["13199"][0] and rate["muni-13199"]["denominator"] == pop["13199"]
    assert rate["muni-13199"]["value"] == pytest.approx(moves["13199"][0] / pop["13199"] * 100, abs=1e-4)
    assert rate["muni-13499"]["value"] is None and rate["muni-13499"]["status"] == "withheld"   # 人口が50人未満
    out = {r["entity_id"]: r for r in load(built, "values/out_migration_rate/2025-01-01/municipalities.json")["rows"]}
    assert out["muni-14199"]["value"] == pytest.approx(moves["14199"][1] / pop["14199"] * 100, abs=1e-4)
    ratio = {r["entity_id"]: r for r in load(
        built, "values/migration_in_out_ratio/2025-01-01/municipalities.json")["rows"]}
    assert ratio["muni-13199"]["value"] == pytest.approx(moves["13199"][0] / moves["13199"][1] * 100, abs=1e-3)
    assert ratio["muni-13499"]["value"] is None and ratio["muni-13499"]["status"] == "withheld"   # 転出者が50人未満
    prefs = {r["entity_id"]: r for r in load(
        built, "values/in_migration_rate/2025-01-01/prefectures.json")["rows"]}
    assert prefs["pref-13"]["value"] is not None   # 都道府県は出典の都道府県の行（県外からの転入）を使う


def test_juki_population_and_vitals(built):
    """住民基本台帳の人口・世帯数（1月1日）と、前の年の1年間の出生・死亡・自然増減・社会増減（#238）。"""
    by = {i["id"]: i for i in load(built, "indicators.json")["indicators"]}
    assert by["juki_population"]["category"] == "人口・世帯"
    assert [p["period"] for p in by["juki_population"]["periods"]] == ["2025-01-01", "2026-01-01"]
    assert [p["label"] for p in by["juki_households"]["periods"]][-1] == "2026年1月1日現在"
    # 令和8年1月1日のファイルの人口動態は2025年の1年間の値
    assert [(p["period"], p["period_end"]) for p in by["juki_births"]["periods"]] == [
        ("2024-01-01", "2024-12-31"), ("2025-01-01", "2025-12-31")]

    def rows(indicator, period):
        return {r["entity_id"]: r for r in load(built, f"values/{indicator}/{period}/municipalities.json")["rows"]}

    pop = fixture.juki_total_values(2026)
    births, deaths = fixture.juki_vitals(2026)["13199"]
    moved_in, moved_out = fixture.juki_moves(2026)["13199"]
    assert rows("juki_population", "2026-01-01")["muni-13199"]["value"] == pop["13199"]
    assert rows("juki_households", "2026-01-01")["muni-13199"]["value"] == round(pop["13199"] * 0.6)
    assert rows("juki_births", "2025-01-01")["muni-13199"]["value"] == births
    assert rows("juki_deaths", "2025-01-01")["muni-13199"]["value"] == deaths
    # 自然増減・社会増減は負の値をそのまま出す（0 にしない）
    assert rows("juki_natural_change", "2025-01-01")["muni-13199"]["value"] == births - deaths < 0
    assert rows("juki_social_change", "2025-01-01")["muni-13199"]["value"] == moved_in - moved_out
    legend = load(built, "values/juki_natural_change/2025-01-01/legend.json")
    assert legend["method"] == "diverging" and 0.0 in legend["levels"]["municipality"]["breaks"]   # 0 を境に増減で色を分ける


def test_census_foreign_by_nationality(built):
    """国勢調査 人口等基本集計の男女・国籍別人口（市区町村・都道府県、2010〜2025年。#102）。"""
    by = {i["id"]: i for i in load(built, "indicators.json")["indicators"]}
    periods = lambda i: [p["period"] for p in by[i]["periods"]]
    assert by["census_foreign_population"]["facets"] == {"type": "総数", "basis": "人数"}
    assert by["census_foreign_china_share"]["facets"] == {"type": "中国", "basis": "割合"}
    assert {by[i]["family"] for i in ("census_foreign_population", "census_foreign_china", "foreign_resident_share")} \
        == {"census_foreign"}
    assert periods("census_foreign_china") == ["2010-10-01", "2015-10-01", "2020-10-01", "2025-10-01"]
    assert periods("census_foreign_india") == ["2015-10-01", "2020-10-01", "2025-10-01"]   # 2010年の表にない
    assert periods("census_foreign_nepal") == ["2020-10-01", "2025-10-01"]
    assert periods("census_foreign_myanmar_share") == ["2025-10-01"]

    def rows(indicator, year, level="municipalities"):
        return {r["entity_id"]: r for r in load(built, f"values/{indicator}/{year}-10-01/{level}.json")["rows"]}

    for year in (2010, 2015, 2020, 2025):
        v = fixture.census_foreign_values(year)
        china, total = rows("census_foreign_china", year), rows("census_foreign_population", year)
        assert china["muni-13199"]["value"] == v["13199"]["中国"] and china["muni-14199"]["value"] == v["14199"]["中国"]
        assert total["muni-14199"]["value"] == v["14199"]["外国人人口"]   # 男女の総数の行・列（男の値ではない）
        assert total["muni-13499"]["value"] == 0 and total["muni-13499"]["status"] == "observed"   # 「-」は0人
        assert set(total) == {"muni-13199", "muni-13299", "muni-13499", "muni-14199"}   # 市全体・消えた村の行は使わない
        prefs = rows("census_foreign_china", year, "prefectures")
        assert prefs["pref-13"]["value"] == v["13000"]["中国"]   # 公表の都道府県の行（市区町村の合計＋3）
        share = rows("census_foreign_china_share", year)
        assert share["muni-14199"]["numerator"] == v["14199"]["中国"]
        assert share["muni-14199"]["denominator"] == v["14199"]["総数"]
        assert share["muni-13499"]["value"] is None and share["muni-13499"]["status"] == "withheld"   # 人口50人未満
        whole = rows("foreign_resident_share", year)
        # 2020年の東京都の市区町村も、小地域集計の表の値でなく人口等基本集計（不詳補完値）の表の値（#154）
        assert whole["muni-13199"]["numerator"] == v["13199"]["外国人人口"]
        assert whole["muni-14199"]["numerator"] == v["14199"]["外国人人口"]
        wprefs = rows("foreign_resident_share", year, "prefectures")
        assert wprefs["pref-13"]["numerator"] == v["13000"]["外国人人口"]
        assert wprefs["pref-13"]["denominator"] == v["13000"]["総数"]
    assert "small_area" not in [lv for p in by["census_foreign_china"]["periods"] for lv in p["levels"]]


def test_zairyu_foreign_by_nationality(built):
    """在留外国人統計の市区町村別・国籍別（全国、12月末）。"""
    by = {i["id"]: i for i in load(built, "indicators.json")["indicators"]}
    thai = by["zairyu_foreign_thailand"]
    assert thai["family"] == "zairyu_foreign" and thai["facets"] == {"type": "タイ", "basis": "人数"}
    assert [p["period"] for p in thai["periods"]] == ["2022-12-31", "2023-12-31", "2025-12-31"]
    for year in (2022, 2023, 2025):
        vals = fixture.zairyu_values(year)
        china = {r["entity_id"]: r for r in load(
            built, f"values/zairyu_foreign_china/{year}-12-31/municipalities.json")["rows"]}
        assert china["muni-13199"]["value"] == vals["13199"]["中国"]
        assert china["muni-14199"]["value"] == vals["14199"]["中国"]
        assert "muni-14190" not in china
        thai_rows = {r["entity_id"]: r for r in load(
            built, f"values/zairyu_foreign_thailand/{year}-12-31/municipalities.json")["rows"]}
        assert thai_rows["muni-13199"]["value"] == 0 and thai_rows["muni-13199"]["status"] == "observed"
    # 2022年末: 都道府県は表の都道府県の行（市区町村の合計より1人多い見本）
    vals = fixture.zairyu_values(2022)
    prefs = {r["entity_id"]: r for r in load(built, "values/zairyu_foreign_china/2022-12-31/prefectures.json")["rows"]}
    assert prefs["pref-13"]["value"] == sum(v["中国"] for c, v in vals.items() if c[:2] == "13") + 1
    # 2023年末: 総数10人以下の市区町村（かりの村）は「その他」にまとめられて値なし。0 にしない。
    # 市区町村がそろわない東京都の値は出さず、そろう神奈川県は市区町村の合計
    vals = fixture.zairyu_values(2023)
    china = {r["entity_id"]: r for r in load(
        built, "values/zairyu_foreign_china/2023-12-31/municipalities.json")["rows"]}
    assert china.get("muni-13499") is None or china["muni-13499"]["value"] is None
    prefs = {r["entity_id"]: r for r in load(built, "values/zairyu_foreign_china/2023-12-31/prefectures.json")["rows"]}
    assert prefs["pref-13"]["value"] is None
    assert prefs["pref-14"]["value"] == vals["14199"]["中国"]
    # 2025年末（Prepare derived sources でまとめた CSV、#155）: 国籍・地域が伏せてある市区町村（かりの村）は値なし。
    # 都道府県は都道府県別の表の値（市区町村の合計より2人多い見本）なので、東京都も値がある
    vals = fixture.zairyu_values(2025)
    for ind in ("zairyu_foreign_china", "zairyu_foreign_thailand"):
        rows = {r["entity_id"]: r for r in load(built, f"values/{ind}/2025-12-31/municipalities.json")["rows"]}
        assert rows["muni-13499"]["value"] is None and rows["muni-13499"]["status"] != "observed"
    prefs = {r["entity_id"]: r for r in load(built, "values/zairyu_foreign_china/2025-12-31/prefectures.json")["rows"]}
    for pref in ("13", "14"):
        assert prefs[f"pref-{pref}"]["value"] == sum(v["中国"] for c, v in vals.items() if c[:2] == pref) + 2


def test_zairyu_prepare_summarizes_both_tables(tmp_path):
    """在留外国人統計（令和6年末以降）の市区町村別（データモデル）・都道府県別の表を CSV にまとめる（#155）。"""
    import csv
    import gzip

    from tdm.prepare import zairyu

    muni_rows = [
        {"国籍・地域": "01_023：中国", "都道府県": "13：東京都", "市区町村コード": "13101", "市区町村": "千代田区", "在留外国人数": 5},
        {"国籍・地域": "01_023：中国", "都道府県": "13：東京都", "市区町村コード": "13101", "市区町村": "千代田区", "在留外国人数": 2},
        {"国籍・地域": "01_022：台湾", "都道府県": "13：東京都", "市区町村コード": "13101", "市区町村": "千代田区", "在留外国人数": 4},
        {"国籍・地域": "-", "都道府県": "13：東京都", "市区町村コード": "13382", "市区町村": "御蔵島村", "在留外国人数": 2},
        {"国籍・地域": "01_023：中国", "都道府県": None, "市区町村コード": "99999", "市区町村": "未定・不詳", "在留外国人数": 1},
    ]
    pref_rows = [
        {"国籍・地域": "01_023：中国", "都道府県": "13：東京都", "在留外国人数": 8},
        {"国籍・地域": "01_022：台湾", "都道府県": "13：東京都", "在留外国人数": 5},
        {"国籍・地域": "01_023：中国", "都道府県": "48：未定・不詳", "在留外国人数": 1},
    ]
    cfg = {"files": {"y2025": {"municipal": "https://example.invalid/t2", "prefecture": "https://example.invalid/t1"}}}
    out = {"y2025": tmp_path / "out" / "moj_zairyu_foreign_2025-v1.csv.gz"}
    result = zairyu.prepare(cfg, out, tmp_path / "work", [], None, downloader=lambda url: b"xlsx",
                            reader=lambda path: muni_rows, prefecture_reader=lambda path: pref_rows)
    assert result["y2025"] == {"rows": 6, "total": 14, "masked_municipalities": 1}
    with gzip.open(out["y2025"], "rt", encoding="utf-8") as f:
        rows = list(csv.reader(f))
    assert rows[0] == zairyu.HEAD
    assert rows[1:] == [["13000", "東京都", "", "中国", "8"], ["13000", "東京都", "", "台湾", "5"],
                        ["13101", "東京都", "千代田区", "中国", "7"], ["13101", "東京都", "千代田区", "台湾", "4"],
                        ["13382", "東京都", "御蔵島村", "-", "2"], ["99999", "", "未定・不詳", "中国", "1"]]
    # 全国の合計が2つの表で違うときは止める（データモデルの読み落としなどに気づくため）
    with pytest.raises(ValueError):
        zairyu.prepare(cfg, out, tmp_path / "work", [], None, downloader=lambda url: b"xlsx",
                       reader=lambda path: muni_rows[1:], prefecture_reader=lambda path: pref_rows)


def test_daytime_night_ratio_uses_same_year_population(built):
    catalog = load(built, "indicators.json")
    ind = next(i for i in catalog["indicators"] if i["id"] == "daytime_night_ratio")
    assert [p["period"] for p in ind["periods"]] == ["2010-10-01", "2015-10-01", "2020-10-01"]
    for period in ["2010-10-01", "2015-10-01"]:
        ratio = {r["entity_id"]: r for r in load(
            built, f"values/daytime_night_ratio/{period}/municipalities.json")["rows"]}["muni-13199"]
        day = {r["entity_id"]: r for r in load(
            built, f"values/daytime_population/{period}/municipalities.json")["rows"]}["muni-13199"]
        pop = {r["entity_id"]: r for r in load(
            built, f"values/population_total/{period}/municipalities.json")["rows"]}["muni-13199"]
        assert ratio["numerator"] == day["value"] and ratio["denominator"] == pop["value"]
        assert ratio["value"] > 100   # 架空のサンプル区は昼間に人が集まる
    assert ind["periods"][-1]["levels"] == ["municipality", "prefecture"]


def test_daytime_population_is_national(built):
    """国勢調査 従業地・通学地集計の昼間人口（全国の市区町村・都道府県、2010・2015・2020年。#107）。"""
    base = fixture._base_values(__import__("random").Random(42))
    for year in (2010, 2015, 2020):
        vals = fixture.census_daytime_values(year, base)
        munis = {r["entity_id"]: r["value"] for r in load(
            built, f"values/daytime_population/{year}-10-01/municipalities.json")["rows"]}
        # 男女・年齢の総数の行（2010年は都道府県ごとのファイル）。政令指定都市の市全体（14100）・消えた村は使わない
        assert munis == {f"muni-{c}": vals[c] for c in ("13199", "13299", "13499", "14199")}
        prefs = {r["entity_id"]: r["value"] for r in load(
            built, f"values/daytime_population/{year}-10-01/prefectures.json")["rows"]}
        assert prefs == {"pref-13": vals["13000"], "pref-14": vals["14000"]}   # 公表の都道府県の行
    # 東京都以外でも、交通事故の昼間人口当たりの分母になる
    rows = {r["entity_id"]: r for r in load(
        built, "values/traffic_accidents_per_100_daytime/2025-01-01/municipalities.json")["rows"]}
    assert rows["muni-14199"]["denominator"] == fixture.census_daytime_values(2020, base)["14199"]


def test_crime_town_names_are_normalized():
    from tdm.ingest.keishicho_crime import normalize_name
    assert normalize_name("飯田橋１丁目") == normalize_name("飯田橋一丁目") == "飯田橋1丁目"
    assert normalize_name("霞ヶ関") == normalize_name("霞が関")
    assert normalize_name("西新宿十二丁目") == "西新宿12丁目"


def test_crime_towns_match_current_map_only(tmp_path):
    # 警視庁の表の町丁目の照合: 2010年の境界にしかない名前のない区市町村に島しょの行を取られない、
    # 「神田」を省いた地図の町名・字体の違い・地図で丁目に分かれていない町に対応付け、
    # 地図のほうが細かい町と同じ名前の町丁目には割り振らずに値なし
    from tdm.ingest import keishicho_crime
    conn = connect(":memory:")
    init_schema(conn)
    conn.execute("PRAGMA foreign_keys = OFF")   # 出典・指標の行は省く
    catalog = {k: d for k, d in load_indicators().items() if d.get("source_kind") == "keishicho_crime"}
    entities = [
        ("muni-13101", "municipality", "千代田区", None, "v"), ("muni-13361", "municipality", "大島町", None, "v"),
        ("muni-13199", "municipality", "", None, "old"),     # 2010年の所属未定地（名前がない）
        ("area-13101000001", "small_area", "三崎町一丁目", "muni-13101", "v"),
        ("area-13101000002", "small_area", "神田司町", "muni-13101", "v"),
        ("area-13101000003", "small_area", "松涛一丁目", "muni-13101", "v"),
        ("area-13101000004", "small_area", "川口町", "muni-13101", "v"),
        ("area-13101000005", "small_area", "川口町", "muni-13101", "v"),
        ("area-13101000006", "small_area", "大字平井本宿", "muni-13101", "v"),
        ("area-13101000007", "small_area", "大字平井谷戸", "muni-13101", "v"),
        ("area-13101000008", "small_area", "鴬谷町", "muni-13101", "v"),
        ("area-13101000009", "small_area", "飯田橋一丁目", "muni-13101", "v"),
        ("area-13101000010", "small_area", "飯田橋二丁目", "muni-13101", "old"),   # 今の地図にない
        ("area-13361000001", "small_area", "元町", "muni-13361", "v"),
        ("area-13361000002", "small_area", "岡田", "muni-13361", "v"),
    ]
    for eid, kind, name, parent, version in entities:
        conn.execute("INSERT INTO entities (entity_id, entity_type, name, parent_id) VALUES (?, ?, ?, ?)",
                     (eid, kind, name, parent))
        conn.execute("INSERT INTO boundaries (boundary_id, boundary_version, entity_id, reference_date, source_id, "
                     "geometry, bbox_west, bbox_south, bbox_east, bbox_north) VALUES (?, ?, ?, '2020', 's', '{}', 0, 0, 0, 0)",
                     (f"{version}:{eid}", version, eid))
    columns = "市区町丁," + ",".join(d["column"] for d in catalog.values()) + "\n"
    zeros = "," + ",".join("0" for _ in range(len(catalog) - 1))
    rows = [("千代田区神田三崎町１丁目", 5), ("千代田区神田司町２丁目", 2), ("千代田区松濤１丁目", 1),
            ("千代田区川口町", 4), ("千代田区大字平井", 6), ("千代田区鶯谷町", 3), ("千代田区計", 21),
            ("大島町元町", 2), ("大島町計", 2), ("２３区計", 21), ("合計", 23)]
    path = tmp_path / "R7.csv"
    path.write_text(columns + "".join(f"{name},{n}{zeros}\n" for name, n in rows), encoding="cp932")
    result = keishicho_crime.ingest(conn, path, "s", catalog, ("2025-01-01", "2025-12-31", "calendar_year"), "v")
    got = {r["entity_id"]: (r["value"], r["status"]) for r in conn.execute(
        "SELECT entity_id, value, status FROM observations WHERE indicator_id = 'crime_total'")}
    assert result["unmatched"] == []
    assert got["muni-13361"] == (2, "observed") and got["area-13361000001"] == (2, "observed")   # 島しょの行
    assert got["area-13361000002"] == (0, "observed")
    assert "muni-13199" not in got and "area-13101000010" not in got
    assert got["area-13101000001"] == (5, "observed")     # 神田三崎町1丁目 → 三崎町一丁目
    assert got["area-13101000002"] == (2, "observed")     # 神田司町2丁目 → 神田司町（地図は丁目に分かれていない）
    assert got["area-13101000003"] == (1, "observed")     # 松濤 → 松涛
    assert got["area-13101000008"] == (3, "observed")     # 鶯谷町 → 鴬谷町
    for eid in ("area-13101000004", "area-13101000005", "area-13101000006", "area-13101000007"):
        assert got[eid] == (None, "missing")              # 同じ名前が2つ・地図のほうが細かい
    assert got["area-13101000009"] == (0, "observed")     # 表にない町丁目（計と一致）
    # 列名が変わったら0件で書かずに止める
    path.write_text("市区町丁,総数\n千代田区計,1\n", encoding="cp932")
    with pytest.raises(ValueError, match="列"):
        keishicho_crime.ingest(conn, path, "s", catalog, ("2025-01-01", "2025-12-31", "calendar_year"), "v")


def test_crime_counts_by_municipality_and_town(built):
    def rows(period, chunk):
        return {r["entity_id"]: r for r in load(built, f"values/crime_total/{period}/{chunk}.json")["rows"]}
    munis = rows("2025-01-01", "municipalities")
    towns = rows("2025-01-01", "13199")
    # 区市町村の値は「計」の行（以下不詳・対応しない町丁目を含むので町丁目の合計より大きい）
    assert munis["muni-13199"]["value"] > sum(r["value"] for r in towns.values())
    # 表にない町丁目は、合計が一致する年は0件（注記つき）
    zero = [r for r in towns.values() if r["value"] == 0]
    assert zero and all("掲載がない" in r["note"] for r in zero)
    # 合計が一致しない年（2024年のサンプル区）は表にない町丁目を値なしにする（0 にしない）
    towns_2024 = rows("2024-01-01", "13199")
    missing = [r for r in towns_2024.values() if r["status"] == "missing"]
    assert missing and all(r["value"] is None for r in missing)
    # 行のない区市町村はその年0件
    assert rows("2024-01-01", "municipalities")["muni-13499"]["value"] == 0


def test_crime_rates_use_2020_population_and_daytime_population(built):
    catalog = {i["id"]: i for i in load(built, "indicators.json")["indicators"]}
    # 5年分（2021〜2025年）と5年合計
    assert [p["levels"] for p in catalog["crime_total_per_100_daytime"]["periods"]] == [["municipality", "prefecture"]] * 6
    assert catalog["crime_total"]["compare_with"] == ["crime_total_per_100_residents", "crime_total_per_100_daytime"]
    pop = {r["entity_id"]: r for r in load(built, "values/population_total/2020-10-01/municipalities.json")["rows"]}
    day = {r["entity_id"]: r for r in load(built, "values/daytime_population/2020-10-01/municipalities.json")["rows"]}
    crime = {r["entity_id"]: r for r in load(built, "values/crime_total/2025-01-01/municipalities.json")["rows"]}
    res = {r["entity_id"]: r for r in load(built, "values/crime_total_per_100_residents/2025-01-01/municipalities.json")["rows"]}
    dt = {r["entity_id"]: r for r in load(built, "values/crime_total_per_100_daytime/2025-01-01/municipalities.json")["rows"]}
    m = "muni-13199"
    assert res[m]["numerator"] == crime[m]["value"] and res[m]["denominator"] == pop[m]["value"]
    assert dt[m]["denominator"] == day[m]["value"]
    assert abs(dt[m]["value"] - crime[m]["value"] / day[m]["value"] * 100) < 0.01


def test_crime_family_facets_and_five_year_total(built):
    catalog = {i["id"]: i for i in load(built, "indicators.json")["indicators"]}
    crime = [i for i in catalog.values() if i["family"] == "crime"]
    assert len(crime) == 18   # 6種別 ×（件数・住民100人当たり・昼間人口100人当たり）
    assert catalog["crime_violent_per_100_residents"]["facets"] == {"type": "凶悪犯", "basis": "住民100人あたり"}
    periods = catalog["crime_violent"]["periods"]
    assert [p["period"] for p in periods][-1] == "2021-2025" and periods[-1]["aggregate"]
    assert periods[-1]["label"] == "2021〜2025年の合計"
    assert catalog["crime_violent"]["default_period"] == "2025-01-01"   # 既定は最新の年
    def muni(ind, period):
        return {r["entity_id"]: r for r in load(built, f"values/{ind}/{period}/municipalities.json")["rows"]}
    m = "muni-13299"
    total = muni("crime_total", "2021-2025")[m]["value"]
    assert total == sum(muni("crime_total", f"{y}-01-01")[m]["value"] for y in range(2021, 2026))
    rate = muni("crime_total_per_100_residents", "2021-2025")[m]
    assert rate["numerator"] == total
    # 年が欠けた町丁目（2024年のサンプル区の表にない町丁目）は5年合計も値なし
    towns = {r["entity_id"]: r for r in load(built, "values/crime_total/2021-2025/13199.json")["rows"]}
    towns_2024 = {r["entity_id"]: r for r in load(built, "values/crime_total/2024-01-01/13199.json")["rows"]}
    gap = [k for k, r in towns_2024.items() if r["status"] == "missing"]
    assert gap and all(towns[k]["value"] is None for k in gap)


def test_zero_is_left_blank_and_breaks_are_round_numbers(built):
    legend = load(built, "values/crime_violent/2025-01-01/legend.json")
    assert legend["zero_blank"] and legend["method"] == "nice"
    for level in legend["levels"].values():
        assert all(b > 0 for b in level["breaks"])   # 0 は区切りに使わない（色を塗らない）
    agg = load(built, "values/crime_total/2021-2025/legend.json")["levels"]["municipality"]["breaks"]
    annual = load(built, "values/crime_total/2025-01-01/legend.json")["levels"]["municipality"]["breaks"]
    assert agg != annual   # 5年合計は年ごとと別の区切り
    dens = load(built, "values/population_density/2020-10-01/legend.json")["levels"]["small_area"]["breaks"]
    assert 0 < len(dens) <= 11


def test_nice_breaks():
    from tdm.breaks import diverging_breaks, nice_breaks
    # 均等に散らばる値は切りのよい等間隔
    assert nice_breaks([float(v) for v in range(0, 121)], 12, 0) == [10.0 * i for i in range(1, 12)]
    # 大半が0で分位点の区切りが作れないときも、0とそれより大きい値は分ける（#75、徳島県の私立中学校）
    assert nice_breaks([5.656] + [0.0] * 23, 12, 1) == [5.6]
    assert nice_breaks([0.05] + [0.0] * 20, 12, 1) == [0.05]
    assert nice_breaks([0.0] * 5, 12, 1) == []
    # 偏った値は分位点の近くの切りのよい数値（0.1 や 5 の倍数など）
    skew = [1.0] * 50 + [2.0] * 30 + [3.0] * 10 + [10.0, 20.0, 50.0, 100.0, 200.0, 500.0, 1000.0, 2000.0, 5000.0, 9000.0]
    b = nice_breaks(skew, 12, 0)
    assert b == sorted(set(b)) and len(b) == 11 and b[0] == 2.0
    assert all(float(f"{x:.1g}") == x for x in b)   # どれも上1桁で切れる数値
    # 飛び抜けた地域があっても、ほかの地域は均等な刻みで分ける
    assert nice_breaks([v / 10 for v in range(10, 33)] * 3 + [50.0], 12, 1) == [1.2, 1.4, 1.6, 1.8, 2.0, 2.2, 2.4, 2.6, 2.8, 3.0]
    shares = [0.123, 0.187, 0.21, 0.26, 0.33, 0.41, 0.48, 0.52, 0.66, 0.71, 0.9, 1.5, 2.6, 8.0] * 10
    for x in nice_breaks(shares, 12, 2):
        assert round(x * 20) == x * 20 or round(x * 100) == x * 100
    d = diverging_breaks([-30.0, -10.0, -5.0, -1.0, 1.0, 2.0, 4.0, 8.0, 15.0, 40.0] * 5, 12, 1)
    assert 0.0 in d and d == sorted(d) and len(d) <= 11


def test_national_breaks():
    from tdm.breaks import FINE_CLASSES, national_breaks
    # 桁の違う値（人口のように数百〜数十万）は、桁ごとの目盛り（1・2・5 の倍数など）を基に区切る。
    # 人口の多い区がまとまる上の端も、少ない村の下の端も分かれる
    pop = [150.0 * 1.04 ** k for k in range(240)]
    b = national_breaks(pop, FINE_CLASSES, 0)
    assert b == sorted(set(b)) and len(b) == FINE_CLASSES - 1
    assert b[-1] >= 300000 and b[0] <= 500
    assert all(float(f"{x:.2g}") == x for x in b)   # どれも上2桁で切れる数値
    # 割合のように幅の狭い値は等間隔の目盛りを基に、地域の多い区分を分ける
    share = [20 + (k % 40) * 0.5 for k in range(400)]
    b = national_breaks(share, FINE_CLASSES, 1)
    assert len(b) == FINE_CLASSES - 1 and all(round(x * 2) == x * 2 for x in b)
    # 0 とそれより大きい値は分ける（#75）。表示すると 0 になる値は 0 と同じ区分
    b = national_breaks([5.656] + [0.0] * 23, FINE_CLASSES, 1)
    assert len(b) == 1 and 0 < b[0] <= 5.656
    assert national_breaks([18.0, 400.0, 900.0] + [0.0] * 5, FINE_CLASSES, 0)[0] == 10.0
    assert national_breaks([0.04] + [0.0] * 5, FINE_CLASSES, 1) == []
    assert national_breaks([0.0] * 5, FINE_CLASSES, 1) == []
    # 値の入らない区分は作らない
    vals = [1.0] * 10 + [2.0] * 10 + [100.0]
    b = national_breaks(vals, FINE_CLASSES, 0)
    counts = [sum(1 for v in vals if (i == 0 or v >= b[i - 1]) and (i == len(b) or v < b[i])) for i in range(len(b) + 1)]
    assert all(counts)


def test_quantile_breaks():
    from tdm.breaks import quantile_breaks
    # 分位点を表示の桁に丸めたまま使い、同じ値になった区切りは1つにする
    assert quantile_breaks([float(v) for v in range(1, 11)], 4, 0) == [3.0, 6.0, 8.0]
    assert quantile_breaks([1.0] * 8 + [2.0, 3.0], 4, 1) == [1.0]
    assert quantile_breaks([1.0], 4, 1) == []


def test_stations_are_per_operator_and_keep_duplicates_apart(built):
    st = load(built, "places/station_passengers.json")
    assert st["periods"][0]["label"] == "2011年度" and st["periods"][-1]["label"] == "2024年度"
    by = {(s["name"], s["operator"]): s for s in st["stations"] if s["lines"] != ["遠方線"]}
    assert ("県外", "架空鉄道") not in by                      # 対象の都道府県の外の駅は含めない
    assert {s["municipality_id"] for s in st["stations"]} <= {"muni-13199", "muni-13299", "muni-14199"}
    # 駅の一覧は都道府県ごとのファイルに分け、places/<指標>.json には都道府県ごとの件数と範囲を書く
    meta = json.loads((built.releases / "test" / "places/station_passengers.json").read_text(encoding="utf-8"))
    assert "stations" not in meta and set(meta["prefectures"]) == {"13", "14"}
    assert meta["prefectures"]["14"]["count"] == 1
    w, s, e, n = meta["prefectures"]["14"]["bbox"]
    assert w <= 139.62 <= e and s <= 35.47 <= n
    kanagawa = load(built, "places/station_passengers/14.json")
    assert kanagawa["prefecture"] == "14" and [x["name"] for x in kanagawa["stations"]] == ["標本"]
    jr = by[("見本中央", "東日本旅客鉄道")]
    assert jr["lines"] == ["見本線", "試験線"] and jr["status"][-1] == "observed"
    # 他路線駅に記載された駅は 0 にせず、含めて公表されている旨を残す
    toei = by[("見本中央", "東京都")]
    assert toei["values"] == [None] * 14 and set(toei["status"]) == {"not_applicable"}
    assert "東京地下鉄 2号線試験線" in toei["notes"]["0"]
    far = next(s for s in st["stations"] if s["lines"] == ["遠方線"])   # 別のグループでも同じ事業者の同名駅を探す
    assert far["status"][0] == "not_applicable" and "（見本線）" in far["notes"]["0"]
    # 同じ事業者で路線別に値があれば合計し、内訳を残す。事業者をまたいでは合計しない
    metro = by[("見本中央", "東京地下鉄")]
    assert metro["values"][-1] == sum(v[-1] for v in metro["by_line"].values())
    assert "路線別の値（1号線見本線・2号線試験線）の合計" in metro["notes"]["13"]
    keio = by[("ためし", "京王電鉄")]
    assert keio["values"][:3] == [None] * 3 and keio["status"][:3] == ["missing"] * 3
    assert set(by[("試験公園", "架空鉄道")]["status"]) == {"suppressed"}
    new = by[("見本新町", "東日本旅客鉄道")]
    assert new["status"][:4] == [None] * 4 and new["values"][4] is not None   # 開業前は行なし
    # 駅の指標は塗り分けの指標一覧には出さない
    assert "station_passengers" not in {i["id"] for i in load(built, "indicators.json")["indicators"]}


def test_schools_are_located_from_addresses(built):
    sc = load(built, "places/school_enrollment.json")
    # 東京都はカタログに載っている年度（2023・2025年度）だけ。2025年度は神奈川県の一覧にもある（年度は出典ごとに違う。#138）
    assert [p["label"] for p in sc["periods"]] == ["2023年5月1日現在", "2025年5月1日現在"]
    by = {s["id"]: s for s in sc["schools"]}
    # 東京都の学校は両方の年度に値がある（令和7年度は r7_ で始まる別のファイル名）
    assert all(v is not None for v in by["school-990010"]["values"])
    assert any(s.startswith("tokyo_schools_2025@") for s in sc["source_ids"])
    # 通信制の課程は学校の点にしない（同じ学校番号の中学校の値に混ぜない）
    assert by["school-990110"]["name"] == "見本中学校"
    assert sum(1 for s in sc["schools"] if "通信制" in s["name"]) == 0
    # 住所の丁目・街区から位置を求める。街区がなければ町丁目の代表点
    assert by["school-990010"]["precision"] == "街区" and by["school-990010"]["coord"] == [139.705, 35.665]
    assert by["school-990020"]["precision"] == "町丁目"
    # 見つからない住所は区市町村の中心などに置かず、位置なし（区市町村は設置者から）
    lost = by["school-990030"]
    assert lost["coord"] is None and lost["municipality_id"] == "muni-13299"
    # 都立の学校は住所の先頭の区市町村
    assert by["school-990120"]["municipality_id"] == "muni-13299"
    # 学年別の合計が総数。「-」は該当なし（0人）
    k = by["school-990210"]
    assert k["values"][0] == sum(v[0] for v in k["by_grade"].values()) and k["by_grade"]["2年"][0] == 0
    # 街区レベルにない大字は大字・町丁目レベルで補う。大字を書かない住所は大字が1つの町村だけ
    assert by["school-990050"]["precision"] == "町丁目" and by["school-990050"]["coord"] == [139.68, 35.7]
    assert by["school-990060"]["coord"] == [139.37, 34.71]
    assert any(s.startswith("mlit_isj_2025@") for s in sc["source_ids"])
    assert any(s.startswith("mlit_isj_oaza_2025@") for s in sc["source_ids"])
    assert "school_enrollment" not in {i["id"] for i in load(built, "indicators.json")["indicators"]}


def test_schools_outside_tokyo(built):
    sc = load(built, "places/school_enrollment.json")
    others = {s["name"]: s for s in sc["schools"] if s["municipality_id"].startswith("muni-14")}
    # 公立の小学校・中学校・義務教育学校だけ（私立・高校・休校は除く）。P29 にない新しい学校も一覧から加える
    assert set(others) == {"みほん市立標本小学校", "みほん市立標本中学校", "みほん市立標本学園", "みほん市立標本東中学校",
                           "新標本小学校"}
    # 学校コードで P29 の点に人数を付ける（位置は P29。設置者は P29 の学校名から）
    s = others["みほん市立標本学園"]
    assert s["values"] == [None, 450] and s["status"] == [None, "observed"] and not s.get("location_only")
    assert s["coord"] == [139.63, 35.47] and s["founder"] == "みほん市立" and len(s["by_grade"]) == 9
    assert s["sources"][0].startswith("school_counts_kanagawa_2025@") and not s.get("closed")
    # 中学校（学校コード C1）も P29 の点に人数を付ける（点は1つだけ）
    s = others["みほん市立標本中学校"]
    assert s["values"] == [None, 210] and s["coord"] == [139.625, 35.468] and len(s["by_grade"]) == 3
    assert sum(1 for x in sc["schools"] if x["name"].endswith("標本中学校")) == 1
    # 一覧にない P29 の学校は位置だけ。どの一覧に見つからなかったかを残す（値は 0 にしない）
    s = others["みほん市立標本東中学校"]
    assert s["location_only"] and s["values"] == [None, None] and s["as_of"] == "2023年度"
    assert s["unlisted"]["year"] == 2025 and s["unlisted"]["source_id"].startswith("school_counts_kanagawa_2025@")
    # P29 にない学校は所在地（神奈川県は所在市区町村だけ）から市区町村を決め、番地がなければ位置なし
    s = others["新標本小学校"]
    assert s["coord"] is None and s["municipality_id"] == "muni-14199" and s["values"] == [None, 120]
    # 東京都は都教委の一覧だけを使う（国土数値情報の東京都の学校は取り込まない）
    assert "サンプル区立見本小学校" not in {x["name"] for x in sc["schools"]}
    assert not any(x.get("location_only") for x in sc["schools"] if x["municipality_id"].startswith("muni-13"))
    meta = json.loads((built.releases / "test" / "places/school_enrollment.json").read_text(encoding="utf-8"))
    assert meta["prefectures"]["14"]["location_only"] == 1 and "location_only" not in meta["prefectures"]["13"]
    assert any(x.startswith("mlit_p29_2023@") for x in sc["source_ids"])
    # 東京都の学校は都の一覧の最新の年度（2025年度）にあれば閉校ではない
    tokyo = [x for x in sc["schools"] if x["municipality_id"].startswith("muni-13")]
    assert any(x["values"][0] is not None and not x.get("closed") for x in tokyo)


def test_school_matching():
    from tdm.ingest.school_counts import Matcher, Point29, SchoolCount, core_name
    pts = [Point29("school-B1", "みほん市立天栄中学校", "junior_high", {"みほん市"}, {}),
           Point29("school-B2", "みほん市立旭小学校", "elementary", {"みほん市"}, {}),
           Point29("school-B3", "名西郡かみ町広野小学校", "elementary", {"かみ町"}, {}),
           Point29("school-B4", "小松島市立江小学校", "elementary", {"小松島市"}, {}),
           Point29("school-B5", "みほん市立第二小学校", "elementary", {"みほん市"}, {})]
    sc = [SchoolCount("14", "みほん市", "天栄", "elementary", 2026, 100),   # 新しい小学校（中学校の点は取らない）
          SchoolCount("14", "みほん市", "天栄中学校", "junior_high", 2026, 50),
          SchoolCount("14", "みほん市", "旭", "elementary", 2026, 80),            # 略称（「小学校」なし）
          SchoolCount("14", "かみ町", "広野", "elementary", 2026, 10),      # P29 は郡名付きで「立」がない
          SchoolCount("14", "小松島市", "立江", "elementary", 2026, 30),    # P29 は「小松島市立江小学校」
          SchoolCount("14", "みほん市", "第２義務教育学校", "compulsory", 2026, 300)]   # 小学校が義務教育学校になった
    got = [p.entity_id if p else None for p in Matcher(pts).match_all(sc)]
    assert got == [None, "school-B1", "school-B2", "school-B3", "school-B4", "school-B5"]
    assert core_name("みほん市立第２小学校", "みほん市") == "第二"


def test_kokode_nurseries(built):
    nc = load(built, "places/nursery_capacity.json")
    assert [p["period"] for p in nc["periods"]] == ["2026-10-01", "2026-10-17"]   # 都の一覧と、ここdeサーチの取得日
    by = {p["name"]: p for p in nc["points"]}
    # 通常営業の認可保育所・認定こども園・小規模保育だけ（家庭的保育・休止中・幼稚園は除く）
    assert {n for n, p in by.items() if p["municipality_id"].startswith("muni-14")} == {
        "標本保育園", "標本こども園", "どこか小規模保育室"}
    p = by["標本保育園"]
    assert p["facility_type"] == "認可保育所" and p["capacity_kind"] == "利用定員" and p["values"] == [None, 60]
    assert p["users"] == [None, 55] and p["by_age"]["0歳"] == [None, 6] and p["precision"] == "街区"
    assert p["coord"] == [139.607, 35.457] and p["founder"] == "社会福祉法人"
    assert any(s.startswith("mlit_isj_block_national@") for s in p["sources"])
    # 利用定員を公表していない施設は値なし（0人にしない）。年齢別の合計が合わなければ年齢別は出さない
    p = by["標本こども園"]
    assert p["facility_type"] == "認定こども園" and p["values"] == [None, None] and p["status"] == [None, "missing"]
    assert p["users"] == [None, 100] and "by_age" not in p
    assert by["どこか小規模保育室"]["coord"] is None and "users" not in by["どこか小規模保育室"]
    # 東京都は認可保育所を都の一覧（認可定員）から、それ以外の施設をここdeサーチから
    assert by["見本ほいくえん"]["capacity_kind"] == "認可定員" and by["見本ほいくえん"]["values"] == [87, None]
    assert by["見本ちいさな保育室"]["facility_type"] == "小規模保育" and by["見本ちいさな保育室"]["values"] == [None, 12]
    # 都の一覧にある施設（保育所型の認定こども園）は、ここdeサーチから重ねて取り込まない
    assert [p["capacity_kind"] for p in nc["points"] if p["name"] == "見本第二保育園"] == ["認可定員"]
    # 代表者の氏名は読まない
    assert "見本 太郎" not in json.dumps(nc, ensure_ascii=False)


def test_cfa_childcare(built):
    for indicator in ("childcare_capacity", "childcare_users", "childcare_occupancy", "waiting_children"):
        assert indicator in {i["id"] for i in load(built, "indicators.json")["indicators"]}
    munis = {r["entity_id"]: r for r in load(built, "values/childcare_capacity/2026-04-01/municipalities.json")["rows"]}
    # 国の「保育所等」の定員（保育所・幼保連携型・幼稚園型等・地域型保育事業の合計。企業主導型・地方単独は含めない）
    assert munis["muni-13199"]["value"] == 1100
    # 政令指定都市は市全体の値だけなので、区には割り振らない
    assert munis["muni-14199"]["value"] is None and munis["muni-14199"]["status"] == "not_applicable"
    prefs = {r["entity_id"]: r for r in load(built, "values/childcare_capacity/2026-04-01/prefectures.json")["rows"]}
    assert prefs["pref-14"]["value"] == 7200 and prefs["pref-13"]["value"] == 1570
    # 割合は分子・分母から（都道府県も合計した分子・分母から）
    occ = {r["entity_id"]: r for r in load(built, "values/childcare_occupancy/2026-04-01/prefectures.json")["rows"]}
    assert occ["pref-14"]["numerator"] == 6920 and occ["pref-14"]["denominator"] == 7200
    assert abs(occ["pref-14"]["value"] - 6920 / 7200 * 100) < 0.01
    # 待機児童数: 東京都は都の発表を使い、国の取りまとめの東京都の行は取り込まない（同じ時点を二重にしない）
    w = load(built, "values/waiting_children/2026-04-01/municipalities.json")["rows"]
    assert sum(1 for r in w if r["entity_id"] == "muni-13199") == 1
    wp = {r["entity_id"]: r for r in load(built, "values/waiting_children/2026-04-01/prefectures.json")["rows"]}
    assert wp["pref-14"]["value"] == 7


def test_isj_locate_address_forms():
    from tdm.ingest.isj_geocode import Gazetteer, kanji_number
    g = Gazetteer()
    g.blocks = {("千代田区", "麹町二丁目"): {"8": (139.74, 35.68, 1)},
                ("千代田区", "三番町"): {"16": (139.741, 35.69, 1)},
                ("八王子市", "子安町二丁目"): {"18": (139.33, 35.65, 1)}}
    assert kanji_number(2) == "二" and kanji_number(10) == "十" and kanji_number(23) == "二十三"
    assert g.locate("千代田区", "麹町2-8").precision == "街区"
    assert g.locate("千代田区", "千代田区麹町２－８").town == "麹町二丁目"      # 区市町村名・全角数字
    assert g.locate("千代田区", "三番町16").town == "三番町"                  # 丁目のない町
    assert g.locate("八王子市", "子安町2-18-1").precision == "街区"           # 地番の枝番
    assert g.locate("千代田区", "麹町2-99").precision == "町丁目"
    assert g.locate("千代田区", "麹町２ー８ー１").town == "麹町二丁目"        # 長音符の区切り
    assert g.locate("千代田区", "麹町2丁目8番1号 麹町ビル3階").precision == "街区"   # 丁目を数字で書く・建物名
    assert g.locate("千代田区", "存在しない町1-1") is None
    # ここdeサーチの町名・番地に都道府県・郡・区名を重ねて書いた住所（#138）
    g.blocks |= {("長泉町", "下土狩"): {"87": (138.9, 35.1, 1)}, ("静岡市葵区", "古庄四丁目"): {"2": (138.4, 35.0, 1)},
                 ("佐賀市", "川副町大字西古賀"): {"320": (130.3, 33.2, 1)}, ("鹿島市", "三河内"): {"1189": (130.1, 33.1, 1)},
                 ("佐賀市", "鍋島町蛎久"): {"646": (130.2, 33.2, 1)}}
    assert g.locate("駿東郡長泉町", "静岡県駿東郡長泉町下土狩８７－１　２階").precision == "街区"
    assert g.locate("静岡市葵区", "葵区古庄４－２－１１").town == "古庄四丁目"
    assert g.locate("佐賀市", "川副町大字西古賀３２０‐１").precision == "街区"      # 「大字」は「字」で分けない
    assert g.locate("佐賀市", "川副町西古賀320-1").town == "川副町大字西古賀"     # 住所に「大字」がない
    assert g.locate("佐賀市", "鍋島町大字蛎久６４６‐３").town == "鍋島町蛎久"      # 位置参照情報に「大字」がない
    assert g.locate("鹿島市", "大字三河内乙１１８９").town == "三河内"             # 地番の前の「乙」


def test_isj_locate_regional_address_forms():
    """全国の保育所の住所で位置が求まらなかった書き方（札幌市の条、沖縄県などの「字」、堺市の「丁」など）。"""
    from tdm.ingest.isj_geocode import Gazetteer
    g = Gazetteer()
    g.blocks = {("札幌市豊平区", "月寒東二条十八丁目"): {"9": (141.40, 43.03, 1)},
                ("札幌市北区", "北十一条西五丁目"): {"1": (141.35, 43.07, 1)},
                ("札幌市白石区", "南郷通一丁目南"): {"8": (141.40, 43.05, 1)},
                ("美唄市", "南美唄町下"): {"1": (141.85, 43.30, 1)},
                ("西原町", "字翁長"): {"665": (127.76, 26.22, 1)},
                ("南城市", "大里字稲嶺"): {"2770": (127.75, 26.18, 1)},
                ("名古屋市瑞穂区", "彌富通三丁目"): {"32": (136.95, 35.13, 1)},
                ("名古屋市南区", "元桜田町三丁目"): {"22": (136.93, 35.11, 1)},
                ("堺市北区", "新堀町二丁"): {"45": (135.51, 34.58, 1)},
                ("堺市堺区", "東湊町一丁"): {"59": (135.46, 34.56, 1)},
                ("京都市伏見区", "久我森の宮町"): {"13": (135.72, 34.93, 1)},
                ("京都市上京区", "元新在家町"): {"163": (135.76, 35.03, 1)},
                ("吹田市", "南吹田二丁目"): {"3": (135.51, 34.75, 1)},
                ("徳島市", "大原町"): {"51": (134.57, 34.05, 1)},
                ("宜野湾市", "宇地泊三丁目"): {"1": (127.74, 26.27, 1)},
                ("宜野湾市", "字宇地泊"): {"3": (127.73, 26.26, 1)},
                ("東根市", "東根甲"): {"1": (140.40, 38.43, 1)}, ("東根市", "東根"): {"7057": (140.45, 38.45, 1)},
                ("盛岡市", "本宮"): {"1-2": (141.13, 39.69, 1)}, ("盛岡市", "本宮一丁目"): {"2": (141.12, 39.68, 1)},
                ("小山市", "乙女"): {"3": (139.78, 36.35, 1)}, ("小山市", "乙女三丁目"): {"1": (139.79, 36.34, 1)}}
    g.koaza = {("金沢市", "寺中町", "リ"): [(136.62, 36.59)], ("阿南市", "橘町", "久保"): [(134.66, 33.86)],
               ("会津若松市", "門田町大字日吉", "小金井"): [(139.92, 37.47)]}
    g.oaza = {("金沢市", "寺中町"): (136.63, 36.60), ("阿南市", "橘町"): (134.67, 33.87),
              ("会津若松市", "門田町大字日吉"): (139.93, 37.48), ("金沢市", "中町"): (136.65, 36.56)}
    assert g.locate("札幌市豊平区", "月寒東２条１８丁目９‐１１").precision == "街区"     # 「2条」は「二条」
    assert g.locate("札幌市北区", "北１１条西５丁目").town == "北十一条西五丁目"         # 番地なし
    assert g.locate("札幌市白石区", "南郷通１丁目南８－１").town == "南郷通一丁目南"
    assert g.locate("美唄市", "南美唄町下５条２丁目").town == "南美唄町下"
    assert g.locate("中頭郡西原町", "字翁長６６５").town == "字翁長"                     # 住所の「字」
    assert g.locate("中頭郡西原町", "翁長665").town == "字翁長"                         # 位置参照情報の「字」
    assert g.locate("南城市", "大里字稲嶺２７７０番地２").precision == "街区"           # 町名の中の「字」
    assert g.locate("名古屋市瑞穂区", "弥富通３丁目３２番１号").precision == "街区"     # 彌/弥
    assert g.locate("名古屋市南区", "元桜田３丁目２２番地の１").precision == "街区"     # 「町」を省いた町名・「の1」
    assert g.locate("堺市北区", "北区新堀町２－４５－３").town == "新堀町二丁"         # 堺市の「丁」
    assert g.locate("堺市堺区", "堺区東湊町１丁５９－１").precision == "街区"
    assert g.locate("京都市伏見区", "久我森ノ宮町１３‐１４２").precision == "街区"     # ノ/の
    assert g.locate("京都市上京区", "新町今出川上る元新在家町１６３‐１").precision == "街区"   # 京都市の通り名
    assert g.locate("吹田市", "吹田市南吹田２?３?２４").precision == "街区"           # 文字化けした区切り
    assert g.locate("徳島市", "徳島市大原町５１の１").precision == "街区"
    # 町名のあとに小字・地番の符号が続く住所は、その小字の点か、町の代表点
    assert g.locate("金沢市", "寺中町リ１０番地").town == "寺中町字リ"
    assert g.locate("阿南市", "橘町久保３８‐３").town == "橘町字久保"
    assert g.locate("会津若松市", "門田町日吉小金井63").town == "門田町大字日吉字小金井"
    assert g.locate("金沢市", "寺中町ヲ１０").town == "寺中町"
    assert g.locate("金沢市", "中町田原台１０") is None           # 続きが長い（別の町かもしれない）ときは置かない
    # 住所どおりの町名（丁目）で見つかれば、「字」だけが違う町名の地番より先にする
    assert g.locate("宜野湾市", "宇地泊３－９－１６").town == "宇地泊三丁目"
    assert g.locate("東根市", "大字東根甲７０５７－１７４").town == "東根甲"   # 「甲」までが町名
    assert g.locate("盛岡市", "本宮字林崎１－２").town == "本宮"             # 「字」のある住所の数字は地番
    assert g.locate("小山市", "大字乙女３‐１‐６").town == "乙女三丁目"        # 3つ続く数字は丁目・番・号


def test_isj_oaza_level_drops_county_name(tmp_path):
    from tdm.ingest.isj_geocode import Gazetteer
    p = tmp_path / "oaza.csv"
    p.write_text("市区町村名,大字町丁目名,緯度,経度\n西多摩郡瑞穂町,箱根ケ崎,35.77,139.35\n"
                 "西多摩郡檜原村,檜原村,35.72,139.15\n", encoding="cp932")
    g = Gazetteer.read(None, p)
    r = g.locate("瑞穂町", "箱根ヶ崎2287")        # 郡名つきの名前・ヶ/ケ のゆれ
    assert r and r.level == "oaza" and (r.lon, r.lat) == (139.35, 35.77)
    assert g.locate("檜原村", "檜原村600").town == "檜原村"   # 大字が1つの村


def test_commute_school_and_residence(built):
    from tdm.ingest.estat_small_area import parse_cell, read_files_table
    by = {i["id"]: i for i in load(built, "indicators.json")["indicators"]}

    def source_row(key, code):
        table = read_files_table(next((built.raw / key / "13").glob("*.csv")))
        return next(r for r in table.rows if r["KEY_CODE"] == code)

    def muni(indicator, code="muni-13199"):
        rows = load(built, f"values/{indicator}/2020-10-01/municipalities.json")["rows"]
        return {r["entity_id"]: r for r in rows}[code]

    # 交通手段: 種別で切り替え、分母は総数から「不詳」を引く（複数回答なので内訳の合計ではない）
    rail = by["commute_rail_share"]
    assert rail["family"] == "commute" and rail["facets"] == {"type": "鉄道・電車", "basis": "割合"}
    assert [p["period"] for p in rail["periods"]] == ["2020-10-01"]
    src = source_row("census2020_small_area_commute", "13199")
    row = muni("commute_rail_share")
    assert row["numerator"] == int(src["鉄道・電車"])
    assert row["denominator"] == int(src["総数"]) - int(src["利用交通手段「不詳」"])
    rows = load(built, "values/commute_rail_share/2020-10-01/13199.json")["rows"]
    assert any(r["status"] == "suppressed" for r in rows)
    # 大学生・大学院生: 大学＋大学院の合計 ÷ 同じ年の人口
    src = source_row("census2020_small_area_school", "13199")
    students = muni("university_students")
    assert students["value"] == int(src["（在学者）大学"]) + int(src["（在学者）大学院"])
    share = muni("university_student_share")
    assert share["numerator"] == students["value"]
    assert share["denominator"] == muni("population_total")["value"]
    # 5年前と同じ場所: 移動状況「不詳」は分母から除く
    src = source_row("census2020_small_area_residence_5y", "13199")
    row = muni("same_residence_5y_share")
    known = [parse_cell(src[c]).value for c in
             ("現住所", "移動あり（5年前の常住市区町村「不詳」を除く）", "5年前の常住市区町村「不詳」")]
    assert row["numerator"] == known[0] and row["denominator"] == sum(known)
    assert row["denominator"] < int(src["常住者（現住地による人口）"]) or int(src["移動状況「不詳」"]) == 0


def test_residence_period(built):
    from tdm.ingest.estat_small_area import read_files_table
    by = {i["id"]: i for i in load(built, "indicators.json")["indicators"]}
    short = by["residence_under1y_share"]
    assert short["family"] == "residence_period" and short["facets"] == {"type": "1年未満", "basis": "割合"}
    assert [p["period"] for p in short["periods"]] == ["2015-10-01", "2020-10-01"]
    for year, key, total in (("2020", "census2020_small_area_residence_period", "総数"),
                             ("2015", "census2015_small_area_residence_period", "総数（居住期間）")):
        table = read_files_table(next((built.raw / key / "13").glob("*.csv")))
        src = next(r for r in table.rows if r["KEY_CODE"] == "13199")
        # 2015年は総数・男・女の列名がくり返す。最初（総数）の列を使う
        assert int(src[total]) > 0 and (year == "2020" or src[f"{total}#2"] == "-")
        rows = {r["entity_id"]: r for r in load(
            built, f"values/residence_under5y_share/{year}-10-01/municipalities.json")["rows"]}
        row = rows["muni-13199"]
        assert row["numerator"] == int(src["1年未満"]) + int(src["1年以上5年未満"])
        assert row["denominator"] == int(src[total]) - int(src["居住期間「不詳」"])


def test_census2025_municipal(built):
    import tomllib
    from tdm.ingest.estat_census_municipal import read_table
    by = {i["id"]: i for i in load(built, "indicators.json")["indicators"]}
    pop = by["population_total"]
    p2025 = next(p for p in pop["periods"] if p["period"] == "2025-10-01")
    assert p2025["levels"] == ["municipality", "prefecture", "small_area"]  # 町丁・字等は小地域集計から（#263）
    assert pop["default_period"] == "2025-10-01"        # 最初は町丁・字等まである最新の時点を表示
    from tdm.config import load_sources
    cfg = load_sources()
    def src(key):
        c = cfg[key]
        t = read_table(built.raw / key / c["files"][0], c["columns"], c.get("filters"))
        return {r["KEY_CODE"]: r for r in t.rows}

    def muni(indicator, code="13199", period="2025-10-01"):
        rows = load(built, f"values/{indicator}/{period}/municipalities.json")["rows"]
        return {r["entity_id"]: r for r in rows}[f"muni-{code}"]

    p = src("census2025_municipal_population")
    # 市区町村と都道府県の行だけ（全国・政令指定都市の市全体・2000年の市区町村の行は使わない）
    assert set(p) == {"13199", "13299", "13499", "14199", "13", "14"}
    people, homes = int(p["13199"]["人口総数"]), int(p["13199"]["世帯総数"])
    assert muni("population_total")["value"] == people and muni("households_total")["value"] == homes
    pph = muni("persons_per_household")
    assert pph["numerator"] == people and pph["denominator"] == homes   # 公表の1世帯当たり人員ではなく分子・分母から
    change = muni("population_change_rate")
    before = muni("population_total", period="2020-10-01")["value"]
    assert abs(change["value"] - (people - before) / before * 100) < 0.001   # 公開値は小数3桁
    assert muni("population_density")["value"] > 0
    # 神奈川県（全国の表）も取り込み、都道府県の値は公表の都道府県の行（市区町村の合計ではない。#73）
    assert muni("population_total", "14199")["value"] == int(p["14199"]["人口総数"])
    prefs = {r["entity_id"]: r for r in load(built, "values/population_total/2025-10-01/prefectures.json")["rows"]}
    assert prefs["pref-13"]["value"] == int(p["13"]["人口総数"])
    assert prefs["pref-13"]["value"] != sum(int(p[c]["人口総数"]) for c in ("13199", "13299", "13499"))
    shares = {r["entity_id"]: r for r in load(built, "values/aged_65_plus_share/2025-10-01/prefectures.json")["rows"]}
    a13 = src("census2025_municipal_age")["13"]
    assert shares["pref-13"]["numerator"] == int(a13["総数65歳以上"])   # 率は都道府県の行の分子・分母から
    # 年齢は国籍総数・男女計の行。分母は年齢3区分の合計（年齢不詳を除く）
    a = src("census2025_municipal_age")["13199"]
    old = muni("aged_65_plus_share")
    assert old["numerator"] == int(a["総数65歳以上"])
    assert old["denominator"] == sum(int(a[k]) for k in ("総数15歳未満", "総数15~64歳", "総数65歳以上"))
    h = src("census2025_municipal_household_size")["13199"]
    single = muni("single_person_household_share")
    assert single["numerator"] == int(h["世帯人員1人"]) and single["denominator"] == int(h["一般世帯数"])
    f = src("census2025_municipal_family_type")["13199"]
    kids = muni("households_with_children_share")
    assert kids["numerator"] == int(f["18歳未満世帯員のいる一般世帯総数"])  # 家族類型の総数の行
    assert kids["denominator"] == int(f["一般世帯総数"])
    # 住宅の所有の関係（表23-4）。分母は住宅に住む一般世帯（#247）
    t = src("census2025_municipal_tenure")
    assert set(t) == {"13199", "13299", "13499", "14199", "13", "14"}   # 2000年の市区町村の行は使わない
    own = muni("owner_occupied_share")
    assert own["numerator"] == int(t["13199"]["持ち家"]) and own["denominator"] == int(t["13199"]["住宅に住む一般世帯"])
    assert muni("private_rented_share")["numerator"] == int(t["13199"]["民営借家"])
    # 11階建以上の共同住宅（表24-4）: 主世帯の行の「11～14階建」と「15階建以上」の合計。「-」は0として足す
    b = src("census2025_municipal_building_type")
    c = cfg["census2025_municipal_building_type"]
    path = built.raw / "census2025_municipal_building_type" / c["files"][0]
    parts = {r["KEY_CODE"]: r for r in read_table(path, {"中": "一般世帯数/1304_共同住宅（11～14階建）",
                                                         "高": "一般世帯数/1305_共同住宅（15階建以上）"}, c["filters"]).rows}
    owned = {r["KEY_CODE"]: r for r in read_table(path, c["columns"], {"住宅の所有の関係": "111_持ち家"}).rows}
    assert any(r["高"] == "-" for r in parts.values())
    for code, r in parts.items():
        assert int(b[code]["共同住宅11階建以上"]) == sum(parse_cell(r[k]).value for k in ("中", "高"))
        assert b[code]["主世帯数"] != owned[code]["主世帯数"]   # 持ち家の行ではなく主世帯の行
    high = muni("high_rise_household_share")
    assert high["numerator"] == int(b["13199"]["共同住宅11階建以上"]) and high["denominator"] == int(b["13199"]["主世帯数"])
    # 町丁・字等の2025年は小地域集計から（#263）
    hp = by["high_rise_household_share"]
    assert [p["period"] for p in hp["periods"]][-1] == "2025-10-01" and hp["default_period"] == "2025-10-01"


def test_census2025_small_area(built):
    """2025年の小地域集計（#263）。2020年の境界と地域コード・名前が合う町丁・字等だけ値を入れる。"""
    from tdm.config import load_sources
    from tdm.ingest.estat_small_area import read_files_table, small_area_rows
    cfg = load_sources()

    def table(key, pref="13"):
        c = cfg[key]
        path = next((built.raw / key / pref).glob("*.csv"))
        t = small_area_rows(read_files_table(path, names=True, columns=c.get("columns"), dimension=c.get("dimension")))
        return {r["KEY_CODE"]: r for r in t.rows}

    def rows(indicator, period="2025-10-01", pref="13"):
        return {r["entity_id"]: r for r in load(built, f"values/{indicator}/{period}/{pref}.json")["rows"]}

    cells = list(fixture._cells("13199", "見本町", 139.70, 35.66))
    first, renamed, dropped = (cells[i][0] for i in (0, fixture.CELL25_RENAMED, fixture.CELL25_DROPPED))
    pop = table("census2025_small_area_population")
    p25 = rows("population_total")
    # 名前は「見本町」＋「一丁目」（漢数字）でも、境界の「見本町1丁目」と同じ町丁目として値を入れる
    assert pop[first]["S_NAME"].endswith("一丁目")
    assert p25["area-" + first]["value"] == int(pop[first]["総数"])
    # 地域コードが同じでも名前が違う町丁・字等と、表にない町丁・字等は値なしと理由
    for key in (renamed, dropped):
        row = p25["area-" + key]
        assert row["value"] is None and row["status"] == "not_applicable"
        assert "2025年の町丁・字等の境界はまだ公表されておらず" in row["note"]
    assert renamed in pop and dropped not in pop
    # 2020年の境界にない新しいコードは取り込まない
    new = "13199" + fixture.CELL25_NEW[0]
    assert new in pop and "area-" + new not in p25
    # 市区町村の値は人口等基本集計のまま（町丁・字等の表の市区町村の行は使わない）
    munis = {r["entity_id"]: r for r in load(built, "values/population_total/2025-10-01/municipalities.json")["rows"]}
    path = next((built.raw / "census2025_small_area_population" / "13").glob("*.csv"))
    whole = {r["KEY_CODE"]: r for r in read_files_table(path).rows}["13199"]
    assert munis["muni-13199"]["value"] != int(whole["総数"])   # 見本の表は市区町村の行を合計からずらしてある
    # 同じ名前でまとめた町丁目（#183）は、まとめた区域の行を足して1つの地域にする
    keys14 = list(fixture._cells("14199", "標本町", 139.60, 35.45))
    p14 = table("census2025_small_area_population", "14")
    assert fixture.SPLIT_KEY in p14
    assert rows("population_total", pref="14")["area-" + keys14[0][0]]["value"] == int(p14[keys14[0][0]]["総数"])
    # 世帯員の年齢による世帯の種類（第6-1表）は行の分類を列にして読む
    fam = table("census2025_small_area_family_type")
    kids = rows("households_with_children_share")["area-" + first]
    assert kids["numerator"] == int(fam[first]["18歳未満世帯員のいる一般世帯総数"])
    assert kids["denominator"] == int(fam[first]["一般世帯総数"])
    # 秘匿の町丁・字等は合算先を書く
    hidden = "area-" + cells[5][0]
    assert rows("single_person_household_share")[hidden]["status"] == "suppressed"
    # 人口密度は2020年の境界の面積、増減率は2020年から
    den25, den20 = rows("population_density")["area-" + first], rows("population_density", "2020-10-01")["area-" + first]
    assert den25["numerator"] == p25["area-" + first]["value"] and den25["denominator"] == den20["denominator"]
    change = rows("population_change_rate")["area-" + first]
    before = rows("population_total", "2020-10-01")["area-" + first]["value"]
    assert change["denominator"] == before and change["numerator"] == p25["area-" + first]["value"] - before
    assert rows("population_change_rate")["area-" + renamed]["status"] == "not_applicable"
    # 区域の一部が新しい町丁目（試験町字はずれ南一丁目）に分かれたとみた町（試験町字はずれ）は値なし。ほかの町丁目は値あり
    split = "area-" + next(k for k, name, _ in fixture._cells("13299", "試験町", 139.64, 35.66) if name.endswith("字はずれ"))
    for indicator in ("population_total", "population_change_rate", "households_with_children_share"):
        row = rows(indicator)[split]
        assert row["value"] is None and row["status"] == "not_applicable"
        assert "区域の一部がそこへ分かれたとみられるため" in row["note"]
    others = [r for e, r in p25.items() if e.startswith("area-13299") and e != split]
    assert others and all(r["value"] is not None for r in others)
    # 町の行が丁目を含む合計のときは、2020年の境界の丁目のない区域に当てない。丁目のない部分の行（末尾00）があればそれを当てる
    regrouped = "area-" + cells[fixture.CELL25_REGROUPED][0]
    assert p25[regrouped]["value"] is None and p25[regrouped]["status"] == "not_applicable"
    assert cells[fixture.CELL25_REGROUPED][0][5:9] in {k[5:9] for k in pop if len(k) == 9}   # 町の行は表にある
    t13299 = {k: r for k, r in table("census2025_small_area_population").items() if k.startswith("13299")}
    remainder = split.removeprefix("area-")
    assert remainder in t13299 and p25["area-" + next(
        k for k, name, _ in fixture._cells("13299", "試験町", 139.64, 35.66) if name.endswith("1丁目"))]["value"] is not None
    # 2020年の境界にない新町一丁目（120人）は、値を入れない町丁目（名前が変わった・表にない）に収まるとみて、
    # サンプル区のほかの町丁目は値を残す
    assert p25["area-" + first]["value"] is not None


def test_carved_areas():
    """2025年の表に2020年の境界にない町丁・字等があるとき、区域の一部が分かれたとみる町丁・字等（#263）。"""
    from tdm.ingest.estat_small_area import CARVED, CARVED_MUNICIPALITY, Table, carved_areas

    names = {"01999000100": "上野", "01999000200": "中野", "01999000301": "下野一丁目"}

    def run(rows, before, same=None):
        table = Table(["KEY_CODE", "S_NAME", "総数"], [dict(KEY_CODE=k, S_NAME=n, 総数=str(p)) for k, n, p in rows])
        keys = {k: f"area-{k}" for k in before}
        same = {k: f"area-{k}" for k in (same or before)}
        return carved_areas(table, keys, same, {f"area-{k}": n for k, n in names.items()},
                            {f"area-{k}": float(p) for k, p in before.items()}, "総数")

    city = [("01999", "", 3200)]
    towns = [("019990001", "上野", 1000), ("019990002", "中野", 1000), ("01999000301", "下野一丁目", 1000)]
    base = {"01999000100": 1000, "01999000200": 1000, "01999000301": 1000}
    # 新しい町丁・字等がなければ何もしない
    assert run(city[:1] + towns, base) == {}
    # 1. 名前: 「上野」→「上野南一丁目」
    got = run(city + towns + [("01999000401", "上野南一丁目", 200)], base)
    assert got == {"area-01999000100": CARVED}
    # 2. 人口が大きく減った町（中野 1000 → 300。市区町村全体はほぼ同じ）
    moved = [towns[0], ("019990002", "中野", 300), towns[2], ("019990005", "みどり台", 700)]
    assert run(city + moved, base) == {"area-01999000200": CARVED}
    # 3. 割り当てられない人口が多いときは、同じ町の丁目（下野一丁目 → 下野三丁目ができた）
    got = run(city + towns + [("01999000303", "下野三丁目", 600)], base)
    assert got == {"area-01999000301": CARVED}
    # 4. それでも収まらなければ、その市区町村の町丁・字等をすべて値なし
    got = run(city + towns + [("019990009", "さくら台", 600)], base)
    assert got == dict.fromkeys(["area-01999000100", "area-01999000200", "area-01999000301"], CARVED_MUNICIPALITY)
    # 名前が変わった町丁・字等（値を入れない区域）に新しい町丁・字等の人口が収まるなら、ほかの町丁・字等は値を残す
    renamed = [towns[0], ("019990002", "中野新町", 400), towns[2], ("019990009", "さくら台", 600)]
    assert run(city + renamed, base, same=["01999000100", "01999000301"]) == {}


def test_town_name_key():
    from tdm.ingest.estat_small_area import town_name_key
    assert town_name_key("丸の内" + "一丁目") == town_name_key("丸の内１丁目") == "丸の内1丁目"
    assert town_name_key("十二丁目") == "12丁目" and town_name_key("二十一丁目") == "21丁目"
    assert town_name_key("十丁目") == "10丁目" and town_name_key("三十丁目") == "30丁目"
    assert town_name_key("霞ヶ関 二丁目") == town_name_key("霞ケ関２丁目")
    assert town_name_key("一ツ橋") == "1ツ橋"   # 名前の中の漢数字も同じ形になる（両方を同じように変える）


def test_child_woman_ratio(built):
    """子ども女性比: 0〜4歳（男女計）÷ 15〜49歳の女性 × 100。不詳補完値の表の別の行を extra_tables で読む（#203）。"""
    from tdm.config import load_sources
    from tdm.ingest.estat_census_municipal import read_table
    cfg = load_sources()
    by = {i["id"]: i for i in load(built, "indicators.json")["indicators"]}
    assert "children_0_4" not in by and "women_15_49" not in by
    assert [p["period"] for p in by["child_woman_ratio"]["periods"]] == ["2015-10-01", "2020-10-01", "2025-10-01"]
    for year in ("2015", "2020", "2025"):
        c = cfg[f"census{year}_municipal_age"]
        young, female = ({r["KEY_CODE"]: r for r in read_table(
            built.raw / f"census{year}_municipal_age" / c["files"][0], e["columns"], e["filters"]).rows}
            for e in c["extra_tables"])
        got = {r["entity_id"]: r for r in load(
            built, f"values/child_woman_ratio/{year}-10-01/municipalities.json")["rows"]}
        women = sum(int(v) for k, v in female["13199"].items() if k.startswith("女"))
        assert got["muni-13199"]["numerator"] == int(young["13199"]["総数0~4歳"])
        assert got["muni-13199"]["denominator"] == women
        assert got["muni-13199"]["value"] == pytest.approx(int(young["13199"]["総数0~4歳"]) / women * 100, abs=1e-2)
        prefs = {r["entity_id"]: r for r in load(
            built, f"values/child_woman_ratio/{year}-10-01/prefectures.json")["rows"]}
        assert prefs["pref-13"]["numerator"] == int(young["13"]["総数0~4歳"])   # 表の都道府県の行


def test_medical_beds(built):
    """病院・一般診療所の病床数と人口10万人あたり（医療施設調査の二次医療圏・市区町村編、#207）。"""
    def rows(ind, level="municipalities"):
        return {r["entity_id"]: r for r in load(built, f"values/{ind}/2025-10-01/{level}.json")["rows"]}
    beds = rows("hospital_clinic_beds")
    assert beds["muni-13199"]["value"] == 1500 + 40 and beds["muni-14199"]["value"] == 919
    assert beds["muni-13299"]["value"] == 820            # 「-」は0
    assert beds["muni-13499"]["value"] == 0 and beds["muni-13499"]["status"] == "observed"
    assert rows("hospital_clinic_beds", "prefectures")["pref-13"]["value"] == 121500   # 表の都道府県の行
    per = rows("hospital_clinic_beds_per_100k")["muni-13199"]
    assert per["numerator"] == 1540 and per["value"] == pytest.approx(1540 / per["denominator"] * 100000, abs=0.5)
    by = {i["id"]: i for i in load(built, "indicators.json")["indicators"]}
    assert by["hospital_clinic_beds_per_100k"]["category"] == "医療・介護"


def test_floor_area_per_person(built):
    """1人あたりの住宅の延べ面積 = 居住世帯あり住宅数 × 1住宅当たり延べ面積 ÷ 主世帯の世帯人員（#208）。"""
    got = {r["entity_id"]: r for r in load(
        built, "values/floor_area_per_person/2023-10-01/municipalities.json")["rows"]}
    n, area, members = fixture.HOUSING_FLOOR["13199"]
    assert got["muni-13199"]["value"] == pytest.approx(n * area / members, abs=0.05)
    assert got["muni-13199"]["denominator"] == members
    assert got["muni-14199"]["denominator"] == fixture.HOUSING_FLOOR["14199"][2]   # 区の行（市全体ではない）
    assert got["muni-13499"]["value"] is None   # 人口1万5千人未満の町村は公表されていない（0 にしない）
    prefs = {r["entity_id"]: r for r in load(
        built, "values/floor_area_per_person/2023-10-01/prefectures.json")["rows"]}
    assert prefs["pref-13"]["value"] == pytest.approx(7235400 * 64.02 / 13766300, abs=0.05)


def test_census_imputed_age_and_official_density(built):
    """年齢の割合は統計局の不詳補完値の表、人口密度は国勢調査の表の面積から（市区町村・都道府県。#154）。"""
    from tdm.config import load_sources
    from tdm.ingest.estat_census_municipal import EXCLUDED_AREA_NOTE, read_table
    cfg = load_sources()

    def src(key):
        c = cfg[key]
        t = read_table(built.raw / key / c["files"][0], c["columns"], c.get("filters"), c.get("encoding", "cp932"))
        return {r["KEY_CODE"]: r for r in t.rows}

    def rows(indicator, period, level="municipalities"):
        got = load(built, f"values/{indicator}/{period}/{level}.json")["rows"]
        assert len({r["entity_id"] for r in got}) == len(got)   # 置き換えた値と元の値が2つにならない
        return {r["entity_id"]: r for r in got}

    # 年齢: 2015・2020年の市区町村・都道府県は不詳補完値の表（年齢3区分の合計が分母）。小地域の表の市区町村の行は使わない
    for year in ("2015", "2020"):
        a = src(f"census{year}_municipal_age")
        period = f"{year}-10-01"
        munis, prefs = rows("aged_65_plus_share", period), rows("aged_65_plus_share", period, "prefectures")
        for code in ("13199", "14199"):
            assert munis[f"muni-{code}"]["numerator"] == int(a[code]["総数65歳以上"])
            assert munis[f"muni-{code}"]["denominator"] == sum(
                int(a[code][k]) for k in ("総数15歳未満", "総数15~64歳", "総数65歳以上"))
        assert prefs["pref-13"]["numerator"] == int(a["13"]["総数65歳以上"])   # 表の都道府県の行
        kids = rows("children_0_14_share", period)["muni-13299"]
        assert kids["numerator"] == int(a["13299"]["総数15歳未満"])
        # 町丁・字等は小地域の表（年齢不詳を除いた原数値）のまま
        small = load(built, f"values/aged_65_plus_share/{period}/13199.json")["rows"]
        assert any(r["entity_id"].startswith("area-") and r.get("numerator") for r in small)
    # 2010年は補完した値がないので小地域の表の市区町村の行（年齢不詳を除く）
    path = next((built.raw / "census2010_small_area_age" / "13").glob("*.txt"))
    from tdm.ingest.estat_small_area import read_table as read_small
    s = next(r for r in read_small(path).rows if r["KEY_CODE"] == "13199")
    old = rows("aged_65_plus_share", "2010-10-01")["muni-13199"]
    assert old["numerator"] == int(s["総数６５歳以上"])
    assert old["denominator"] == sum(int(s[k]) for k in ("総数１５歳未満", "総数１５～６４歳", "総数６５歳以上"))

    # 人口密度: 人口 ÷ 表の面積。境界データの面積（町丁・字等の合計）ではない
    for year, key in (("2025", "census2025_municipal_population"), ("2020", "census2020_municipal_area"),
                      ("2015", "census2015_municipal_area"), ("2010", "census2010_municipal_area")):
        t = src(key)
        period = f"{year}-10-01"
        munis = rows("population_density", period)
        r = munis["muni-13199"]
        assert r["numerator"] == int(t["13199"]["人口総数"]) and r["denominator"] == fixture.CENSUS_AREAS["13199"]
        assert r["value"] == pytest.approx(int(t["13199"]["人口総数"]) / fixture.CENSUS_AREAS["13199"], abs=0.01)
        # 面積に調査対象外の地域を含む村は、公表の人口密度に合わせる（分母は人口 ÷ 公表の人口密度）
        island = munis["muni-13499"]
        assert island["value"] == pytest.approx(float(t["13499"]["人口密度"]), abs=1e-3)
        assert island["denominator"] < fixture.CENSUS_AREAS["13499"]
        if year in ("2025", "2020"):
            assert EXCLUDED_AREA_NOTE in island["note"]   # 2015・2010年は今の区域への組み替えの注記になる
        pref = rows("population_density", period, "prefectures")["pref-13"]
        assert pref["value"] == pytest.approx(float(t["13"]["人口密度"]), abs=1e-3)   # 表の都道府県の行
        assert pref["numerator"] == int(t["13"]["人口総数"])
    small = load(built, "values/population_density/2020-10-01/13199.json")["rows"]
    assert any(r["entity_id"].startswith("area-") and r.get("value") for r in small)   # 町丁・字等は境界の面積のまま

    # 2025年の都道府県の増減率は、表の都道府県の行の人口と「2020年の人口（組替）」から
    p = src("census2025_municipal_population")["13"]
    change = rows("population_change_rate", "2025-10-01", "prefectures")["pref-13"]
    now, before = int(p["人口総数"]), int(p["前回の人口"])
    assert change["numerator"] == now - before and change["denominator"] == before
    assert change["value"] == pytest.approx((now - before) / before * 100, abs=1e-3)


def test_resident_tax(built):
    from tdm.ingest.soumu_tax import read_rows
    by = {i["id"]: i for i in load(built, "indicators.json")["indicators"]}
    tax = by["resident_tax_per_taxpayer"]
    assert [p["period"] for p in tax["periods"]] == ["2024-fiscal", "2025-fiscal"] or \
        [p["label"] for p in tax["periods"]] == ["2024年度", "2025年度"]
    assert all(p["levels"] == ["municipality", "prefecture"] for p in tax["periods"])
    src = read_rows(next((built.raw / "soumu_tax_2025").glob("*.xlsx")))
    assert "01100" not in src                  # 東京都の行だけ
    city, pref = src["13199"]["市町村民税"], src["13199"]["道府県民税"]
    pid = tax["periods"][-1]["period"]
    row = {r["entity_id"]: r for r in load(built, f"values/resident_tax_per_taxpayer/{pid}/municipalities.json")["rows"]}["muni-13199"]
    levy = city["所得割額（税額控除・減免後）"] + pref["所得割額（税額控除・減免後）"]
    assert row["numerator"] == levy and row["denominator"] == city["所得割の納税義務者数"]
    assert abs(row["value"] - levy * 1000 / city["所得割の納税義務者数"]) < 1     # 千円 → 円
    inc = {r["entity_id"]: r for r in load(built, f"values/taxable_income_per_taxpayer/{pid}/municipalities.json")["rows"]}["muni-13199"]
    assert inc["numerator"] == city["課税対象所得"]
    # 神奈川県も取り込むが、政令指定都市（市全体の行）の値を区に割り振らない
    assert "14190" in read_rows(next((built.raw / "soumu_tax_2025").glob("*.xlsx")), ["13", "14"])
    rows = {r["entity_id"]: r for r in load(built, f"values/resident_tax_per_taxpayer/{pid}/municipalities.json")["rows"]}
    assert rows["muni-14199"]["value"] is None and rows["muni-14199"]["status"] == "not_applicable"
    assert "市全体の値だけ" in rows["muni-14199"]["note"]                      # 「データなし」に見えないよう理由を書く
    # 所得割を納める人の割合: 分母は同じ年の1月1日の住民基本台帳の人口（#106）
    share = by["income_levy_taxpayer_share"]
    assert share["unit"] == "%" and "income_levy_taxpayers" not in by    # 分子の人数は公開しない
    r = {r["entity_id"]: r for r in load(built, f"values/income_levy_taxpayer_share/{pid}/municipalities.json")["rows"]}
    assert r["muni-13199"]["numerator"] == city["所得割の納税義務者数"]
    assert r["muni-13199"]["denominator"] == fixture.juki_total_values(2025)["13199"]
    assert abs(r["muni-13199"]["value"] - city["所得割の納税義務者数"] / fixture.juki_total_values(2025)["13199"] * 100) < 0.01
    assert r["muni-13499"]["value"] is None                                # 人口50人未満は出さない
    pref = {r["entity_id"]: r for r in load(built, f"values/income_levy_taxpayer_share/{pid}/prefectures.json")["rows"]}
    assert 0 < pref["pref-13"]["value"] < 100



def test_finance(built):
    """財政（主要財政指標一覧・市町村別決算状況調、#119）。"""
    by = {i["id"]: i for i in load(built, "indicators.json")["indicators"]}
    # 住民税と課税対象所得は「種別」で切り替えず、別々の指標にする
    assert by["resident_tax_per_taxpayer"]["family"] is None and by["taxable_income_per_taxpayer"]["family"] is None
    fs = by["fiscal_strength_index"]
    assert fs["category"] == "財政" and fs["unit"] == ""
    assert [p["label"] for p in fs["periods"]] == ["2023年度", "2024年度", "2025年度"]

    def rows(indicator, level="municipalities", period="2024-04-01"):
        return {r["entity_id"]: r for r in load(built, f"values/{indicator}/{period}/{level}.json")["rows"]}

    v = fixture.fiscal_values(2024)
    assert rows("fiscal_strength_index")["muni-13199"]["value"] == v["13199"][0]
    assert rows("current_balance_ratio")["muni-13299"]["value"] == v["13299"][1]
    assert rows("real_debt_service_ratio")["muni-13199"]["value"] == v["13199"][2] < 0     # マイナスもそのまま
    burden = rows("future_burden_ratio")
    # 「-」（将来負担なし）は0で塗り、注記を付ける。空欄は値なしのまま（0にしない）
    assert burden["muni-13199"]["value"] == 0 and "将来負担なし" in burden["muni-13199"]["note"]
    assert burden["muni-13499"]["value"] is None and burden["muni-13499"]["status"] == "missing"
    assert burden["muni-13299"]["value"] == v["13299"][3]
    # 政令指定都市は市全体の値だけなので、区には割り振らない（区には理由を書く）
    assert burden["muni-14199"]["value"] is None and burden["muni-14199"]["status"] == "not_applicable"
    assert "市全体の値だけ" in burden["muni-14199"]["note"]
    # 比率は合計できないので、都道府県の値は出さない
    pref = rows("future_burden_ratio", "prefectures")
    assert pref["pref-13"]["value"] is None and pref["pref-13"]["status"] == "not_applicable"

    s = {r[0]: r for r in fixture.SETTLEMENT_ROWS}
    exp = rows("expenditure_per_capita")["muni-13199"]
    assert exp["numerator"] == s["13199"][4] and exp["denominator"] == s["13199"][3]
    assert abs(exp["value"] - s["13199"][4] * 1000 / s["13199"][3]) < 0.01           # 千円 → 円
    # 歳入内訳の「地方税」は最初の列（内訳の表の同じ名前の列ではない）
    assert rows("local_tax_per_capita")["muni-13299"]["numerator"] == s["13299"][5]
    assert rows("local_debt_per_capita")["muni-13199"]["value"] == 0                   # 「-」は地方債なし
    assert rows("reserve_fund_per_capita")["muni-13499"]["denominator"] == s["13499"][3]
    # 都道府県の値は、政令指定都市（市全体）も含めた県内の合計 ÷ 人口の合計
    pref = rows("expenditure_per_capita", "prefectures")
    tokyo = [s[c] for c in ("13199", "13299", "13499")]
    assert abs(pref["pref-13"]["value"] - sum(r[4] for r in tokyo) * 1000 / sum(r[3] for r in tokyo)) < 0.01
    assert abs(pref["pref-14"]["value"] - s["14190"][4] * 1000 / s["14190"][3]) < 0.01
    ward = rows("expenditure_per_capita")["muni-14199"]
    assert ward["value"] is None and ward["status"] == "not_applicable" and "市全体の値だけ" in ward["note"]
    assert "01100" not in {e[5:] for e in rows("expenditure_per_capita")}              # 取り込まない都道府県
    # 法人市民税（歳入内訳の「市町村民税 法人分」、#205）。23区と東京都は都が課税するので値なし（0 にしない）
    corp = rows("corporate_tax_per_capita")
    assert corp["muni-13299"]["value"] == pytest.approx(s["13299"][5] * 0.1 * 1000 / s["13299"][3], abs=0.01)
    assert corp["muni-13199"]["value"] is None and corp["muni-13199"]["status"] == "not_applicable"
    assert "東京都が課税" in corp["muni-13199"]["note"]
    cpref = rows("corporate_tax_per_capita", "prefectures")
    assert cpref["pref-13"]["value"] is None and cpref["pref-13"]["status"] == "not_applicable"
    assert cpref["pref-14"]["value"] == pytest.approx(s["14190"][5] * 0.1 * 1000 / s["14190"][3], abs=0.01)


def test_designated_city_wards():
    """政令指定都市の区を、市のすぐ後ろの区の地域区分（市の名前）で集める（#119）。"""
    conn = connect(":memory:")
    init_schema(conn)
    wards = {"14131": "川崎市", "14137": "川崎市", "14151": "相模原市", "14153": "相模原市",
             "22131": "浜松市", "22138": "浜松市", "22140": "浜松市", "14201": None, "13101": "区部"}
    for pref in ("13", "14", "22"):
        upsert_entity(conn, f"pref-{pref}", "prefecture", pref)
    for code, region in wards.items():
        upsert_entity(conn, f"muni-{code}", "municipality", code, f"pref-{code[:2]}", region)
    assert designated_city_wards(conn, "14130") == ["muni-14131", "muni-14137"]   # 相模原市の区（14151〜）は入れない
    assert designated_city_wards(conn, "14150") == ["muni-14151", "muni-14153"]
    assert designated_city_wards(conn, "22130") == ["muni-22131", "muni-22138", "muni-22140"]
    assert designated_city_wards(conn, "14200") == [] and designated_city_wards(conn, "13100") == []


def test_area(built):
    """面積（国土地理院の面積調、#119）。"""
    by = {i["id"]: i for i in load(built, "indicators.json")["indicators"]}
    area = by["area"]
    assert area["category"] == "土地" and area["unit"] == "km²"
    assert [p["period"] for p in area["periods"]] == ["2020-10-01", "2025-10-01", "2026-10-01"]
    for period in ("2020-10-01", "2025-10-01", "2026-10-01"):
        munis = {r["entity_id"]: r for r in load(built, f"values/area/{period}/municipalities.json")["rows"]}
        prefs = {r["entity_id"]: r for r in load(built, f"values/area/{period}/prefectures.json")["rows"]}
        assert munis["muni-13299"]["value"] == fixture.area_value(period, "13299")
        assert "参考値" in munis["muni-13199"]["note"]                                    # 境界未定
        assert "湖の一部を除く" in munis["muni-13499"]["note"]
        assert munis["muni-14199"]["value"] == fixture.area_value(period, "14199")        # 政令指定都市の区
        # 都道府県は公表値（市区町村の合計ではない）
        assert prefs["pref-13"]["value"] == fixture.area_value(period, "13000")
        assert prefs["pref-13"]["value"] != round(sum(r["value"] for e, r in munis.items() if e.startswith("muni-13")), 2)


def test_land_use_and_elevation(built):
    """土地利用・都市の土地利用・標高（tdm/prepare で作った町丁・字等ごとの集計、#123）。"""
    by = {i["id"]: i for i in load(built, "indicators.json")["indicators"]}
    building, urban, mean, rng = (by[k] for k in ("land_use_building_share", "urban_high_rise_share",
                                                    "elevation_mean", "elevation_range"))
    assert building["category"] == "土地"
    assert [p["period"] for p in building["periods"]] == ["1976-04-01", "1991-04-01", "2006-04-01", "2021-04-01"]
    assert [p["period"] for p in urban["periods"]] == ["2021-04-01"]
    towns = {key: t for key, t, _, _ in fixture._fixture_towns()}

    def expected(key, year, column):
        c = fixture.land_use_counts(key, towns[key], year)
        return c[fixture.LAND_USE_COLUMNS.index(column)], sum(c[:-1])

    for year in fixture.LAND_USE_FIXTURE_YEARS:
        rows = {r["entity_id"]: r for r in load(built, f"values/land_use_paddy_share/{year}-04-01/13.json")["rows"]}
        key = "13299001001"
        num, den = expected(key, year, "田")
        assert rows[f"area-{key}"]["numerator"] == num and rows[f"area-{key}"]["denominator"] == den
        assert rows[f"area-{key}"]["value"] == pytest.approx(num / den * 100, abs=1e-3)
        assert rows["area-13499001001"]["status"] == "not_applicable"     # 陸のマスがない
        assert rows["area-13499001002"]["status"] == "withheld"           # 陸のマスが5つ未満
        # データなしのマスが5%を超えると値なし（0 にしない）。13299 の t=3 はデータなしが3マスで5%未満
        assert rows["area-13499001003"]["status"] == ("missing" if year == 1976 else "derived")
        assert rows["area-13299001004"]["status"] == "derived"
        # 市区町村はマスの数の合計（町丁・字等の値の平均ではない）。都道府県は市区町村の分子・分母の合計
        munis = {r["entity_id"]: r for r in
                 load(built, f"values/land_use_paddy_share/{year}-04-01/municipalities.json")["rows"]}
        for city in ("13199", "13299", "13499", "14199"):
            cs = [fixture.land_use_counts(k, t, year) for k, t in towns.items() if k.startswith(city)]
            assert munis[f"muni-{city}"]["numerator"] == sum(c[0] for c in cs)
            assert munis[f"muni-{city}"]["denominator"] == sum(sum(c[:-1]) for c in cs)
        prefs = {r["entity_id"]: r for r in
                 load(built, f"values/land_use_paddy_share/{year}-04-01/prefectures.json")["rows"]}
        assert prefs["pref-13"]["denominator"] == sum(munis[f"muni-{c}"]["denominator"] for c in ("13199", "13299", "13499"))

    # 都市地域: 範囲外のマスが5%を超える地域は値なし。集計に含まれない神奈川県は行を作らない
    rows = {r["entity_id"]: r for r in load(built, "values/urban_high_rise_share/2021-04-01/13.json")["rows"]}
    assert rows["area-13299090000"]["status"] == "missing"                  # t=15: 範囲外30マス
    assert rows["area-13299004003"]["status"] == "derived"                  # t=14: 範囲外2マス
    assert rows["area-13499001003"]["status"] == "missing"                  # 都市地域の外
    assert rows["area-13199001001"]["value"] > rows["area-13299001001"]["value"] > 0   # 市街地ほど高層建物が多い
    assert urban["prefectures"] == ["13"] and building["prefectures"] == ["13", "14"]
    munis = {r["entity_id"]: r for r in
             load(built, "values/urban_high_rise_share/2021-04-01/municipalities.json")["rows"]}
    assert munis["muni-13499"]["status"] == "missing" and "muni-14199" not in munis
    assert load(built, "values/urban_high_rise_share/2021-04-01/prefectures.json")["rows"][0]["value"] is None

    # 標高: 平均は合計 ÷ 点の数（分子・分母は書き出さない）、高低差は最高 − 最低（都道府県も中の点すべてから）
    rows = {r["entity_id"]: r for r in load(built, "values/elevation_mean/2026-10-01/13.json")["rows"]}
    n, total, _, _ = fixture.elevation_stats("13199001001", 0)
    assert rows["area-13199001001"]["value"] == pytest.approx(total / n, abs=1e-3)
    assert "numerator" not in rows["area-13199001001"]
    assert rows["area-13499001001"]["status"] == "not_applicable" and rows["area-13499001002"]["status"] == "withheld"
    prefs = {r["entity_id"]: r for r in load(built, "values/elevation_mean/2026-10-01/prefectures.json")["rows"]}
    stats = [fixture.elevation_stats(k, t) for k, t in towns.items() if k.startswith("14")]
    assert prefs["pref-14"]["value"] == pytest.approx(sum(s[1] for s in stats) / sum(s[0] for s in stats), abs=1e-3)
    ranges = {r["entity_id"]: r for r in load(built, "values/elevation_range/2026-10-01/prefectures.json")["rows"]}
    assert ranges["pref-14"]["value"] == pytest.approx(max(s[3] for s in stats) - min(s[2] for s in stats))
    assert "最低 -1.5m" in ranges["pref-14"]["note"]
    assert rng["unit"] == "m" and mean["unit"] == "m"

    # 土地利用図のタイルと一覧（manifest にも載る）
    index = load(built, "land_use/tiles.json")
    assert [y["year"] for y in index["years"]] == list(fixture.LAND_USE_FIXTURE_YEARS)
    assert [l["name"] for l in index["legend"]] == fixture.LAND_USE_COLUMNS and index["source_ids"]
    first = index["years"][0]
    tile = f"land_use/{first['year']}/7/{first['tiles']['7'][0]}.png"
    assert (built.releases / "test" / tile).read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    assert tile in {f["path"] for f in load(built, "manifest.json")["files"]}


def _dbf(fields: list[tuple[str, int]], records: list[list[str]]) -> bytes:
    """文字の列だけの DBF。"""
    import struct
    header_len = 32 + 32 * len(fields) + 1
    record_len = 1 + sum(size for _, size in fields)
    out = bytearray(struct.pack("<BBBBIHH", 3, 120, 1, 1, len(records), header_len, record_len) + bytes(20))
    for name, size in fields:
        out += name.encode().ljust(11, b"\0") + b"C" + bytes(4) + bytes([size, 0]) + bytes(14)
    out += b"\x0d"
    for rec in records:
        out += b" " + b"".join(v.encode().ljust(size) for v, (_, size) in zip(rec, fields))
    return bytes(out + b"\x1a")


def test_land_use_mesh_grid_and_town_counts():
    """土地利用細分メッシュの DBF → 1次メッシュの配列 → 町丁・字等ごとのマスの数（#123）。"""
    import numpy as np
    import shapely
    from tdm.prepare import land_use as lu
    from tdm.prepare.mesh import cell_centers, first_mesh_origin, mesh_grid
    from tdm.prepare.towns import Towns

    codes = lu.CODE_TABLES["09"]
    # 5339-00-00-00 の南西の角から: (行, 列) → 区分
    cells = {(0, 0): "0100", (0, 1): "0700", (1, 0): "1500", (9, 9): "0901"}
    recs = [[f"533900{r // 10}{c // 10}{r % 10}{c % 10}", v] for (r, c), v in cells.items()]
    grid = mesh_grid(_dbf([("L03b_001", 10), ("L03b_002", 4)], recs), "t.dbf", codes, "5339")
    assert grid.shape == (800, 800)
    assert grid[0, 0] == lu.LAND_USE.index("田") + 1 and grid[0, 1] == lu.LAND_USE.index("建物用地") + 1
    assert grid[1, 0] == lu.SEA and grid[9, 9] == lu.LAND_USE.index("道路・鉄道") + 1 and grid[5, 5] == 0
    with pytest.raises(ValueError):   # コードリストにない区分は止める
        mesh_grid(_dbf([("L03b_001", 10), ("L03b_002", 4)], [["5339000000", "9999"]]), "t.dbf", codes, "5339")

    # 2つの町丁・字等（1次メッシュ 5339 の南西の角の10×10マスを左右に分ける）
    row0, col0 = first_mesh_origin("5339")
    lon0, lat0 = cell_centers(np.array([row0]), np.array([col0]))
    w, s = lon0[0] - 0.5 / 800, lat0[0] - 0.5 / 1200
    geoms = [shapely.box(w, s, w + 5 / 800, s + 10 / 1200), shapely.box(w + 5 / 800, s, w + 10 / 800, s + 10 / 1200)]
    towns = Towns("53", ["A", "B"], geoms, shapely.STRtree(geoms))
    g2021 = np.zeros((800, 800), dtype=np.uint8)
    g2021[:10, :5] = lu.LAND_USE.index("建物用地") + 1
    g2021[:2, :5] = lu.LAND_USE.index("田") + 1
    g2021[:10, 5:] = lu.LAND_USE.index("森林") + 1
    g2021[:4, 5:] = lu.SEA                         # 海は陸のマスに数えない
    urban = np.zeros((800, 800), dtype=np.uint8)
    urban[2:10, :5] = lu.URBAN.index("高層建物") + 1  # A の建物用地だけ都市地域。田の10マスは範囲外
    years = [{"year": 2006}, {"year": 2021}]
    rows, urban_rows = lu.count_towns(towns, years, {2006: {}, 2021: {"5339": g2021}}, {"5339": urban})
    by = {(r[0], r[1]): r[2:] for r in rows}
    n = len(lu.LAND_USE)
    assert len(by[("A", 2021)]) == n + 1
    assert by[("A", 2021)][lu.LAND_USE.index("田")] == 10 and by[("A", 2021)][lu.LAND_USE.index("建物用地")] == 40
    assert by[("B", 2021)][lu.LAND_USE.index("森林")] == 30 and sum(by[("B", 2021)]) == 30
    # 2006年度はこの1次メッシュのデータがない → 2021年度の陸のマスの数を「データなし」に
    assert by[("A", 2006)] == [0] * n + [50] and by[("B", 2006)] == [0] * n + [30]
    u = {r[0]: r[2:] for r in urban_rows}
    assert u["A"][lu.URBAN.index("高層建物")] == 40 and u["A"][-1] == 10 and len(u["A"]) == len(lu.URBAN) + 1
    assert u["B"][-1] == 30

    # 土地利用図: 1画素に入るマスの最も多い区分。海だけの所は透明
    tiles = lu.render_tiles({"5339": g2021}, "jgd", 7, 2048)
    (tx, ty), img = next(iter(tiles.items()))
    assert set(np.unique(img)) <= {0, lu.LAND_USE.index("田") + 1, lu.LAND_USE.index("建物用地") + 1,
                                    lu.LAND_USE.index("森林") + 1}
    assert (img > 0).sum() > 0


def test_tokyo_datum_mesh_is_shifted():
    """日本測地系のメッシュ（1976・1991年度）は、マスの中心を世界測地系に直してから町丁・字等に当てる。"""
    import numpy as np
    from tdm.prepare.mesh import jgd_to_tokyo, tokyo_to_jgd
    lon, lat = tokyo_to_jgd(np.array([139.7]), np.array([35.68]))
    # 東京付近では世界測地系の経度が約 -11秒（-0.0032度）、緯度が約 +12秒（+0.0032度）ずれる
    assert lon[0] - 139.7 == pytest.approx(-0.00321, abs=2e-4) and lat[0] - 35.68 == pytest.approx(0.00322, abs=2e-4)
    back = jgd_to_tokyo(lon, lat)
    assert back[0][0] == pytest.approx(139.7, abs=1e-6) and back[1][0] == pytest.approx(35.68, abs=1e-6)


def test_elevation_tile_decode_and_summary(tmp_path):
    """標高タイルの PNG の色 → 標高（2^23 は値なし、2^23 より大きい値は海面より低い）と町丁・字等ごとの集計。"""
    import io
    import urllib.error
    import numpy as np
    import shapely
    pil = pytest.importorskip("PIL.Image")
    from tdm.prepare import elevation as el
    from tdm.prepare.towns import Towns

    h = np.zeros((256, 256, 3), dtype=np.uint8)
    h[:, :128] = (0, 0x03, 0xE8)          # 10.00m
    h[:, 128:] = (0xFF, 0xFF, 0x9C)       # 2^24 − 100 → −1.00m
    h[0, 0] = (0x80, 0, 0)                # 2^23: 値なし
    buf = io.BytesIO()
    pil.fromarray(h, "RGB").save(buf, "PNG")
    png = buf.getvalue()
    dem = el.decode(png)
    assert dem[1, 1] == pytest.approx(10.0) and dem[1, 200] == pytest.approx(-1.0) and np.isnan(dem[0, 0])

    zoom, tx, ty = 12, 3637, 1612
    west, south, east, north = el.tile_box(zoom, tx, ty)
    mid = (west + east) / 2
    geoms = [shapely.box(west, south, mid, north), shapely.box(mid, south, east, north),
             shapely.box(east + 1, south, east + 2, north)]   # タイルのない（海の）地域
    towns = Towns("13", ["W", "E", "S"], geoms, shapely.STRtree(geoms))

    def get(url):
        if url.endswith(f"/{tx}/{ty}.png"):
            return png
        raise urllib.error.HTTPError(url, 404, "Not Found", None, None)
    rows = {r[0]: r[1:] for r in el.summarize(towns, "https://example.invalid/{z}/{x}/{y}.png", zoom, tmp_path, get)}
    assert rows["W"][0] == 128 * 256 - 1 and rows["W"][2] == 10.0 and rows["W"][3] == 10.0
    assert rows["E"][0] == 128 * 256 and rows["E"][1] == pytest.approx(-128 * 256)
    assert rows["S"] == [0, "", "", ""]
    assert list(tmp_path.rglob("*.none"))   # 404 のタイルは覚えておき、やり直したときに取り直さない


def test_slope(built):
    """地面の傾斜（標高タイルから計算した町丁・字等ごとの集計、#179）。平均は合計 ÷ 点の数、割合は点の数から。"""
    by = {i["id"]: i for i in load(built, "indicators.json")["indicators"]}
    mean, flat, steep = (by[k] for k in ("slope_mean", "slope_flat_share", "slope_steep_share"))
    assert mean["unit"] == "度" and flat["unit"] == steep["unit"] == "%" and mean["category"] == "土地"
    assert [p["period"] for p in mean["periods"]] == ["2026-10-01"]
    towns = {key: t for key, t, _, _ in fixture._fixture_towns()}
    th = fixture.SLOPE_THRESHOLDS
    from tdm.prepare import load_jobs
    assert load_jobs()["slope"]["thresholds"] == th   # 集計の境目と fixture を揃える（背景「傾斜」の区分とも同じ）

    def values(indicator, level):
        return {r["entity_id"]: r for r in load(built, f"values/{indicator}/2026-10-01/{level}.json")["rows"]}
    key = "13299001001"
    n, total, at_least = fixture.slope_stats(key, towns[key])
    assert values("slope_mean", "13")[f"area-{key}"]["value"] == pytest.approx(total / n, abs=1e-3)
    assert "numerator" not in values("slope_mean", "13")[f"area-{key}"]
    assert values("slope_flat_share", "13")[f"area-{key}"]["value"] == pytest.approx(
        (n - at_least[th.index(3)]) / n * 100, abs=1e-3)
    rows = values("slope_steep_share", "13")
    assert rows[f"area-{key}"]["value"] == pytest.approx(at_least[th.index(15)] / n * 100, abs=1e-3)
    assert rows["area-13499001001"]["status"] == "not_applicable"     # 海だけ（点がない）
    assert rows["area-13499001002"]["status"] == "withheld"           # 点が20未満
    # 市区町村は中の町丁・字等の点の数の合計（値を出さない小さな地域の点も入る）。都道府県は市区町村の合計
    stats = {k: fixture.slope_stats(k, t) for k, t in towns.items()}
    munis = values("slope_steep_share", "municipalities")
    city = [v for k, v in stats.items() if k.startswith("13499")]
    assert munis["muni-13499"]["value"] == pytest.approx(
        sum(v[2][th.index(15)] for v in city) / sum(v[0] for v in city) * 100, abs=1e-3)
    pref = [v for k, v in stats.items() if k.startswith("14")]
    assert values("slope_mean", "prefectures")["pref-14"]["value"] == pytest.approx(
        sum(v[1] for v in pref) / sum(v[0] for v in pref), abs=1e-3)
    # 山の多い島は平らな市街地より急な斜面が多い
    assert munis["muni-13499"]["value"] > munis["muni-13199"]["value"]


def test_slope_tiles_and_summary(tmp_path):
    """標高タイルから画素ごとの傾斜（周りの8画素。タイルの端は隣のタイルを使う）と、町丁・字等ごとの集計（#179）。"""
    import io
    import math
    import urllib.error
    import numpy as np
    import shapely
    pil = pytest.importorskip("PIL.Image")
    from tdm.prepare import slope as sl
    from tdm.prepare.elevation import tile_box
    from tdm.prepare.towns import Towns

    zoom, tx, ty = 14, 14550, 6451
    rise = math.tan(math.radians(11)) * float(sl.pixel_meters(zoom, ty).mean())   # 東へ11度で上がる斜面

    def png(dx: int, dy: int) -> bytes:
        _, c = np.mgrid[0:256, 0:256]
        x = np.round((100 + (dx * 256 + c) * rise) * 100).astype(np.int64)
        rgb = np.stack([x >> 16, (x >> 8) & 255, x & 255], axis=-1).astype(np.uint8)
        buf = io.BytesIO()
        pil.fromarray(rgb, "RGB").save(buf, "PNG")
        return buf.getvalue()
    pngs = {(tx + dx, ty + dy): png(dx, dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1)}

    west, south, east, north = tile_box(zoom, tx, ty)
    mid = (west + east) / 2
    geoms = [shapely.box(west, south, mid, north), shapely.box(mid, south, east, north),
             shapely.box(east + 1, south, east + 2, north)]   # タイルのない（海の）地域
    towns = Towns("13", ["W", "E", "S"], geoms, shapely.STRtree(geoms))
    thresholds = [3, 10, 12, 30]
    url = "https://example.invalid/{z}/{x}/{y}.png"

    def getter(missing=()):
        def get(u):
            x, y = (int(v) for v in u.removesuffix(".png").split("/")[-2:])
            if (x, y) in pngs and (x, y) not in missing:
                return pngs[(x, y)]
            raise urllib.error.HTTPError(u, 404, "Not Found", None, None)
        return get

    rows = {r[0]: r[1:] for r in sl.summarize(towns, url, zoom, thresholds, tmp_path / "a", getter(), workers=4)}
    half = 128 * 256
    assert rows["W"][0] == half and rows["E"][0] == half
    assert rows["E"][1] == pytest.approx(11 * half, rel=1e-3)          # タイルの端の画素も11度
    assert rows["E"][2:] == [half, half, 0, 0]                          # 3度以上・10度以上・12度以上・30度以上
    assert rows["S"] == [0, "", "", "", "", ""]
    # 東のタイルがない（海）と、東の端の列は東隣を同じ高さとして計算するので傾斜がゆるくなる
    east_missing = {(tx + 1, ty + dy) for dy in (-1, 0, 1)}
    rows = {r[0]: r[1:] for r in sl.summarize(towns, url, zoom, thresholds, tmp_path / "b", getter(east_missing),
                                              workers=4)}
    assert rows["E"][2:] == [half, half - 256, 0, 0] and rows["W"][2:] == [half, half, 0, 0]


def test_slope_land_use(built):
    """土地利用別の傾斜（#181）。区分の行だけを使い、平均は合計 ÷ 点の数、割合は点の数から。
    その区分のない地域は値なし、市区町村は min_denominator_municipality で点の少ない値を出さない。
    町丁・字等は区分が地域の5%未満（#182）、建物用地は人口100人未満（#186）でも出さない。"""
    by = {i["id"]: i for i in load(built, "indicators.json")["indicators"]}
    ids = ["slope_building_mean", "slope_building_steep_share", "slope_paddy_mean", "slope_paddy_slope_share",
           "slope_field_mean", "slope_field_steep_share"]
    assert all(by[i]["category"] == "土地" for i in ids)
    assert [p["period"] for p in by["slope_paddy_mean"]["periods"]] == ["2021-04-01"]
    th = fixture.SLOPE_LAND_USE_THRESHOLDS
    from tdm.prepare import load_jobs
    job = load_jobs()["slope_land_use"]
    assert job["thresholds"] == th and job["land_uses"] == fixture.SLOPE_LAND_USES
    towns = {key: t for key, t, _, _ in fixture._fixture_towns()}
    stats = {k: {land: (n, total, at_least) for land, n, total, at_least in fixture.slope_land_use_stats(k, t)}
             for k, t in towns.items()}

    def values(indicator, level):
        return {r["entity_id"]: r for r in load(built, f"values/{indicator}/2021-04-01/{level}.json")["rows"]}
    key = "13499002002"
    n, total, at_least = stats[key]["田"]
    assert values("slope_paddy_mean", "13")[f"area-{key}"]["value"] == pytest.approx(total / n, abs=1e-3)
    assert "numerator" not in values("slope_paddy_mean", "13")[f"area-{key}"]
    assert values("slope_paddy_slope_share", "13")[f"area-{key}"]["value"] == pytest.approx(
        at_least[th.index(2.86)] / n * 100, abs=1e-3)
    n, _, at_least = stats["13499002003"]["建物用地"]
    assert values("slope_building_steep_share", "13")["area-13499002003"]["value"] == pytest.approx(
        at_least[th.index(15)] / n * 100, abs=1e-3)
    building = values("slope_building_mean", "13")
    assert building["area-13499001001"]["status"] == "not_applicable"   # 海だけ（点がない）
    assert building["area-13499001002"]["status"] == "withheld"         # 建物用地の点が150未満
    paddy = values("slope_paddy_mean", "13")
    assert paddy["area-13199001001"]["status"] == "not_applicable"      # 田のない市街地（0 にしない）
    assert paddy["area-13199001001"]["value"] is None
    munis = values("slope_paddy_mean", "municipalities")
    assert munis["muni-13199"]["status"] == "not_applicable" and munis["muni-13199"]["value"] is None
    city = [v["田"] for k, v in stats.items() if k.startswith("13499") and "田" in v]
    assert munis["muni-13499"]["value"] == pytest.approx(sum(v[1] for v in city) / sum(v[0] for v in city), abs=1e-3)
    # 町丁・字等は、その区分が地域のすべての点の5%未満なら出さない（森の多い地域の境目のマスの一部だけを測らない、#182）
    th3 = "area-13499001004"
    assert stats[th3[5:]]["田"][0] >= 150 and stats[th3[5:]]["田"][0] < 0.05 * fixture.slope_stats(th3[5:], 3)[0]
    for ind in ("slope_paddy_mean", "slope_paddy_slope_share"):
        row = values(ind, "13")[th3]
        assert row["status"] == "withheld" and row["value"] is None and "5%未満" in row["note"]
    assert values("slope_building_mean", "13")[th3]["status"] == "derived"   # 建物用地は地域の5%以上
    assert values("slope_paddy_mean", "13")["area-13499001003"]["status"] == "derived"
    # 畑などは町丁・字等では地域の5%未満、市区町村では合計が1,500点未満なので、どちらも出さない
    field = values("slope_field_mean", "municipalities")
    assert field["muni-13299"]["status"] == "withheld"
    assert values("slope_field_mean", "13")["area-13299001001"]["status"] == "withheld"
    assert values("slope_field_mean", "14")["area-14199001001"]["status"] == "derived"
    # 建物用地の2指標は、2020年国勢調査の人口が100人未満か値のない町丁・字等も出さない（人の住んでいない地域、#186）。
    # 田・畑などは人口によらない。市区町村の値には出さない町丁・字等の点も入る
    pop = {r["entity_id"]: r["value"] for r in load(built, "values/population_total/2020-10-01/13.json")["rows"]}
    few, unknown = "area-13499003002", "area-13499002002"
    assert pop[few] < 100 and pop[unknown] is None and stats[few[5:]]["建物用地"][0] >= 150
    for ind in ("slope_building_mean", "slope_building_steep_share"):
        rows = values(ind, "13")
        assert rows[few]["status"] == "withheld" and rows[few]["value"] is None and "100人未満" in rows[few]["note"]
        assert rows[unknown]["status"] == "withheld" and "人口が値なし" in rows[unknown]["note"]
        assert all(r["status"] != "derived" or (pop.get(e) or 0) >= 100 for e, r in rows.items())
    assert values("slope_paddy_mean", "13")[unknown]["status"] == "derived"
    built_munis = values("slope_building_mean", "municipalities")
    city = [v["建物用地"] for k, v in stats.items() if k.startswith("13499") and "建物用地" in v]
    assert built_munis["muni-13499"]["value"] == pytest.approx(
        sum(v[1] for v in city) / sum(v[0] for v in city), abs=1e-3)
    # 都道府県は市区町村の点の合計（田のない市区町村・点の少ない市区町村の点も入る）
    pref = [v["畑など"] for k, v in stats.items() if k.startswith("13") and "畑など" in v]
    assert values("slope_field_mean", "prefectures")["pref-13"]["value"] == pytest.approx(
        sum(v[1] for v in pref) / sum(v[0] for v in pref), abs=1e-3)
    pref = [v["田"] for k, v in stats.items() if k.startswith("13") and "田" in v]
    assert values("slope_paddy_slope_share", "prefectures")["pref-13"]["value"] == pytest.approx(
        sum(v[2][th.index(2.86)] for v in pref) / sum(v[0] for v in pref) * 100, abs=1e-3)
    # 斜面の島の田は平らな郊外の田より急
    assert munis["muni-13499"]["value"] > munis["muni-13299"]["value"]


def test_slope_land_use_classify_and_summary(tmp_path):
    """画素の中心が入る100mのマスの土地利用で傾斜の点を分ける（#181）。マスの外・海・ほかの区分の点は数えない。"""
    import io
    import math
    import urllib.error
    import numpy as np
    import shapely
    pil = pytest.importorskip("PIL.Image")
    from tdm.prepare import land_use as lu
    from tdm.prepare import slope as sl
    from tdm.prepare import slope_land_use as slu
    from tdm.prepare.elevation import pixel_centers, tile_box
    from tdm.prepare.mesh import CELLS, first_mesh_origin
    from tdm.prepare.towns import Towns

    # 区分の判定: 1次メッシュ 5339 の南西の角から数えたマス
    grid = np.zeros((CELLS, CELLS), dtype=np.uint8)
    grid[10, 20] = lu.LAND_USE.index("田") + 1
    grid[10, 21] = lu.LAND_USE.index("森林") + 1
    grid[11, 20] = lu.SEA
    classify = slu.classifier({"5339": grid}, ["建物用地", "田"])
    row0, col0 = first_mesh_origin("5339")
    lat = np.array([(row0 + 10.5) / 1200, (row0 + 10.5) / 1200, (row0 + 11.5) / 1200, (row0 + 10.5) / 1200,
                    (row0 + 10.5) / 1200])
    lon = 100 + np.array([col0 + 20.5, col0 + 21.5, col0 + 20.5, col0 + 900.5, col0 + 20.99]) / 800
    assert classify(lon, lat).tolist() == [2, 0, 0, 0, 2]   # 田・森林（数えない）・海・メッシュなし・田

    # 集計: 東へ11度で上がる斜面のタイルの西半分を建物用地、東半分を田とする
    zoom, tx, ty = 14, 14550, 6451
    rise = math.tan(math.radians(11)) * float(sl.pixel_meters(zoom, ty).mean())

    def png(dx: int) -> bytes:
        _, c = np.mgrid[0:256, 0:256]
        x = np.round((100 + (dx * 256 + c) * rise) * 100).astype(np.int64)
        rgb = np.stack([x >> 16, (x >> 8) & 255, x & 255], axis=-1).astype(np.uint8)
        buf = io.BytesIO()
        pil.fromarray(rgb, "RGB").save(buf, "PNG")
        return buf.getvalue()
    pngs = {(tx + dx, ty + dy): png(dx) for dx in (-1, 0, 1) for dy in (-1, 0, 1)}

    def get(u):
        x, y = (int(v) for v in u.removesuffix(".png").split("/")[-2:])
        if (x, y) in pngs:
            return pngs[(x, y)]
        raise urllib.error.HTTPError(u, 404, "Not Found", None, None)
    west, south, east, north = tile_box(zoom, tx, ty)
    mid = (west + east) / 2
    lons, _ = pixel_centers(zoom, tx, ty)

    def by_half(lon, lat):
        return np.where(lon < mid, 1, 2)
    geoms = [shapely.box(west, south, east, north), shapely.box(east + 1, south, east + 2, north)]
    towns = Towns("13", ["A", "S"], geoms, shapely.STRtree(geoms))
    rows = slu.summarize(towns, "https://example.invalid/{z}/{x}/{y}.png", zoom, [3, 12], tmp_path, by_half,
                         ["建物用地", "田"], get, workers=4)
    half = 128 * 256
    assert [r[:3] for r in rows] == [["A", "建物用地", half], ["A", "田", half]]   # 点のない地域（S）は書かない
    assert rows[1][3] == pytest.approx(11 * half, rel=1e-3) and rows[1][4:] == [half, 0]
    assert int((lons < mid).sum()) == half


def test_fetch_skips_optional_source_not_yet_released(tmp_path):
    """まだ Release に置いていない集計（optional = true）は 404 なら飛ばす。ほかのエラーや、optional でない出典は止める。"""
    import urllib.error
    from tdm.fetch import fetch_source

    def missing(u):
        raise urllib.error.HTTPError(u, 404, "Not Found", None, None)

    def refuse(u):
        raise urllib.error.HTTPError(u, 403, "Forbidden", None, None)
    cfg = {"url": "https://example.invalid/page", "download_url": "https://example.invalid/a-v1.csv.gz",
           "optional": True}
    assert fetch_source("k", cfg, tmp_path / "a", downloader=missing) == []
    with pytest.raises(OSError):
        fetch_source("k", cfg, tmp_path / "b", downloader=refuse)
    with pytest.raises(OSError):
        fetch_source("k", {**cfg, "optional": False}, tmp_path / "c", downloader=missing)


def test_farmland_and_vegetation(built):
    """農地の区画（筆ポリゴン）・植生（現存植生図2024）の町丁・字等ごとの面積（#124）。"""
    by = {i["id"]: i for i in load(built, "indicators.json")["indicators"]}
    paddy, parcel, natural = by["farmland_paddy_share"], by["farmland_parcel_area"], by["vegetation_natural_forest_share"]
    assert [(p["period"], p["label"]) for p in paddy["periods"]] == [("2026-04-01", "2026年度公開")]
    assert [(p["period"], p["label"]) for p in natural["periods"]] == [("2024-04-01", "現存植生図2024")]
    assert paddy["category"] == natural["category"] == "土地" and parcel["unit"] == "㎡"
    towns = {key: t for key, t, _, _ in fixture._fixture_towns()}
    key_of = {(k[:5], t): k for k, t in towns.items()}

    # 田の区画の割合 = 田の面積 ÷ 町丁・字等の面積。分子・分母は書き出さない
    rows = {r["entity_id"]: r for r in load(built, "values/farmland_paddy_share/2026-04-01/13.json")["rows"]}
    first = rows[f"area-{key_of[('13299', 0)]}"]
    assert first["value"] == pytest.approx(8 / 40 * 100, abs=1e-3) and "numerator" not in first
    assert rows[f"area-{key_of[('13299', 4)]}"]["status"] == "withheld"    # 面積が5ha未満
    over = rows[f"area-{key_of[('13299', 6)]}"]                            # 区画の面積が地域の面積を超える
    assert over["status"] == "withheld" and over["value"] is None
    assert rows[f"area-{key_of[('13199', 0)]}"]["value"] == 0              # 田のない市街地は 0（値なしではない）
    # 市区町村・都道府県は面積の合計から（値を出さない町丁・字等の分も入れる）
    munis = {r["entity_id"]: r for r in load(built, "values/farmland_paddy_share/2026-04-01/municipalities.json")["rows"]}
    rows13299 = [fixture.farmland_areas(k, t) for k, t in towns.items() if k.startswith("13299")]
    assert munis["muni-13299"]["value"] == pytest.approx(
        sum(r[0] for r in rows13299) / sum(r[4] for r in rows13299) * 100, abs=1e-3)
    prefs = {r["entity_id"]: r for r in load(built, "values/farmland_paddy_share/2026-04-01/prefectures.json")["rows"]}
    rows13 = [fixture.farmland_areas(k, t) for k, t in towns.items() if k.startswith("13")]
    assert prefs["pref-13"]["value"] == pytest.approx(sum(r[0] for r in rows13) / sum(r[4] for r in rows13) * 100, abs=1e-3)

    # 1区画の平均面積（㎡）= 田・畑の面積 ÷ 区画の数。区画が5つ未満は非表示、区画がなければ算出しない
    rows = {r["entity_id"]: r for r in load(built, "values/farmland_parcel_area/2026-04-01/13.json")["rows"]}
    t3 = fixture.farmland_areas(key_of[("13299", 3)], 3)
    assert rows[f"area-{key_of[('13299', 3)]}"]["value"] == pytest.approx((t3[0] + t3[1]) / (t3[2] + t3[3]) * 1e4, abs=1e-2)
    assert rows[f"area-{key_of[('13199', 0)]}"]["status"] == "withheld"
    assert rows[f"area-{key_of[('13499', 0)]}"]["status"] == "not_applicable"
    prefs = {r["entity_id"]: r for r in load(built, "values/farmland_parcel_area/2026-04-01/prefectures.json")["rows"]}
    rows14 = [fixture.farmland_areas(k, t) for k, t in towns.items() if k.startswith("14")]
    assert prefs["pref-14"]["value"] == pytest.approx(
        sum(r[0] + r[1] for r in rows14) / sum(r[2] + r[3] for r in rows14) * 1e4, abs=1e-2)

    # 植生: 分母は植生図のある面積。植生図のない範囲が5%を超える地域は値なし（0 にしない）
    rows = {r["entity_id"]: r for r in
            load(built, "values/vegetation_natural_forest_share/2024-04-01/13.json")["rows"]}
    v = fixture.vegetation_areas(key_of[("13199", 0)], 0)
    assert rows[f"area-{key_of[('13199', 0)]}"]["value"] == pytest.approx(v[0] / sum(v[:-1]) * 100, abs=1e-3)
    assert rows[f"area-{key_of[('13299', 3)]}"]["status"] == "missing"
    assert rows[f"area-{key_of[('13499', 0)]}"]["status"] == "missing"
    assert rows[f"area-{key_of[('13499', 1)]}"]["status"] == "withheld"
    bamboo = {r["entity_id"]: r for r in
              load(built, "values/vegetation_bamboo_share/2024-04-01/municipalities.json")["rows"]}
    vs = [fixture.vegetation_areas(k, t) for k, t in towns.items() if k.startswith("14199")]
    assert bamboo["muni-14199"]["value"] == pytest.approx(sum(x[3] for x in vs) / sum(sum(x[:-1]) for x in vs) * 100,
                                                          abs=1e-3)
    assert by["vegetation_bamboo_share"]["prefectures"] == ["13", "14"]


def test_farmland_service_paging_and_area(tmp_path, monkeypatch):
    """筆ポリゴンのサービス: 都道府県の OBJECTID の範囲の二分探索、OBJECTID 順の読み出し、面積の換算、重心での集計。"""
    import json as js
    import math
    import urllib.parse
    import numpy as np
    import shapely
    from tdm.prepare import farmland
    from tdm.prepare.towns import Towns

    # OBJECTID 1〜30（7・8 は欠番）。市区町村コードの順に並ぶ: 1〜10 は北海道、11〜24 は東京都、25〜30 は神奈川県
    recs = []
    for oid in [i for i in range(1, 31) if i not in (7, 8)]:
        code = "011011" if oid <= 10 else "131016" if oid <= 24 else "141011"
        lat = 35.0 + (oid % 4) * 0.001
        recs.append({"OBJECTID": oid, "local_government_cd": code, "land_type": 100 if oid % 3 else 200,
                     "point_lng": 139.0005 + (oid % 2) * 0.001, "point_lat": lat, "SHAPE__Area": 1000.0 * oid})
    calls = []

    def service(url):
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
        calls.append(q)
        where = q["where"]
        rows = recs
        for part in where.split(" AND "):
            if part.startswith("OBJECTID>="):
                rows = [r for r in rows if r["OBJECTID"] >= int(part[10:])]
            elif part.startswith("OBJECTID>"):
                rows = [r for r in rows if r["OBJECTID"] > int(part[9:])]
            elif part.startswith("OBJECTID<"):
                rows = [r for r in rows if r["OBJECTID"] < int(part[9:])]
        rows = sorted(rows, key=lambda r: r["OBJECTID"], reverse=q.get("orderByFields", "").endswith("DESC"))
        n = int(q.get("resultRecordCount", 1000))
        fields = q["outFields"].split(",")
        return js.dumps({"features": [{"attributes": {f: r[f] for f in fields}} for r in rows[:n]],
                         "exceededTransferLimit": len(rows) > n}).encode()

    last = farmland._last_id("svc", service)
    assert last == 30
    assert farmland.pref_range("svc", "13", last, service) == (11, 25)
    assert farmland.pref_range("svc", "14", last, service) == (25, 31)
    monkeypatch.setattr(farmland, "PAGE", 4)
    calls.clear()
    got = farmland.fetch_parcels("svc", tmp_path, 11, 25, service)
    assert len(got["kind"]) == 14 and len(calls) == 4                    # 4件ずつ OBJECTID の順に読む
    lat = 35.0 + (11 % 4) * 0.001
    assert got["area"][0] == pytest.approx(11000.0 * math.cos(math.radians(lat)) ** 2)   # メルカトルの面積 → 地表
    calls.clear()
    again = farmland.fetch_parcels("svc", tmp_path, 11, 25, service)    # 取得したものは work から読む
    assert not calls and np.array_equal(again["area"], got["area"])

    # 重心が入る町丁・字等に数える。どこにも入らない区画は数えない
    geoms = [shapely.box(139.0, 34.99, 139.001, 35.01), shapely.box(139.001, 34.99, 139.002, 35.01)]
    towns = Towns("13", ["A", "B"], geoms, shapely.STRtree(geoms), [50000.0, 70000.0])
    parcels = {k: np.append(v, v[:1]) for k, v in got.items()}
    parcels["lon"][-1] = 140.0                                           # 町丁・字等の外
    rows, counted = farmland.count_towns(towns, parcels, 2026)
    assert counted == 14
    a = [r for r in recs if 11 <= r["OBJECTID"] <= 24 and r["OBJECTID"] % 2 == 0]   # 経度 139.0005（A）
    area = lambda r: r["SHAPE__Area"] * math.cos(math.radians(r["point_lat"])) ** 2   # noqa: E731
    assert rows[0][:2] == ["A", 2026] and rows[0][6] == 5.0
    assert rows[0][2] == pytest.approx(sum(area(r) for r in a if r["land_type"] == 100) / 1e4, abs=1e-3)
    assert rows[0][4] == sum(1 for r in a if r["land_type"] == 100)
    assert rows[0][5] == sum(1 for r in a if r["land_type"] == 200)


def _gpkg(path, table: str, features: list[tuple]) -> None:
    """GeoPackage（面・植生自然度・凡例コードと R-tree の索引だけ）。features は (図形, 植生自然度, 凡例コード)。"""
    import sqlite3
    import struct
    import shapely
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE gpkg_geometry_columns (table_name TEXT, column_name TEXT, geometry_type_name TEXT,"
                " srs_id INTEGER, z INTEGER, m INTEGER)")
    con.execute("INSERT INTO gpkg_geometry_columns VALUES (?, 'geom', 'POLYGON', 6668, 0, 0)", (table,))
    con.execute(f'CREATE TABLE "{table}" (fid INTEGER PRIMARY KEY AUTOINCREMENT, geom BLOB, '
                '"植生自然度" TEXT, "凡例コード" TEXT)')
    con.execute(f'CREATE VIRTUAL TABLE "rtree_{table}_geom" USING rtree(id, minx, maxx, miny, maxy)')
    for g, nat, legend in features:
        x0, y0, x1, y1 = g.bounds
        # ヘッダー: GP・版・フラグ（リトルエンディアン、範囲 minx/maxx/miny/maxy つき）・SRS・範囲
        blob = b"GP" + bytes([0, 0b011]) + struct.pack("<i4d", 6668, x0, x1, y0, y1) + shapely.to_wkb(g)
        fid = con.execute(f'INSERT INTO "{table}" (geom, "植生自然度", "凡例コード") VALUES (?, ?, ?)',
                          (blob, nat, legend)).lastrowid
        con.execute(f'INSERT INTO "rtree_{table}_geom" VALUES (?, ?, ?, ?, ?)', (fid, x0, x1, y0, y1))
    con.commit()
    con.close()


def test_vegetation_overlay(tmp_path):
    """植生図の面と町丁・字等の形の重なりの面積を区分ごとに足す。植生図のない部分は範囲外（#124）。"""
    import numpy as np
    import shapely
    from tdm.prepare import vegetation as veg
    from tdm.prepare.towns import Towns

    assert veg.category("9", "350601") == 0 and veg.category("8", "400100") == 1 and veg.category("7", "") == 1
    assert veg.category("6", "540100") == 2 and veg.category("3", "550000") == 3
    assert veg.category("6", "440000") == veg.OTHER and veg.category("99", "580600") == veg.OTHER
    # 1度あたりの面積: 緯度35度で南北約110.9km × 東西約91.3km
    assert veg.m2_per_deg2(np.array([35.0]))[0] == pytest.approx(110_946 * 91_288, rel=1e-3)

    d = 0.01
    a = shapely.box(139.0, 35.0, 139.0 + d, 35.0 + d)          # 町丁・字等 A（左）と B（右）
    b = shapely.box(139.0 + d, 35.0, 139.0 + 2 * d, 35.0 + d)
    towns = Towns("13", ["A", "B"], [a, b], shapely.STRtree([a, b]))
    # 自然林が A の左半分、植林地が A の右半分から B の左半分、竹林は B の右上の4分の1。B の右下は植生図がない
    _gpkg(tmp_path / "bk1.gpkg", "veg2024bk1", [
        (shapely.box(139.0, 35.0, 139.0 + d / 2, 35.0 + d), "9", "350601"),
        (shapely.box(139.0 + d / 2, 35.0, 139.0 + 1.5 * d, 35.0 + d), "6", "540100"),
    ])
    _gpkg(tmp_path / "bk2.gpkg", "veg2024bk2", [
        (shapely.box(139.0 + 1.5 * d, 35.0 + d / 2, 139.0 + 2 * d, 35.0 + d), "3", "550000"),
        (shapely.box(140.0, 36.0, 140.1, 36.1), "9", "350601"),   # 遠くの面は読まない
    ])
    geoms, cats = veg.read_polygons(tmp_path / "bk2.gpkg", [towns.bounds])
    assert len(geoms) == 1 and cats.tolist() == [3]
    rows = {r[0]: r[1:] for r in veg.summarize(towns, [tmp_path / "bk1.gpkg", tmp_path / "bk2.gpkg"], 2024)}
    cell = d * d * veg.m2_per_deg2(np.array([35.0 + d / 2]))[0] / 1e4   # 町丁・字等1つの面積（ha）
    assert rows["A"][0] == 2024
    assert rows["A"][1] == pytest.approx(cell / 2, rel=1e-3) and rows["A"][3] == pytest.approx(cell / 2, rel=1e-3)
    assert rows["A"][6] == pytest.approx(0, abs=1e-3)
    assert rows["B"][3] == pytest.approx(cell / 2, rel=1e-3) and rows["B"][4] == pytest.approx(cell / 4, rel=1e-3)
    assert rows["B"][6] == pytest.approx(cell / 4, rel=1e-3)          # 植生図の範囲外


def test_childcare(built):
    from tdm.ingest.tokyo_childcare import read_table
    by = {i["id"]: i for i in load(built, "indicators.json")["indicators"]}
    waiting = by["waiting_children"]
    # 2026年の発表から2026年、2023年の発表から2023年と前年の2022年（見本では2024・2025年の発表はない）
    assert [p["period"] for p in waiting["periods"]] == ["2022-04-01", "2023-04-01", "2026-04-01"]
    t26 = read_table(next((built.raw / "tokyo_childcare_2026").glob("*.xlsx")))
    t23 = read_table(next((built.raw / "tokyo_childcare_2023").glob("*.xlsx")))
    assert sorted(t26) == [2025, 2026] and sorted(t23) == [2022, 2023]   # 日付のセルと「令和5年」の文字列
    name = fixture.MUNICIPALITIES[0][1]

    def muni(indicator, period):
        rows = load(built, f"values/{indicator}/{period}/municipalities.json")["rows"]
        return {r["entity_id"]: r for r in rows}["muni-13199"]

    assert muni("waiting_children", "2026-04-01")["value"] == t26[2026][name]["waiting"]
    assert muni("waiting_children", "2022-04-01")["value"] == t23[2022][name]["waiting"]
    rate = muni("childcare_usage_rate", "2023-04-01")
    assert rate["numerator"] == t23[2023][name]["users"] and rate["denominator"] == t23[2023][name]["children"]


def test_street_trees(built):
    from tdm.ingest.tokyo_street_trees import read_trees
    trees = read_trees(built.raw / "tokyo_street_trees_ku" / "tokyo_gairoju.csv")
    assert len(trees) == 300                    # 位置のない木は数えない
    areas = {r["entity_id"]: r for r in load(built, "values/street_trees/2026-04-01/13199.json")["rows"]}
    munis = {r["entity_id"]: r for r in load(built, "values/street_trees/2026-04-01/municipalities.json")["rows"]}
    assert munis["muni-13199"]["value"] == 300 and sum(r["value"] for r in areas.values()) == 300
    assert any(r["value"] == 0 and r["status"] == "observed" for r in areas.values())   # 都道のない町丁目は0本
    assert munis["muni-13299"]["value"] == 0
    assert munis["muni-13499"]["value"] is None and munis["muni-13499"]["status"] == "missing"   # 島しょは対象外
    ginkgo = {r["entity_id"]: r for r in load(built, "values/street_trees_ginkgo/2026-04-01/municipalities.json")["rows"]}
    assert ginkgo["muni-13199"]["value"] == sum(1 for t in trees if t[0] == "イチョウ")
    cherry = {r["entity_id"]: r for r in load(built, "values/street_trees_cherry/2026-04-01/municipalities.json")["rows"]}
    assert cherry["muni-13199"]["value"] == sum(1 for t in trees if t[0] == "ソメイヨシノ")
    assert munis["muni-13199"]["note"].startswith("最も多い樹種: ")
    kinds = {r["entity_id"]: r for r in load(built, "values/street_tree_species/2026-04-01/municipalities.json")["rows"]}
    assert kinds["muni-13199"]["value"] == len({t[0] for t in trees})
    # 東京都のほかの道府県の地域は0本にしない（値を出さず、指標の対象も東京都だけ）
    assert not any(e.startswith("muni-14") for e in munis)
    by = {i["id"]: i for i in load(built, "indicators.json")["indicators"]}
    assert by["street_trees"]["prefectures"] == ["13"]


def test_traffic_accidents(built):
    from tdm.ingest.npa_traffic import dms_to_degrees, read_accidents
    assert abs(dms_to_degrees("354115168", 2) - (35 + 41 / 60 + 15.168 / 3600)) < 1e-9
    assert dms_to_degrees("0000000000", 3) is None
    by = {i["id"]: i for i in load(built, "indicators.json")["indicators"]}
    total = by["traffic_accidents"]
    assert total["family"] == "traffic" and total["facets"] == {"type": "総数", "basis": "件数"}
    periods = [p["period"] for p in total["periods"]]
    assert periods == ["2021-01-01", "2022-01-01", "2023-01-01", "2024-01-01", "2025-01-01", "2021-2025"]
    rows = read_accidents(next((built.raw / "npa_traffic_2025").glob("*.csv")))
    assert all(r["都道府県コード"] == "30" for r in rows)   # 他の道府県の行は除く（既定は東京都だけ）
    assert {r["都道府県コード"] for r in read_accidents(
        next((built.raw / "npa_traffic_2025").glob("*.csv")), prefs=["13", "14"])} == {"30", "45"}
    located = [r for r in rows if r["地点　緯度（北緯）"].strip("0")]
    munis = {r["entity_id"]: r for r in load(
        built, "values/traffic_accidents/2025-01-01/municipalities.json")["rows"]}
    assert munis["muni-13199"]["value"] + munis["muni-13299"]["value"] == len(located)
    areas = {r["entity_id"]: r for r in load(built, "values/traffic_accidents/2025-01-01/13199.json")["rows"]}
    assert sum(r["value"] for r in areas.values()) == munis["muni-13199"]["value"]
    assert any(r["value"] == 0 and r["status"] == "observed" for r in areas.values())   # 事故のない町丁目は0件
    assert munis["muni-14199"]["value"] == 1   # 神奈川県警の事故は神奈川県の地域に数える
    ped = {r["entity_id"]: r for r in load(
        built, "values/traffic_accidents_pedestrian/2025-01-01/municipalities.json")["rows"]}
    assert ped["muni-13199"]["value"] == sum(
        1 for r in located if r["市区町村コード"] == "199" and r["事故類型"] == "01")
    five = {r["entity_id"]: r for r in load(
        built, "values/traffic_accidents/2021-2025/municipalities.json")["rows"]}
    yearly = [{r["entity_id"]: r for r in load(
        built, f"values/traffic_accidents/{y}-01-01/municipalities.json")["rows"]} for y in range(2021, 2026)]
    assert five["muni-13199"]["value"] == sum(y["muni-13199"]["value"] for y in yearly)
    # 住民100人当たり・昼間人口100人当たり（犯罪と同じ組み立て、#46）
    # 種別ごとに別の組（指標の一覧で4つから選ぶ。#105）。組の中は件数・住民100人当たり・昼間人口100人当たり
    for family, name in (("traffic", "交通事故の件数"), ("traffic_pedestrian", "歩行者が関係する交通事故の件数"),
                         ("traffic_bicycle", "自転車が関係する交通事故の件数"), ("traffic_fatal", "死亡事故の件数")):
        members = [i for i in by.values() if i.get("family") == family]
        assert len(members) == 3 and len({m["facets"]["type"] for m in members}) == 1
        assert members[0]["name"] == name and all(m["name"].startswith(name) for m in members)
    assert by["traffic_accidents_bicycle_per_100_daytime"]["facets"] == {"type": "自転車が関係", "basis": "昼間人口100人あたり"}
    pop = {r["entity_id"]: r for r in load(built, "values/population_total/2020-10-01/municipalities.json")["rows"]}
    res = {r["entity_id"]: r for r in load(
        built, "values/traffic_accidents_per_100_residents/2021-2025/municipalities.json")["rows"]}
    m = "muni-13199"
    assert res[m]["numerator"] == five[m]["value"] and res[m]["denominator"] == pop[m]["value"]
    assert abs(res[m]["value"] - five[m]["value"] / pop[m]["value"] * 100) < 0.01
    day = load(built, "values/traffic_accidents_per_100_daytime/2025-01-01/municipalities.json")["rows"]
    assert day and all(r["entity_id"].startswith("muni-") for r in day)


def test_fetch_keep_rows():
    from tdm.fetch import keep_rows
    data = "都道府県コード,値\n30,1\n01,2\n30,3\n".encode("cp932")
    assert keep_rows(data, "都道府県コード", "30").decode("cp932") == "都道府県コード,値\n30,1\n30,3\n"


def test_fetch_keeps_xlsx_as_one_file(tmp_path):
    import io, zipfile
    from tdm.fetch import fetch_source
    from tdm.xlsx import read_sheet, write_sheet
    book = tmp_path / "src.xlsx"
    write_sheet(book, [["団体コード", "値"], ["131016", 1]])
    files = fetch_source("t", {"download_url": "https://example.jp/x/J51-25-b.xlsx"}, tmp_path / "out",
                         downloader=lambda url: book.read_bytes())
    assert [f.name for f in files] == ["J51-25-b.xlsx"] and read_sheet(files[0])[1] == ["131016", 1.0]
    # 普通の ZIP は展開する
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("a.csv", "x\n")
    files = fetch_source("z", {"download_url": "https://example.jp/a.zip"}, tmp_path / "zip",
                         downloader=lambda url: buf.getvalue())
    assert [f.name for f in files] == ["a.csv"]


def test_xlsx_ignores_furigana(tmp_path):
    import zipfile
    from tdm.xlsx import read_sheet, write_sheet
    plain = tmp_path / "a.xlsx"
    write_sheet(plain, [["x", 1]])
    assert read_sheet(plain) == [["x", 1.0]]
    # 日本語の Excel は共有文字列にふりがな（rPh）を一緒に保存する。読みの文字は含めない
    m = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    shared = (f'<sst xmlns="{m}"><si><t>団体コード</t><rPh sb="0" eb="2"><t>ダンタイ</t></rPh></si>'
              f'<si><r><t>表</t></r><r><rPr><b/></rPr><t>側</t></r></si></sst>')
    sheet = (f'<worksheet xmlns="{m}"><sheetData><row r="1"><c r="A1" t="s"><v>0</v></c>'
             f'<c r="C1" t="s"><v>1</v></c></row></sheetData></worksheet>')
    book = tmp_path / "b.xlsx"
    with zipfile.ZipFile(plain) as zi, zipfile.ZipFile(book, "w") as zo:
        for name in zi.namelist():
            zo.writestr(name, sheet if name.endswith("sheet1.xml") else zi.read(name))
        zo.writestr("xl/sharedStrings.xml", shared)
    assert read_sheet(book) == [["団体コード", None, "表側"]]


def test_land_prices(built):
    lp = load(built, "places/land_price.json")
    labels = [p["period"] for p in lp["periods"]]
    assert labels[0] == "1983-01-01" and labels[-1] == "2026-01-01" and len(labels) == 44
    by = {p["name"]: p for p in lp["points"]}
    # 番号は市区町村名・用途・連番（住宅地は用途の数字なし）
    assert set(by) == {"サンプル-1", "サンプル-2", "サンプル5-1", "ためし-1", "ためし9-1", "みほん中-1"}  # 神奈川県は別ファイル
    assert by["みほん中-1"]["municipality_id"] == "muni-14199"
    assert by["サンプル5-1"]["use_label"] == "商業地" and by["ためし9-1"]["use_label"] == "工業地"
    assert by["サンプル-1"]["municipality_id"] == "muni-13199" and by["サンプル-1"]["coord"] == [139.705, 35.665]
    # 標準地でなかった年（元データの 0）は値なし。0円にしない
    late = by["サンプル-2"]["values"]
    assert late[:2008 - 1983] == [None] * (2008 - 1983) and all(v and v > 0 for v in late[2008 - 1983:])
    assert all(v is None or v > 0 for p in lp["points"] for v in p["values"])
    assert by["サンプル-1"]["residential_address"] is None   # 「_」は記載なし
    assert any(s.startswith("mlit_l01_2026@") for s in lp["source_ids"])
    assert "land_price" not in {i["id"] for i in load(built, "indicators.json")["indicators"]}


def test_land_price_point_with_new_ward_code_is_located_by_position(tmp_path):
    # 区を再編した市（浜松市中央区 22138 など）の地点は、コードが地図にないので位置から地図の区を決める
    import json as _json
    from shapely.geometry import box, mapping
    from tdm.ingest import mlit_landprice
    conn = connect(":memory:")
    init_schema(conn)
    conn.execute("PRAGMA foreign_keys = OFF")
    shapes = {"muni-22131": box(137.70, 34.69, 137.75, 34.73), "muni-22132": box(137.75, 34.69, 137.80, 34.73)}
    for eid, g in shapes.items():
        conn.execute("INSERT INTO entities (entity_id, entity_type, name) VALUES (?, 'municipality', ?)", (eid, eid))
        conn.execute("INSERT INTO boundaries VALUES (?, 'v', ?, '2020-10-01', 's', ?, NULL, NULL, ?, ?, ?, ?)",
                     (f"v:{eid}", eid, _json.dumps(mapping(g)), *g.bounds))
    props = {"L01_001": "22138", "L01_002": "000", "L01_003": 1, "L01_007": 1984, "L01_008": 120000, "L01_009": 0.5,
             "L01_024": "浜松中央", "L01_062": 0, "L01_063": 120000}
    gj = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": props, "geometry": {"type": "Point", "coordinates": [137.77, 34.71]}},
        {"type": "Feature", "properties": {**props, "L01_003": 2},
         "geometry": {"type": "Point", "coordinates": [140.0, 36.0]}},   # どの区にも入らない
        {"type": "Feature", "properties": {**props, "L01_001": "22900", "L01_003": 3},   # 県の林地
         "geometry": {"type": "Point", "coordinates": [137.72, 34.70]}}]}
    path = tmp_path / "L01-26_22.geojson"
    path.write_text(_json.dumps(gj), encoding="utf-8")
    result = mlit_landprice.ingest(conn, path, "s", "land_price", {"definition_version": "1"}, "v")
    assert result["points"] == 1 and result["located_by_point"] == 1 and result["no_municipality"] == 2
    row = conn.execute("SELECT name, parent_id FROM entities WHERE entity_id = 'land-22138-000-001'").fetchone()
    assert (row["name"], row["parent_id"]) == ("浜松中央-1", "muni-22132")
    got = conn.execute("SELECT period_start, value FROM observations WHERE entity_id = 'land-22138-000-001'").fetchall()
    assert [(r["period_start"], r["value"]) for r in got] == [("1984-01-01", 120000)]   # 0 の年は値なし


def test_land_survey_shifted_columns_stop_ingest(tmp_path):
    """都道府県地価調査の欄の並びが版で変わったら（2025年版→2026年版で最寄駅から後ろが1つずれた）、取込を止める（#247）。"""
    import json as _json
    from tdm.ingest import mlit_landprice
    conn = connect(":memory:")
    init_schema(conn)
    # 2025年版の並び: 価格の推移が L02_055（1983年）〜 L02_097（2025年）
    props = {"L02_001": "000", "L02_002": "001", "L02_005": 2025, "L02_006": 300000, "L02_020": "13101",
             "L02_021": "千代田", **{f"L02_{55 + i:03d}": 0 for i in range(43)}, "L02_097": 300000}
    path = tmp_path / "L02-25_13.geojson"
    path.write_text(_json.dumps({"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": props, "geometry": {"type": "Point", "coordinates": [139.74, 35.69]}}]}),
        encoding="utf-8")
    with pytest.raises(ValueError, match="欄の並び"):
        mlit_landprice.ingest(conn, path, "s", "land_survey_price", {"definition_version": "1"})
    # 2026年版の並び（L02_056〜L02_099）で読む。L02_097 は2024年の欄になる
    new = {**props, "L02_005": 2026, "L02_006": 310000, "L02_099": 310000}
    assert mlit_landprice.price_history(new) == {2024: 300000.0, 2026: 310000.0}
    assert mlit_landprice._price_matches(new) and not mlit_landprice._price_matches(props)


def test_estat_file_ids_are_found_by_prefecture_and_table(tmp_path):
    from tdm.fetch import resolve_file_ids
    pages = {
        "": '<li><a href="/stat-search/files?tclass2=000001159850">北海道</a></li>'
            '<li><a href="/stat-search/files?tclass2=000001159886"><span>東京都</span></a></li>',
        "000001159850": '<div>第2表 男女別人口</div><a href="/file-download?statInfId=000032100001&fileKind=1">CSV</a>'
                        '<div>第13表 最終卒業学校</div><a href="/file-download?statInfId=000032100013&fileKind=0">Excel</a>'
                        '<a href="/file-download?statInfId=000032100013&fileKind=1">CSV</a>',
    }

    def downloader(url):
        import re as _re
        m = _re.search(r"tclass2=(\d+)", url)
        page = int(_re.search(r"page=(\d+)", url).group(1))
        return (pages.get(m.group(1) if m else "", "") if page == 1 else "").encode()

    cfg = {"estat_lookup": {"tstat": "1", "tclass1": "2", "table": "第13表"}, "known_ids": {"13": "000032210414"}}
    ids = resolve_file_ids("k", cfg, tmp_path, ["01", "13", "14"], downloader)
    assert ids == {"01": "000032100013", "13": "000032210414"}
    assert json.loads((tmp_path / "_ids.json").read_text(encoding="utf-8")) == ids


def test_estat_file_ids_are_found_in_flat_list(tmp_path):
    """都道府県の分類のリンクがない一覧（全都道府県のファイルが1つの表に並ぶ）からも探せる。"""
    from tdm.fetch import resolve_file_ids
    html = ('<tr><td>第13表 最終卒業学校</td><td>神奈川県</td>'
            '<td><a href="/file-download?statInfId=000032100113&fileKind=1">CSV</a></td></tr>'
            '<tr><td>第2表 男女別人口</td><td>大阪府</td>'
            '<td><a href="/file-download?statInfId=000032100202&fileKind=1">CSV</a></td></tr>'
            '<tr><td>第13表 最終卒業学校</td><td>大阪府</td>'
            '<td><a href="/file-download?statInfId=000032100213&fileKind=0">Excel</a>'
            '<a href="/file-download?statInfId=000032100213&fileKind=1">CSV</a></td></tr>')

    def downloader(url):
        return (html if "page=1&" in url or url.endswith("page=1") else "").encode()

    cfg = {"estat_lookup": {"tstat": "9", "tclass1": "8", "table": "第13表"}}
    ids = resolve_file_ids("k", cfg, tmp_path, ["14", "27"], downloader)
    assert ids == {"14": "000032100113", "27": "000032100213"}


def test_prefecture_values_are_summed_from_municipalities(built):
    """都道府県の値は区市町村の分子・分母（人数などは値）の合計から出し、欠けた区市町村があれば値なし。"""
    areas = load(built, "areas.json")
    assert all(len(p["center"]) == 2 for p in areas["prefectures"])
    gj = load(built, f"boundaries/{areas['boundary_version']}/prefectures.geojson")
    assert sorted(f["properties"]["id"] for f in gj["features"]) == ["pref-13", "pref-14"]
    # 地図が最初に読むファイルなので、座標は全国の区市町村界と同じ小数3桁に丸めてある（#221）
    def numbers(obj):
        if isinstance(obj, list):
            for o in obj:
                yield from numbers(o)
        else:
            yield obj
    for f in gj["features"]:
        assert f["geometry"]["type"] in ("Polygon", "MultiPolygon")
        coords = list(numbers(f["geometry"]["coordinates"]))
        assert coords and all(x == round(x, 3) for x in coords)
    munis = load(built, "values/population_total/2020-10-01/municipalities.json")["rows"]
    prefs = {r["entity_id"]: r for r in load(built, "values/population_total/2020-10-01/prefectures.json")["rows"]}
    tokyo = [r for r in munis if r["entity_id"].startswith("muni-13")]
    if all(r["value"] is not None for r in tokyo):
        assert prefs["pref-13"]["value"] == round(sum(r["value"] for r in tokyo), 2)
    else:
        assert prefs["pref-13"]["value"] is None
    # 2010年の年齢の割合は小地域の表だけ（2015年以降は統計局の不詳補完値の表の都道府県の行。#154）
    share = load(built, "values/aged_65_plus_share/2010-10-01/municipalities.json")["rows"]
    pshare = {r["entity_id"]: r for r in load(built, "values/aged_65_plus_share/2010-10-01/prefectures.json")["rows"]}
    k = [r for r in share if r["entity_id"].startswith("muni-14")]
    assert pshare["pref-14"]["numerator"] == round(sum(r["numerator"] for r in k), 4)
    assert abs(pshare["pref-14"]["value"] - pshare["pref-14"]["numerator"] / pshare["pref-14"]["denominator"] * 100) < 0.01
    # 住民税は区に値のない政令指定都市も含めて、出典の行から都道府県の値を出す
    tax_periods = {i["id"]: i for i in load(built, "indicators.json")["indicators"]}["resident_tax_per_taxpayer"]["periods"]
    tax = {r["entity_id"]: r for r in load(built, f"values/resident_tax_per_taxpayer/{tax_periods[-1]['period']}/prefectures.json")["rows"]}
    assert tax["pref-14"]["value"] is not None


def test_estat_file_ids_are_guessed_and_verified(tmp_path):
    """一覧から探せないときは、分かっている都道府県の番号から推測し、中身（表番号・地域コード）で確かめる。"""
    from tdm.fetch import fetch_source

    def csv_for(table, pref):
        rows = ["1,令和２年国勢調査　小地域集計", f"2,{table}　男女，…－町丁・字等", "3,,",
                "4,市区町村コード,町丁字コード,秘匿処理,秘匿先情報,合算地域,市区町村名,大字・町名,字・丁目名,人口",
                f"5,{pref}101,-,,,,a,,,10"]
        return "\n".join(rows).encode("cp932")

    # 東京都（13）= 100013 から都道府県の順。27 は1つずれていて、推測した番号は別の表（確かめて除く）
    files = {"000000100013": csv_for("第13表", "13"), "000000100014": csv_for("第13表", "14"),
             "000000100027": csv_for("第14表", "27"), "000000100028": csv_for("第13表", "27")}

    def downloader(url):
        import re as _re
        m = _re.search(r"statInfId=(\d+)", url)
        if m:
            if m.group(1) not in files:
                raise OSError("404")
            return files[m.group(1)]
        return b"<html></html>"  # 一覧のページは中身がない

    cfg = {"per_prefecture": True, "estat_lookup": {"tstat": "1", "tclass1": "2", "table": "第13表"},
           "known_ids": {"13": "000000100013"},
           "download_url": "https://example/file-download?statInfId={id}&fileKind=1",
           "download_filename": "h13_{pref}.csv", "files": ["*.csv"]}
    got = fetch_source("k", cfg, tmp_path, downloader, ["13", "14", "27"])
    ids = json.loads((tmp_path / "_ids.json").read_text(encoding="utf-8"))
    assert ids == {"13": "000000100013", "14": "000000100014", "27": "000000100028"}
    assert sorted(p.parent.name for p in got) == ["13", "14", "27"]


def test_estat_file_ids_follow_the_step_between_prefectures(tmp_path):
    """都道府県ごとに表がまとまる並び方（間隔が1でない）でも、広く探して間隔を求める。"""
    from tdm.fetch import fetch_source

    def csv_for(pref):
        return "\n".join(["1,令和２年国勢調査", "2,第2表　男女別人口－町丁・字等", "3,,",
                          "4,市区町村コード,町丁字コード,人口", f"5,{pref}101,-,10"]).encode("cp932")

    files = {f"{100013 + 7 * (p - 13):012d}": csv_for(f"{p:02d}") for p in (13, 14, 27)}

    def downloader(url):
        import re as _re
        m = _re.search(r"statInfId=(\d+)", url)
        if m and m.group(1) in files:
            return files[m.group(1)]
        if m:
            raise OSError("404")
        return b"<html></html>"

    cfg = {"per_prefecture": True, "estat_lookup": {"tstat": "1", "tclass1": "2", "table": "第2表"},
           "known_ids": {"13": "000000100013"}, "files": ["*.csv"],
           "download_url": "https://example/file-download?statInfId={id}&fileKind=1"}
    fetch_source("k", cfg, tmp_path, downloader, ["13", "14", "27", "28"])
    ids = json.loads((tmp_path / "_ids.json").read_text(encoding="utf-8"))
    assert ids == {"13": "000000100013", "14": "000000100020", "27": "000000100111"}
    assert json.loads((tmp_path / "_missing.json").read_text(encoding="utf-8")) == ["28"]

def test_nurseries(built):
    nc = load(built, "places/nursery_capacity.json")
    by = {p["name"]: p for p in nc["points"] if p["capacity_kind"] == "認可定員"}   # 東京都の認可保育所（都の一覧）
    assert set(by) == {"見本ほいくえん", "見本第二保育園", "ためし保育園", "かりの保育所"}
    # 全角の住所・街区から位置を求める。街区がなければ町丁目の代表点
    assert by["見本ほいくえん"]["precision"] == "街区" and by["見本ほいくえん"]["coord"] == [139.705, 35.665]
    assert by["見本ほいくえん"]["values"] == [87, None] and by["見本ほいくえん"]["municipality_id"] == "muni-13199"
    assert by["見本第二保育園"]["precision"] == "町丁目"
    # 見つからない住所は位置なし（区市町村はコードから）
    assert by["ためし保育園"]["coord"] is None and by["ためし保育園"]["municipality_id"] == "muni-13299"
    # 島名から書く住所も区市町村名から後ろで位置を求める
    assert by["かりの保育所"]["coord"] == [139.37, 34.71]
    assert any(s.startswith("tokyo_nurseries_2026@") for s in nc["source_ids"])
    assert "nursery_capacity" not in {i["id"] for i in load(built, "indicators.json")["indicators"]}


def test_furusato(built):
    from tdm.ingest.soumu_furusato import fiscal_year
    assert fiscal_year("令和元年度") == 2019 and fiscal_year("令和７年度") == 2025 and fiscal_year("平成20年度") == 2008
    by = {i["id"]: i for i in load(built, "indicators.json")["indicators"]}
    amount = by["furusato_amount"]
    assert [p["period"] for p in amount["periods"]] == ["2023-04-01", "2024-04-01", "2025-04-01"]
    assert amount["periods"][-1]["label"] == "2025年度" and amount["family"] == "furusato"

    def muni(ind, period):
        return {r["entity_id"]: r for r in load(built, f"values/{ind}/{period}/municipalities.json")["rows"]}
    v = muni("furusato_amount", "2025-04-01")
    assert set(v) == {"muni-13199", "muni-13299", "muni-13499"}   # 都道府県の行・政令指定都市の市の行は区市町村に出さない
    assert muni("furusato_amount", "2023-04-01")["muni-13499"]["value"] is None   # 空欄は 0 にしない
    per = muni("furusato_amount_per_capita", "2025-04-01")["muni-13199"]
    assert abs(per["value"] - per["numerator"] / per["denominator"] * 1e6) < 1
    assert abs(per["numerator"] - v["muni-13199"]["value"]) < 0.01
    assert "furusato_amount_per_capita" in by and "furusato_count" in by

    # 都道府県の値は、都道府県（庁）自身と県内の全市区町村（政令指定都市は市全体の行）の合計
    def pref(ind, period):
        return {r["entity_id"]: r for r in load(built, f"values/{ind}/{period}/prefectures.json")["rows"]}
    p = pref("furusato_amount", "2025-04-01")
    assert abs(p["pref-13"]["value"] - (1.8 + sum(r["value"] for r in v.values()))) < 0.01
    assert abs(p["pref-14"]["value"] - (0.4 + 22.0)) < 0.01   # 政令指定都市の区に値はないが県の合計には入る
    assert pref("furusato_amount", "2023-04-01")["pref-13"]["value"] is None   # 空欄の市町村があれば値なし
    pc = pref("furusato_amount_per_capita", "2025-04-01")["pref-13"]
    # 分母は2025年国勢調査の人口（最新の年度に合わせる。#231）。都道府県は国勢調査の表にある都道府県の人口
    def population(period, level="municipalities"):
        return {r["entity_id"]: r["value"] for r in load(built, f"values/population_total/{period}/{level}.json")["rows"]}
    assert pc["denominator"] == population("2025-10-01", "prefectures")["pref-13"]
    assert abs(pc["numerator"] - p["pref-13"]["value"]) < 0.01
    assert abs(pc["value"] - pc["numerator"] / pc["denominator"] * 1e6) < 1
    assert per["denominator"] == population("2025-10-01")["muni-13199"] != population("2020-10-01")["muni-13199"]
    assert "2025年国勢調査の人口" in by["furusato_amount_per_capita"]["description"]


def test_jhs_progress(built):
    by = {i["id"]: i for i in load(built, "indicators.json")["indicators"]}
    assert by["jhs_progress_private"]["periods"][0]["label"] == "2025年3月卒業"

    def muni(ind):
        return {r["entity_id"]: r for r in load(built, f"values/{ind}/2025-03-31/municipalities.json")["rows"]}
    pri, pub = muni("jhs_progress_private"), muni("jhs_progress_public")
    assert pri["muni-13199"]["value"] == 35.0 and pri["muni-13199"]["numerator"] == 70
    assert pub["muni-13199"]["value"] == 60.0 and muni("jhs_progress_outside")["muni-13199"]["value"] == 1.5
    assert pri["muni-13499"]["value"] is None and pri["muni-13499"]["status"] == "withheld"   # 卒業者10人未満


def test_jhs_progress_sources_have_labels():
    """進路状況調査の出典の時点（3月31日）には、どの指標にも「〇年3月卒業」の名前がある（#247 で2023・2024年を足した）。"""
    from tdm.config import load_sources
    periods = {c["period"] for c in load_sources().values() if c.get("kind") == "tokyo_jhs_progress"}
    assert periods == {"2023-03-31", "2024-03-31", "2025-03-31"}
    for d in load_indicators().values():
        if d.get("source_kind") == "tokyo_jhs_progress":
            assert {p: f"{p[:4]}年3月卒業" for p in periods} == d["period_labels"]


def test_elections(built):
    from tdm.ingest.tokyo_election import read_turnout
    by = {i["id"]: i for i in load(built, "indicators.json")["indicators"]}
    names = {n for _, n, *_ in fixture.MUNICIPALITIES}
    turnout = by["voter_turnout"]
    assert [p["period"] for p in turnout["periods"]] == ["2024-07-07", "2024-10-27", "2025-07-20", "2026-02-08"]
    assert [p["label"] for p in turnout["periods"]] == ["2024年7月 都知事選", "2024年10月 衆院選", "2025年7月 参院選",
                                                        "2026年2月 衆院選"]

    def rows(indicator, period, level="municipalities"):
        path = built.releases / "test" / "values" / indicator / period / f"{level}.json"
        return {r["entity_id"]: r for r in json.loads(path.read_text(encoding="utf-8"))["rows"]} if path.exists() else {}

    # 区市町村の投票率は都選管（小選挙区で分かれる区は「…計」の行を使う）、都道府県は総務省の表
    t = read_turnout(built.raw / "tokyo_election_2024_shugiin_touhyou" / "r6_syuugiin_hirei_touhyou.csv", names)
    assert sorted(t) == sorted(names)
    row = rows("voter_turnout", "2024-10-27")["muni-13199"]
    assert (row["numerator"], row["denominator"]) == t["サンプル区"]
    for period in ("2024-10-27", "2025-07-20", "2026-02-08"):
        prefs = rows("voter_turnout", period, "prefectures")
        for pref in ("13", "14"):
            voters, electorate = fixture.election_turnout(period, pref)
            assert (prefs[f"pref-{pref}"]["numerator"], prefs[f"pref-{pref}"]["denominator"]) == (voters, electorate)
    assert "muni-14199" not in rows("voter_turnout", "2025-07-20")   # 市区町村の投票率は東京都だけ

    def share(period, party, name):
        votes = fixture.election_votes(period, name)
        return votes[fixture.ELECTION_PARTIES[period].index(party)], sum(votes)

    # 令和6年衆院選: 小選挙区で分かれた行（「サンプル区第４区」「…第２６区」）を合計する
    ldp = rows("vote_share_ldp", "2024-10-27")
    num, den = share("2024-10-27", "自由民主党", "サンプル区")
    assert abs(ldp["muni-13199"]["numerator"] - num) < 0.01 and abs(ldp["muni-13199"]["denominator"] - den) < 0.01
    num, den = share("2024-10-27", "自由民主党", "みほん市中区")
    assert abs(ldp["muni-14199"]["value"] - num / den * 100) < 0.01
    # 都道府県の値は都道府県別の表から（市区町村の合計ではない）
    pref = rows("vote_share_ldp", "2024-10-27", "prefectures")["pref-13"]
    votes = fixture.election_prefecture_votes("2024-10-27", "13")
    assert abs(pref["value"] - votes[3] / sum(votes) * 100) < 0.01
    # 表の最後の「合計」の欄を政党の得票数に取り違えない（分母は全政党の合計）
    for period in ["2024-10-27", "2025-07-20", "2026-02-08"]:
        votes = fixture.election_prefecture_votes(period, "14")
        assert abs(rows("vote_share_ldp", period, "prefectures")["pref-14"]["denominator"] - sum(votes)) < 0.01
    # 令和7年参院選: 政党ごとの3列のうち得票総数。空欄の村は値なし（0 にしない）
    sanseito = rows("vote_share_sanseito", "2025-07-20")
    num, den = share("2025-07-20", "参政党", "ためし市")
    assert sanseito["muni-13299"]["numerator"] == num and abs(sanseito["muni-13299"]["denominator"] - den) < 0.01
    assert sanseito["muni-13499"]["value"] is None and "空欄" in sanseito["muni-13499"]["note"]
    assert rows("vote_share_sanseito", "2025-07-20", "prefectures")["pref-14"]["value"] is not None
    # 令和8年衆院選: 区全体の行を使い「…第１」の行は足さない。政令指定都市の市全体の行は使わない
    mirai = rows("vote_share_mirai", "2026-02-08")
    num, den = share("2026-02-08", "チームみらい", "サンプル区")
    assert mirai["muni-13199"]["numerator"] == num and mirai["muni-13199"]["denominator"] == den
    num, den = share("2026-02-08", "チームみらい", "みほん市中区")
    assert mirai["muni-14199"]["numerator"] == num
    ldp = by["vote_share_ldp"]
    assert [p["label"] for p in ldp["periods"]] == ["2024年10月 衆院選（比例）", "2025年7月 参院選（比例）",
                                                    "2026年2月 衆院選（比例）"]
    # 名簿を出していない選挙は値を入れない（参政党は見本の衆院選に出ていない）
    assert [p["period"] for p in by["vote_share_sanseito"]["periods"]] == ["2025-07-20"]
    assert [p["period"] for p in by["vote_share_chudo"]["periods"]] == ["2026-02-08"]
    assert "vote_share_ishin" not in by


def test_soumu_election_names():
    from tdm.ingest.soumu_election import municipality_votes, norm
    names = {norm(n): f"muni-{i}" for i, n in enumerate(["鰺ケ沢町", "檮原町", "茅ヶ崎市", "佐伯市", "大田区"])}
    rows = {norm("鯵ケ沢町"): {"a": 1.0}, norm("梼原町"): {"a": 2.0}, norm("茅ケ崎市"): {"a": 3.0},
            norm("佐伯氏"): {"a": 4.0}, norm("大田区第４区"): {"a": 5.0}, norm("大田区第２６区"): {"a": 6.0}}
    assert municipality_votes(rows, names) == {"muni-0": {"a": 1.0}, "muni-1": {"a": 2.0}, "muni-2": {"a": 3.0},
                                               "muni-3": {"a": 4.0}, "muni-4": {"a": 11.0}}


def test_tokyo_only_sources_skip_same_named_municipalities_in_other_prefectures(tmp_path):
    # 東京都の出典は区市町村名で突き合わせる。府中市は広島県にもあるので、東京都の府中市だけに入れる
    from tdm.ingest import tokyo_election
    conn = connect(":memory:")
    init_schema(conn)
    conn.execute("PRAGMA foreign_keys = OFF")   # 出典の行は省く
    catalog = load_indicators()
    upsert_indicators(conn, catalog)
    for eid in ("muni-13206", "muni-34208"):   # 都道府県の順に取り込むので広島県が後
        conn.execute("INSERT INTO entities (entity_id, entity_type, name) VALUES (?, 'municipality', '府中市')",
                     (eid,))
    path = tmp_path / "touhyou.csv"
    path.write_text("x,\u3000府中市,100,100,200,50,60,110\n", encoding="utf-8-sig")
    result = tokyo_election.ingest(conn, path, "s", catalog,
                                   {"period": "2024-10-27", "layout": "turnout"})
    assert result["unmatched"] == []
    got = conn.execute("SELECT entity_id, value FROM observations WHERE indicator_id = 'voter_turnout'").fetchall()
    assert [(r["entity_id"], round(r["value"], 1)) for r in got] == [("muni-13206", 55.0)]


def test_street_trees_tama_format(tmp_path):
    from tdm.ingest.tokyo_street_trees import read_trees
    p = tmp_path / "tokyo_tama_gairoju.csv"
    p.write_text("name,type,height,perimeter,width,route,route_name,route_nickname,route_type,longitude,latitude\n"
                 "イチョウ,高木,8,76,2,3,世田谷町田線,鶴川街道,主要地方道,139.5909642,35.6334512\n"
                 "ケヤキ,高木,8,76,2,3,世田谷町田線,鶴川街道,主要地方道,,\n", encoding="utf-8-sig")
    assert read_trees(p, "cp932") == [("イチョウ", 139.5909642, 35.6334512)]


def test_traffic_accident_in_enclave_counts_for_its_own_municipality(tmp_path):
    # 区市町村の境界は穴を埋めているので、飛び地を囲む区市町村の形は飛び地にも重なる。
    # 区市町村の件数は町丁目の属する区市町村で数え、町丁目の合計と食い違わないようにする
    import json as _json
    from shapely.geometry import box, mapping
    from tdm.db import connect, init_schema
    from tdm.ingest import npa_traffic
    conn = connect(":memory:")
    init_schema(conn)
    conn.execute("PRAGMA foreign_keys = OFF")   # 出典・指標の行は省く
    outer, inner = box(139.0, 35.0, 139.1, 35.1), box(139.04, 35.04, 139.06, 35.06)
    shapes = {"muni-13101": outer, "muni-13102": inner,
              "area-13101001001": outer.difference(inner), "area-13102001001": inner}
    for eid, g in shapes.items():
        kind = "municipality" if eid.startswith("muni-") else "small_area"
        parent = None if kind == "municipality" else "muni-" + eid[5:10]
        conn.execute("INSERT INTO entities (entity_id, entity_type, name, parent_id) VALUES (?, ?, ?, ?)",
                     (eid, kind, eid, parent))
        conn.execute("INSERT INTO boundaries VALUES (?, 'v', ?, '2020-10-01', 's', ?, NULL, NULL, ?, ?, ?, ?)",
                     (f"v:{eid}", eid, _json.dumps(mapping(g)), *g.bounds))
    csv_path = tmp_path / "honhyo.csv"
    csv_path.write_text("都道府県コード,事故内容,事故類型,当事者種別（当事者A）,当事者種別（当事者B）,"
                        "地点　緯度（北緯）,地点　経度（東経）\n30,2,21,03,03,350300000,1390300000\n",
                        encoding="cp932")
    catalog = {"traffic_accidents": {"source_kind": "npa_traffic", "traffic_filter": "all",
                                     "definition_version": "1"}}
    npa_traffic.ingest(conn, csv_path, "s", catalog, ("2025-01-01", "2025-12-31", "calendar_year"), "v")
    got = dict(conn.execute("SELECT entity_id, value FROM observations").fetchall())
    assert got == {"muni-13101": 0, "muni-13102": 1, "area-13101001001": 0, "area-13102001001": 1}
    # 列名が変わったら0件で書かずに止める
    csv_path.write_text("都道府県コード,事故内容\n30,2\n", encoding="cp932")
    with pytest.raises(ValueError, match="列"):
        npa_traffic.read_accidents(csv_path)


def test_town_total_row_is_not_put_on_unsplit_remainder(tmp_path):
    # 丁目に分かれた町の合計（9桁）を、境界の丁目のない部分（末尾00）に入れると二重に数える
    from tdm.db import connect, init_schema
    from tdm.ingest.estat_small_area import Table, match_rows
    conn = connect(":memory:")
    init_schema(conn)
    conn.execute("PRAGMA foreign_keys = OFF")
    for eid in ("area-13199001001", "area-13199001002", "area-13199001000", "area-13199002000"):
        conn.execute("INSERT INTO entities (entity_id, entity_type, name) VALUES (?, 'small_area', ?)", (eid, eid))
    rows = [{"KEY_CODE": k} for k in ("131990010", "13199001001", "13199001002", "131990020")]
    matched, unmatched = match_rows(conn, Table(["KEY_CODE"], rows))
    assert sorted(e for e, _ in matched) == ["area-13199001001", "area-13199001002", "area-13199002000"]
    assert unmatched == []


def test_inbound_guests(built):
    by = {i["id"]: i for i in load(built, "indicators.json")["indicators"]}
    assert by["inbound_guest_nights"]["periods"][-1]["levels"] == ["prefecture"]

    def pref(ind):
        return {r["entity_id"]: r for r in load(built, f"values/{ind}/2025-01-01/prefectures.json")["rows"]}
    total, foreign = fixture.inbound_values("13")
    nights, share = pref("inbound_guest_nights"), pref("inbound_guest_share")
    assert abs(nights["pref-13"]["value"] - foreign * 0.0001) < 0.01   # 万人泊
    assert abs(share["pref-13"]["value"] - foreign / total * 100) < 0.01
    assert share["pref-13"]["numerator"] == foreign and share["pref-13"]["denominator"] == total
    assert abs(nights["pref-14"]["value"] - fixture.inbound_values("14")[1] * 0.0001) < 0.01   # コードなしの行

    # 延べ宿泊者数・日本人（延べ − 外国人）・県外の割合（県外 ÷（県内 ＋ 県外））
    assert abs(pref("guest_nights")["pref-13"]["value"] - total * 0.0001) < 0.01
    jp = pref("guest_nights_japanese")["pref-13"]
    assert abs(jp["value"] - (total - foreign) * 0.0001) < 0.01 and jp["status"] == "derived"
    inside, outside = fixture.inbound_residence("13")
    out = pref("guest_outside_share")["pref-13"]
    assert abs(out["value"] - outside / (inside + outside) * 100) < 0.01
    assert out["numerator"] == outside and out["denominator"] == inside + outside
    # 宿泊施設タイプ別（第4表）
    fac = fixture.inbound_facilities("13")
    assert abs(pref("guest_nights_ryokan")["pref-13"]["value"] - fac["旅館"] * 0.0001) < 0.01
    assert abs(pref("guest_nights_simple_lodging")["pref-14"]["value"]
               - fixture.inbound_facilities("14")["簡易宿所"] * 0.0001) < 0.01


def test_onsen_tax(built):
    from tdm.ingest.soumu_finance import WARD_NOTE

    def rows(period, level):
        return {r["entity_id"]: r for r in load(built, f"values/onsen_tax/{period}/{level}.json")["rows"]}
    muni = rows("2024-04-01", "municipalities")
    assert muni["muni-13199"]["value"] == 8.0   # 千円 → 百万円
    assert muni["muni-13299"]["value"] == 0.0 and muni["muni-13299"]["status"] == "observed"   # 0円は0
    assert muni["muni-13499"]["value"] == 650.0
    # 政令指定都市は市全体の値だけなので区には入れない
    assert muni["muni-14199"]["value"] is None and muni["muni-14199"]["status"] == "not_applicable"
    assert muni["muni-14199"]["note"] == WARD_NOTE
    pref = rows("2024-04-01", "prefectures")
    assert abs(pref["pref-13"]["value"] - (8000 + 0 + 650000) / 1000) < 1e-9   # 一部事務組合は含めない
    assert pref["pref-14"]["value"] == 12.0
    # 2023年度（団体コードの先頭の0がない形）
    assert rows("2023-04-01", "municipalities")["muni-13499"]["value"] == fixture.tax_collection_value(2023, "13499") / 1000
    # 2025年度（e-Stat に CSV がなく Excel。2つのシートに分かれている）
    muni25 = rows("2025-04-01", "municipalities")
    assert muni25["muni-13499"]["value"] == fixture.tax_collection_value(2025, "13499") / 1000
    assert muni25["muni-13199"]["value"] == fixture.tax_collection_value(2025, "13199") / 1000
    assert muni25["muni-13299"]["value"] == 0.0


def test_gakuryoku(built):
    def pref(ind):
        return {r["entity_id"]: r for r in load(built, f"values/{ind}/2025-04-17/prefectures.json")["rows"]}
    assert pref("gakuryoku_elem_japanese")["pref-13"]["value"] == 70.0
    assert pref("gakuryoku_elem_math")["pref-13"]["value"] == 64.0
    assert pref("gakuryoku_jhs_japanese")["pref-13"]["value"] == 57.0
    assert pref("gakuryoku_jhs_math")["pref-14"]["value"] == 47.0
    by = {i["id"]: i for i in load(built, "indicators.json")["indicators"]}
    assert [p["label"] for p in by["gakuryoku_elem_math"]["periods"]] == ["2025年度（4月実施）", "2026年度（4月実施）"]
    # 令和8年度（中学校のファイル名が m_26r、理科の代わりに英語のシートがある。#155）
    new = {r["entity_id"]: r for r in load(built, "values/gakuryoku_jhs_math/2026-04-23/prefectures.json")["rows"]}
    assert new["pref-13"]["value"] == 51.0 and new["pref-14"]["value"] == 45.0
    assert {r["entity_id"]: r for r in load(
        built, "values/gakuryoku_elem_japanese/2026-04-23/prefectures.json")["rows"]}["pref-13"]["value"] == 68.0


def test_jhs_students(built):
    def rows(ind, level):
        return {r["entity_id"]: r for r in load(built, f"values/{ind}/2025-05-01/{level}.json")["rows"]}
    pri = rows("jhs_students_private", "municipalities")
    assert pri["muni-13199"]["value"] == 40.0 and pri["muni-13199"]["denominator"] == 1000
    assert pri["muni-13499"]["value"] is None and pri["muni-13499"]["status"] == "not_applicable"   # 生徒0人
    # 私立の割合1つにまとめた（公立・国立は出さない。#75）
    ids = {i["id"] for i in load(built, "indicators.json")["indicators"]}
    assert "jhs_students_public" not in ids and "jhs_students_national" not in ids
    # 都道府県の値は「計」の行から（区市町村の分子分母の合計ではない）
    p = rows("jhs_students_private", "prefectures")["pref-13"]
    assert p["denominator"] == 3000


def test_school_municipal(built):
    def rows(ind, period, level):
        return {r["entity_id"]: r for r in load(built, f"values/{ind}/{period}/{level}.json")["rows"]}
    size = rows("elem_class_size", "2025-05-01", "municipalities")
    # 通常の学級（特別支援学級を除く）: (1000 − 20) ÷ (40 − 4)
    assert abs(size["muni-13199"]["value"] - 980 / 36) < 0.001
    assert size["muni-13199"]["numerator"] == 980 and size["muni-13199"]["denominator"] == 36
    assert size["muni-13499"]["value"] is None and size["muni-13499"]["status"] == "not_applicable"   # 学校なし
    special = rows("elem_special_class_share", "2025-05-01", "municipalities")
    assert special["muni-13299"]["value"] == 2.0
    # 都道府県は「計」の行（区市町村の合計と同じ作り）
    pref = rows("elem_special_class_share", "2025-05-01", "prefectures")["pref-13"]
    assert pref["numerator"] == 50 and pref["denominator"] == 2500
    uni = rows("hs_grad_university_rate", "2025-03-31", "municipalities")
    assert uni["muni-13199"]["value"] == 60.0
    assert uni["muni-13299"]["status"] == "withheld"   # 卒業者が10人未満
    assert rows("hs_grad_vocational_rate", "2025-03-31", "municipalities")["muni-13199"]["value"] == 20.0
    assert rows("hs_grad_employment_rate", "2025-03-31", "municipalities")["muni-14199"]["value"] == 30.0
    by = {i["id"]: i for i in load(built, "indicators.json")["indicators"]}
    assert by["hs_grad_university_rate"]["periods"][-1]["label"] == "2025年3月卒業"
    assert by["elem_class_size"]["category"] == "教育"


def test_road_census(built):
    # 道路交通センサスの区間を市区町村ごとに集めた平均（#172）
    def rows(ind, period, level):
        return {r["entity_id"]: r for r in load(built, f"values/{ind}/{period}/{level}.json")["rows"]}
    vol = rows("road_traffic_volume", "2021-04-01", "municipalities")
    # 台キロ (10000×1 + 6000×2 + 4000×2 + 5000×1 + 1000×1) ÷ 延長 (1 + 2×½ + 2×½ + 1)。上下線が分かれた区間は
    # 延長を半分ずつ、複断面の側道は延長に数えず、高速自動車国道・指定市の一般市道と値のない区間は含めない
    assert vol["muni-13199"]["value"] == 9000
    assert "numerator" not in vol["muni-13199"]   # fraction = false
    assert vol["muni-13299"]["value"] is None and vol["muni-13299"]["status"] == "missing"
    assert vol["muni-13499"]["value"] is None and vol["muni-13499"]["status"] == "not_applicable"
    assert vol["muni-14199"]["value"] == 20000
    # 都道府県は区間すべてから（値のない市区町村があっても出す）
    assert rows("road_traffic_volume", "2021-04-01", "prefectures")["pref-13"]["value"] == 9000
    share = rows("road_large_vehicle_share", "2021-04-01", "municipalities")
    assert abs(share["muni-13199"]["value"] - 10.0) < 1e-6 and abs(share["muni-14199"]["value"] - 25.0) < 1e-6
    speed = rows("road_congested_speed", "2021-04-01", "municipalities")
    # 距離 (1 + 1 + 2 + 2) ÷ 時間 (1/20 + 1/30 + 2/40 + 2/40)。車種別・非混雑時・前回の速度の列は使わない
    assert abs(speed["muni-13199"]["value"] - 6 / (1 / 20 + 1 / 30 + 2 / 40 + 2 / 40)) < 0.01
    assert speed["muni-14199"]["value"] == 15.0
    # 平成27年度の表（BOM 付き UTF-8・見出しの違う列）
    old = rows("road_traffic_volume", "2015-04-01", "municipalities")
    assert old["muni-13199"]["value"] == 8000 and old["muni-14199"]["value"] == 18000
    assert rows("road_congested_speed", "2015-04-01", "municipalities")["muni-13199"]["value"] == 25.0
    assert abs(rows("road_large_vehicle_share", "2015-04-01", "prefectures")["pref-14"]["value"] - 10.0) < 1e-6
    by = {i["id"]: i for i in load(built, "indicators.json")["indicators"]}
    assert [p["label"] for p in by["road_traffic_volume"]["periods"]] == ["2015年度", "2021年度"]
    assert by["road_congested_speed"]["category"] == "交通"


def test_road_census_columns():
    from tdm.ingest.mlit_road_census import _columns, road_length_weight
    head = ["市区町村コード", "道路種別", "区間延長（ｋｍ）", "区間種別", "分離区間／分離区分",
            "２４時間自動車類交通量（上下合計）／合計（台）", "２４時間自動車類交通量（上下合計）／大型車（台）",
            "朝夕（混雑時）／上り／旅行速度／合計（ｋｍ／ｈ）"]
    with pytest.raises(ValueError, match="下り"):
        _columns(head)   # 速度の列が見つからないときは止める
    assert road_length_weight("1", "1") == 0.5 and road_length_weight("3", "3") == 0.0
    assert road_length_weight("0", "0") == 1.0 and road_length_weight("2", "2") == 1.0


def test_preschool_shares(built):
    rows = {r["entity_id"]: r for r in
            load(built, "values/preschool_kindergarten_share/2020-10-01/municipalities.json")["rows"]}
    r = rows["muni-13199"]
    assert r["value"] is None or abs(r["value"] - r["numerator"] / r["denominator"] * 100) < 0.01
    ids = {i["id"] for i in load(built, "indicators.json")["indicators"]}
    assert {"preschool_kindergarten_share", "preschool_nursery_share", "preschool_kodomoen_share"} <= ids


def test_prefecture_rows_include_withheld():
    # 分母が小さくて値を出さない市区町村も、都道府県の分子・分母の合計には入れる（#109）
    from collections import defaultdict
    from tdm.export import _add_prefecture_rows
    rows = defaultdict(list)
    rows[("municipality", "municipalities")] = [
        {"entity_id": "muni-13101", "value": 50.0, "status": "derived", "numerator": 50.0, "denominator": 100.0},
        {"entity_id": "muni-13362", "value": None, "status": "withheld", "_parts": (3.0, 10.0)},
        {"entity_id": "muni-13999", "value": None, "status": "not_applicable", "_parts": (0.0, 0.0)}]
    munis = {"13": [{"entity_id": e} for e in ("muni-13101", "muni-13362", "muni-13999")]}
    _add_prefecture_rows(rows, {"scale": 100, "digits": 1, "kind": "ratio",
                                "legend": {"method": "quantile"}}, munis)
    pref = rows[("prefecture", "prefectures")][0]
    assert pref["numerator"] == 53 and pref["denominator"] == 110
    # 秘匿などで分子・分母もない市区町村があれば、これまでどおり都道府県の値は出さない
    rows[("municipality", "municipalities")][1] = {"entity_id": "muni-13362", "value": None, "status": "suppressed"}
    rows[("prefecture", "prefectures")] = []
    _add_prefecture_rows(rows, {"scale": 100, "digits": 1, "kind": "ratio",
                                "legend": {"method": "quantile"}}, munis)
    assert rows[("prefecture", "prefectures")][0]["value"] is None



def test_fine_levels_use_national_breaks(built):
    # 市区町村・町丁目は全国で共通の区切り（nice・quantile の指標は national_breaks、#145）。都道府県は classes のまま
    from tdm.breaks import national_breaks
    from tdm.export import _fine_classes
    legend = load(built, "values/population_total/2020-10-01/legend.json")
    vals = []
    for f in (built.releases / "test" / "values" / "population_total").glob("*/municipalities.json"):
        vals += [r["value"] for r in json.loads(f.read_text())["rows"] if r["value"] is not None]
    assert legend["levels"]["municipality"]["breaks"] == national_breaks(vals, _fine_classes(12, len(vals)), 0)
    assert len(legend["levels"]["prefecture"]["breaks"]) <= 11
    assert _fine_classes(12, 52) == 12 and _fine_classes(12, 415) == 20 and _fine_classes(12, 10**6) == 20


def test_small_area_rows_have_national_rank(built):
    # 全国の順位は書き出し時に数える（値の大きい順、同値は同順位、値のない地域は数えない）
    base = "values/population_total/2020-10-01"
    rows = load(built, f"{base}/13.json")["rows"] + load(built, f"{base}/14.json")["rows"]
    total = load(built, f"{base}/legend.json")["levels"]["small_area"]["count"]
    valued = [r for r in rows if r["value"] is not None]
    assert len(valued) == total and {r["entity_id"][5:7] for r in valued} == {"13", "14"}
    for r in rows:
        if r["value"] is None:
            assert "national_rank" not in r
        else:
            assert r["national_rank"] == sum(o["value"] > r["value"] for o in valued) + 1
    assert min(r["national_rank"] for r in valued) == 1
    # 東京都だけの指標には入れない（都道府県内の順位と同じため）
    crime = load(built, "values/crime_total/2025-01-01/13.json")["rows"]
    assert crime and all("national_rank" not in r for r in crime)


def test_housing_income_and_vacancy(built):
    def rows(ind, period, level):
        return {r["entity_id"]: r for r in load(built, f"values/{ind}/{period}/{level}.json")["rows"]}
    for year in (2023, 2018):
        vals = fixture.housing_income_values(year)
        classes = fixture.HOUSING_INCOME_CLASSES[year]
        for code in ("13199", "13299", "14199"):
            v = [x or 0 for x in vals[code]]
            low = sum(x for x, c in zip(v, classes) if c.startswith("01_") or "～" in c and int(c[3:].split("～")[1][:-4]) <= 300)
            high = sum(x for x, c in zip(v, classes) if c.endswith(("1000～1500万円未満", "1500万円以上")))
            r = rows("household_income_under300_share", f"{year}-10-01", "municipalities")[f"muni-{code}"]
            assert r["denominator"] == sum(v) and r["numerator"] == low   # 分母は収入階級の合計（不詳を含む総数ではない）
            r = rows("household_income_1000plus_share", f"{year}-10-01", "municipalities")[f"muni-{code}"]
            assert r["numerator"] == high
        # 表に載らない小さい町村は0ではなく値なし
        r = rows("household_income_under300_share", f"{year}-10-01", "municipalities")["muni-13499"]
        assert r["value"] is None and "公表されていません" in r["note"]
        # 都道府県の値は表の都道府県の行（市区町村の合計ではない）
        p = rows("household_income_under300_share", f"{year}-10-01", "prefectures")["pref-13"]
        assert p["denominator"] == sum(vals["13000"])
        total, vacant = fixture.housing_stock_values(year)["13199"]
        r = rows("vacant_house_rate", f"{year}-10-01", "municipalities")["muni-13199"]
        assert r["numerator"] == vacant and r["denominator"] == total
        assert rows("vacant_house_rate", f"{year}-10-01", "municipalities")["muni-13499"]["value"] is None
    # 世帯年収の2つは組にまとめず、別々の指標として一覧から選ぶ（種別の欄は出ない。#106）
    by = {i["id"]: i for i in load(built, "indicators.json")["indicators"]}
    assert by["household_income_under300_share"]["family"] is None
    assert by["household_income_1000plus_share"]["family"] is None


def test_fertility_and_life_expectancy(built):
    def rows(ind, period, level):
        return {r["entity_id"]: r for r in load(built, f"values/{ind}/{period}/{level}.json")["rows"]}
    tfr = rows("total_fertility_rate", "2018-01-01", "municipalities")
    assert tfr["muni-13199"]["value"] == 0.98 and tfr["muni-14199"]["value"] == 1.31
    assert tfr["muni-13499"]["value"] is None   # 「-」は0にしない
    assert rows("total_fertility_rate", "2018-01-01", "prefectures")["pref-13"]["value"] == 1.11
    ind = next(i for i in load(built, "indicators.json")["indicators"] if i["id"] == "total_fertility_rate")
    assert any(p["label"] == "2018〜2022年" for p in ind["periods"])
    assert ind["unit"] == ""   # 率なので単位を付けない（「2.25 人」と出さない。#231）
    male = rows("life_expectancy_male", "2020-01-01", "municipalities")
    female = rows("life_expectancy_female", "2020-01-01", "municipalities")
    assert male["muni-13199"]["value"] == 82.4 and female["muni-13199"]["value"] == 88.3
    assert rows("life_expectancy_female", "2020-01-01", "prefectures")["pref-14"]["value"] == 87.9


def test_population_history_by_prefecture(built):
    vals = fixture.census_history_values()
    rows = {r["entity_id"]: r for r in load(built, "values/population_history/1920-10-01/prefectures.json")["rows"]}
    assert rows["pref-13"]["value"] == vals["13"][1920]
    r = {r["entity_id"]: r for r in load(built, "values/population_history/1945-10-01/prefectures.json")["rows"]}
    assert r["pref-14"]["value"] is None and r["pref-13"]["value"] == vals["13"][1945]   # 「-」は0にしない
    ind = next(i for i in load(built, "indicators.json")["indicators"] if i["id"] == "population_history")
    assert len(ind["periods"]) == 21


def test_economic_census_matches_town_names(built):
    def rows(ind, level):
        return {r["entity_id"]: r for r in load(built, f"values/{ind}/2021-06-01/{level}.json")["rows"]}
    est = rows("establishments", "municipalities")
    assert est["muni-13199"]["value"] == 120 + 15 + 7 + 3   # 市区町村は「その他」や対応できない行も含めた合計
    emp = rows("employees", "municipalities")
    assert emp["muni-13199"]["value"] == 3400 + 0 + 40 + 12   # 「-」は0
    areas = {r["entity_id"]: r for r in load(built, "values/establishments/2021-06-01/13199.json")["rows"]}
    assert areas["area-13199001001"]["value"] == 120   # 「見本町１丁目」→ 見本町1丁目（全角数字の表記ゆれ）
    assert areas["area-13199001002"]["value"] == 15
    other = areas["area-13199001003"]
    assert other["value"] is None and "対応付けられない" in other["note"]   # 0にしない
    # 丁目に分かれていない町には、丁目の行を合計する
    t = {r["entity_id"]: r for r in load(built, "values/establishments/2021-06-01/13299.json")["rows"]}
    assert t["area-13299090000"]["value"] == 3
    from tdm.ingest.estat_economic_census import town_key
    assert town_key("北三条東１５丁目") == town_key("北3条東15丁目")
    assert town_key("浅香山町１丁") == town_key("浅香山町一丁") and town_key("海澤") == town_key("海沢")


def test_accommodation_industry(built):
    """宿泊業の事業所数・従業者数（表31、町丁目まで）と旅館・ホテル、簡易宿所の数（表9-1A、市区町村）。"""
    def rows(ind, level):
        return {r["entity_id"]: r for r in load(built, f"values/{ind}/2021-06-01/{level}.json")["rows"]}
    est = rows("accommodation_establishments", "municipalities")
    assert est["muni-13199"]["value"] == 3 + 0 + 1   # 「その他」も含めた合計。「1_うち民営」の行は使わない
    assert est["muni-14199"]["value"] == 5           # 政令指定都市は区の行（市全体の行と二重に数えない）
    emp = {r["entity_id"]: r for r in load(built, "values/accommodation_employees/2021-06-01/13199.json")["rows"]}
    assert emp["area-13199001001"]["value"] == 120   # 「見本町１丁目」→ 見本町1丁目
    assert emp["area-13199001002"]["value"] == 0     # 「-」は0
    assert emp["area-13199001003"]["value"] is None  # 対応する行がない町丁目は値なし（0にしない）
    t = {r["entity_id"]: r for r in load(built, "values/accommodation_establishments/2021-06-01/13299.json")["rows"]}
    assert t["area-13299090000"]["value"] == 2       # 丁目に分かれていない町に丁目の行を合計
    hotels = rows("ryokan_hotels", "municipalities")
    assert hotels["muni-13199"]["value"] == 6 and hotels["muni-14199"]["value"] == 7
    simple = rows("simple_lodgings", "municipalities")
    assert simple["muni-13299"]["value"] == 0 and simple["muni-13299"]["status"] == "observed"
    assert rows("ryokan_hotels", "prefectures")["pref-13"]["value"] == 400
    # 飲食店・飲食料品小売業（#204）。住民1,000人あたりの分母は2020年の国勢調査の人口
    eat = rows("restaurants", "municipalities")
    assert eat["muni-13199"]["value"] == 2500 and eat["muni-14199"]["value"] == 410
    assert eat["muni-13499"]["value"] == 0 and eat["muni-13499"]["status"] == "observed"   # 「-」は該当なし
    assert rows("food_retail_establishments", "prefectures")["pref-13"]["value"] == 9000
    per = rows("restaurants_per_1000", "municipalities")["muni-13199"]
    assert per["numerator"] == 2500 and per["value"] == pytest.approx(2500 / per["denominator"] * 1000, abs=1e-2)
    # 可住地面積あたり（分母は統計でみる市区町村のすがたの可住地面積、#206）
    dens = {r["entity_id"]: r for r in load(
        built, "values/food_retail_per_inhabitable_km2/2021-06-01/municipalities.json")["rows"]}
    assert dens["muni-13199"]["value"] == pytest.approx(300 / 5.0, abs=1e-2)
    assert dens["muni-14199"]["value"] == pytest.approx(80 / 8.0, abs=1e-2)   # 区の行（市全体の行ではない）
    assert dens["muni-13499"]["value"] is None and dens["muni-13499"]["status"] == "withheld"
    pdens = {r["entity_id"]: r for r in load(
        built, "values/food_retail_per_inhabitable_km2/2021-06-01/prefectures.json")["rows"]}
    assert pdens["pref-13"]["value"] == pytest.approx(9000 / 1424.3, abs=1e-2)
    assert "inhabitable_area" not in {i["id"] for i in load(built, "indicators.json")["indicators"]}


def test_reduce_xlsx_keeps_named_columns(tmp_path):
    # 取得するときに Excel の表から必要な列・行だけの CSV にする
    from tdm.fetch import FetchError, reduce_xlsx
    from tdm.xlsx import write_sheet
    rows = [["題名"], [], [None, None, "AS_全産業", "75_宿泊業", "75_宿泊業"], [None, None, "事業所数", "事業所数", "従業者数_男"],
            ["コード", "経営組織"], ["13101_千代田区", "0_総数", 9.0, 2.0, "-"], ["13101_千代田区", "1_うち民営", 8.0, 1.0, 3.0],
            [None, None, 1.0, 1.0, 1.0]]
    write_sheet(tmp_path / "t.xlsx", rows)
    data = (tmp_path / "t.xlsx").read_bytes()
    out = reduce_xlsx(data, {"columns": ["75_宿泊業"], "measures": ["事業所数"], "label_columns": 2,
                             "row_filter": {"column": 2, "values": ["0_総数"]}}).decode()
    assert out.splitlines() == ["コード,経営組織,75_宿泊業|事業所数", "13101_千代田区,0_総数,2"]
    with pytest.raises(FetchError):
        reduce_xlsx(data, {"columns": ["76_飲食店"], "label_columns": 2})


def test_michi_no_eki(built):
    """道の駅の数（一覧の所在地で数える）と点（国土地理院の地名 → Wikidata → 手で書いた表の位置）。"""
    def rows(level):
        return {r["entity_id"]: r for r in load(built, f"values/roadside_stations/2026-09-04/{level}.json")["rows"]}
    muni = rows("municipalities")
    assert muni["muni-13199"]["value"] == 2 and muni["muni-13299"]["value"] == 2   # 2つにまたがる駅は両方で数える
    assert muni["muni-13499"]["value"] == 1
    assert muni["muni-14199"]["value"] == 1   # 政令指定都市は位置の区
    pref = rows("prefectures")
    assert pref["pref-13"]["value"] == 4      # 都道府県では駅の数（重ねて数えない）
    assert pref["pref-14"]["value"] == 2      # 市区町村の決まらない駅も都道府県には入れる
    places = load(built, "places/michi_no_eki.json")
    by = {p["name"]: p for p in places["points"]}
    assert len(by) == 6 and all(p["coord"] for p in by.values())
    assert by["見本の里"]["registered"] == "1993年4月" and by["見本の里"]["url"] == "https://example.jp/mihon"
    assert by["見本の里"]["round"] == 1 and by["かりの"]["round"] == 50   # 数値のセル（1.0）は第1回
    assert by["ためし（試験）"]["coord"] == [139.66, 35.68] and by["ためし（試験）"]["registered"] == "2008年4月"
    assert by["かりの"]["coord"] == [139.38, 34.72] and by["かりの"]["url"] == "https://example.jp/a"
    assert by["ふたまた"]["coord"] == [139.71, 35.67]   # 上り線・下り線の2点は1つ目
    assert by["みほん"]["municipality_id"] == "muni-14199"
    yadoriki = by["やどりきテラス　清流の里"]
    assert yadoriki["municipality_id"] is None and "おおよその位置" in yadoriki["location_note"]
    assert places["periods"][0]["period"] == "2026-09-04"


def test_cultural_properties(built):
    """国指定文化財の種類別の件数（点の市区町村で数える）と点（棟をまとめた件、所在地から求めた位置）。"""
    def rows(ind, level):
        return {r["entity_id"]: r["value"] for r in load(built, f"values/{ind}/2026-10-18/{level}.json")["rows"]}
    important = rows("important_cultural_buildings", "municipalities")
    assert important["muni-13199"] == 1 and important["muni-13299"] == 1   # 棟は1件に。同じ名前の別の市の件は別
    assert important["muni-13499"] == 0
    registered = rows("registered_cultural_buildings", "municipalities")
    assert registered["muni-13299"] == 1 and registered["muni-13199"] == 1   # 都道府県の欄が壊れた行は点の市区町村
    sites = rows("historic_sites", "municipalities")
    assert sites["muni-13499"] == 1 and sites["muni-13199"] == 2   # 史跡及び名勝・２県以上の史跡・点の誤った碑
    assert rows("scenic_places", "municipalities")["muni-13499"] == 1
    assert rows("natural_monuments", "municipalities")["muni-14199"] == 1   # 特別天然記念物を含む。地域を定めないものは除く
    # 所属未定地（鳥島の位置）の天然記念物は都道府県の件数にだけ入れる（#260）
    assert rows("natural_monuments", "prefectures") == {"pref-13": 1, "pref-14": 1}
    assert not any(v for k, v in rows("natural_monuments", "municipalities").items() if k.startswith("muni-13"))
    assert rows("preservation_districts", "municipalities")["muni-13499"] == 1
    assert rows("historic_sites", "prefectures")["pref-13"] == 3

    meta = load(built, "places/cultural_properties.json")
    assert set(meta["prefectures"]) == {"13", "14"} and meta["periods"][0]["period"] == "2026-10-18"
    by = {(p["name"], p["municipality_id"]): p for p in load(built, "places/cultural_properties/13.json")["points"]}
    temple = by[("見本寺", "muni-13199")]
    assert temple["kind"] == "国宝（建造物）" and temple["buildings"] == ["本堂", "山門"]
    assert temple["date"] == "1901年1月1日指定" and temple["treasure"] == "1953年3月31日国宝に指定"
    assert temple["coord"] == [139.72, 35.68] and "location_note" not in temple
    other = by[("見本寺", "muni-13299")]
    assert other["coord"] == [139.65, 35.67] and other["location_note"] == "所在地から求めた位置"
    shell = by[("見本貝塚（北貝塚・南貝塚）", "muni-13499")]
    assert shell["kind"] == "史跡・名勝" and shell["types"] == ["史跡", "名勝"] and "おおよその位置" in shell["location_note"]
    assert by[("ずれた碑", "muni-13199")]["coord"] == [139.71, 35.668]   # 所在地の街区の位置
    assert by[("かりの村仮置", "muni-13499")]["subtype"] == "漁村"
    island = by[("とりの島", "pref-13")]   # 所属未定地: 位置は元の点のまま、市区町村は決めない
    assert island["coord"] == [140.30114, 30.48446] and "location_note" not in island
    shifted = by[("ずれた家住宅主屋", "muni-13199")]
    assert shifted["address"] == "東京都サンプル区見本町一丁目" and shifted["subtype"] == "住宅・その他工作物"
    assert all("所有者名" not in p for p in by.values())
    assert not any(p["name"] == "カモシカ" for p in load(built, "places/cultural_properties/14.json")["points"])


def test_cultural_properties_supplement_table():
    """補いの表（#269）: 本物の表が読めて、データベースの行と同じ列になる。"""
    from tdm.ingest.cultural_properties import SUPPLEMENT_ID, read_supplement
    from tdm.prepare.cultural_properties import DROP, HEAD
    rows = read_supplement()
    assert {r["名称"] for r in rows} == {"宇和島市津島町岩松", "佐渡市小木町", "須坂市須坂", "松江市美保関"}
    for r in rows:
        assert set(r) == {*(c for c in HEAD if c not in DROP), "取得日", SUPPLEMENT_ID}
        assert r["台帳ID"] == "103" and re.fullmatch(r"20\d{6}", r["重文指定年月日"])
        assert r["所在地"].startswith(r["都道府県"]) and "2026-10-18" >= f"{r['重文指定年月日'][:4]}-{r['重文指定年月日'][4:6]}-{r['重文指定年月日'][6:]}"
    assert next(r for r in rows if r["名称"] == "須坂市須坂")["種別1"] == "製糸町・商家町"


def test_cultural_properties_supplement(built, tmp_path):
    """補いの表（#269）: データベースにない地区だけを足して数え、時点は変えない。載っている地区は二重に数えない。"""
    import shutil
    from tdm.ingest import cultural_properties as cp
    from tdm.sources import register_source
    db = tmp_path / "tdm.sqlite"
    shutil.copy(built.db, db)
    conn = connect(db)
    table = tmp_path / "supplement.toml"
    table.write_text("""
[districts.same]
name = "かりの村仮置"
prefecture = "東京都"
address = "東京都かりの村"
type = "漁村"
selected = "2005-07-22"
[districts.new]
name = "ためし市試験町"
prefecture = "東京都"
address = "東京都ためし市試験町"
type = "宿場町"
selected = "2024-08-15"
[districts.other]
name = "よその町"
prefecture = "愛媛県"
address = "愛媛県よその市"
type = "在郷町"
selected = "2023-12-15"
""", encoding="utf-8")
    supplement = cp.read_supplement(table)
    new, known = cp.new_supplement_rows(cp.read_rows(built.raw / "kunishitei_cultural_properties"
                                                     / "kunishitei_cultural_properties-v1.csv.gz"), supplement)
    assert known == ["かりの村仮置"] and [r["名称"] for r in new] == ["ためし市試験町", "よその町"]
    src = conn.execute("SELECT source_id FROM sources WHERE dataset_key = 'kunishitei_cultural_properties'").fetchone()[0]
    extra = register_source(conn, "cultural_properties_supplement", cp.SUPPLEMENT_SOURCE, [table])
    version = load_censuses()[-1]["boundary_version"]
    result = cp.ingest(conn, built.raw / "kunishitei_cultural_properties" / "kunishitei_cultural_properties-v1.csv.gz",
                       src, load_indicators(), version, ["13", "14"], {}, supplement, extra)
    assert result["supplement"] == 1   # 愛媛県は対象の都道府県の外

    def obs(ind, eid):
        return conn.execute("""SELECT value, period_start, source_id, denominator_source_id FROM observations
                               WHERE indicator_id = ? AND entity_id = ?""", (ind, eid)).fetchall()
    assert [tuple(r) for r in obs("preservation_districts", "muni-13299")] == [(1.0, "2026-10-18", src, extra)]
    assert [tuple(r) for r in obs("preservation_districts", "pref-13")] == [(2.0, "2026-10-18", src, extra)]
    assert [tuple(r) for r in obs("preservation_districts", "muni-13499")] == [(1.0, "2026-10-18", src, extra)]
    assert [tuple(r) for r in obs("historic_sites", "muni-13499")] == [(1.0, "2026-10-18", src, None)]
    attrs = json.loads(conn.execute("SELECT attributes FROM entity_attributes WHERE entity_id = 'cp-103-add-new'").fetchone()[0])
    assert attrs["db"] is None and attrs["source_id"] == extra and attrs["subtype"] == "宿場町"
    assert attrs["date"] == "2024年8月15日選定" and attrs["as_of"] == "2026-10-18"
    assert conn.execute("SELECT parent_id FROM entities WHERE entity_id = 'cp-103-add-new'").fetchone()[0] == "muni-13299"


def test_cultural_properties_fetch_splits(monkeypatch, tmp_path):
    """国指定文化財等データベースの取得: 大きすぎる単位は都道府県・副条件で分け、都道府県の壊れた行は名称で取り直す。"""
    import csv
    import gzip as _gzip
    from tdm.prepare import cultural_properties as cp
    from tdm.regions import PREFECTURES
    prefs = list(PREFECTURES.values())
    db = []
    for p in prefs:
        for k in range(1900 if p == "東京都" else 3):   # 東京都だけ1回では取れない大きさ
            i = len(db) + 1
            db.append(["101", f"{i:08d}", f"名{i}", "", "登録有形文化財(建造物)", "住宅", "建築物", "",
                       ["明治", "大正"][k % 2], "20000101", "", p, p + "某所", "", "所有者", "", "35.0", "139.0"])
    db.append(["101", "99999999", "壊れた行", "", "登録有形文化財(建造物)", "住宅", "建築物", "", "昭和前", "", "",
               "98", "某所", "", "", "", "", ""])

    def match(row, params):
        d = dict(params)
        return (d.get("seat_pref", row[11]) == row[11] and d.get("era_101", row[8]) == row[8]
                and d.get("freeword", "") in row[2])

    def fake_search(client, params, retries=3):
        rows = [r for r in db if match(r, params)]
        d = dict(params)
        body = f'<td class="searchnum">\n{len(rows)}\t件中'
        if d.get("sortTarget") == "area":
            rows.sort(key=lambda r: prefs.index(r[11]) if r[11] in prefs else 99, reverse=True)
            page, size = int(d["pageNumber"]), int(d["pageSize"])
            body += '<div class="pc_view"><table>' + "".join(
                f'<tr class="resultback0"><td><a href="/heritage/detail/101/{r[1]}">{r[2]}</a></td><td>{r[11]}</td></tr>'
                for r in rows[(page - 1) * size: page * size]) + "</table>"
        return body

    calls = {"504": 0}

    def fake_get_csv(client, params):
        rows = [r for r in db if match(r, params)]
        if len(rows) > 1800:
            calls["504"] += 1
            raise cp.Retryable("HTTP 504")
        return rows

    monkeypatch.setattr(cp, "search", fake_search)
    monkeypatch.setattr(cp, "get_csv", fake_get_csv)
    monkeypatch.setattr(cp, "DIRECT_LIMIT", 100000)   # わざと大きな単位も試させて 504 を起こす
    out = tmp_path / "cp.csv.gz"
    result = cp.prepare({"categories": ["101"]}, {"list": out}, tmp_path, list(PREFECTURES), None)
    assert result["101"] == len(db) and calls["504"] == 2   # 全国 → 東京都 → 明治・大正
    with _gzip.open(out, "rt", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == len(db) and "所有者名" not in rows[0] and rows[0]["取得日"]
    assert any(r["名称"] == "壊れた行" for r in rows)

    db.append(["101", "99999998", "見つからない行", "", "登録有形文化財(建造物)", "住宅", "建築物", "", "その他", "",
               "", "東京都", "東京都某所", "", "", "", "", ""])   # 副条件のどれにも当てはまらない行
    with pytest.raises(RuntimeError, match="件数が合いません"):
        cp.prepare({"categories": ["101"]}, {"list": out}, tmp_path, list(PREFECTURES), None)


def test_cultural_properties_csv_token_refresh():
    """CSV の代わりに HTML の画面が返ったら（トークン切れ）、トークンを取り直してもう一度頼む。"""
    from tdm.prepare import cultural_properties as cp
    csv_body = ("\ufeff" + ",".join(f'"{c}"' for c in cp.HEAD) + "\n").encode("utf-8")

    class Stub:
        def __init__(self, bodies):
            self.token, self.bodies, self.calls = "old", bodies, 0

        def post(self, path, params):
            self.calls += 1
            return 200, self.bodies.pop(0), 0.1

    stub = Stub([b"<!DOCTYPE html>\n<html>", csv_body])
    assert cp.get_csv(stub, []) == [] and stub.calls == 2 and stub.token == ""
    with pytest.raises(cp.Retryable):
        cp.get_csv(Stub([b"<!DOCTYPE html>", b"<!DOCTYPE html>"]), [])


def test_school_table_marks():
    # 学校基本調査の「-」は該当なし（0）、「…」は計数不明なので値なし
    from tdm.ingest.estat_school_municipal import _num
    assert _num(["-", "…", "1,234", 5], 0) == 0.0
    assert _num(["-", "…", "1,234", 5], 1) is None
    assert _num(["-", "…", "1,234", 5], 2) == 1234.0 and _num(["-", "…", "1,234", 5], 3) == 5.0


def test_economic_census_stops_on_suppressed_cells(tmp_path):
    # 秘匿（X）・空欄のセルを0として数えない（2021年の表にはないはずなので、あれば止める）
    from tdm.ingest import estat_economic_census
    conn = connect(":memory:")
    init_schema(conn)
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("INSERT INTO entities (entity_id, entity_type, name) VALUES ('muni-13101', 'municipality', '千代田区')")
    catalog = {k: d for k, d in load_indicators().items() if d.get("source_kind") == estat_economic_census.KIND}
    cols = sorted({d["column"] for d in catalog.values()})
    head = "KEY_CODE,CITY_NAME,AZA_CODE,AZA_NAME," + ",".join(cols) + "\n"
    path = tmp_path / "tblT001167C13.txt"
    path.write_text(head + head + "13101000000000001,千代田区,1,丸の内,X" + ",-" * (len(cols) - 1) + "\n",
                    encoding="cp932")
    with pytest.raises(ValueError, match="秘匿"):
        estat_economic_census.ingest(conn, [path], "s", catalog, ("2021-06-01", "2021-06-01", "point"), "v")


def test_economic_census_industries(built):
    """業種別（農林漁業・製造業・卸売業，小売業）の従業者数と、全産業に占める割合。"""
    def rows(ind, level):
        return {r["entity_id"]: r for r in load(built, f"values/{ind}/2021-06-01/{level}.json")["rows"]}
    manu = rows("employees_manufacturing", "municipalities")
    assert manu["muni-13199"]["value"] == 3400 // 4 + 40 // 4 + 12 // 4
    share = rows("employees_manufacturing_share", "13199")
    assert share["area-13199001001"]["value"] == 25.0   # 850 ÷ 3400
    assert share["area-13199001002"]["value"] is None   # 従業者0人の町丁目は割合を出さない
    comm = rows("employees_commerce_share", "municipalities")
    assert round(comm["muni-13199"]["value"], 3) == round((1133 + 13 + 4) / 3452 * 100, 3)
    agri = rows("employees_agriculture", "13199")
    assert agri["area-13199001001"]["value"] == 340
    inds = {i["id"]: i for i in load(built, "indicators.json")["indicators"]}
    assert inds["employees_manufacturing"]["family"] == inds["employees_manufacturing_share"]["family"]
    assert inds["employees_commerce"]["category"] == "商業"


def test_agri_output(built):
    """農業産出額: 千万円→億円、「-」は0、「x」「…」は値なし、23区・政令指定都市の区には値を入れない。"""
    def rows(ind, year, level):
        return {r["entity_id"]: r for r in load(built, f"values/{ind}/{year}-01-01/{level}.json")["rows"]}
    m = rows("agri_output", 2024, "municipalities")
    assert m["muni-13299"]["value"] == 1.2 and m["muni-13499"]["value"] == 0.5
    assert "muni-13199" not in m or m["muni-13199"]["value"] is None   # 23区は「特別区」全体の値だけ
    assert "muni-14199" not in m or m["muni-14199"]["value"] is None   # 政令指定都市の区
    assert rows("agri_output", 2023, "municipalities")["muni-13299"]["value"] == 1.1
    rice = rows("agri_output_rice", 2024, "municipalities")
    assert rice["muni-13299"]["value"] is None and rice["muni-13499"]["value"] == 0   # x は値なし、- は0
    assert rows("agri_output_livestock", 2024, "municipalities")["muni-13499"]["value"] is None   # …
    # 都道府県は生産農業所得統計の都道府県別の値（億円。市町村の推計の合計ではない。#155）
    p = rows("agri_output", 2024, "prefectures")
    assert p["pref-13"]["value"] == 9.0 and p["pref-14"]["value"] == 600.0
    assert rows("agri_output_livestock", 2024, "prefectures")["pref-14"]["value"] == 150.0   # 畜産の小計の列
    assert rows("agri_output_fruits", 2024, "prefectures")["pref-13"]["value"] == 1.0
    rice = rows("agri_output_rice", 2024, "prefectures")["pref-13"]
    assert rice["value"] is None and rice["status"] == "suppressed"   # 「x」は秘匿
    # 都道府県の表がない年は県内の市町村の合計（特別区・ためし市・かりの村）。秘匿があれば合計しない
    p = rows("agri_output", 2023, "prefectures")
    assert p["pref-13"]["value"] == 4.4 and p["pref-14"]["value"] == 3.9
    assert rows("agri_output_rice", 2023, "prefectures")["pref-13"]["value"] is None
    # 都道府県の値だけの新しい年（2025年）があっても、最初に表示するのは市町村の値がある年（#275）
    ind = next(i for i in load(built, "indicators.json")["indicators"] if i["id"] == "agri_output")
    assert {p["period"]: p["levels"] for p in ind["periods"]}["2025-01-01"] == ["prefecture"]
    assert ind["default_period"] == "2024-01-01"
    assert rows("agri_output", 2025, "prefectures")["pref-14"]["value"] == 600.0


def test_agri_prefecture_table_in_multi_sheet_workbook(tmp_path):
    """速報の Excel は表がいくつものシートに分かれる。見出しと都道府県の行がそろったシートを読み、なければ形を書いて止める（#275）。"""
    from tdm.ingest.maff_agri_output import read_prefecture_table
    from tdm.xlsx import write_sheets
    head = [["", "計", "耕種", None, None, None, "畜産"], [None, None, "小計", "米", "野菜", "果実", "小計"]]
    region = head + [["北海道", 100.0, 50.0, 10.0, 20.0, 5.0, 50.0], ["東北", 90.0, 60.0, 20.0, 20.0, 5.0, 30.0]]
    actual = [["表1 実額"]] + head + [["北海道", 100.0, 50.0, 10.0, 20.0, 5.0, 50.0], ["青森県", 40.0, 30.0, "x", 8.0, 12.0, 10.0]]
    share = [["表2 構成割合"]] + head + [["北海道", 1.0, 0.5, 0.1, 0.2, 0.1, 0.5], ["青森県", 1.0, 0.7, "x", 0.2, 0.3, 0.3]]
    write_sheets(tmp_path / "a.xlsx", {"目次": [["目次"]], "地域別": region, "実額": actual, "割合": share})
    t = read_prefecture_table(tmp_path / "a.xlsx")
    assert t["02"] == {"農業産出額": 40.0, "米": "x", "野菜計": 8.0, "果実計": 12.0, "畜産計": 10.0} and set(t) == {"01", "02"}
    write_sheets(tmp_path / "b.xlsx", {"目次": [["目次"]]})
    with pytest.raises(ValueError, match="目次"):
        read_prefecture_table(tmp_path / "b.xlsx")
    write_sheets(tmp_path / "c.xlsx", {"年ごと": actual + [["北海道", 90.0, 40.0, 10.0, 20.0, 5.0, 50.0]]})
    with pytest.raises(ValueError, match="北海道"):          # 同じ都道府県の行が2つ（年ごとの行など）は取り込まない
        read_prefecture_table(tmp_path / "c.xlsx")


def test_manufacturing_shipments(built):
    def rows(level):
        return {r["entity_id"]: r for r in load(built, f"values/manufacturing_shipments/2024-01-01/{level}.json")["rows"]}
    m = rows("municipalities")
    assert m["muni-13199"]["value"] == 25.0   # 万円→億円
    assert m["muni-13299"]["value"] is None   # X（秘匿）は0にしない
    assert m["muni-13499"]["value"] == 0      # ***（事業所なし）は0
    assert m["muni-14199"]["value"] == 12.0   # 政令指定都市は区の行を使う
    p = rows("prefectures")
    assert p["pref-13"]["value"] == 50.0 and p["pref-14"]["value"] == 80.0   # 都道府県の行


def test_commerce_sales(built):
    def rows(ind, level):
        return {r["entity_id"]: r for r in load(built, f"values/{ind}/2020-01-01/{level}.json")["rows"]}
    r = rows("retail_sales", "municipalities")
    assert r["muni-13199"]["value"] == 70.0 and r["muni-13499"]["value"] == 0.12 and r["muni-14199"]["value"] == 8.0
    w = rows("wholesale_sales", "municipalities")
    assert w["muni-13499"]["value"] is None and w["muni-13299"]["value"] == 40.0
    assert rows("retail_sales", "prefectures")["pref-13"]["value"] == 90.0
    pc = rows("retail_sales_per_capita", "municipalities")["muni-13199"]
    assert pc["value"] is not None and pc["value"] > 0
    inds = {i["id"]: i for i in load(built, "indicators.json")["indicators"]}
    assert inds["retail_sales"]["category"] == "商業" and inds["agri_output"]["category"] == "農業"


def test_land_survey_points(built):
    data = load(built, "places/land_survey_price.json")
    pts = {p["id"]: p for p in data["points"]}
    assert set(pts) == {"landsv-13199-000-001", "landsv-13199-000-002", "landsv-13299-005-001"}
    p = pts["landsv-13199-000-001"]
    assert p["name"] == "サンプル(都)-1" and pts["landsv-13299-005-001"]["name"] == "ためし(都)5-1"
    periods = [x["period"] for x in data["periods"]]
    assert periods[0] == "1983-07-01" and periods[-1] == "2026-07-01"
    assert pts["landsv-13299-005-001"]["values"][periods.index("2009-07-01")] is None   # 基準地でなかった年は0円にしない
    # 地価公示の点には混ざらない
    assert not any(x["id"].startswith("landsv-") for x in load(built, "places/land_price.json")["points"])
    assert data["source_ids"] != load(built, "places/land_price.json")["source_ids"]


def test_land_price_medians(built):
    """地価公示・地価調査の地点の価格を、市区町村・都道府県ごとの中央値にまとめる（#137）。"""
    import statistics
    pub, sur = load(built, "places/land_price.json"), load(built, "places/land_survey_price.json")

    def price(data, point_id, period):
        p = next(x for x in data["points"] if x["id"] == point_id)
        return p["values"][[x["period"] for x in data["periods"]].index(period)]

    by = {i["id"]: i for i in load(built, "indicators.json")["indicators"]}
    res, com = by["land_price_residential"], by["land_price_commercial"]
    # 住宅地の地点は最新の年に5つ（共通地点は1つに数える）。古い年は地点が少ないので、8割（4つ）以上ある1995年から
    assert [p["period"] for p in res["periods"]] == [f"{y}-01-01" for y in range(1995, 2027)]
    assert res["periods"][-1]["levels"] == ["municipality", "prefecture"]
    assert {s.split("@")[0] for s in res["periods"][-1]["source_ids"]} == {"mlit_l01_2026", "mlit_l02_2026"}
    # 商業地は地価調査の基準地が加わった2011年（前年7月の価格）から
    assert com["periods"][0]["period"] == "2011-01-01"
    rows = {r["entity_id"]: r for r in load(built, "values/land_price_residential/2026-01-01/municipalities.json")["rows"]}
    # サンプル区: 地価公示2地点と地価調査1地点。地価調査のもう1地点は地価公示のサンプル-2 と同じ土地なので数えない
    sample = [price(pub, "land-13199-000-001", "2026-01-01"), price(pub, "land-13199-000-002", "2026-01-01"),
              price(sur, "landsv-13199-000-001", "2025-07-01")]
    assert rows["muni-13199"]["value"] == pytest.approx(statistics.median(sample))
    assert rows["muni-13199"]["status"] == "derived" and rows["muni-13199"]["note"] == "3地点の中央値"
    assert "numerator" not in rows["muni-13199"]
    assert rows["muni-13299"]["value"] is None and rows["muni-13299"]["status"] == "withheld"   # 1地点だけ
    assert rows["muni-13499"]["value"] is None and rows["muni-13499"]["status"] == "missing"    # 地点なし（0円にしない）
    old = {r["entity_id"]: r for r in load(built, "values/land_price_residential/2007-01-01/municipalities.json")["rows"]}
    assert old["muni-13199"]["status"] == "withheld"   # サンプル-2 は2008年から
    # 都道府県は市区町村の値からではなく、都道府県の中の地点すべての中央値
    prefs = {r["entity_id"]: r for r in load(built, "values/land_price_residential/2026-01-01/prefectures.json")["rows"]}
    tokyo = sample + [price(pub, "land-13299-000-001", "2026-01-01")]
    assert prefs["pref-13"]["value"] == pytest.approx(statistics.median(tokyo))
    assert prefs["pref-13"]["note"] == "4地点の中央値"
    assert prefs["pref-14"]["value"] is None and prefs["pref-14"]["status"] == "withheld"


def test_land_point_pairs():
    """地価公示の標準地と地価調査の基準地の共通地点（地図の pairLandPoints と同じ決まり。#134）。"""
    from tdm.derive import normalize_land_address, pair_land_points
    assert normalize_land_address("東京都 中央区新富一丁目５番１") == "東京都中央区新富1丁目5番1"
    assert normalize_land_address("港区赤坂二十三丁目") == "港区赤坂23丁目"

    def point(i, coord, address):
        return {"id": i, "coord": coord, "address": address}

    publics = [point("land-a", (139.7, 35.6), "東京都 千代田区三番町６番２５外"),
               point("land-b", (139.71, 35.61), "東京都 中央区新富１丁目５番１"),
               point("land-c", (139.72, 35.62), "東京都 中央区銀座１丁目１番")]
    surveys = [point("landsv-a", (139.7, 35.6), "東京都 千代田区三番町６番２５外"),          # 位置が同じ
               point("landsv-b", (139.7101, 35.6101), "東京都 中央区新富一丁目５番１"),     # 所在地が同じで約14m
               point("landsv-c", (139.73, 35.62), "東京都 中央区銀座１丁目１番"),           # 所在地は同じだが約900m
               point("landsv-a2", (139.7, 35.6), "東京都 千代田区三番町６番２５")]          # land-a はもう組んでいる
    assert pair_land_points(publics, surveys) == {"landsv-a": "land-a", "landsv-b": "land-b"}


def test_npa_crime_stats_prefecture_values(built):
    # 警察庁「犯罪統計」の都道府県別。北海道は「計」の行、東京都は2列目が空の行
    for ind, k in (("crime_npa_total", 0), ("crime_npa_theft", 1), ("crime_npa_serious", 2)):
        rows = {r["entity_id"]: r for r in load(built, f"values/{ind}/2025-01-01/prefectures.json")["rows"]}
        assert rows["pref-13"]["value"] == fixture.npa_crime_values(2025, "13")[k]
        assert rows["pref-14"]["value"] == fixture.npa_crime_values(2025, "14")[k]
    meta = next(i for i in load(built, "indicators.json")["indicators"] if i["id"] == "crime_npa_total")
    assert [p["period"] for p in meta["periods"]][-1] == "2021-2025"
    assert meta["periods"][-1]["levels"] == ["prefecture"]
    five = {r["entity_id"]: r for r in load(built, "values/crime_npa_total/2021-2025/prefectures.json")["rows"]}
    assert five["pref-13"]["value"] == sum(fixture.npa_crime_values(y, "13")[0] for y in range(2021, 2026))
    rate = {r["entity_id"]: r for r in load(built, "values/crime_npa_total_per_100_residents/2025-01-01/prefectures.json")["rows"]}
    assert rate["pref-13"]["numerator"] == fixture.npa_crime_values(2025, "13")[0] and rate["pref-13"]["denominator"] > 0


def test_npa_crime_stats_checks_national_total(tmp_path):
    from tdm.ingest.npa_crime_stats import read_tables
    fixture._write_npa_crime_stats(tmp_path)
    path = tmp_path / "npa_crime_stats_2025" / "npa_crime_stats_2025.csv"
    assert read_tables(path)[3]["01"] == fixture.npa_crime_values(2025, "01")[0]   # 方面ごとの行は使わない
    path.write_bytes(path.read_bytes().replace("全国,,".encode("cp932"), "全国,,1".encode("cp932"), 1))
    with pytest.raises(ValueError, match="全国"):
        read_tables(path)


def test_police_crime_opendata_counts(built):
    # 窃盗7手口: 市区町村は年ごと、町丁目は5年合計だけ
    def rows(ind, period, chunk):
        return {r["entity_id"]: r for r in load(built, f"values/{ind}/{period}/{chunk}.json")["rows"]}
    munis = rows("street_crime_total", "2025-01-01", "municipalities")
    assert munis["muni-13199"]["value"] == 4 * 7            # 町丁目が空の行も市区町村には入る
    assert munis["muni-13499"]["value"] == 0                # 行のない市区町村は0件
    assert munis["muni-14199"]["value"] == 7
    assert rows("street_crime_total", "2025-01-01", "prefectures")["pref-13"]["value"] == 7 * 7
    meta = {i["id"]: i for i in load(built, "indicators.json")["indicators"]}
    total = meta["street_crime_total"]
    assert all(p["levels"] == ["municipality", "prefecture"] for p in total["periods"] if not p["aggregate"])
    assert total["default_period"] == "2021-2025"           # 町丁目の値は5年合計にだけある
    assert not (built.releases / "test" / "values/street_crime_total/2025-01-01/13.json").exists()
    areas = rows("street_crime_total", "2021-2025", "13")
    assert areas["area-13199001001"]["value"] == 2 * 7 * 5  # 「見本町１丁目」（全角数字の表記ゆれ）
    assert areas["area-13199001002"]["value"] == 7 * 5      # 「見本町一丁目二」
    assert areas["area-13199001003"]["value"] is None       # 町丁目が空の行が5%を超えるので、記録のない町丁目も値なし
    assert areas["area-13299090000"]["value"] == 7 * 5      # 丁目の行を、地図では丁目に分かれていない町にまとめる
    assert areas["area-13299003003"]["value"] == 7 * 5      # 地図にない町名は、位置参照情報の代表点が入る小地域へ
    assert areas["area-13299001002"]["value"] == 0          # 対応できない行がないので、記録のない町丁目は0件
    bike = rows("street_crime_bicycle", "2021-2025", "13")
    assert bike["area-13199001001"]["value"] == 2 * 5
    rate = rows("street_crime_total_per_100_residents", "2021-2025", "municipalities")["muni-13199"]
    assert rate["numerator"] == 4 * 7 * 5


def test_police_crime_opendata_uncertain_towns(tmp_path):
    # 地図のほうが細かい町は割り振らずに値なし、名前の合わない行が多い市区町村は記録のない町丁目も値なし
    from tdm.ingest import police_crime_opendata as od
    conn = connect(":memory:")
    init_schema(conn)
    conn.execute("PRAGMA foreign_keys = OFF")
    catalog = {k: d for k, d in load_indicators().items() if k == "street_crime_bicycle"}
    upsert_indicators(conn, catalog)
    conn.execute("INSERT INTO entities (entity_id, entity_type, name) VALUES ('muni-27999', 'municipality', '見本市')")
    for i, name in enumerate(["本町１丁目", "本町２丁目", "栄町", "緑町"]):
        eid = f"area-27999{i:06d}"
        conn.execute("INSERT INTO entities (entity_id, entity_type, name, parent_id) VALUES (?, 'small_area', ?, 'muni-27999')",
                     (eid, name))
        conn.execute("INSERT INTO boundaries (boundary_id, boundary_version, entity_id, reference_date, source_id, "
                     "geometry, bbox_west, bbox_south, bbox_east, bbox_north) VALUES (?, 'b', ?, '2020', 's', '{}', 0, 0, 0, 0)",
                     (f"b:{eid}", eid))
    head = "罪名,手口,市区町村コード（発生地）,市区町村（発生地）,町丁目（発生地）\n"
    for y in range(2021, 2026):
        body = head + "窃盗,自転車盗,279994,見本市,本町\n" + "窃盗,自転車盗,279994,見本市,大字栄町\n" * 30
        (tmp_path / f"{y}_zitensyatou.csv").write_text(body, encoding="cp932")
    files = sorted(tmp_path.glob("*.csv"))
    od.ingest(conn, files, "s", catalog, "27", list(range(2021, 2026)), "b")
    got = {r["entity_id"]: (r["value"], r["method_note"]) for r in conn.execute(
        "SELECT entity_id, value, method_note FROM observations WHERE period_kind = 'multi_year'")}
    assert got["area-27999000000"][0] is None and "割り振れない" in got["area-27999000000"][1]
    assert got["area-27999000002"][0] == 150                # 「大字栄町」→ 栄町
    assert got["area-27999000003"][0] == 0                  # 名前の合わない行は5%以下


def test_police_crime_opendata_reorganized_wards(tmp_path):
    # 区を再編した市（浜松市は2024年1月）は、地図にない新しい区の行がある年の区と、その年を含む5年合計の町丁目を値なしにする
    from tdm.ingest import police_crime_opendata as od
    conn = connect(":memory:")
    init_schema(conn)
    conn.execute("PRAGMA foreign_keys = OFF")
    catalog = {k: d for k, d in load_indicators().items() if k == "street_crime_bicycle"}
    upsert_indicators(conn, catalog)
    for eid, kind, name, parent in [("muni-22131", "municipality", "浜松市中区", None),
                                    ("muni-22132", "municipality", "浜松市東区", None),
                                    ("muni-22203", "municipality", "沼津市", None),
                                    ("area-22131000001", "small_area", "元城町", "muni-22131"),
                                    ("area-22203000001", "small_area", "大手町", "muni-22203")]:
        conn.execute("INSERT INTO entities (entity_id, entity_type, name, parent_id) VALUES (?, ?, ?, ?)",
                     (eid, kind, name, parent))
        conn.execute("INSERT INTO boundaries (boundary_id, boundary_version, entity_id, reference_date, source_id, "
                     "geometry, bbox_west, bbox_south, bbox_east, bbox_north) VALUES (?, 'b', ?, '2020', 's', '{}', 0, 0, 0, 0)",
                     (f"b:{eid}", eid))
    head = "罪名,手口,市区町村コード（発生地）,市区町村（発生地）,町丁目（発生地）\n"
    for y in range(2021, 2026):
        body = head + "窃盗,自転車盗,222038,沼津市,大手町\n"
        body += ("窃盗,自転車盗,221384,浜松市中央区,元城町\n" if y >= 2024 else "窃盗,自転車盗,221317,浜松市中区,元城町\n")
        (tmp_path / f"{y}_zitensyatou.csv").write_text(body, encoding="cp932")
    result = od.ingest(conn, sorted(tmp_path.glob("*.csv")), "s", catalog, "22", list(range(2021, 2026)), "b")
    assert result["reorganized"] == {2024: ["浜松市"], 2025: ["浜松市"]}
    got = {(r["entity_id"], r["period_start"][:4], r["period_kind"]): r["value"] for r in conn.execute(
        "SELECT entity_id, period_start, period_kind, value FROM observations")}
    assert got[("muni-22131", "2023", "calendar_year")] == 1
    assert got[("muni-22131", "2024", "calendar_year")] is None    # 0件にしない
    assert got[("muni-22132", "2025", "calendar_year")] is None
    assert got[("muni-22203", "2025", "calendar_year")] == 1       # ほかの市は変わらない
    assert got[("area-22131000001", "2021", "multi_year")] is None
    assert got[("area-22203000001", "2021", "multi_year")] == 5


def test_police_crime_opendata_tab_and_old_town_names(tmp_path):
    # タブ区切りのファイルを読み、地図で省かれた旧町名（「水口町本町２丁目」→地図「本町二丁目」）は末尾で対応付ける
    from tdm.ingest import police_crime_opendata as od
    head = "罪名\t手口\t市区町村コード（発生地）\t市区町村（発生地）\t町丁目（発生地）\n"
    data = (head + "窃盗\t自転車盗\t252093\t甲賀市\t水口町本町２丁目\n").encode("cp932")
    assert od.read_incidents(data) == [("25209", "甲賀市", "水口町本町２丁目", 1)]
    assert od.detect_technique(data) == "zitensyatou"
    areas = {od.town_key("本町二丁目"): ["a1"], od.town_key("新町"): ["a2"], od.town_key("松涛一丁目"): ["a3"]}
    assert od._area_ids(areas, od.town_key("水口町本町２丁目")) == ["a1"]
    assert od._area_ids(areas, od.town_key("西新町")) == []          # 前に残る部分が旧町村名に見えないものは対応付けない
    assert od._area_ids(areas, od.town_key("松濤1丁目")) == ["a3"]   # 字体の違い
    assert od.town_key("中町4丁目丁目") == od.town_key("中町四丁目")
    areas[od.town_key("浄水町")] = ["a4"]
    assert od._area_ids(areas, od.town_key("浄水町伊保原")) == ["a4"]   # 小字まで書いた行は地図の町にまとめる
    assert od._area_ids(areas, od.town_key("浄水町字南平")) == ["a4"]
    assert od._area_ids(areas, od.town_key("浄水町通1丁目")) == []
    assert od.town_key("曾根崎新地1丁目") == od.town_key("曽根崎新地一丁目")   # 旧字体


def test_police_crime_opendata_file_shapes(tmp_path):
    # 発生なしの年は「問合せの結果に行はありません」だけのファイル。ZIP の中の CSV は名前が読めなくても1つなら使う
    import zipfile
    from tdm.ingest import police_crime_opendata as od
    assert od.read_incidents("\ufeff問合せの結果に行はありません".encode("utf-8")) == []
    head = "罪名,手口,市区町村コード（発生地）,市区町村（発生地）,町丁目（発生地）\n"
    body = (head + "窃盗,車上ねらい,342025,呉市,本町\n").encode("cp932")
    with zipfile.ZipFile(tmp_path / "2023_syazyounerai.csv", "w") as z:
        z.writestr("\x93\x8c.csv", body)   # 文字化けした日本語のファイル名
    got = od._files_by_year([tmp_path / "2023_syazyounerai.csv"])
    assert od.read_incidents(got[2023]["syazyounerai"]) == [("34202", "呉市", "本町", 1)]
    # Excel の数値のセル（件数の列など）は「3.0」を30と読まない
    from tdm.xlsx import write_sheets
    write_sheets(tmp_path / "2024_syazyounerai.xlsx",
                 {"Sheet1": [["罪名", "市区町村コード（発生地）", "市区町村（発生地）", "町丁目（発生地）", "件数"],
                             ["窃盗", "342025", "呉市", "本町", 3.0]]})
    data = od._sheet_as_csv(tmp_path / "2024_syazyounerai.xlsx")
    assert od.read_incidents(data) == [("34202", "呉市", "本町", 3)]


def test_weather_normals(built):
    data = load(built, "places/weather_normals.json")
    st = {s["id"]: s for s in data["stations"]}
    assert set(st) == {"wx-44901", "wx-44902", "wx-46901"}   # 地図の範囲外の観測所は取り込まない
    assert [e["id"] for e in data["elements"]] == [
        "sunshine_normal", "precipitation_normal", "snow_depth_normal", "snowfall_normal"]
    s = st["wx-44901"]
    assert s["name"] == "見本" and s["municipality_id"] == "muni-13199"
    assert s["coord"] == [139.72, 35.68]   # 度・分から度に直す
    assert s["values"] == {"sunshine_normal": 1923, "precipitation_normal": 1599,
                           "snow_depth_normal": 6, "snowfall_normal": 8}   # 0.1時間・0.1mm を直す
    assert s["monthly"]["precipitation_normal"][8] == 225
    # 統計値なし（品質0）は値なしにし、0 にしない。統計期間の短い観測所は期間を持つ
    t = st["wx-44902"]
    assert set(t["values"]) == {"precipitation_normal"} and t["years"]["precipitation_normal"] == [2003, 2020, 18]
    # 雪の降らない観測所の正常値 0cm は 0 として載せる
    assert st["wx-46901"]["values"]["snow_depth_normal"] == 0
    assert any(x.startswith("jma_normals_2020@") for x in data["source_ids"])
    # 観測所の値は地域に割り振らない
    assert not any(i["id"].endswith("_normal") for i in load(built, "indicators.json")["indicators"])


def test_prefecture_denominator_ignores_municipalities_without_rows():
    # 分母の指標に行のない区市町村（今はない市区町村など）があっても、都道府県の分母は区市町村の合計で作る
    from tdm.derive import _add_prefecture_denominators
    den = {("muni-13101", None): {"value": 10.0, "source_id": "s"},
           ("muni-13102", None): {"value": 5.0, "source_id": "s"}}
    types = {"muni-13101": "municipality", "muni-13102": "municipality", "muni-13100": "municipality"}
    _add_prefecture_denominators(den, types)
    assert den[("pref-13", None)]["value"] == 15.0
    den = {("muni-13101", None): {"value": 10.0, "source_id": "s"},
           ("muni-13102", None): {"value": None, "source_id": "s"}}
    _add_prefecture_denominators(den, types)
    assert ("pref-13", None) not in den                     # 値のない区市町村があれば作らない


def test_school_aid_rate(built):
    """就学援助率: 文部科学省の PDF（見本はテキスト）の5%刻みの区分を、区分の上の端の値で持つ（#106）。"""
    from tdm.ingest.mext_school_aid import read_rates
    year, rates = read_rates((built.raw / "mext_school_aid_2024" / "13" / "13.txt").read_text(encoding="utf-8"))
    assert year == 2024 and rates[("東京都", "サンプル区")] == 20
    # 上下に折り返された名前をつなぐ。郡名・「役場」付きの名前は取り込むときに市区町村と突き合わせる
    assert rates[("東京都", "ためし市")] == 10 and rates[("東京都", "見本郡かりの村役場")] == 0
    by = {i["id"]: i for i in load(built, "indicators.json")["indicators"]}
    aid = by["school_aid_rate"]
    assert [p["label"] for p in aid["periods"]] == ["2021年度", "2022年度", "2023年度", "2024年度"]
    assert all(p["levels"] == ["municipality"] for p in aid["periods"])   # 都道府県の値は作らない
    rows = {r["entity_id"]: r for r in load(built, "values/school_aid_rate/2024-04-01/municipalities.json")["rows"]}
    assert rows["muni-13199"]["value"] == 20 and rows["muni-13299"]["value"] == 10
    assert rows["muni-13499"]["value"] == 0                    # 「0%未満」は0%（援助を受けた子どもがいない）
    assert rows.get("muni-14199", {}).get("value") is None     # 政令指定都市の区には割り振らない
    old = {r["entity_id"]: r for r in load(built, "values/school_aid_rate/2021-04-01/municipalities.json")["rows"]}
    assert old["muni-13299"]["value"] is None                  # 区分の欄が空なら0ではなく値なし
    # 凡例は区分ごとに1色（全時点の最大の区分まで5%ごと）
    legend = load(built, "values/school_aid_rate/2024-04-01/legend.json")
    assert legend["levels"]["municipality"]["breaks"] == [5, 10, 15, 20]


def test_gsi_port_alias(tmp_path):
    """港湾統計と地名で名前が違う港は「<都道府県>_<港名>@<地名>.json」の地名で引く。"""
    import json
    from tdm.ingest.mlit_transport import read_gsi_ports
    f = tmp_path / "13_青ヶ島@三宝港.json"
    f.write_text(json.dumps([{"geometry": {"coordinates": [139.76, 32.45]}, "properties": {"title": "三宝港"}},
                             {"geometry": {"coordinates": [139.0, 32.0]}, "properties": {"title": "青ヶ島港"}}],
                            ensure_ascii=False), encoding="utf-8")
    assert read_gsi_ports(f) == {("13", "青ヶ島"): [(139.76, 32.45, None)]}


def test_airports_and_ports(built):
    import hashlib
    h = lambda s: hashlib.sha1(s.encode()).hexdigest()[:8]
    air = load(built, "places/airport_passengers.json")
    assert [p["label"] for p in air["periods"]] == ["2024年", "2025年"]
    pts = {p["name"]: p for p in air["points"]}
    # 地図の範囲外（遠く）とどの年も乗降客数が0の空港（ゼロ）は出さない。C28 にない空港（ない）は国土地理院の地名の位置
    assert set(pts) == {"見本国際", "かりの", "ない"}
    assert pts["ない"]["coord"] == [139.68, 35.7] and any(s.startswith("gsi_airport_names@") for s in air["source_ids"])
    a = pts["見本国際"]
    assert a["id"] == f"airport-{h('見本')}" and a["municipality_id"] == "muni-13199"
    assert a["coord"] == [139.731, 35.69]   # 国土数値情報の空港標点
    # 12か月の合計。国際線は乗客・降客・通過客の小計
    assert a["values"] == [145200, 170400] and a["domestic"] == [120000, 120000] and a["international"] == [25200, 50400]
    # 月の値が欠けた年は値なし（0 にしない）
    assert pts["かりの"]["values"] == [7200, None] and pts["かりの"]["international"] == [0, None]
    assert any(s.startswith("mlit_c28_2021@") for s in air["source_ids"])

    port = load(built, "places/port_passengers.json")
    assert [p["label"] for p in port["periods"]] == ["2023年", "2024年"]
    pp = {p["name"]: p for p in port["points"]}
    # どの年も乗降のない港は出さない。港名と同じ名前の都道府県（東京）も港として読む
    assert set(pp) == {"東京", "見本", "みほん", "ない"}
    # Wikidata にない港は国土地理院の地名から。ほかの都道府県の同じ名前の地名は使わない
    assert pp["ない"]["coord"] == [139.67, 35.69] and any(s.startswith("gsi_port_names@") for s in port["source_ids"])
    t = pp["東京"]
    assert t["id"] == f"port-13-{h('東京')}" and t["coord"] == [139.75, 35.7]   # 大阪府の同名の港と取り違えない
    assert t["values"] == [1200, 1500] and t["domestic"] == [1200, 1400]
    assert t["international"] == [None, 100]   # 外国航路の行がない年は値なし
    assert pp["みほん"]["municipality_id"] == "muni-14199"
    assert any(s.startswith("wikidata_ports@") for s in port["source_ids"])
    assert not any(s.startswith("mlit_airports") for s in port["source_ids"])
    # 空港・港の値は地域に割り振らない
    ids = {i["id"] for i in load(built, "indicators.json")["indicators"]}
    assert not ids & {"airport_passengers", "port_passengers"}


def _rows(paths, indicator, period, level="municipalities"):
    return {r["entity_id"]: r for r in load(paths, f"values/{indicator}/{period}/{level}.json")["rows"]}


def test_care_facilities(built):
    """介護保険施設の定員: 3種類の施設の定員の合計。「-」は0。政令指定都市は区の行を使う（#209）。"""
    rows = _rows(built, "care_facility_capacity", "2024-10-01")
    assert rows["muni-13199"]["value"] == 80 and rows["muni-13299"]["value"] == 250
    assert rows["muni-13499"]["value"] == 0 and rows["muni-13499"]["status"] == "observed"   # 「-」は該当なし
    assert rows["muni-14199"]["value"] == 70                     # 区の行（市全体の行は使わない）
    prefs = _rows(built, "care_facility_capacity", "2024-10-01", "prefectures")
    assert prefs["pref-13"]["value"] == 330
    # 65歳以上の人口1,000人あたり（分母は2025年国勢調査の市区町村の表）
    per = _rows(built, "care_facility_capacity_per_1000_elderly", "2024-10-01")
    r = per["muni-13299"]
    assert r["status"] == "derived" and r["numerator"] == 250
    assert r["value"] == pytest.approx(round(250 / r["denominator"] * 1000, 3))
    by = {i["id"]: i for i in load(built, "indicators.json")["indicators"]}
    assert by["care_facility_capacity"]["category"] == "医療・介護"
    assert "population_65_plus" not in by                      # 分母だけの指標は公開しない


def test_city_parks(built):
    """都市計画区域の住民1人あたりの都市公園の面積: カントリーパークを除く面積 ÷ 都市計画区域の人口（#210）。"""
    rows = _rows(built, "city_park_area_per_capita", "2025-03-31")
    assert rows["muni-13199"]["value"] == 2.0                  # 20ha ÷ 10万人
    r = rows["muni-13299"]
    assert r["numerator"] == 600000 and r["denominator"] == 50000 and r["value"] == 12.0   # カントリーパーク 0.5ha を引く
    assert rows["muni-13499"]["value"] is None and rows["muni-13499"]["status"] == "not_applicable"   # 都市計画区域がない
    assert rows["muni-14199"]["value"] is None and "市全体" in rows["muni-14199"]["note"]     # 区には割り振らない
    prefs = _rows(built, "city_park_area_per_capita", "2025-03-31", "prefectures")
    assert prefs["pref-13"]["numerator"] == 800000 and prefs["pref-13"]["denominator"] == 150000
    assert prefs["pref-14"]["value"] == 5.0                    # 政令指定都市は市全体の行で合計する


def test_sewerage(built):
    """汚水処理人口普及率: PDF の単語の位置で縦に並んだ表を読む（#211）。"""
    from tdm.ingest.mlit_sewerage import read_table
    period, munis, prefs = read_table(built.raw / "mlit_sewerage_2026" / "sewerage_2026.html")
    assert period == "2026-03-31"
    assert munis[("13", "区部")] == (100.0, True) and munis[("13", "かりの村")] == (60.0, False)
    assert prefs == {"13": 99.9, "14": 98.0}                   # 列をまたいだ都道府県の行も読む
    rows = _rows(built, "sewage_treatment_coverage", "2026-03-31")
    assert rows["muni-13299"]["value"] == 95.5 and rows["muni-13499"]["value"] == 60.0
    # 東京都の23区・政令指定都市の区は全体の値しかないので値なし
    assert rows["muni-13199"]["value"] is None and "100.0%" in rows["muni-13199"]["note"]
    assert rows["muni-14199"]["value"] is None and rows["muni-14199"]["status"] == "not_applicable"
    prefs = _rows(built, "sewage_treatment_coverage", "2026-03-31", "prefectures")
    assert prefs["pref-13"]["value"] == 99.9 and prefs["pref-14"]["value"] == 98.0


def test_waste(built):
    """1人1日あたりのごみの量とリサイクル率: 量（t）と人口から計算する。区は全体の値しかないので値なし（#264）。"""
    from tdm.ingest.env_waste import read_table
    table = read_table(built.raw / "env_waste_2024" / "waste_2024.xlsx")
    assert set(table) == set(fixture.WASTE) | {"48000"}
    per = _rows(built, "waste_per_person_day", "2024-04-01")
    r = per["muni-13299"]
    assert r["numerator"] == 16000 and r["denominator"] == 50000 * 365   # 計画収集＋直接搬入＋集団回収
    assert abs(r["value"] - 16000e6 / 50000 / 365) < 0.01
    assert abs(r["value"] - table["13299"]["per_person"]) < 1   # 表の値（整数）とほぼ同じ
    rec = _rows(built, "recycling_rate", "2024-04-01")["muni-13299"]
    assert rec["numerator"] == 1000 + 1800 + 500 and rec["denominator"] == 15500 + 500
    # 東京都の区・政令指定都市の区は値なし（0 にしない）
    for ward, word in (("muni-13199", "23区全体"), ("muni-14199", "市全体")):
        assert per[ward]["value"] is None and per[ward]["status"] == "not_applicable" and word in per[ward]["note"]
    # 都道府県は市区町村の分子・分母の合計。東京都は区の行（量0）ではなく23区全体の行を足す
    prefs = _rows(built, "waste_per_person_day", "2024-04-01", "prefectures")
    assert prefs["pref-13"]["numerator"] == 30000 + 16000 + 95
    assert prefs["pref-13"]["denominator"] == (100000 + 50000 + 300) * 365
    assert prefs["pref-14"]["numerator"] == 68000
    by = {i["id"]: i for i in load(built, "indicators.json")["indicators"]}
    assert by["recycling_rate"]["periods"][0]["label"] == "2024年度"


def test_care_certification_rate(built):
    """要介護認定率: 第1号被保険者の認定者数 ÷ 第1号被保険者数。保険者の名前で市区町村に合わせる（#265）。"""
    rows = _rows(built, "care_certification_rate", "2025-03-31")
    assert rows["muni-13199"]["numerator"] == 3800 and rows["muni-13199"]["denominator"] == 20000
    assert rows["muni-13199"]["value"] == 19.0   # 第4-1-1表の「その2」（第1号被保険者）の合計。「その1」（総数）ではない
    # 広域連合で運営している町村と政令指定都市の区は値なし
    assert rows["muni-13499"]["status"] == "not_applicable" and "広域連合" in rows["muni-13499"]["note"]
    assert rows["muni-14199"]["status"] == "not_applicable" and "市全体" in rows["muni-14199"]["note"]
    # 都道府県は広域連合を含む保険者の合計
    prefs = _rows(built, "care_certification_rate", "2025-03-31", "prefectures")
    assert prefs["pref-13"]["numerator"] == 3800 + 2520 + 90 and prefs["pref-13"]["denominator"] == 32400


def test_child_medical(built):
    """子どもの医療費の助成の対象年齢: 通院・入院の「◯歳年度末」。政令指定都市は市の制度を区にも入れる（#212）。"""
    out = _rows(built, "child_medical_age_outpatient", "2025-04-01")
    inp = _rows(built, "child_medical_age_inpatient", "2025-04-01")
    assert out["muni-13199"]["value"] == 18 and out["muni-13199"]["note"] == "所得制限なし。一部自己負担なし"
    assert out["muni-13299"]["value"] == 15 and inp["muni-13299"]["value"] == 18
    assert "所得制限は通院あり・入院なし" in out["muni-13299"]["note"]
    assert out["muni-13499"]["value"] == 6 and "小学校に入る前" in out["muni-13499"]["note"]   # 就学前
    assert inp["muni-13499"]["value"] == 22 and "大学など" in inp["muni-13499"]["note"]      # 名前の※
    assert out["muni-14199"]["value"] == 18 and out["muni-14199"]["note"].startswith("みほん市全体の制度")
    by = {i["id"]: i for i in load(built, "indicators.json")["indicators"]}
    assert all(p["levels"] == ["municipality"] for p in by["child_medical_age_outpatient"]["periods"])
    # 表に行のない市町村は値なしにして理由を書く
    from tdm.ingest import cfa_child_medical
    conn = connect(":memory:")
    init_schema(conn)
    conn.execute("PRAGMA foreign_keys = OFF")
    catalog = {k: d for k, d in load_indicators().items() if k == "child_medical_age_outpatient"}
    upsert_indicators(conn, catalog)
    for code, name in (("13299", "ためし市"), ("13599", "ない町")):
        conn.execute("INSERT INTO entities (entity_id, entity_type, name) VALUES (?, 'municipality', ?)", (f"muni-{code}", name))
    result = cfa_child_medical.ingest(conn, built.raw / "cfa_child_medical_2025" / "child_medical_2025.txt", "s",
                                      catalog, "2025-04-01")
    got = {r["entity_id"]: (r["value"], r["method_note"]) for r in conn.execute(
        "SELECT entity_id, value, method_note FROM observations")}
    assert got["muni-13599"] == (None, cfa_child_medical.NOT_LISTED_NOTE) and result["not_listed"] == ["muni-13599"]
    assert got["muni-13299"][0] == 15


def test_child_medical_rejects_other_period(built):
    from tdm.ingest import cfa_child_medical
    conn = connect(":memory:")
    init_schema(conn)
    with pytest.raises(ValueError, match="2025-04-01 時点"):
        cfa_child_medical.ingest(conn, built.raw / "cfa_child_medical_2025" / "child_medical_2025.txt", "s", {},
                                 "2024-04-01")


def test_water_fee(built):
    """水道料金（家庭用・1か月20m³）: 市区町村営の水道事業の料金。給水人口が住民の半分未満なら値なし（#213）。"""
    rows = _rows(built, "water_fee_household", "2024-04-01")
    assert rows["muni-13299"]["value"] == 3000 and rows["muni-13299"]["status"] == "observed"
    assert rows["muni-13499"]["value"] is None and "半分未満" in rows["muni-13499"]["note"]
    assert rows["muni-13199"]["value"] is None and "水道事業がなく" in rows["muni-13199"]["note"]
    assert rows["muni-14199"]["value"] == 2200 and rows["muni-14199"]["note"] == "みほん市全体の料金"
    by = {i["id"]: i for i in load(built, "indicators.json")["indicators"]}
    assert [p["label"] for p in by["water_fee_household"]["periods"]] == ["2024年度"]


def test_water_fee_suppliers(built):
    """都道府県営・企業団・隣の市の水道は設定の suppliers で、料金が地域ごとに違う企業団は area_tariffs で決める。"""
    from tdm.ingest import digital_water
    conn = connect(":memory:")
    init_schema(conn)
    conn.execute("PRAGMA foreign_keys = OFF")
    catalog = {k: d for k, d in load_indicators().items() if k == "water_fee_household"}
    upsert_indicators(conn, catalog)
    for code, name, region in [("13199", "サンプル区", "区部"), ("13299", "ためし市", "多摩"), ("13499", "かりの村", "島しょ"),
                               ("13599", "みほん町", "島しょ"), ("14191", "みほん市北区", "みほん市"),
                               ("14192", "みほん市南区", "みほん市")]:
        conn.execute("INSERT INTO entities (entity_id, entity_type, name, region) VALUES (?, 'municipality', ?, ?)",
                     (f"muni-{code}", name, region))
    cfg = {"fiscal_year": 2024, "suppliers": {"130001": ["13199"], "13299": ["13599"], "999999": ["13199"]},
           "area_tariffs": {"134996": ["13499"]}}
    result = digital_water.ingest(conn, built.raw / "digital_water_2024" / "water_supply_table_02.zip", "s",
                                  catalog, cfg)
    got = {r["entity_id"]: (r["value"], r["method_note"]) for r in conn.execute(
        "SELECT entity_id, value, method_note FROM observations")}
    assert got["muni-13199"] == (2560, "東京都の水道の料金")
    assert got["muni-13599"] == (3000, "ためし市の水道の料金")     # 隣の市の水道（市区町村コード5桁で書く）
    assert got["muni-13499"][0] is None and "かりの村が給水" in got["muni-13499"][1]
    assert got["muni-14191"] == got["muni-14192"] == (2200, "みほん市全体の料金")   # 政令指定都市は区にも市の料金
    assert result["missing_suppliers"] == ["999999"]           # その年度の表にない事業者は飛ばす
    with pytest.raises(ValueError, match="料金の項目"):       # 項目の名前が変わった表は止める
        digital_water.read_table(built.raw / "digital_water_2024" / "water_supply_table_02.zip", 2023)
    with pytest.raises(ValueError, match="2022.csv がありません"):
        digital_water.read_table(built.raw / "digital_water_2024" / "water_supply_table_02.zip", 2022)


def test_child_medical_repeated_row(built, tmp_path):
    # ページの境目でくり返された同じ行は1つにし、中身の違う同じ名前の行は止める
    from tdm.ingest.cfa_child_medical import read_table
    lines = (built.raw / "cfa_child_medical_2025" / "child_medical_2025.txt").read_text(encoding="utf-8").splitlines()
    row = next(line for line in lines if "ためし市" in line)
    f = tmp_path / "child_medical.txt"
    f.write_text("\n".join(lines + [row]) + "\n", encoding="utf-8")
    assert read_table(f)[1][("13", "ためし市")]["outpatient"] == 15
    f.write_text("\n".join(lines + [row.replace("15歳", "12歳")]) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="行が2つあります"):
        read_table(f)


def test_nagoya_right_page_name_typo():
    """名古屋市の表の見開き: 右ページの学校名が1つだけ誤植でも、人数が合えば左ページの名前で読む（#275）。"""
    from tdm.ingest.school_readers.nagoya import _spread
    left_rows = [("豊国", (5, 6, 11, 7, 8, 15, 9, 10, 19)), ("日比津", (20, 21, 41, 22, 23, 45, 24, 25, 49)),
                 ("なごやか", (6, 10, 16, 11, 13, 24, 10, 7, 17)), ("中村区計", (31, 37, 68, 40, 44, 84, 43, 42, 85))]
    left = "\n".join(f"{n}".ljust(12) + "".join(f"{v:8d}" for v in vals) for n, vals in left_rows)

    def right(names):
        rows = []
        for name, (_, v) in zip(names, left_rows):
            boys, girls = v[0] + v[3] + v[6], v[1] + v[4] + v[7]
            rows.append(f"   {boys}   {girls}   {boys + girls}   3   3   12   {name}")
        return "\n".join(rows)
    got = _spread("p", left, right(["豊国", "日比津", "日比津", "中村区計"]), 3, 3)
    assert [r[0] for r in got] == ["豊国", "日比津", "なごやか", "中村区計"] and all(r[3] for r in got)
    assert got[2][1] == 57 and got[2][2] == [16, 24, 17]
    # 2行違う・行の数が違う・区計の名前が違うときは読まない
    for names in (["豊国", "豊国", "日比津", "中村区計"], ["豊国", "日比津", "なごやか"], ["豊国", "日比津", "なごやか", "中区計"]):
        assert _spread("p", left, right(names), 3, 3) == [("(読めない見開き)", None, None, False)]


def test_nagoya_address_of_new_school():
    """P29 にない学校には所在地を付け、地図の位置を求められるようにする（#275）。"""
    from tdm.ingest.school_readers.nagoya import _schools
    rows = [("内山北", 12, [2] * 6, True), ("みやこ", 18, [3] * 6, True), ("千種区計", 30, [5] * 6, True)]
    got = {s.name: s.address for s in _schools("p", rows, "elementary", 6, 2026)}
    assert got == {"内山北": None, "みやこ": "名古屋市千種区内山一丁目4-15"}


def test_child_medical_numbered_marks(tmp_path):
    """令和8年度の表: 「※１」〜「※３」（名前との間に空白がある行もない行も）を読み、読めない行・注記のない印は止める（#275）。"""
    from tdm.ingest.cfa_child_medical import read_table
    f = tmp_path / "child_medical.txt"
    head = "こども医療費に対する助成の実施状況調査（令和８年４月１日時点）\n"
    rows = ("  愛知県   12    みほん市　※２     18歳年度末    24歳年度末    無   無   無   無\n"
            "  愛知県   36    ためし市 ※１     18歳年度末    24歳年度末    無   無   無   無\n"
            "  山口県   15    かり町※３       22歳年度末    22歳年度末    無   無   無   無\n"
            "  山口県   16    ふつう町        15歳年度末    18歳年度末    有   有   無   無\n")
    notes = ("※１　18歳年度末以降は学生医療として実施しており、対象の大学等に通う者に限る。\n"
             "※２　18歳年度末以降は学生医療として実施しており、対象は大学等に\n 通う者に限る。（一定の所得制限あり。）\n"
             "※３　18歳年度末以降は学生医療として実施しており、対象は大学等に通う者に限る。（居住要件あり。）\n")
    f.write_text(head + rows + notes, encoding="utf-8")
    period, t = read_table(f)
    assert period == "2026-04-01" and set(t) == {("23", "みほん市"), ("23", "ためし市"), ("35", "かり町"), ("35", "ふつう町")}
    assert t[("23", "みほん市")]["inpatient"] == 24
    assert t[("23", "みほん市")]["notes"][-1] == "18歳の年度末より後は、大学などに通う人だけが対象（一定の所得制限あり）"
    assert t[("23", "ためし市")]["notes"][-1] == "18歳の年度末より後は、対象の大学などに通う人だけが対象"
    assert t[("35", "かり町")]["notes"][-1].endswith("（居住要件あり）") and len(t[("35", "ふつう町")]["notes"]) == 2
    f.write_text(head + rows + notes.split("※３")[0], encoding="utf-8")
    with pytest.raises(ValueError, match="注記が読めません"):
        read_table(f)
    f.write_text(head + rows + "  山口県   17    よめない町   18歳年度末   18歳年度末   有（一部）   無   無   無\n" + notes, encoding="utf-8")
    with pytest.raises(ValueError, match="よめない町"):
        read_table(f)


def test_water_fee_without_fee(tmp_path):
    # 料金が0円か空欄の市町村営の水道事業は、0円にせず値なし
    import csv
    import io
    import zipfile
    from tdm.ingest import digital_water
    buf = io.StringIO()
    w = csv.DictWriter(buf, fixture.WATER_COLUMNS)
    w.writeheader()
    for code, fee in (("132993", "0"), ("134996", "")):
        for item, value in ((digital_water.FEE_ITEM, fee), (digital_water.POP_ITEM, "100")):
            w.writerow({k: "" for k in fixture.WATER_COLUMNS} | {
                "fiscal_year": "2024", "local_public_enterprise_code": code, "local_public_enterprise_name": "見本",
                "facility_code": "005", "cond_2_operating_entity": "4:町村営", "item_name": item, "item_value": value})
    w.writerow({k: "" for k in fixture.WATER_COLUMNS} | {
        "fiscal_year": "2024", "local_public_enterprise_code": "130001", "local_public_enterprise_name": "東京都",
        "facility_code": "001", "cond_2_operating_entity": "1:都道府県営", "item_name": digital_water.FEE_ITEM,
        "item_value": "2,560"})
    path = tmp_path / "water.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("data/2024.csv", buf.getvalue().encode("utf-8-sig"))
    conn = connect(":memory:")
    init_schema(conn)
    conn.execute("PRAGMA foreign_keys = OFF")
    catalog = {k: d for k, d in load_indicators().items() if k == "water_fee_household"}
    upsert_indicators(conn, catalog)
    for code in ("13299", "13499"):
        conn.execute("INSERT INTO entities (entity_id, entity_type, name) VALUES (?, 'municipality', '見本')", (f"muni-{code}",))
    result = digital_water.ingest(conn, path, "s", catalog, {"fiscal_year": 2024})
    got = {r["entity_id"]: (r["value"], r["method_note"]) for r in conn.execute(
        "SELECT entity_id, value, method_note FROM observations")}
    assert got["muni-13299"] == got["muni-13499"] == (None, digital_water.NO_FEE_NOTE)
    assert result["no_fee"] == 2 and result["unmatched"] == []


def _water_zip(tmp_path, years: dict[int, list[tuple]]) -> Path:
    """水道ダッシュボードの公開データの見本。years: 年度 → [(事業者コード, 事業の区分, 経営主体, 20m³の料金, 10m³の料金)]"""
    import csv
    import io
    import zipfile
    from tdm.ingest import digital_water
    path = tmp_path / "water.zip"
    with zipfile.ZipFile(path, "w") as z:
        for year, rows in years.items():
            buf = io.StringIO()
            w = csv.DictWriter(buf, fixture.WATER_COLUMNS)
            w.writeheader()
            for code, facility, entity, fee, fee10 in rows:
                for item, value in ((digital_water.FEE_ITEM, fee), (digital_water.FEE10_ITEM, fee10),
                                    (digital_water.POP_ITEM, 10_000_000)):
                    w.writerow({k: "" for k in fixture.WATER_COLUMNS} | {
                        "fiscal_year": str(year), "local_public_enterprise_code": code, "local_public_enterprise_name": f"見本{code}",
                        "facility_code": facility, "cond_2_operating_entity": entity, "item_name": item, "item_value": str(value)})
            z.writestr(f"data/{year}.csv", buf.getvalue().encode("utf-8-sig"))
    return path


def test_water_fee_fixes(tmp_path):
    """元の表の誤り（1m³あたりの単価や、超過料金を1m³分しか足していない20m³の料金）は、設定の fee_fixes で直すか値なしにする。
    安すぎる料金や、20m³と10m³の差が小さすぎる料金は、設定で確かめたものでなければ止める（#239）。"""
    from tdm.ingest import digital_water
    rows = [("132993", "005", "3:市営", 171, 102),      # 1m³あたりの単価が入っている → 直す
            ("134996", "005", "4:町村営", 1228, 1100),  # 超過料金を1m³分しか足していない → 値なし
            ("135992", "005", "4:町村営", 890, 440),    # 安いが料金表で確かめた
            ("141909", "001", "2:指定市営", 3759, 3721)]  # 差は小さいが前の年度と同じ（毎年同じ値の報告）
    path = _water_zip(tmp_path, {2023: [("141909", "001", "2:指定市営", 3759, 3721)], 2024: rows})
    catalog = {k: d for k, d in load_indicators().items() if k == "water_fee_household"}
    cfg = {"fiscal_year": 2024, "low_fee_floor": 1000, "min_step": 250,
           "fee_fixes": {"132993": {"table": 171, "fee": 3875, "note": "元の表の料金は1m³あたりの単価のため直した料金です"},
                         "134996": {"table": 1228, "note": "元の表の料金は誤りと見られるため、値を表示しません"},
                         "999999": {"table": 100, "note": "表にない事業者"}},
           "low_fees_checked": {"135992": 890}}

    def run(c):
        conn = connect(":memory:")
        init_schema(conn)
        conn.execute("PRAGMA foreign_keys = OFF")
        upsert_indicators(conn, catalog)
        for code in ("13299", "13499", "13599", "14190"):
            conn.execute("INSERT INTO entities (entity_id, entity_type, name) VALUES (?, 'municipality', '見本')",
                         (f"muni-{code}",))
        result = digital_water.ingest(conn, path, "s", catalog, c)
        return result, {r["entity_id"]: (r["value"], r["status"], r["method_note"]) for r in conn.execute(
            "SELECT entity_id, value, status, method_note FROM observations")}
    result, got = run(cfg)
    assert got["muni-13299"] == (3875, "observed", "元の表の料金は1m³あたりの単価のため直した料金です")
    assert got["muni-13499"] == (None, "missing", "元の表の料金は誤りと見られるため、値を表示しません")   # 0 にしない
    assert got["muni-13599"][:2] == (890, "observed") and got["muni-14190"][:2] == (3759, "observed")
    assert result["fixed"] == 2 and result["missing_fixes"] == ["999999"]
    # 元の表の料金が設定の table と違えば止める（表が直ったら確かめ直す）
    with pytest.raises(ValueError, match="設定の table"):
        run(cfg | {"fee_fixes": {"132993": {"table": 170, "fee": 3875, "note": "x"}}})
    # 確かめていない安い料金・差の小さい料金は止める
    with pytest.raises(ValueError, match="見本132993.*見本134996"):
        run(cfg | {"fee_fixes": {}})
    with pytest.raises(ValueError, match="見本135992"):
        run(cfg | {"low_fees_checked": {}})
    with pytest.raises(ValueError, match="low_fees_checked"):
        run(cfg | {"low_fees_checked": {"135992": 900}})
    # 前の年度がなければ、差の小さい料金は毎年の報告とは言えないので止める
    path.unlink()
    path = _water_zip(tmp_path, {2024: rows})
    with pytest.raises(ValueError, match="見本141909"):
        run(cfg)


def test_name_matching_uses_map_municipalities(built):
    # 過去の境界にしかない同じ名前の市（政令指定都市になる前の市など）と取り違えず、地図の区に入れる
    from tdm.ingest import cfa_child_medical, mlit_sewerage
    from tdm.regions import map_municipalities, wards_without_rows
    conn = connect(":memory:")
    init_schema(conn)
    conn.execute("PRAGMA foreign_keys = OFF")
    catalog = {k: d for k, d in load_indicators().items()
               if k in ("child_medical_age_outpatient", "sewage_treatment_coverage")}
    upsert_indicators(conn, catalog)
    for code, name, region, version in [("14201", "みほん市", None, "census2010"), ("14191", "みほん市北区", "みほん市", "census2020"),
                                        ("14192", "みほん市南区", "みほん市", "census2020"), ("13299", "ためし市", None, "census2020")]:
        conn.execute("INSERT INTO entities (entity_id, entity_type, name, region) VALUES (?, 'municipality', ?, ?)",
                     (f"muni-{code}", name, region))
        conn.execute("INSERT INTO boundaries (boundary_id, boundary_version, entity_id, reference_date, source_id, "
                     "geometry, bbox_west, bbox_south, bbox_east, bbox_north) VALUES (?, ?, ?, '2020', 's', '{}', 0, 0, 0, 0)",
                     (f"b:{code}", version, f"muni-{code}"))
    assert [r["entity_id"] for r in map_municipalities(conn)] == ["muni-13299", "muni-14191", "muni-14192"]
    cfa_child_medical.ingest(conn, built.raw / "cfa_child_medical_2025" / "child_medical_2025.txt", "s", catalog, "2025-04-01")
    mlit_sewerage.ingest(conn, built.raw / "mlit_sewerage_2026" / "sewerage_2026.html", "s", catalog, "2026-03-31")
    got = {(r["entity_id"], r["indicator_id"]): (r["value"], r["status"]) for r in conn.execute(
        "SELECT entity_id, indicator_id, value, status FROM observations")}
    assert got[("muni-14191", "child_medical_age_outpatient")] == (18, "observed")
    assert got[("muni-14192", "sewage_treatment_coverage")] == (None, "not_applicable")
    assert not any(e == "muni-14201" for e, _ in got)          # 今はない市には入れない
    assert wards_without_rows(conn, {"muni-14191"}) == ["muni-14192"]
