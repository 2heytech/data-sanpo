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


def titles(label, url, pat, limit=40, width=110):
    st, ct, b = fetch(url)
    if st != 200:
        print("TTL", label, "STATUS", st); return
    t = text_of(b)
    ms = [t[max(0, m.start() - 10):m.end() + width] for m in re.finditer(pat, t)][:limit]
    print("TTL", label, "count", len(ms))
    for x in ms:
        print("   ", x)


titles("census25_small_13", E + "layout=datalist&toukei=00200521&tstat=000001230925&cycle=0&tclass1=000001230926&tclass2=000001250569&tclass3=000001250582&tclass4val=0", r"(表\s?\d+|第\d+表)", limit=20)
anchors("census25_t2", E + "toukei=00200521&tstat=000001230925&cycle=0&tclass1=000001230926", r"tclass2=", r"\S", limit=12)
exists("census25_bnd_13a", "https://www.e-stat.go.jp/gis/statmap-search/data?dlserveyId=A002005212025&code=13&coordSys=1&format=shape&downloadType=5&datum=2011")
exists("census25_bnd_13b", "https://www.e-stat.go.jp/gis/statmap-search/data?dlserveyId=A002005212025&code=13101&coordSys=1&format=shape&downloadType=5&datum=2011")
anchors("agri_t1", E + "toukei=00500209&tstat=000001032920", r"tclass1=", r"\S", limit=12)
anchors("ishi_t1", E + "toukei=00450026&tstat=000001135683", r"tclass[12]=", r"\S", limit=12)
titles("ishi_2024_muni", E + "layout=dataset&toukei=00450026&tstat=000001135683&query=%E5%B8%82%E5%8C%BA%E7%94%BA%E6%9D%91", r"市区町村", limit=12, width=80)
anchors("kaigo_246736", E + "tstat=000001031648&toukei=00450351&cycle=8&tclass1=000001246736&layout=datalist&tclass2val=0", r"tclass2=", r"\S", limit=12)
titles("kaigo_246736_t", E + "tstat=000001031648&toukei=00450351&cycle=8&tclass1=000001246736&layout=datalist&tclass2val=0", r"(令和\d+年度|保険者別)", limit=10, width=80)
