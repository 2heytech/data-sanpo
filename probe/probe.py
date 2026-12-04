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




import csv, io
L = E + "layout=datalist&"


def statinf(label, url, limit=40):
    """一覧のページの statInfId と、その前の表題。"""
    st, ct, b = fetch(url)
    if st != 200:
        print("SID", label, "STATUS", st); return []
    s = b.decode("utf-8", "replace")
    out, prev = [], 0
    for m in re.finditer(r"statInfId=(\d+)&(?:amp;)?fileKind=(\d)", s):
        t = unicodedata.normalize("NFKC", re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s[prev:m.start()]))).replace("&nbsp;", " ")
        prev = m.end()
        tm = re.findall(r"表番号\s*(\S+)\s+(.+?)\s+(?:調査年月|$)", t)
        out.append((m.group(1), m.group(2), tm[-1] if tm else t.strip()[-80:]))
    for x in out[:limit]:
        print("SID", label, x)
    return out


def show_csv(label, url, enc="cp932", n=9):
    st, ct, b = fetch(url)
    if st != 200:
        print("CSV", label, "STATUS", st); return None
    try:
        text = b.decode(enc)
    except UnicodeDecodeError:
        text = b.decode("utf-8-sig", "replace"); enc = "utf-8?"
    rows = list(csv.reader(io.StringIO(text)))
    print("CSV", label, "bytes", len(b), "enc", enc, "rows", len(rows))
    for r in rows[:n]:
        print("   ", r[:40])
    hdr = next((i for i, r in enumerate(rows) if "市区町村コード" in [c.strip() for c in r]), None)
    if hdr is not None:
        h = [c.strip() for c in rows[hdr]]
        print("CSVH", label, "header_at", hdr, h)
        body = rows[hdr + 1:]
        for k in ("秘匿処理", "男女"):
            if k in h:
                vals = {}
                for r in body:
                    if len(r) > h.index(k):
                        vals[r[h.index(k)].strip()] = vals.get(r[h.index(k)].strip(), 0) + 1
                print("CSVV", label, k, dict(list(vals.items())[:10]))
        for r in body[:4] + body[200:203]:
            print("   ", r[:30])
    return rows


ids = statinf("c25_13", L + "toukei=00200521&tstat=000001230925&cycle=0&tclass1=000001230926&tclass2=000001250569&tclass3=000001250582")
want = {"1-2", "2", "3", "5-2", "6-1", "7-1", "8-1"}
for sid, kind, title in ids:
    if kind == "1" and isinstance(title, tuple) and title[0] in want:
        show_csv("c25_13_" + title[0], f"https://www.e-stat.go.jp/stat-search/file-download?statInfId={sid}&fileKind=1")
ids01 = statinf("c25_01", L + "toukei=00200521&tstat=000001230925&cycle=0&tclass1=000001230926&tclass2=000001250569&tclass3=000001250570", limit=3)

# 2020年の第2表（形の比較）
show_csv("c20_13_h02", "https://www.e-stat.go.jp/stat-search/file-download?statInfId=000032210374&fileKind=1", n=6)

# 介護保険事業状況報告 令和6年度 保険者別
kids = statinf("kaigo", L + "tstat=000001031648&toukei=00450351&cycle=8&tclass1=000001246736&tclass2val=0", limit=60)

import openpyxl, subprocess, sys


def show_xlsx(label, url, sheets=None, n=14, cols=30):
    st, ct, b = fetch(url)
    if st != 200:
        print("XL", label, "STATUS", st); return
    open("/tmp/x.xlsx", "wb").write(b)
    try:
        wb = openpyxl.load_workbook("/tmp/x.xlsx", read_only=True, data_only=True)
    except Exception as e:
        print("XL", label, "open failed", e, b[:8]); return
    print("XL", label, "bytes", len(b), "sheets", wb.sheetnames[:20])
    for name in (sheets or wb.sheetnames[:2]):
        if name not in wb.sheetnames:
            continue
        ws = wb[name]
        rows = list(ws.iter_rows(values_only=True))
        print("XLS", label, name, "rows", len(rows), "cols", max((len(r) for r in rows), default=0))
        for r in rows[:n]:
            print("   ", [c for c in r[:cols]])
        for r in rows[n:n + 3] + rows[-3:]:
            print("   ", [c for c in r[:cols]])


for sid, kind, title in kids:
    if isinstance(title, tuple) and title[0] in ("01h", "02h", "04-1-1h", "4-1-1h") or (isinstance(title, tuple) and "認定者数 男女計 - 総数" in title[1]):
        show_xlsx("kaigo_" + title[0], f"https://www.e-stat.go.jp/stat-search/file-download?statInfId={sid}&fileKind={kind}", n=12, cols=16)

show_xlsx("waste_01", "https://www.env.go.jp/recycle/waste_tech/ippan/r6/data/shori/total/01.xlsx", n=10, cols=40)
