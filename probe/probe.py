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


exists("gsi_20261001_pdf", "https://www.gsi.go.jp/KOKUJYOHO/MENCHO/backnumber/GSI-menseki20261001.pdf")
exists("gsi_R8_10_csv", "https://www.gsi.go.jp/KOKUJYOHO/MENCHO/backnumber/R8_10_mencho.csv")
exists("gsi_R8_07_csv", "https://www.gsi.go.jp/KOKUJYOHO/MENCHO/backnumber/R8_07_mencho.csv")
check("gsi_title", "https://www.gsi.go.jp/KOKUJYOHO/MENCHO-title.htm", [r"令和\d+年\d+月\d+日"], limit=6)
check("soumu_jokyo", "https://www.soumu.go.jp/iken/jokyo_chousa_shiryo.html", [r"令和[78]年度[^ ]{0,40}"], limit=10)
check("soumu_fiscal_r6page", "https://www.soumu.go.jp/menu_seisaku/toukei/02zaisei07_04000135.html", [r"令和[678]年度[^ ]{0,40}"], limit=10)
check("soumu_settlement_r7", "https://www.soumu.go.jp/iken/zaisei/r07_shichouson.html", [r"令和7年度[^ ]{0,30}"], limit=4)
check("mext_kihon", "https://www.mext.go.jp/b_menu/toukei/chousa01/kihon/1267995.htm", [r"令和8年度[^ ]{0,40}"], limit=10)
check("mext_kihon_kekka", "https://www.mext.go.jp/b_menu/toukei/chousa01/kihon/kekka/1268046.htm", [r"令和8年度[^ ]{0,40}"], limit=10)
check("care_list", "https://www.mhlw.go.jp/toukei/list/24-22-2.html", [r"令和[67]年[^ ]{0,40}"], limit=10)
check("care_saikin", "https://www.mhlw.go.jp/toukei/saikin/hw/kaigo/service25/index.html", [r"令和7年[^ ]{0,40}"], limit=5)
check("zairyu_press", "https://www.moj.go.jp/isa/publications/press/13_00070.html", [r"令和8年6月末[^ ]{0,60}", r"公表|e-Stat"], limit=6)
check("zairyu_toukei", "https://www.moj.go.jp/isa/policies/statistics/toukei_ichiran_touroku.html", [r"202[56]年\s?\d+月末?[^ ]{0,20}"], limit=8)
for lab, url in [("estat_school", "https://www.e-stat.go.jp/stat-search/files?page=1&layout=datalist&toukei=00400001&tstat=000001011528&cycle=0"),
                 ("estat_care", "https://www.e-stat.go.jp/stat-search/files?page=1&layout=datalist&toukei=00450042&tstat=000001029805&cycle=0"),
                 ("estat_zairyu", "https://www.e-stat.go.jp/stat-search/files?page=1&layout=datalist&toukei=00250012&tstat=000001018034&cycle=1"),
                 ("estat_census2025", "https://www.e-stat.go.jp/stat-search/files?page=1&layout=datalist&toukei=00200521&tstat=000001230925&cycle=0"),
                 ("estat_ports", "https://www.e-stat.go.jp/stat-search/files?page=1&layout=datalist&toukei=00600280&tstat=000001018967&cycle=7")]:
    check(lab, url, [r"(20\d\d年(度)?|令和\d+年(度)?)[^ ]{0,30}"], width=10, limit=12)
check("census_kekka", "https://www.stat.go.jp/data/kokusei/2025/kekka.html", [r"小地域集計.{0,400}", r"移動人口.{0,200}", r"就業状態等基本集計.{0,200}"], width=0, limit=3)
exists("census2025_boundary_13", "https://www.e-stat.go.jp/gis/statmap-search/data?dlserveyId=A002005212025&code=13&coordSys=1&format=shape&downloadType=5&datum=2011")
check("agri_census", "https://www.maff.go.jp/j/tokei/census/afc/index.html", [r"2025年[^ ]{0,60}"], limit=10)
check("child_med_list", "https://www.cfa.go.jp/policies/boshihoken", [r"令和[78]年度[^ ]{0,40}医療費[^ ]{0,20}"], limit=5)
check("parks", "https://www.mlit.go.jp/toshi/park/toshi_parkgreen_tk_000156.html", [r"令和[678]年度末[^ ]{0,30}"], limit=6)
check("tax_index", "https://www.soumu.go.jp/main_sosiki/jichi_zeisei/czaisei/czaisei_seido/ichiran09.html", [r"令和[678]年度[^ ]{0,30}"], limit=6)
check("water", "https://www.digital.go.jp/resources/govdashboard/watersupply", [r"20\d\d年度[^ ]{0,30}"], limit=6)
check("ports_mlit", "https://www.mlit.go.jp/k-toukei/kowan/kowan_tokei.html", [r"202[56]年[^ ]{0,30}"], limit=6)
