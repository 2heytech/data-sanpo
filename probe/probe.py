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



def dump(label, url, start_pat=r"表番号", n=1800):
    st, ct, b = fetch(url)
    if st != 200:
        print("DMP", label, "STATUS", st); return
    t = text_of(b).replace("&nbsp;", " ")
    m = re.search(start_pat, t)
    i = m.start() if m else 0
    print("DMP", label, len(t), "|", t[i:i + n])



L = E + "layout=datalist&"
titles("agri_245697_muni", L + "toukei=00500209&tstat=000001032920&cycle=7&tclass1=000001234602&tclass2=000001245696&tclass3=000001245697&tclass4val=0", r"(市区町村|市町村|農業集落)", limit=10, width=80)
anchors("agri_245696", E + "toukei=00500209&tstat=000001032920&cycle=7&tclass1=000001234602&tclass2=000001245696", r"tclass3=", r"\S", limit=20)
anchors("agri_234602", E + "toukei=00500209&tstat=000001032920&cycle=7&tclass1=000001234602", r"tclass2=", r"\S", limit=20)
titles("agri_234602_t", E + "toukei=00500209&tstat=000001032920&cycle=7&tclass1=000001234602", r"(第\d巻|都道府県別統計書|報告書|確定値)[^ ]{0,40}", limit=20, width=60)
dump("ishi_000001236308", L + "toukei=00450026&tstat=000001135683&cycle=7&tclass1=000001236302&tclass2=000001236308&tclass3val=0", n=1200)
titles("ishi_t", E + "toukei=00450026&tstat=000001135683&cycle=7&tclass1=000001236302", r"(医師|歯科医師|薬剤師|閲覧|二次医療圏|市区町村)[^ ]{0,40}", limit=20, width=40)
