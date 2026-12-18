"""コマンドライン: python -m tdm <command>

  init        管理用DBを作る
  fetch       出典ファイルを取得する（download_url がない出典は取得先を案内する）
  ingest      data/raw の元ファイルを取り込み、派生指標を計算する
  validate    DBの内容を検証する
  export      公開用ファイルを生成する
  build       ingest → validate → export を続けて実行する
  fixture     架空データで build を実行する（開発・CI用）
  prepare     大きな元データを町丁・字等ごとの集計にまとめる（Actions「Prepare derived sources」用、#123）
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import time
import tempfile
from collections import Counter
from datetime import datetime
from pathlib import Path

from . import fixture
from .config import DEFAULT_PATHS, Paths, load_censuses, load_indicators, load_sources
from .db import (connect, create_secondary_indexes, delete_area_observations, drop_secondary_indexes, init_schema,
                 tune_for_bulk_load, upsert_indicators)
from .derive import derive_change, derive_density, derive_land_median, derive_multi_year_sum, derive_rate
from .export import comparable_areas, export_release
from .fetch import FetchError, fetch_source, source_prefectures
from .ingest import (cfa_childcare, estat_boundary, estat_census_history, estat_census_municipal, estat_foreign,
                     estat_housing, derived_towns, estat_commerce, estat_economic_census, estat_school_basic, estat_school_municipal,
                     gsi_area, jma_normals,
                     estat_small_area, maff_agri_output, meti_manufacturing, mhlw_vital,
                     keishicho_crime, kokode_nurseries, mext_school_aid, school_counts, school_readers,
                     mlit_facilities, mlit_inbound, mlit_landprice, mlit_road_census, mlit_stations, mlit_transport,
                     nier_gakuryoku,
                     cultural_properties, michi_no_eki, npa_crime_stats, npa_traffic, police_crime_opendata, soumu_election, soumu_finance,
                     soumu_furusato, ssds_municipal, mhlw_medical, mhlw_care, mhlw_kaigo_jigyo, mlit_parks, mlit_sewerage,
                     env_waste,
                     cfa_child_medical, digital_water,
                     soumu_tax, tokyo_childcare,
                     tokyo_election,
                     tokyo_foreign, tokyo_jhs_progress, tokyo_nurseries, tokyo_schools, tokyo_street_trees)
from .regions import selected_prefectures
from .regroup import regroup_municipalities
from .sources import find_files, register_source
from .validate import validate
from .progress import progress

def cmd_fetch(paths: Paths, keys: list[str]) -> int:
    sources = load_sources()
    prefs = selected_prefectures()
    failed = 0
    for key in keys or list(sources):
        started = time.monotonic()
        try:
            files = fetch_source(key, sources[key], paths.raw / key, prefs=prefs)
        except (FetchError, OSError) as e:
            print(f"取得失敗: {e}", file=sys.stderr)
            failed += 1
            continue
        print(f"[{key}] {len(files)} ファイルを取得しました（{time.monotonic() - started:.0f} 秒）")
        for f in files[:12]:
            print(f"  {f.relative_to(paths.raw / key)} ({f.stat().st_size:,} bytes)")
        if len(files) > 12:
            print(f"  …ほか {len(files) - 12} ファイル")
    return 1 if failed else 0


def ingest_all(paths: Paths, overrides: dict | None = None, prefs: list[str] | None = None) -> dict:
    sources, catalog, censuses = load_sources(), load_indicators(), load_censuses()
    prefs = prefs or selected_prefectures()
    conn = connect(paths.db)
    tune_for_bulk_load(conn)
    init_schema(conn)
    drop_secondary_indexes(conn)
    upsert_indicators(conn, catalog)
    result: dict = {}
    with conn:
        # 古い時点から取り込み、地域名は最新の境界の名称で上書きされるようにする
        # 同じ名前でまとめる町丁・字等は、最新の境界で決めて過去の時点にも当てる（#183）
        aliases = _SameNameAliases(paths, sources, censuses[-1])
        for census in censuses:
            latest = census is censuses[-1]
            try:
                result.update(_ingest_census(conn, paths, census, sources, catalog, overrides, prefs, aliases))
            except FileNotFoundError as e:
                if latest:
                    raise
                # 過去の時点の元ファイルがなければ、その時点を除いて続ける
                result[census["label"]] = f"元ファイルがないため除外（{e}）"
        progress("国勢調査の取込が終わった")
        latest_version = censuses[-1]["boundary_version"]
        # 市区町村の値だけの国勢調査（2025年や、過去の昼間人口・外国人の表）。2025年は最新の境界の面積で
        # 人口密度、前回の調査からの増減率も出す
        result.update(_ingest_municipal_census(conn, paths, sources, catalog, overrides, censuses[-1], prefs))
        # 境界がまだない新しい時点の町丁・字等の値（2025年の小地域集計）を、最新の境界の町丁・字等に重ねる（#263）
        result.update(_ingest_small_area_update(conn, paths, sources, catalog, overrides, censuses[-1], prefs))
        # 過去の時点の市区町村の値を、地図の市区町村の区域に組み替える（編入した市に旧町村の値を足す。#125）。
        # 増減率より先に行う
        for c in censuses[:-1]:
            result[f"{c['label']} 市区町村の組み替え"] = regroup_municipalities(conn, catalog, c, latest_version)
        progress("過去の市区町村の値を今の区域に組み替えた")
        # 前回からの増減率は全時点を取り込んだあとに計算する（境界の比較に最新の境界を使う）
        comparable = {c["period"]: comparable_areas(conn, c["boundary_version"], latest_version)
                      for c in censuses[:-1]}
        for indicator_id, d in catalog.items():
            if d["kind"] == "change":
                result[indicator_id] = derive_change(conn, indicator_id, d, catalog[d["base"]],
                                                     censuses, comparable)
        progress("増減率を計算した")
        # 国勢調査以外の出典（犯罪・交通事故・駅など）。地域IDは最新の境界の町丁・字等を使う
        result.update(_ingest_other_sources(conn, paths, sources, catalog, overrides,
                                            latest_version, prefs))
        progress("国勢調査以外の出典を取り込んだ")
        # 地価公示・地価調査の地点の価格を、市区町村・都道府県の中央値にまとめる（#137）
        for indicator_id, d in catalog.items():
            if d.get("land_median"):
                result[indicator_id] = derive_land_median(conn, indicator_id, d, catalog)
        # 複数年の合計（例: 犯罪の5年合計）は率より先に作り、率も合計から計算する
        for indicator_id, d in catalog.items():
            if d.get("multi_year_total"):
                result[f"{indicator_id} 合計"] = derive_multi_year_sum(
                    conn, indicator_id, d, int(d["multi_year_total"]))
        for indicator_id, d in catalog.items():
            if d.get("denominator_indicator"):
                result[indicator_id] = derive_rate(conn, indicator_id, d, catalog)
        progress("率を計算した")
        create_secondary_indexes(conn)
        progress("索引を作った")
    conn.close()
    return result


def _ingest_municipal_census(conn, paths: Paths, sources: dict, catalog: dict,
                        overrides: dict | None, last_census: dict, prefs: list[str] | None = None) -> dict:
    result: dict = {}
    for key, cfg in sources.items():
        if cfg.get("kind") != "census_municipal":
            continue
        if cfg.get("per_prefecture"):
            # 都道府県ごとの表（平成22年の従業地・通学地集計など）は、取得した都道府県の分をつなげる
            by_pref = _prefecture_files(paths, key, cfg, prefs or selected_prefectures())
            files = [fs[0] for _, fs in sorted(by_pref.items())]
        else:
            files = find_files(paths.raw / key, cfg["files"])[:1]
        if not files:
            result[key] = "元ファイルがないため除外"
            continue
        src = register_source(conn, key, cfg, files, overrides)
        # extra_tables: 同じファイルから別の行（例: 女の行）を別の表として読む（子ども女性比、#203）
        for variant in [cfg] + [dict(cfg, official_density=False, **extra) for extra in cfg.get("extra_tables", [])]:
            result.update(_ingest_municipal_census_table(conn, key, variant, files, src, catalog, last_census))
    return result


# 境界がまだない時点の町丁・字等（2025年）で、2020年の境界と地域コード・名前が合わない地域の注記（#263）
UPDATE_UNMATCHED_NOTE = "{label}の町丁・字等の境界はまだ公表されておらず、{base}の境界と地域コード・名前が合わないため値なし"
UPDATE_REORGANIZED_NOTE = "区の再編などで市区町村のコードが変わり、{label}の表に{base}の地域コードの町丁・字等がないため値なし"
UPDATE_CARVED_NOTES = {
    estat_small_area.CARVED: "{label}の表に{base}の境界にない町丁・字等ができており、この町丁・字等の区域の一部が"
                             "そこへ分かれたとみられるため値なし",
    estat_small_area.CARVED_MUNICIPALITY: "{label}の表に{base}の境界にない町丁・字等ができており、どの町丁・字等から"
                                          "分かれたか分からないため、この市区町村の町丁・字等はすべて値なし",
}


def _carved_areas(conn, path: Path, cfg: dict, population: dict, keys: dict[str, str], pref: str,
                  before_period: str) -> dict[str, str]:
    """estat_small_area.carved_areas に、表（市区町村の行を含む）・地域の名前・前回（境界の時点）の人口を渡す（#263）。"""
    table = estat_small_area.read_files_table(path, cfg.get("encoding", "cp932"), names=True,
                                              columns=cfg.get("columns"))
    same = estat_small_area.same_name_keys(conn, estat_small_area.small_area_rows(table), keys, pref)
    names = {r[0]: r[1] or "" for r in conn.execute(
        "SELECT entity_id, name FROM entities WHERE entity_type = 'small_area' AND entity_id LIKE ?",
        (f"area-{pref}%",))}
    before: dict[str, float] = {}
    merged: dict[str, str] = {}   # 前回に秘匿処理で値を合算した地域 → 合算先
    for entity_id, value, note in conn.execute(
            """SELECT entity_id, value, coverage_note FROM observations WHERE indicator_id = 'population_total'
                 AND definition_version = ? AND period_start = ? AND dimension_key = 'all' AND entity_id LIKE ?""",
            (population["definition_version"], before_period, f"area-{pref}%")):
        if value is not None:
            before[entity_id] = value
        elif note and (m := re.search(r"地域コード (\d{11})", note)) and m[1] in keys:
            merged[entity_id] = keys[m[1]]
    return estat_small_area.carved_areas(table, keys, same, names, before, table.column(population["column"]),
                                         merged)


def _ingest_small_area_update(conn, paths: Paths, sources: dict, catalog: dict, overrides: dict | None,
                              last_census: dict, prefs: list[str] | None = None) -> dict:
    """境界がまだ公表されていない新しい時点の国勢調査の町丁・字等の表（kind = census_small_area。2025年の小地域集計）を、
    最新の境界（2020年）の町丁・字等に入れる（#263）。

    地域コードと名前が最新の境界と同じ町丁・字等だけ値を入れ（estat_small_area.same_name_keys）、ほかの町丁・字等は
    値なし（not_applicable）と理由を書く。区域が少し変わってもコード・名前が同じなら同じ地域として扱う（境界が
    公表されたら、その境界の時点として取り込み直す）。表の市区町村・都道府県の行は使わない（市区町村の値は
    kind = census_municipal の表から）。人口密度は最新の境界の面積で、増減率は最新の時点（2020年）からを計算する。"""
    cfgs = {k: c for k, c in sources.items() if c.get("kind") == "census_small_area"}
    result: dict = {}
    if not cfgs:
        return result
    prefs = prefs or selected_prefectures()
    version, base_label = last_census["boundary_version"], last_census["label"]
    keys_by_pref: dict[str, dict[str, str]] = {}
    periods: dict[str, dict] = {}
    # 区域の一部が新しい町丁・字等に分かれたとみる地域は、人口の表で都道府県ごとに1回決めて、どの表にも当てる
    carved: dict[tuple[str, str], dict[str, str]] = {}
    for key, cfg in cfgs.items():
        if cfg["table"] != catalog["population_total"]["table"]:
            continue
        label = cfg.get("label", cfg["period"][:4] + "年")
        for pref, fs in sorted(_prefecture_files(paths, key, cfg, prefs).items()):
            keys_by_pref.setdefault(pref, estat_boundary.area_keys(conn, version, pref))
            found = _carved_areas(conn, fs[0], cfg, catalog["population_total"], keys_by_pref[pref], pref,
                                  last_census["period"])
            carved[(cfg["period"], pref)] = {e: UPDATE_CARVED_NOTES[kind].format(label=label, base=base_label)
                                             for e, kind in found.items()}
            _add_counts(result, f"{key} 区域が分かれたとみた地域", {
                **Counter(found.values()),
                "municipality_codes": sorted({e[5:10] for e, kind in found.items()
                                              if kind == estat_small_area.CARVED_MUNICIPALITY})})
    for key, cfg in cfgs.items():
        files = _prefecture_files(paths, key, cfg, prefs)
        if not files:
            result[key] = "元ファイルがないため除外"
            continue
        src = register_source(conn, key, cfg, [f for fs in files.values() for f in fs], overrides)
        period = (cfg["period"], cfg["period"], "point")
        label = cfg.get("label", cfg["period"][:4] + "年")
        periods[cfg["period"]] = {"period": cfg["period"], "label": label, "boundary_version": version}
        notes = (UPDATE_UNMATCHED_NOTE.format(label=label, base=base_label),
                 UPDATE_REORGANIZED_NOTE.format(label=label, base=base_label))
        targets = {i: d for i, d in catalog.items()
                   if d.get("table") == cfg["table"] and "small_area" in d.get("levels", [])}
        for pref, fs in sorted(files.items()):
            progress(f"国勢調査 {label}の町丁・字等: {key} {pref}")
            if pref not in keys_by_pref:
                keys_by_pref[pref] = estat_boundary.area_keys(conn, version, pref)
            keys = keys_by_pref[pref]
            table = estat_small_area.small_area_rows(estat_small_area.read_files_table(
                fs[0], cfg.get("encoding", "cp932"), names=True, columns=cfg.get("columns"),
                dimension=cfg.get("dimension")))
            split = carved.get((cfg["period"], pref), {})
            same = {k: e for k, e in estat_small_area.same_name_keys(conn, table, keys, pref).items()
                    if e not in split}
            _add_counts(result, f"{key} 境界と合う地域", {"keys": len(same), "boundary_keys": len(keys)})
            for indicator_id, d in targets.items():
                missing = _missing_columns(d, table)
                if missing:
                    raise KeyError(f"{key}: {indicator_id} の列 {missing} が {fs[0].name} にありません（列名 {table.labels}）")
                fn = (estat_small_area.ingest_ratio if d["kind"] == "ratio"
                      else estat_small_area.ingest_counts)
                r = fn(conn, table, src, indicator_id, d, period, same)
                r["not_applicable"] = estat_small_area.insert_missing_areas(
                    conn, keys, table, src, indicator_id, d, period, *notes, notes=split)
                _add_counts(result, f"{key} {indicator_id}", r)
    small_areas = {r[0] for r in conn.execute(
        "SELECT entity_id FROM boundaries WHERE boundary_version = ? AND entity_id LIKE 'area-%'", (version,))}
    tables = {c["table"] for c in cfgs.values()}
    for period, pseudo in sorted(periods.items()):
        for indicator_id, d in catalog.items():
            if "small_area" not in d.get("levels", []):
                continue
            if d["kind"] == "density" and catalog[d["numerator"]].get("table") in tables:
                result[f"{pseudo['label']} 町丁・字等 {indicator_id}"] = {"rows": derive_density(
                    conn, indicator_id, d, catalog[d["numerator"]], version, period, entity_prefix="area-")}
            elif d["kind"] == "change" and catalog[d["base"]].get("table") in tables:
                # 前回（最新の境界の時点）の値は同じ境界の上にあるので、どの町丁・字等も比べられる
                result[f"{pseudo['label']} 町丁・字等 {indicator_id}"] = derive_change(
                    conn, indicator_id, d, catalog[d["base"]], [last_census, pseudo],
                    {last_census["period"]: small_areas}, entity_prefix="area-")
    return result


def _ingest_municipal_census_table(conn, key: str, cfg: dict, files: list, src: str, catalog: dict,
                                   last_census: dict) -> dict:
    result: dict = {}
    parts = [estat_census_municipal.read_table(f, cfg["columns"], cfg.get("filters"),
                                               cfg.get("encoding", "cp932"), cfg.get("row_codes"))
             for f in files]
    table = estat_small_area.Table(parts[0].labels, [r for t in parts for r in t.rows], True)
    period = (cfg["period"], cfg["period"], "point")
    for indicator_id, d in catalog.items():
        # municipal_table: 町丁・字等の値は小地域の表（table）から、市区町村・都道府県の値はこの表からも取る（#102）
        if cfg["table"] not in (d.get("table"), d.get("municipal_table")):
            continue
        missing = _missing_columns(d, table)
        if missing:
            # 調査の年によって国籍の区分が違う（例: 2010年の表にインドはない）。その年は値なし
            result[f"{key} {indicator_id}"] = f"列 {missing} がないため対象外"
            continue
        fn = (estat_small_area.ingest_ratio if d["kind"] == "ratio"
              else estat_small_area.ingest_counts)
        if cfg.get("replace_municipal_values"):
            # 統計局の不詳補完値の表（#154）: 小地域の表から取り込んだ同じ時点の市区町村・都道府県の値を置き換える
            delete_area_observations(conn, indicator_id, cfg["period"], keep_source=src)
            rows = table
        else:
            rows = _without_ingested(conn, table, indicator_id, d, period)
        result[f"{key} {indicator_id}"] = fn(conn, rows, src, indicator_id, d, period)
    pseudo = {"period": cfg["period"], "label": cfg.get("label", cfg["period"][:4] + "年"),
              "boundary_version": last_census["boundary_version"]}
    for indicator_id, d in catalog.items():
        if d["kind"] == "density" and cfg.get("official_density") and d["numerator"] == "population_total":
            # 市区町村・都道府県の人口密度は国勢調査の表の面積・人口密度から（統計局の公表値に合わせる。#154）
            result[f"{key} {indicator_id}"] = estat_census_municipal.ingest_official_density(
                conn, table, src, indicator_id, d, period)
        elif d["kind"] == "density" and catalog[d["numerator"]].get("table") == cfg["table"]:
            result[f"{key} {indicator_id}"] = {"rows": derive_density(
                conn, indicator_id, d, catalog[d["numerator"]], last_census["boundary_version"],
                cfg["period"])}
        elif d["kind"] == "change" and catalog[d["base"]].get("table") == cfg["table"]:
            # 前回（最新の小地域まである国勢調査）→ 今回。今回は市区町村だけなので境界の比較は要らない
            result[f"{key} {indicator_id}"] = derive_change(
                conn, indicator_id, d, catalog[d["base"]], [last_census, pseudo], {})
            if "前回の人口" in table.labels and d["base"] == "population_total":
                # 都道府県は表の都道府県の行の今回・前回の人口から（区の再編などで市区町村がそろわなくても出す）
                result[f"{key} {indicator_id} 都道府県"] = estat_census_municipal.ingest_prefecture_change(
                    conn, table, src, indicator_id, d, period)
    return result


def _missing_columns(d: dict, table) -> list[list[str]]:
    """国勢調査の表を使う指標が参照する列のうち、表にないもの。column・numerator_column は候補の並び
    （どれか1つがあればよい）、sum_columns などは候補の並びの並び。"""
    groups: list[list[str]] = []
    for k in ("column", "numerator_column"):
        if d.get(k) is not None:
            groups.append(d[k] if isinstance(d[k], list) else [d[k]])
    for k in ("sum_columns", "numerator_sum_columns", "denominator_sum_columns", "denominator_subtract_columns"):
        groups.extend(d.get(k) or [])
    missing = []
    for g in groups:
        try:
            table.column(g)
        except KeyError:
            missing.append(g)
    return missing


def _without_ingested(conn, table, indicator_id: str, d: dict, period: tuple) -> "estat_small_area.Table":
    """小地域の表から市区町村の値を取り込み済みの時点（2020年の外国人の割合など）は、その市区町村の行を除く
    （同じ地域・時点の値が出典違いで2つにならないように）。"""
    if not d.get("municipal_table"):
        return table
    done = {r[0] for r in conn.execute(
        """SELECT entity_id FROM observations WHERE indicator_id = ? AND period_start = ?
           AND entity_id LIKE 'muni-%'""", (indicator_id, period[0]))}
    if not done:
        return table
    rows = [r for r in table.rows if f"muni-{r['KEY_CODE']}" not in done]
    return estat_small_area.Table(table.labels, rows, table.prefecture_rows)


def _ingest_other_sources(conn, paths: Paths, sources: dict, catalog: dict,
                          overrides: dict | None, boundary_version: str, prefs: list[str]) -> dict:
    result: dict = {}
    school_tables: list[dict] = []
    tree_files: list[tuple] = []
    nursery_files: list[tuple] = []
    gazetteers: dict = {}
    traffic_indexes: dict = {}   # 交通事故の年ごとのファイルで境界の索引を使い回す
    airport_tables: list[tuple] = []   # 空港・港は位置の出典と合わせて、すべての年を読んでから取り込む
    port_tables: list[tuple] = []
    transport_locations: dict = {}
    michi: dict[str, list] = {}       # 道の駅の一覧と位置（ほかの出典がそろってから取り込む）
    count_sources: list[tuple] = []   # 東京都以外の学校の児童・生徒数（P29 の点を取り込んでから付ける）
    kokode: tuple | None = None        # ここdeサーチの保育所など（位置参照情報をそろえてから取り込む）
    cultural: tuple | None = None      # 国指定文化財（位置参照情報をそろえてから取り込む）
    block_points: tuple | None = None  # 全国の位置参照情報（街区レベル、都道府県ごと）
    keys_cache: dict[str, dict[str, str]] = {}

    def town_keys(version: str) -> dict[str, str]:
        """町丁・字等ごとの集計の KEY_CODE → 地域ID（同じ名前でまとめた地域は1つに。#183）。"""
        if version not in keys_cache:
            keys_cache[version] = estat_boundary.area_keys(conn, version)
        return keys_cache[version]

    for key, cfg in sources.items():
        kind = cfg.get("kind")
        if kind not in ("keishicho_crime", "mlit_stations", "tokyo_schools",
                        "isj_gazetteer", "tokyo_foreign", "npa_traffic", "mlit_landprice",
                        "soumu_tax", "tokyo_childcare", "tokyo_street_trees", "tokyo_election",
                        "tokyo_nurseries", "soumu_furusato", "tokyo_jhs_progress", "mlit_inbound",
                        "nier_gakuryoku", "estat_school_basic", "estat_school_classes", "estat_school_progress", "mlit_schools",
                        "soumu_juki_foreign", "soumu_juki_total", "moj_zairyu_foreign", "estat_housing_income",
                        "estat_housing_stock", "estat_housing_members", "mhlw_tfr", "mhlw_life_table", "estat_census_history",
                        "estat_economic_census", "estat_economic_census_town_industry",
                        "estat_economic_census_municipal_industry", "ssds_municipal", "mhlw_medical_facilities", "mhlw_care_facilities",
                        "mlit_city_parks", "mlit_sewerage", "env_waste", "mhlw_kaigo_jigyo", "cfa_child_medical", "digital_water_supply", "mlit_landsurvey", "jma_normals", "npa_crime_stats",
                        "police_crime_opendata", "mext_school_aid", "maff_agri_output", "maff_agri_prefecture",
                        "meti_manufacturing",
                        "estat_commerce", "mlit_airports", "mlit_airport_locations", "mlit_ports", "wikidata_ports",
                        "gsi_airports", "gsi_ports", "soumu_election", "soumu_fiscal_indicators",
                        "soumu_settlement", "soumu_tax_collection", "gsi_area", "land_use_cells", "urban_land_use_cells",
                        "town_elevation", "town_slope", "town_slope_land_use", "land_use_tiles", "farmland_areas",
                        "vegetation_areas",
                        "school_counts", "kokode_nurseries", "cfa_childcare", "isj_block_points",
                        "mlit_michi_no_eki", "gsi_michi_no_eki", "wikidata_michi_no_eki",
                        "kunishitei_cultural_properties", "mlit_road_census"):
            continue
        if cfg.get("per_prefecture"):
            # 都道府県ごとの出典は、今回の対象の都道府県のファイルだけを使う（キャッシュにほかの都道府県があっても）
            files = [f for fs in _prefecture_files(paths, key, cfg, prefs).values() for f in fs]
        else:
            files = find_files(paths.raw / key, cfg["files"])
        if not files:
            result[key] = "元ファイルがないため除外"
            continue
        src = register_source(conn, key, cfg, files, overrides)
        progress(f"取込: {key}")
        if kind == "mlit_airports":
            airport_tables.append((int(cfg["year"]), files[0], src))
        elif kind == "mlit_ports":
            port_tables.append((int(cfg["year"]), files, src))
        elif kind in ("mlit_michi_no_eki", "gsi_michi_no_eki", "wikidata_michi_no_eki"):
            michi.setdefault(kind, []).append((files[0], src, cfg))
        elif kind == "kunishitei_cultural_properties":
            cultural = (key, files[0], src)
        elif kind == "mlit_airport_locations":
            transport_locations["airport"] = (files, src)
        elif kind == "gsi_airports":
            transport_locations.setdefault("airport_extra", []).extend((f, src) for f in files)
        elif kind in ("wikidata_ports", "gsi_ports"):
            transport_locations.setdefault("port", []).extend((f, src, kind) for f in files)
        elif kind == "tokyo_schools":
            school_tables += tokyo_schools.tables_of(files, cfg, src)
        elif kind == "school_counts":
            count_sources.append((key, files, src, cfg))
        elif kind == "kokode_nurseries":
            kokode = (key, _prefecture_files(paths, key, cfg, prefs), src)
        elif kind == "isj_block_points":
            block_points = (_prefecture_files(paths, key, cfg, prefs), src)
        elif kind == "cfa_childcare":
            result[key] = cfa_childcare.ingest(conn, files[0], src, catalog, int(cfg["year"]), prefs)
        elif kind == "isj_gazetteer":
            gazetteers[cfg.get("level", "block")] = (files[0], src)
        elif kind == "keishicho_crime":
            y = cfg["year"]
            period = (f"{y}-01-01", f"{y}-12-31", "calendar_year")
            result[key] = keishicho_crime.ingest(conn, files[0], src, catalog, period, boundary_version,
                                                 cfg.get("encoding", "cp932"))
        elif kind == "npa_traffic":
            y = cfg["year"]
            period = (f"{y}-01-01", f"{y}-12-31", "calendar_year")
            result[key] = npa_traffic.ingest(conn, files[0], src, catalog, period, boundary_version,
                                             cfg.get("encoding", "cp932"), source_prefectures(cfg, prefs),
                                             traffic_indexes)
        elif kind == "tokyo_foreign":
            period = (cfg["period"], cfg["period"], "point")
            result[key] = tokyo_foreign.ingest(conn, files[0], src, catalog, period,
                                               cfg.get("encoding", "utf-8-sig"))
        elif kind in ("soumu_juki_foreign", "soumu_juki_total"):
            result[key] = estat_foreign.ingest_juki(conn, files[0], src, catalog,
                                                    (cfg["period"], cfg["period"], "point"), kind)
        elif kind == "moj_zairyu_foreign":
            result[key] = estat_foreign.ingest_zairyu(conn, files[0], src, catalog,
                                                      (cfg["period"], cfg["period"], "point"), cfg.get("sheet"))
        elif kind == "estat_housing_income":
            result[key] = estat_housing.ingest_income(conn, files[0], src, catalog,
                                                      (cfg["period"], cfg["period"], "point"))
        elif kind == "estat_housing_members":
            result[key] = estat_housing.ingest_members(conn, files[0], src, catalog,
                                                       (cfg["period"], cfg["period"], "point"))
        elif kind == "estat_housing_stock":
            result[key] = estat_housing.ingest_stock(conn, files[0], src, catalog,
                                                     (cfg["period"], cfg["period"], "point"))
        elif kind in ("estat_economic_census", "estat_economic_census_town_industry"):
            result[key] = estat_economic_census.ingest(conn, files, src, catalog,
                                                       (cfg["period"], cfg["period"], "point"),
                                                       boundary_version, cfg.get("encoding", "cp932"), kind)
        elif kind == "estat_economic_census_municipal_industry":
            result[key] = estat_economic_census.ingest_municipal_industry(
                conn, files[0], src, catalog, (cfg["period"], cfg["period"], "point"))
        elif kind == "mhlw_medical_facilities":
            result[key] = mhlw_medical.ingest(conn, files, src, catalog, (cfg["period"], cfg["period"], "point"))
        elif kind == "ssds_municipal":
            result[key] = ssds_municipal.ingest(conn, files[0], src, catalog, (cfg["period"], cfg["period"], "point"))
        elif kind == "mhlw_care_facilities":
            result[key] = mhlw_care.ingest(conn, files[0], src, catalog, (cfg["period"], cfg["period"], "point"))
        elif kind == "mlit_city_parks":
            result[key] = mlit_parks.ingest(conn, files[0], src, catalog, (cfg["period"], cfg["period"], "point"))
        elif kind == "mlit_sewerage":
            result[key] = mlit_sewerage.ingest(conn, files[0], src, catalog, cfg["period"])
        elif kind == "env_waste":
            y = int(cfg["fiscal_year"])
            result[key] = env_waste.ingest(conn, files[0], src, catalog, (f"{y}-04-01", f"{y + 1}-03-31", "fiscal_year"))
        elif kind == "mhlw_kaigo_jigyo":
            result[key] = mhlw_kaigo_jigyo.ingest(conn, files, src, catalog, (cfg["period"], cfg["period"], "point"))
        elif kind == "cfa_child_medical":
            result[key] = cfa_child_medical.ingest(conn, files[0], src, catalog, cfg["period"])
        elif kind == "digital_water_supply":
            result[key] = digital_water.ingest(conn, files[0], src, catalog, cfg)
        elif kind == "npa_crime_stats":
            result[key] = npa_crime_stats.ingest(conn, files[0], src, catalog, int(cfg["year"]),
                                                 cfg.get("encoding", "cp932"))
        elif kind == "police_crime_opendata":
            # 都道府県警察ごとの出典（prefectures に1つだけ書く）。5年分の年計から町丁目の合計を作る
            pref = cfg["prefectures"][0]
            # 町丁目の名前で地図に対応付けられない行は、位置参照情報（大字・町丁目）の代表点で地図の小地域に入れる
            pkey = cfg.get("town_points", "")
            points = _prefecture_files(paths, pkey, sources[pkey], [pref]).get(pref, []) if pkey in sources else []
            if points:
                register_source(conn, pkey, sources[pkey], points, overrides)
            result[key] = police_crime_opendata.ingest(conn, files, src, catalog, pref,
                                                       [int(y) for y in cfg["years"]], boundary_version,
                                                       cfg.get("no_incident", []), points)
        elif kind == "estat_census_history":
            result[key] = estat_census_history.ingest(conn, files[0], src, catalog)
        elif kind == "maff_agri_output":
            result[key] = maff_agri_output.ingest(conn, files[0], src, catalog)
        elif kind == "maff_agri_prefecture":
            result[key] = maff_agri_output.ingest_prefectures(conn, files[0], src, catalog, int(cfg["year"]))
        elif kind == "meti_manufacturing":
            result[key] = meti_manufacturing.ingest(conn, files[0], src, catalog)
        elif kind == "estat_commerce":
            result[key] = estat_commerce.ingest(conn, files, src, catalog, int(cfg["year"]))
        elif kind == "mhlw_tfr":
            # ベイズ推定の合計特殊出生率は5年分の出生をまとめた1つの値。multi_year（年計の合計）とは違い、
            # スライドバーの時点として並べたいので年の時点として扱い、表示名は period_labels で付ける
            result[key] = mhlw_vital.ingest_tfr(conn, files[0], src, catalog,
                                                (f"{cfg['first_year']}-01-01", f"{cfg['last_year']}-12-31",
                                                 "calendar_year"))
        elif kind == "mhlw_life_table":
            y = cfg["year"]
            result[key] = mhlw_vital.ingest_life_table(conn, files[0], src, catalog,
                                                       (f"{y}-01-01", f"{y}-12-31", "calendar_year"))
        elif kind == "tokyo_street_trees":
            tree_files.append((src, files[0], cfg.get("encoding", "cp932"), cfg["period"]))
        elif kind == "tokyo_nurseries":
            nursery_files.append((key, files[0], src, cfg))
        elif kind == "tokyo_childcare":
            result[key] = tokyo_childcare.ingest(conn, files[0], src, catalog, cfg["years"])
        elif kind == "tokyo_election":
            result[key] = tokyo_election.ingest(conn, files[0], src, catalog, cfg)
        elif kind == "soumu_election":
            # 全国の国政選挙。比例代表の得票数はブロック・都道府県ごとの複数のファイル
            result[key] = soumu_election.ingest(conn, files, src, catalog, cfg, prefs)
        elif kind == "tokyo_jhs_progress":
            result[key] = tokyo_jhs_progress.ingest(conn, files[0], src, catalog,
                                                    (cfg["period"], cfg["period"], "point"))
        elif kind == "soumu_furusato":
            result[key] = soumu_furusato.ingest(conn, files[0], src, catalog)
        elif kind == "mlit_inbound":
            result[key] = mlit_inbound.ingest(conn, files[0], src, catalog, int(cfg["year"]))
        elif kind == "mlit_road_census":   # 道路交通センサスの箇所別基本表（都道府県ごとの CSV）
            result[key] = mlit_road_census.ingest(conn, _prefecture_files(paths, key, cfg, prefs), src, catalog,
                                                  int(cfg["fiscal_year"]))
        elif kind == "nier_gakuryoku":
            result[key] = nier_gakuryoku.ingest(conn, files, src, catalog, cfg["school"],
                                                (cfg["period"], cfg["period"], "point"))
        elif kind == "estat_school_basic":
            result[key] = estat_school_basic.ingest(conn, files, src, catalog,
                                                    (cfg["period"], cfg["period"], "point"), prefs)
        elif kind == "estat_school_classes":
            result[key] = estat_school_municipal.ingest_classes(
                conn, files, src, catalog, (cfg["period"], cfg["period"], "point"), prefs, cfg["school"])
        elif kind == "estat_school_progress":
            result[key] = estat_school_municipal.ingest_progress(
                conn, files, src, catalog, (cfg["period"], cfg["period"], "point"), prefs)
        elif kind == "mext_school_aid":
            result[key] = mext_school_aid.ingest(conn, files, src, catalog, int(cfg["fiscal_year"]))
        elif kind in ("soumu_fiscal_indicators", "soumu_settlement", "soumu_tax_collection"):
            y = int(cfg["fiscal_year"])
            period = (f"{y}-04-01", f"{y + 1}-03-31", "fiscal_year")
            if kind == "soumu_fiscal_indicators":
                result[key] = soumu_finance.ingest_fiscal_indicators(conn, files[0], src, catalog, period, prefs)
            elif kind == "soumu_settlement":
                result[key] = soumu_finance.ingest_settlement(conn, files, src, catalog, period, prefs)
            else:
                result[key] = soumu_finance.ingest_tax_collection(conn, files[0], src, catalog, period, prefs, cfg)
        elif kind in ("land_use_cells", "urban_land_use_cells", "farmland_areas", "vegetation_areas"):
            result[key] = derived_towns.ingest_cells(conn, files[0], src, catalog, cfg, prefs,
                                                     town_keys(boundary_version))
        elif kind == "town_elevation":
            result[key] = derived_towns.ingest_elevation(conn, files[0], src, catalog, cfg, prefs,
                                                         town_keys(boundary_version))
        elif kind == "town_slope":
            result[key] = derived_towns.ingest_slope(conn, files[0], src, catalog, cfg, prefs,
                                                     town_keys(boundary_version))
        elif kind == "town_slope_land_use":
            # 町丁・字等のすべての点の数は傾斜の出典（land_points）から読む（その区分が地域の何%かを見る。#182）
            lkey = cfg.get("land_points", "")
            lfiles = find_files(paths.raw / lkey, sources[lkey]["files"]) if lkey in sources else []
            result[key] = derived_towns.ingest_slope_land_use(conn, files[0], src, catalog, cfg, prefs,
                                                              lfiles[0] if lfiles else None,
                                                              town_keys(boundary_version))
        elif kind == "land_use_tiles":
            result[key] = f"{len(files)} ファイル（公開版の land_use/ に書き出す）"
        elif kind == "gsi_area":
            result[key] = gsi_area.ingest(conn, files[0], src, catalog, cfg["column"],
                                          (cfg["period"], cfg["period"], "point"), prefs)
        elif kind == "soumu_tax":
            y = int(cfg["fiscal_year"])
            result[key] = soumu_tax.ingest(conn, files[0], src, catalog,
                                           (f"{y}-04-01", f"{y + 1}-03-31", "fiscal_year"),
                                           source_prefectures(cfg, prefs))
        elif kind in ("mlit_landprice", "mlit_landsurvey"):   # 地価公示（L01）・都道府県地価調査（L02）
            for indicator_id, d in catalog.items():
                if d.get("source_kind") == kind:
                    for f in files:   # 都道府県ごとのファイル
                        _add_counts(result, f"{key} {indicator_id}",
                                    mlit_landprice.ingest(conn, f, src, indicator_id, d, boundary_version))
        elif kind == "jma_normals":   # 気象庁の平年値（観測所の点）
            result[key] = jma_normals.ingest(conn, files, src, catalog, boundary_version, prefs)
        elif kind == "mlit_schools":
            result[key] = mlit_facilities.ingest_schools(conn, files, src, boundary_version,
                                                         source_prefectures(cfg, prefs), cfg["as_of"])
        elif kind == "mlit_stations":
            for indicator_id, d in catalog.items():
                if d.get("source_kind") == kind:
                    result[f"{key} {indicator_id}"] = mlit_stations.ingest(
                        conn, files[0], src, indicator_id, d, boundary_version, source_prefectures(cfg, prefs))
    traffic_indexes.clear()   # 全国の町丁目の形は数GBあるので、使い終わったらすぐ手放す
    if airport_tables:
        result["mlit_airports"] = mlit_transport.ingest_airports(
            conn, airport_tables, transport_locations.get("airport"), catalog, boundary_version, prefs,
            transport_locations.get("airport_extra"))
    if port_tables:
        result["mlit_ports"] = mlit_transport.ingest_ports(
            conn, port_tables, transport_locations.get("port"), catalog, boundary_version, prefs)
    if michi.get("mlit_michi_no_eki"):
        path, src, cfg = michi["mlit_michi_no_eki"][0]
        manual = (register_source(conn, "michi_no_eki_locations", michi_no_eki.MANUAL_SOURCE, [michi_no_eki.LOCATIONS])
                  if michi_no_eki.read_locations() else "")
        result["mlit_michi_no_eki"] = michi_no_eki.ingest(
            conn, (path, src), [(f, s) for f, s, _ in michi.get("gsi_michi_no_eki", [])],
            [(f, s) for f, s, _ in michi.get("wikidata_michi_no_eki", [])], manual, catalog, cfg["period"],
            boundary_version, prefs)
    if tree_files:
        period = (tree_files[0][3], tree_files[0][3], "point")
        result["tokyo_street_trees"] = tokyo_street_trees.ingest(
            conn, [f[:3] for f in tree_files], catalog, period, boundary_version)
    for key, path, src, cfg in nursery_files:
        period = (cfg["period"], cfg["period"], "point")
        for indicator_id, d in catalog.items():
            if d.get("source_kind") == "tokyo_nurseries":
                result[f"{key} {indicator_id}"] = tokyo_nurseries.ingest(
                    conn, path, src, gazetteers, indicator_id, d, period, boundary_version)
    if school_tables:
        for indicator_id, d in catalog.items():
            if d.get("source_kind") == "tokyo_schools":
                result[indicator_id] = tokyo_schools.ingest(
                    conn, school_tables, gazetteers, indicator_id, d, boundary_version)
    national = _national_gazetteers(conn, paths, sources, overrides, prefs, block_points)
    if count_sources:
        batches = []
        for key, files, src, cfg in count_sources:
            schools = school_readers.READERS[cfg["reader"]](files, cfg)
            batches.append((schools, src))
            result[key] = f"{len(schools)} 校"
        for indicator_id, d in catalog.items():
            if d.get("source_kind") == "tokyo_schools":
                result[f"school_counts {indicator_id}"] = school_counts.ingest(
                    conn, batches, indicator_id, d, boundary_version, national)
    if kokode:
        key, files, src = kokode
        gaz = {**national, "13": gazetteers} if gazetteers else national
        for indicator_id, d in catalog.items():
            if d.get("source_kind") == "tokyo_nurseries":
                result[f"{key} {indicator_id}"] = kokode_nurseries.ingest(
                    conn, files, src, gaz, indicator_id, d, boundary_version)
    if cultural:
        key, path, src = cultural
        gaz = {**national, "13": gazetteers} if gazetteers else national
        # データベースにまだない重要伝統的建造物群保存地区を補う表（#269）
        supplement = cultural_properties.read_supplement()
        extra_src = (register_source(conn, "cultural_properties_supplement", cultural_properties.SUPPLEMENT_SOURCE,
                                     [cultural_properties.SUPPLEMENT]) if supplement else None)
        result[key] = cultural_properties.ingest(conn, path, src, catalog, boundary_version, prefs, gaz,
                                                 supplement, extra_src)
    return result


def _national_gazetteers(conn, paths: Paths, sources: dict, overrides: dict | None, prefs: list[str],
                         block_points: tuple | None) -> dict[str, dict]:
    """東京都以外の都道府県の位置参照情報（街区レベル・大字町丁目レベル）。都道府県コード → {"block"|"oaza": (ファイル, 出典)}。
    大字町丁目レベルは犯罪オープンデータの照合に使っている全国版（kind = isj_town_points）を使う。"""
    out: dict[str, dict] = {}
    if block_points:
        files, src = block_points
        for pref, fs in files.items():
            out.setdefault(pref, {})["block"] = (fs[0], src)
    key = next((k for k, c in sources.items() if c.get("kind") == "isj_town_points"), None)
    if key:
        oaza = _prefecture_files(paths, key, sources[key], prefs)
        if oaza:
            src = register_source(conn, key, sources[key], [f for fs in oaza.values() for f in fs], overrides)
            for pref, fs in oaza.items():
                out.setdefault(pref, {})["oaza"] = (fs[0], src)
    out.pop("13", None)   # 東京都は東京都の位置参照情報（kind = isj_gazetteer）を使う
    return out


def _prefecture_files(paths: Paths, key: str, cfg: dict, prefs: list[str]) -> dict[str, list]:
    """都道府県ごとの出典の元ファイル（都道府県コード → ファイル）。取得していない都道府県は含めない。"""
    out = {}
    for pref in source_prefectures(cfg, prefs):
        files = find_files(paths.raw / key / pref, cfg["files"])
        if files:
            out[pref] = files
    return out


class _SameNameAliases:
    """都道府県 → 同じ名前でまとめる町丁・字等（estat_boundary.same_name_alias）。最新の国勢調査の境界から作り、
    過去の時点の境界にも同じ KEY_CODE のまとめ方を当てる（過去の値を最新の地図の地域に重ねられるように。#183）。"""

    def __init__(self, paths: Paths, sources: dict, latest: dict):
        self.paths, self.key = paths, latest["boundary"]
        self.cfg = sources[self.key]
        self.cache: dict[str, dict[str, str]] = {}

    def __call__(self, pref: str) -> dict[str, str]:
        if pref not in self.cache:
            files = _prefecture_files(self.paths, self.key, self.cfg, [pref]).get(pref)
            if not files:
                raise FileNotFoundError(f"{self.key}: 境界の元ファイルがない都道府県 {pref}")
            shp = next(f for f in files if f.suffix.lower() == ".shp")
            self.cache[pref] = estat_boundary.same_name_alias(shp, pref, self.cfg.get("encoding", "cp932"))
        return self.cache[pref]


def _ingest_census(conn, paths: Paths, census: dict, sources: dict, catalog: dict,
                   overrides: dict | None, prefs: list[str] | None = None,
                   aliases: _SameNameAliases | None = None) -> dict:
    """国勢調査の1時点を、都道府県ごとに境界 → 表の順で取り込む（design-changes #52）。
    aliases: 同じ名前でまとめる町丁・字等（省くと、その時点の境界の名前でまとめる）。"""
    prefs = prefs or selected_prefectures()
    result: dict = {}
    label = census["label"]
    period = (census["period"], census["period"], "point")
    key = census["boundary"]
    bcfg = sources[key]
    bfiles = _prefecture_files(paths, key, bcfg, prefs)
    missing = [p for p in prefs if p not in bfiles]
    if missing:
        raise FileNotFoundError(f"{key}: 境界の元ファイルがない都道府県 {', '.join(missing)}")
    # 出典は都道府県をまとめて1つとして登録する（出典一覧に都道府県の数だけ並ばないように）
    bsrc = register_source(conn, key, bcfg, [f for fs in bfiles.values() for f in fs], overrides)
    tables: dict[str, tuple[str, dict]] = {}  # 表 → (source_id, 都道府県 → 元ファイル)
    for d in catalog.values():
        table_name = d.get("table")
        if not table_name or table_name not in census or table_name in tables:
            continue  # この時点の調査にない表（例: 最終学歴は10年ごとの大規模調査のみ）
        tkey = census[table_name]
        cfg = sources[tkey]
        files = _prefecture_files(paths, tkey, cfg, prefs)
        if not files:
            raise FileNotFoundError(f"{tkey}: 元ファイルが見つかりません")
        tables[table_name] = (register_source(conn, tkey, cfg, [f for fs in files.values() for f in fs],
                                              overrides), files)
    for pref in prefs:
        progress(f"国勢調査 {label}: {pref}")
        shp = next(f for f in bfiles[pref] if f.suffix.lower() == ".shp")
        r = estat_boundary.ingest(conn, shp, bsrc, census["boundary_version"], census["period"],
                                  bcfg.get("encoding", "cp932"), pref_code=pref,
                                  alias=aliases(pref) if aliases else None)
        _add_counts(result, f"{label} 境界", r)
        # 表の行はこの時点の境界の KEY_CODE で町丁・字等に対応付ける（同じ名前でまとめた地域は1つに。#183）
        keys = estat_boundary.area_keys(conn, census["boundary_version"], pref)
        for table_name, (src, files) in tables.items():
            if pref not in files:
                continue  # 東京都だけで取得している表（e-Stat「ファイル」の表など）
            cfg = sources[census[table_name]]
            reader = estat_small_area.READERS[cfg.get("format", "estat_gis")]
            table = reader(files[pref][0], cfg.get("encoding", "cp932"))
            for indicator_id, d in catalog.items():
                if d.get("table") != table_name:
                    continue
                fn = (estat_small_area.ingest_ratio if d["kind"] == "ratio"
                      else estat_small_area.ingest_counts)
                _add_counts(result, f"{label} {indicator_id}", fn(conn, table, src, indicator_id, d, period, keys))
    for indicator_id, d in catalog.items():
        if d["kind"] == "density":
            n = derive_density(conn, indicator_id, d, catalog[d["numerator"]],
                               census["boundary_version"], census["period"])
            result[f"{label} {indicator_id}"] = {"rows": n}
    return result


def _add_counts(result: dict, key: str, r: dict) -> None:
    """都道府県ごとの取込結果を足し合わせる（件数は合計、対応しないコードはつなげる）。"""
    acc = result.setdefault(key, {})
    for k, v in r.items():
        if isinstance(v, list):
            acc[k] = acc.get(k, []) + v
        elif isinstance(v, (int, float)):
            acc[k] = acc.get(k, 0) + v
        else:
            acc[k] = v


def cmd_validate(paths: Paths) -> int:
    conn = connect(paths.db)
    rep = validate(conn, load_indicators())
    for w in rep.warnings:
        print(f"警告: {w}")
    for e in rep.errors:
        print(f"エラー: {e}", file=sys.stderr)
    print("検証: OK" if rep.ok else f"検証: エラー {len(rep.errors)} 件")
    return 0 if rep.ok else 1


SNAPSHOT_MAX_PREFECTURES = 10


def cmd_export(paths: Paths, release_id: str | None, note: str | None = None) -> int:
    release_id = release_id or datetime.now().strftime("%Y%m%d-%H%M%S")
    conn = connect(paths.db)
    with conn:
        out = export_release(conn, load_indicators(), paths.releases, release_id,
                             load_censuses(), note, raw=paths.raw)
    print(f"公開用ファイルを生成しました: {out}")
    size = json.loads((out / "manifest.json").read_text(encoding="utf-8"))["size"]
    print(f"容量: {size['file_count']:,} ファイル、合計 {size['total_bytes']:,} bytes（圧縮後 {size['total_gzip_bytes']:,}）、"
          f"初回表示 {size['initial_load_gzip_bytes']:,}、"
          f"最大の区市町村 {size['largest_area_load']['gzip_bytes']:,}（圧縮後）")
    for w in size["warnings"]:
        print(f"容量の警告: {w}")
    for e in size["errors"]:
        print(f"容量のエラー: {e}", file=sys.stderr)
    # 管理用DBのスナップショットを同じ release_id で残す（設計書 第10章「保存と復旧」）。
    # 全国では20GB近くあってディスクに入らず、Artifacts にも上げないので作らない（元ファイルから作り直せる）
    prefecture_count = conn.execute("SELECT COUNT(*) FROM entities WHERE entity_type = 'prefecture'").fetchone()[0]
    if prefecture_count <= SNAPSHOT_MAX_PREFECTURES:
        snap = connect(paths.releases / f"{release_id}.sqlite")
        conn.backup(snap)
        snap.close()
    return 1 if size["errors"] else 0


def _print_result(result: dict) -> None:
    for k, v in result.items():
        codes = v.get("unmatched") if isinstance(v, dict) else None
        if isinstance(v, dict) and v.get("incomplete"):
            print(f"    町丁目の合計が区市町村の計と一致しない: {', '.join(v['incomplete'])}")
            v = {**v, "incomplete": len(v["incomplete"])}
        if codes is not None:
            v = {**v, "unmatched": len(codes)}
        print(f"  {k}: {v}")
        if codes:
            print(f"    境界に対応しないコード: {', '.join(codes[:30])}{' …' if len(codes) > 30 else ''}")


def cmd_build(paths: Paths, release_id: str | None, overrides=None, note=None, prefs=None) -> int:
    prefs = prefs or selected_prefectures()
    print(f"取込（{len(prefs)} 都道府県: {','.join(prefs)}）:")
    _print_result(ingest_all(paths, overrides, prefs))
    progress("検証")
    if cmd_validate(paths) != 0:
        return 1
    progress("公開用ファイルの作成（別のプロセスで行う）")
    # 取込で大きくなったメモリ（全国では4GB超）を手放すため、書き出しは新しいプロセスで行う
    argv = [sys.executable, "-m", "tdm", "--data-dir", str(paths.data_dir), "export"]
    if release_id:
        argv += ["--release-id", release_id]
    if note:
        argv += ["--note", note]
    return subprocess.run(argv, check=False).returncode


def cmd_prepare(paths: Paths, job: str, out: Path, list_only: bool = False) -> int:
    from . import prepare   # numpy・Pillow を使う。公開版の取込には要らない
    if list_only:
        for f in prepare.outputs_of(prepare.load_jobs()[job], load_sources(), out).values():
            print(f.name)
        return 0
    prefs = selected_prefectures()
    print(f"集計 {job}（{len(prefs)} 都道府県）→ {out}")
    print(prepare.run(job, paths, out, prefs))
    return 0


def cmd_fixture(data_dir: Path) -> int:
    if data_dir.exists():
        shutil.rmtree(data_dir)
    paths = Paths(data_dir)
    fixture.write(paths.raw)
    return cmd_build(paths, "dev-fixture", overrides=fixture.FIXTURE_SOURCE,
                     note="開発用の架空データ", prefs=list(fixture.PREF_NAMES))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tdm", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_PATHS.data_dir)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init")
    p = sub.add_parser("fetch")
    p.add_argument("keys", nargs="*")
    sub.add_parser("ingest")
    sub.add_parser("validate")
    for name in ("export", "build"):
        p = sub.add_parser(name)
        p.add_argument("--release-id")
        p.add_argument("--note")
    p = sub.add_parser("prepare")
    p.add_argument("job", help="config/prepare.toml の集計の名前（land_use・elevation・slope・farmland・vegetation など）")
    p.add_argument("--out", type=Path, default=DEFAULT_PATHS.data_dir / "derived")
    p.add_argument("--list", action="store_true", help="作るファイルの名前だけを表示する")
    p = sub.add_parser("fixture")
    p.add_argument("--out", type=Path,
                   default=Path(tempfile.gettempdir()) / "tdm-fixture")
    args = parser.parse_args(argv)
    paths = Paths(args.data_dir)

    if args.command == "init":
        init_schema(connect(paths.db))
        print(f"作成しました: {paths.db}")
        return 0
    if args.command == "fetch":
        return cmd_fetch(paths, args.keys)
    if args.command == "ingest":
        _print_result(ingest_all(paths))
        return 0
    if args.command == "validate":
        return cmd_validate(paths)
    if args.command == "export":
        return cmd_export(paths, args.release_id, args.note)
    if args.command == "build":
        return cmd_build(paths, args.release_id, note=args.note)
    if args.command == "fixture":
        return cmd_fixture(args.out)
    if args.command == "prepare":
        return cmd_prepare(paths, args.job, args.out, args.list)
    return 2
