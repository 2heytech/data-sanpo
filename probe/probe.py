import re, json, time, urllib.request, urllib.parse
UA = {"User-Agent": "Mozilla/5.0"}


def get(url, tries=3):
    for i in range(tries):
        try:
            b = urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=90).read()
            for enc in ("utf-8", "cp932", "euc-jp"):
                try:
                    return b.decode(enc)
                except UnicodeDecodeError:
                    pass
            return b.decode("utf-8", "replace")
        except Exception as e:
            err = e
            time.sleep(3 * (i + 1))
    return f"ERROR {err}"


def text(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


def check(label, url, pats, width=70, limit=8):
    t = text(get(url))
    if t.startswith("ERROR"):
        print("CHK", label, t[:200]); return
    for p in pats:
        ms = [t[max(0, m.start() - width):m.end() + width] for m in re.finditer(p, t)][:limit]
        print("CHK", label, repr(p), len(ms))
        for s in ms:
            print("   ", s)


# 学校基本調査
check("school_basic", "https://www.e-stat.go.jp/stat-search/files?page=1&toukei=00400001&tstat=000001011528", [r"2026年度|令和8年度", r"確定値"])
check("school_basic_news", "https://www.mext.go.jp/b_menu/toukei/chousa01/kihon/1267995.htm", [r"令和8年度[^ ]{0,30}(確定|速報)"])
# 主要財政指標
check("fiscal", "https://www.soumu.go.jp/iken/shihyo_ichiran.html", [r"令和[78]年度"])
# 面積調
check("gsi_area", "https://www.gsi.go.jp/KOKUJYOHO/MENCHO-title.htm", [r"令和[78]年\d+月\d+日"])
# 介護サービス施設・事業所調査
check("care", "https://www.mhlw.go.jp/toukei/list/24-22-2.html", [r"令和[67]年"])
check("care_estat", "https://www.e-stat.go.jp/stat-search/files?page=1&toukei=00450042", [r"202[56]年"])
# 在留外国人統計
check("zairyu", "https://www.e-stat.go.jp/stat-search/files?page=1&toukei=00250012&tstat=000001018034", [r"2026年\s?6月|2026年"])
check("zairyu_moj", "https://www.moj.go.jp/isa/policies/statistics/toukei_ichiran_touroku.html", [r"令和8年6月末"])
# 東京都の進路（カタログ）
q = urllib.parse.quote("title:進路状況調査編")
r = get(f"https://catalog.data.metro.tokyo.lg.jp/api/3/action/package_search?q={q}&rows=20")
try:
    for p in json.loads(r)["result"]["results"]:
        print("TOKYO_CAT", p["name"], p["title"], p.get("metadata_modified"))
except Exception as e:
    print("TOKYO_CAT ERR", e, r[:200])
check("tokyo_kyoiku", "https://www.kyoiku.metro.tokyo.lg.jp/administration/statistics_and_research/list/sotsugo", [r"令和8年度|2026年3月"])
# 港湾統計 年報
check("ports", "https://www.e-stat.go.jp/stat-search/files?page=1&toukei=00600280&tstat=000001018967", [r"2025年"])
# 市町村税課税状況等の調
check("tax", "https://www.soumu.go.jp/main_sosiki/jichi_zeisei/czaisei/czaisei_seido/ichiran09_26.html", [r"令和8年度"])
check("tax_index", "https://www.soumu.go.jp/main_sosiki/jichi_zeisei/czaisei/czaisei_seido/ichiran09.html", [r"令和[78]年度"])
# 都市公園
check("parks", "https://www.mlit.go.jp/toshi/park/toshi_parkgreen_tk_000156.html", [r"令和[67]年度末"])
# こども医療費
check("child_med", "https://www.cfa.go.jp/policies/boshihoken/kodomoiryouhityousa-r8", [r"令和8年度"])
# 水道
check("water", "https://www.digital.go.jp/resources/govdashboard/watersupply", [r"202[56]年度"])
# 国勢調査 2025 の新しい表・小地域
check("census2025", "https://www.e-stat.go.jp/stat-search/files?page=1&toukei=00200521&tstat=000001226640", [r"小地域|就業状態|移動人口|集計"])
check("census2025_stat", "https://www.stat.go.jp/data/kokusei/2025/kekka.html", [r"(令和|2026|2027)[^ ]{0,20}公表|小地域|就業状態等"], limit=12)
check("census_gis", "https://www.e-stat.go.jp/gis/statmap-search?page=1&type=1&toukeiCode=00200521&toukeiYear=2025", [r"2025"])
# 農林業センサス 2025
check("agri_census", "https://www.maff.go.jp/j/tokei/census/afc/2025/top.html", [r"確定値|概数値|市町村|公表"], limit=12)
# 人口動態 市区町村
check("vital", "https://www.mhlw.go.jp/toukei/list/81-1a.html", [r"令和[78]年"])
# 医師統計
check("doctors", "https://www.mhlw.go.jp/toukei/list/33-20.html", [r"令和6年"])
# 一般廃棄物
check("waste", "https://www.env.go.jp/recycle/waste_tech/ippan/stats.html", [r"令和[67]年度"])
# 地方公共団体定員管理調査
check("teiin", "https://www.soumu.go.jp/iken/kazu.html", [r"令和[78]年"])
# 国土数値情報 学校 P29
check("ksj_p29", "https://nlftp.mlit.go.jp/ksj/gml/datalist/KsjTmplt-P29-2023.html", [r"P29-2[3-6]|令和[5-8]年"])
# マイナンバーカード
check("mynumber", "https://www.soumu.go.jp/kojinbango_card/kofujokyo.html", [r"令和8年\d+月末"], limit=4)
