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



def head_req(label, url):
    try:
        r = urllib.request.urlopen(urllib.request.Request(url, headers=UA, method="HEAD"), timeout=60)
        print("HEAD", label, r.status, r.headers.get("Content-Type", "")[:40], r.headers.get("Content-Length"), r.headers.get("Last-Modified"))
    except urllib.error.HTTPError as e:
        print("HEAD", label, e.code)
    except Exception as e:
        print("HEAD", label, 0, str(e)[:80])


def anchors(label, url, href_pat, text_pat=None, limit=60):
    st, ct, b = fetch(url)
    if st != 200:
        print("ANC", label, "STATUS", st, ct[:80]); return
    s = b.decode("utf-8", "replace")
    n = 0
    for m in re.finditer(r'<a\s[^>]*?href="([^"]*' + href_pat + r'[^"]*)"[^>]*>(.*?)</a>', s, flags=re.S):
        t = unicodedata.normalize("NFKC", re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", m.group(2)))).strip()
        if text_pat and not re.search(text_pat, t):
            continue
        print("ANC", label, t[:120], "|", m.group(1).replace("&amp;", "&")[:170])
        n += 1
        if n >= limit: break
    print("ANC", label, "count", n)


E = "https://www.e-stat.go.jp/stat-search/files?page=1&"
anchors("school", E + "toukei=00400001&tstat=000001011528", r"tclass1=", r"\S")
anchors("care", E + "toukei=00450042&tstat=000001029805", r"tclass[12]=", r"\S")
anchors("census25_t1", E + "toukei=00200521&tstat=000001230925", r"tclass[12]=", r"\S")
anchors("census25_249508", E + "toukei=00200521&tstat=000001230925&cycle=0&tclass1=000001230926&tclass2=000001249508", r"tclass3=", r"\S", limit=8)
anchors("ishi", E + "toukei=00450026", r"tstat=", r"\S", limit=20)
anchors("kaigo_jigyo", E + "tstat=000001031648", r"(tclass1=|year=)", r"\S", limit=20)
anchors("agri_census", E + "toukei=00500209", r"tstat=", r"\S", limit=20)
for code in ["00400001", "00450041", "00450042", "00500209", "00250012", "00600280", "00200521", "00450026"]:
    anchors("cal_" + code, "https://www.e-stat.go.jp/release-calendar/statistics/" + code, r"release-calendar/detail", r"\S", limit=8)
check("estat_update_info", "https://www.e-stat.go.jp/help/data-definition-information/update-information", [r"(令和7年|2025年)国勢調査[^ ]{0,80}", r"小地域[^ ]{0,80}"], limit=10)
check("census_kekka_full", "https://www.stat.go.jp/data/kokusei/2025/kekka.html", [r"小地域集計.{0,900}"], width=0, limit=2)
check("waste_press", "https://www.env.go.jp/press/press_03502.html", [r"令和\d+年\d+月\d+日", r"一般廃棄物[^ ]{0,80}"], limit=4)
anchors("waste_r6_city", "https://www.env.go.jp/recycle/waste_tech/ippan/r6/index.html", r"\.xlsx?", r"市町村|全体", limit=12)
check("waste_r6_date", "https://www.env.go.jp/recycle/waste_tech/ippan/r6/index.html", [r"(令和\d+年\d+月\d+日|20\d\d年\d+月\d+日|更新)[^ ]{0,40}"], limit=5)
head_req("s12_26", "https://nlftp.mlit.go.jp/ksj/gml/data/S12/S12-26/S12-26_GML.zip")
head_req("s12_25", "https://nlftp.mlit.go.jp/ksj/gml/data/S12/S12-25/S12-25_GML.zip")
check("s12_2025_page", "https://nlftp.mlit.go.jp/ksj/gml/datalist/KsjTmplt-S12-2025.html", [r"\S{0,20}年度\S{0,20}"], limit=3)
check("s12_2024_page", "https://nlftp.mlit.go.jp/ksj/gml/datalist/KsjTmplt-S12-2024.html", [r"S12-2\d[^ ]{0,30}", r"(20\d\d|令和\d+)年(度)?[^ ]{0,30}"], limit=6)
head_req("p29_25_13", "https://nlftp.mlit.go.jp/ksj/gml/data/P29/P29-25/P29-25_13_GML.zip")
check("ksj_index_new", "https://nlftp.mlit.go.jp/ksj/index.html", [r"(新着|更新|公開)[^ ]{0,80}"], limit=12)
head_req("isj_oaza_20a", "https://nlftp.mlit.go.jp/isj/dls/data/20.0a/13000-20.0a.zip")
head_req("isj_block_25a", "https://nlftp.mlit.go.jp/isj/dls/data/25.0a/13000-25.0a.zip")
head_req("isj_oaza_19b", "https://nlftp.mlit.go.jp/isj/dls/data/19.0b/13000-19.0b.zip")
CK = "https://catalog.data.metro.tokyo.lg.jp/api/3/action/package_search?rows=6&sort=metadata_modified%20desc&q="
for q in ["社会福祉施設等一覧", "東京都公立学校一覧", "卒業者の進路状況"]:
    st, ct, b = fetch(CK + urllib.parse.quote(q))
    try:
        res = json.loads(b)["result"]["results"]
        for r in res:
            print("CKAN", q, r["name"], r["title"][:70], r.get("metadata_modified", "")[:10])
    except Exception as e:
        print("CKAN", q, "ERR", st, str(e)[:80])
