import re, json, time, unicodedata, urllib.request, urllib.parse
UA = {"User-Agent": "Mozilla/5.0"}


def fetch(url, tries=3):
    err = None
    for i in range(tries):
        try:
            r = urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=90)
            return r.status, r.headers.get("Content-Type", ""), r.read()
        except urllib.error.HTTPError as e:
            return e.code, "", b""
        except Exception as e:
            err = e
            time.sleep(3 * (i + 1))
    return 0, str(err), b""


def text_of(b):
    for enc in ("utf-8", "cp932", "euc-jp"):
        try:
            s = b.decode(enc); break
        except UnicodeDecodeError:
            continue
    else:
        s = b.decode("utf-8", "replace")
    s = re.sub(r"<script.*?</script>|<style.*?</style>", " ", s, flags=re.S)
    return unicodedata.normalize("NFKC", re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s)))


def check(label, url, pats, width=80, limit=8):
    st, ct, b = fetch(url)
    if st != 200:
        print("CHK", label, "STATUS", st, ct[:80]); return
    t = text_of(b)
    for p in pats:
        ms = [t[max(0, m.start() - width):m.end() + width] for m in re.finditer(p, t)][:limit]
        print("CHK", label, repr(p), len(ms))
        for s in ms:
            print("   ", s)


def exists(label, url):
    st, ct, b = fetch(url)
    print("EXISTS", label, st, ct[:60], len(b))



import ssl, subprocess
LEG = ssl.create_default_context(); LEG.options |= getattr(ssl, "OP_LEGACY_SERVER_CONNECT", 0x4)


def fetch_leg(url):
    try:
        r = urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=90, context=LEG)
        return r.status, r.headers.get("Content-Type", ""), r.read()
    except urllib.error.HTTPError as e:
        return e.code, "", b""
    except Exception as e:
        return 0, str(e), b""


def links(label, url, href_pat, after=120, limit=40, leg=False):
    st, ct, b = (fetch_leg if leg else fetch)(url)
    if st != 200:
        print("LNK", label, "STATUS", st, ct[:80]); return
    s = b.decode("utf-8", "replace")
    n = 0
    seen = set()
    for m in re.finditer(r'href="([^"]*' + href_pat + r'[^"]*)"', s):
        h = m.group(1)
        if h in seen: continue
        seen.add(h)
        t = unicodedata.normalize("NFKC", re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s[m.end():m.end() + after * 4])))[:after]
        print("LNK", label, h[:160], "|", t.strip())
        n += 1
        if n >= limit: break
    print("LNK", label, "total", len(seen))


def pdf_text(label, url, pats, width=100, limit=12, leg=False):
    st, ct, b = (fetch_leg if leg else fetch)(url)
    if st != 200:
        print("PDF", label, "STATUS", st); return
    open("/tmp/x.pdf", "wb").write(b)
    try:
        t = subprocess.run(["pdftotext", "-layout", "/tmp/x.pdf", "-"], capture_output=True, text=True, timeout=120).stdout
    except Exception as e:
        print("PDF", label, "pdftotext failed", e); return
    t = unicodedata.normalize("NFKC", re.sub(r"\s+", " ", t))
    print("PDF", label, "chars", len(t))
    for p in pats:
        ms = [t[max(0, m.start() - width):m.end() + width] for m in re.finditer(p, t)][:limit]
        print("PDF", label, repr(p), len(ms))
        for x in ms:
            print("   ", x)


# --- 既存の系列 ---
for name in ["GSI-menseki20261001.pdf", "R8_10_mencho.csv", "R8_07_mencho.csv"]:
    st, ct, b = fetch_leg("https://www.gsi.go.jp/KOKUJYOHO/MENCHO/backnumber/" + name)
    print("EXISTS gsi", name, st, ct[:40], len(b))
st, ct, b = fetch_leg("https://www.gsi.go.jp/KOKUJYOHO/MENCHO-title.htm")
t = text_of(b) if st == 200 else ""
print("CHK gsi_title", st, [t[max(0, m.start()-40):m.end()+60] for m in re.finditer(r"令和\d+年\d+月\d+日", t)][:6])
links("gsi_title_links", "https://www.gsi.go.jp/KOKUJYOHO/MENCHO-title.htm", r"(mencho|menseki)", leg=True, limit=10)

links("cal_root", "https://www.e-stat.go.jp/release-calendar", r"release-calendar", limit=30)
check("cal_census_1218", "https://www.e-stat.go.jp/release-calendar/detail/00200521/202612181400", [r"(国勢調査|移動人口|小地域)[^ ]{0,80}"], limit=8)

links("estat_school_years", "https://www.e-stat.go.jp/stat-search/files?page=1&toukei=00400001&tstat=000001011528", r"(year=|tclass1=)", limit=15)
links("estat_care_years", "https://www.e-stat.go.jp/stat-search/files?page=1&toukei=00450042&tstat=000001029805", r"(year=|tclass1=)", limit=15)
links("estat_census2025_t1", "https://www.e-stat.go.jp/stat-search/files?page=1&toukei=00200521&tstat=000001230925", r"tclass1=", limit=30)
links("gis2025_stats", "https://www.e-stat.go.jp/gis/statmap-search?page=1&type=1&toukeiCode=00200521&toukeiYear=2025&aggregateUnit=A&serveyId=A002005212025", r"statsId=", limit=40)
links("gis2025_boundary", "https://www.e-stat.go.jp/gis/statmap-search?page=1&type=2&aggregateUnitForBoundary=A&toukeiCode=00200521&toukeiYear=2025&serveyId=A002005212025&coordsys=1&format=shape&datum=2011", r"(dlserveyId|code=)", limit=8)
links("gis_years", "https://www.e-stat.go.jp/gis/statmap-search?type=2", r"toukeiYear=", limit=30)

check("parks", "https://www.mlit.go.jp/toshi/park/toshi_parkgreen_tk_000156.html", [r"令和[0-9]+年度末[^ ]{0,30}", r"更新[^ ]{0,30}"], limit=6)
links("parks_links", "https://www.mlit.go.jp/toshi/park/toshi_parkgreen_tk_000156.html", r"\.(xlsx|xls|pdf)", limit=10)
check("meti_kozo", "https://www.meti.go.jp/statistics/tyo/kougyo/index.html", [r"202[5-7]年[^ ]{0,50}"], limit=10)
check("maff_shotoku", "https://www.maff.go.jp/j/tokei/kouhyou/nougyou_sansyutu/", [r"令和[67]年[^ ]{0,50}"], limit=8)
check("road_census", "https://www.mlit.go.jp/road/census/r7/index.html", [r"令和7年度[^ ]{0,60}", r"公表[^ ]{0,40}"], limit=6)
check("road_census_top", "https://www.mlit.go.jp/road/ir/ir-data/ir-data.html", [r"令和[3-8]年度[^ ]{0,40}"], limit=6)
check("nlftp_s12", "https://nlftp.mlit.go.jp/ksj/gml/datalist/KsjTmplt-S12-2025.html", [r"(20\d\d|令和\d+)年(度)?[^ ]{0,30}"], limit=8)
check("nlftp_p29", "https://nlftp.mlit.go.jp/ksj/gml/datalist/KsjTmplt-P29-2025.html", [r"(20\d\d|令和\d+)年(度)?[^ ]{0,30}"], limit=4)
pdf_text("ksj_r8_release", "https://nlftp.mlit.go.jp/ksj/pdf/R8_release.pdf", [r"(新規|更新)[^ ]{0,80}", r"(学校|医療|駅|福祉|避難|公園)[^ ]{0,60}"], width=60, limit=20)
check("isj", "https://nlftp.mlit.go.jp/isj/", [r"令和[78]年[^ ]{0,40}", r"202[56]年[^ ]{0,40}", r"\d+\.\d[ab][^ ]{0,20}"], limit=6)
check("cfa_child_med", "https://www.cfa.go.jp/policies/boshihoken/iryouhi", [r"令和[789]年度[^ ]{0,60}"], limit=6)
check("mext_aid", "https://www.mext.go.jp/a_menu/shotou/career/05010502/017.htm", [r"令和[789]年度[^ ]{0,60}"], limit=6)

# --- 新しい候補 ---
check("agri2025", "https://www.maff.go.jp/j/tokei/census/afc/2025/index.html", [r"(確定値|概数値|市町村|e-Stat|農業集落)[^ ]{0,60}", r"令和[78]年\d+月\d+日[^ ]{0,40}"], limit=12)
links("agri2025_links", "https://www.maff.go.jp/j/tokei/census/afc/2025/index.html", r"(e-stat|\.html|\.xlsx)", limit=30)
check("agri_press_260331", "https://www.maff.go.jp/j/press/tokei/census/260331.html", [r"2025年農林業センサス[^ ]{0,80}", r"(確定|概数)[^ ]{0,60}"], limit=6)
check("ishi24", "https://www.mhlw.go.jp/toukei/saikin/hw/ishi/24/index.html", [r"令和[78]年\d+月\d+日[^ ]{0,40}", r"(市区町村|e-Stat|二次医療圏|統計表)[^ ]{0,60}"], limit=8)
check("ishi_list", "https://www.mhlw.go.jp/toukei/list/33-20.html", [r"令和[678]年[^ ]{0,60}", r"(市区町村|e-Stat)[^ ]{0,60}"], limit=8)
check("waste_r6", "https://www.env.go.jp/recycle/waste_tech/ippan/r6/index.html", [r"令和[678]年度[^ ]{0,60}", r"(市町村|組合|全体集計|調査結果)[^ ]{0,60}"], limit=10)
links("waste_r6_links", "https://www.env.go.jp/recycle/waste_tech/ippan/r6/index.html", r"\.(xlsx|xls|zip|csv)", limit=20)
check("waste_top", "https://www.env.go.jp/recycle/waste_tech/ippan/stats.html", [r"令和[678]年度[^ ]{0,60}"], limit=8)
check("kaigo_jigyo24", "https://www.mhlw.go.jp/topics/kaigo/osirase/jigyo/24/index.html", [r"(保険者|市町村|e-Stat|統計表|公表)[^ ]{0,60}", r"令和[78]年\d+月\d+日[^ ]{0,40}"], limit=10)
links("kaigo_jigyo24_links", "https://www.mhlw.go.jp/topics/kaigo/osirase/jigyo/24/index.html", r"\.(xlsx|xls|csv|zip|html)", limit=25)
check("mynumber", "https://www.soumu.go.jp/kojinbango_card/kofujokyo.html", [r"令和[78]年\d+月末[^ ]{0,40}"], limit=6)
links("mynumber_links", "https://www.soumu.go.jp/kojinbango_card/kofujokyo.html", r"\.(xlsx|xls|csv|pdf)", limit=10)
check("fit_portal", "https://www.fit-portal.go.jp/publicinfosummary", [r"(20\d\d|令和\d+)年\d+月[^ ]{0,40}", r"市町村[^ ]{0,60}"], limit=8)
links("fit_portal_links", "https://www.fit-portal.go.jp/publicinfosummary", r"\.(xlsx|xls|csv|zip)", limit=10)
check("teiin", "https://www.soumu.go.jp/iken/teiin.html", [r"令和[78]年[^ ]{0,60}"], limit=6)
check("lasp", "https://www.soumu.go.jp/iken/kyuyo.html", [r"令和[78]年[^ ]{0,60}"], limit=6)
