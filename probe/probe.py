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



import concurrent.futures as cf, zipfile, openpyxl, warnings
warnings.filterwarnings("ignore")
import shapefile

WANT = ["1-2", "2", "3", "5-2", "6-1", "7-1", "8-1"]


def list_ids(pref):
    t3 = f"{1250570 + int(pref) - 1:012d}"
    url = L + f"toukei=00200521&tstat=000001230925&cycle=0&tclass1=000001230926&tclass2=000001250569&tclass3={t3}"
    st, ct, b = fetch(url)
    if st != 200:
        return pref, {}, f"STATUS {st}"
    s = b.decode("utf-8", "replace")
    out, prev = {}, 0
    for m in re.finditer(r"statInfId=(\d+)&(?:amp;)?fileKind=(\d)", s):
        t = unicodedata.normalize("NFKC", re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s[prev:m.start()]))).replace("&nbsp;", " ")
        prev = m.end()
        tm = re.findall(r"表番号\s*(\S+)\s", t)
        if tm and m.group(2) == "1" and tm[-1] in WANT and tm[-1] not in out:
            out[tm[-1]] = m.group(1)
    name = re.search(r"(\d\d):([^ <]{2,4}[都道府県])", unicodedata.normalize("NFKC", s))
    return pref, out, name.group(0) if name else "?"


PREFS = [f"{i:02d}" for i in range(1, 48)]
ALL = {}
with cf.ThreadPoolExecutor(6) as ex:
    for pref, out, nm in ex.map(list_ids, PREFS):
        ALL[pref] = out
        print("IDS", pref, nm, " ".join(f"{k}={out.get(k, '-')}" for k in WANT))

KAN = {"〇": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def kan2num(s):
    def rep(m):
        t = m.group(0)
        if "十" not in t:
            return "".join(str(KAN[c]) for c in t)
        a, _, b = t.partition("十")
        return str((KAN[a] if a else 1) * 10 + (KAN[b] if b else 0))
    return re.sub(r"[〇一二三四五六七八九十]+", rep, s)


def norm(s):
    s = unicodedata.normalize("NFKC", s or "").replace(" ", "").replace("　", "")
    s = s.replace("ヶ", "ケ").replace("ヵ", "カ").replace("ケ", "ケ")
    return kan2num(s)


def read_csv(sid):
    st, ct, b = fetch(f"https://www.e-stat.go.jp/stat-search/file-download?statInfId={sid}&fileKind=1")
    if st != 200:
        return None
    rows = list(csv.reader(io.StringIO(b.decode("cp932", "replace"))))
    at = next(i for i, r in enumerate(rows) if "市区町村コード" in [c.strip() for c in r])
    return [c.strip() for c in rows[at]], rows[at + 1:]


def study(pref):
    lines = []
    try:
        st, ct, zb = fetch(f"https://www.e-stat.go.jp/gis/statmap-search/data?dlserveyId=A002005212020&code={pref}&coordSys=1&format=shape&downloadType=5&datum=2011")
        z = zipfile.ZipFile(io.BytesIO(zb))
        dbf = next(n for n in z.namelist() if n.lower().endswith(".dbf"))
        r = shapefile.Reader(dbf=io.BytesIO(z.read(dbf)), encoding="cp932")
        fields = [f[0] for f in r.fields[1:]]
        b20 = {}
        for rec in r.iterRecords():
            d = dict(zip(fields, rec))
            if int(d.get("HCODE") or 0) == 8154:
                continue
            k = str(d["KEY_CODE"]).strip()
            if len(k) <= 5:
                continue
            b20[k] = (str(d.get("S_NAME") or "").strip(), str(d.get("CITY_NAME") or "").strip(), int(d.get("HCODE") or 0))
        h, body = read_csv(ALL[pref]["1-2"])
        c = {n: i for i, n in enumerate(h)}
        levels = {}
        t25 = {}
        for row in body:
            if len(row) < len(h):
                continue
            town = row[c["町丁字コード"]].strip()
            lv = row[c["地域階層レベル"]].strip()
            levels[lv] = levels.get(lv, 0) + 1
            if town in ("", "-"):
                continue
            key = row[c["市区町村コード"]].strip() + town
            a, j = row[c["大字・町名"]].strip(), row[c["字・丁目名"]].strip()
            name = (a if a != "-" else "") + (j if j != "-" else "")
            t25[key] = (name, lv, row[c["総数"]].strip())
        code_hit = name_hit = 0
        miss_code, miss_name = [], []
        for k, (sn, city, hc) in sorted(b20.items()):
            cand = [k] + ([k[:9]] if len(k) == 11 and k.endswith("00") else [])
            hit = next((x for x in cand if x in t25), None)
            if hit is None:
                miss_code.append((k, sn))
                continue
            code_hit += 1
            n25 = t25[hit][0]
            if norm(n25 or city) == norm(sn or city):
                name_hit += 1
            else:
                miss_name.append((k, sn, n25))
        lines.append(f"STUDY {pref} b20={len(b20)} t25={len(t25)} levels={levels} code={code_hit} code+name={name_hit} nocode={len(miss_code)}")
        for x in miss_name[:25]:
            lines.append(f"  NAMEDIFF {pref} {x}")
        for x in miss_code[:12]:
            lines.append(f"  NOCODE {pref} {x}")
        new25 = [k for k in t25 if k not in b20 and k + "00" not in b20 and not any(b.startswith(k) for b in [])][:0]
    except Exception as e:
        lines.append(f"STUDY {pref} ERROR {e!r}")
    return lines


with cf.ThreadPoolExecutor(4) as ex:
    for lines in ex.map(study, ["13", "01", "26", "27", "04", "47", "22", "40"]):
        print("\n".join(lines), flush=True)

# 第6-1表の「世帯員の年齢による世帯の種類」
h, body = read_csv(ALL["13"]["6-1"])
k = h.index("世帯員の年齢による世帯の種類")
vals = {}
for r in body:
    if len(r) > k:
        vals[r[k].strip()] = vals.get(r[k].strip(), 0) + 1
print("DIM61", vals)

# 公開サイトの市区町村
st, ct, b = fetch("https://data-sanpo.com/")
rel = re.search(rb"/data/(\d{8}-\d{4}-[0-9a-f]{7})/", b)
munis = []
if rel:
    st, ct, ab = fetch(f"https://data-sanpo.com/data/{rel.group(1).decode()}/areas.json")
    if st == 200:
        munis = json.loads(ab)["municipalities"]
print("SITE", rel.group(1) if rel else None, len(munis))
by_pref = {}
for m in munis:
    by_pref.setdefault(m["prefecture"], []).append(m)
regions = {(m["prefecture"], m["region"]) for m in munis if m.get("region") and m["prefecture"] != "13"}

# 介護保険
st, ct, b = fetch(L + "tstat=000001031648&toukei=00450351&cycle=8&tclass1=000001246736&tclass2val=0")
s = b.decode("utf-8", "replace")
prev = 0
kid = {}
for m in re.finditer(r"statInfId=(\d+)&(?:amp;)?fileKind=(\d)", s):
    t = unicodedata.normalize("NFKC", re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s[prev:m.start()]))).replace("&nbsp;", " ")
    prev = m.end()
    tm = re.findall(r"表番号\s*(\S+)\s+(.+?)\s+(?:調査年月|$)", t)
    if tm and tm[-1][0].endswith("h"):
        kid[tm[-1][0]] = m.group(1)
        print("KID", tm[-1][0], m.group(1), tm[-1][1][:60])


def xl_rows(sid, sheet=None):
    st, ct, b = fetch(f"https://www.e-stat.go.jp/stat-search/file-download?statInfId={sid}&fileKind=0")
    open("/tmp/k.xlsx", "wb").write(b)
    wb = openpyxl.load_workbook("/tmp/k.xlsx", read_only=True, data_only=True)
    ws = wb[sheet] if sheet else wb[wb.sheetnames[0]]
    return list(ws.iter_rows(values_only=True))

PN = {v: k for k, v in {"01": "北海道"}.items()}
PREFNAME = {}
for m in munis:
    pass
rows02 = xl_rows(kid["02h"])
rows04 = xl_rows(kid["04-1-1h"], "04-1-1h②")
den = {(r[0], r[1]): r[2] for r in rows02 if r[0] and r[1]}
num = {(r[0], r[1]): r[9] for r in rows04 if r[0] and r[1]}
print("KAIGO rows", len(den), len(num), "same keys", len(den.keys() & num.keys()))
import collections
pref_names = {}
for r in rows02:
    if r[0] and r[1]:
        pref_names.setdefault(r[0], 0)
print("KAIGO prefs", len(pref_names))
code_of = {"北海道": "01"}
names47 = ["北海道","青森県","岩手県","宮城県","秋田県","山形県","福島県","茨城県","栃木県","群馬県","埼玉県","千葉県","東京都","神奈川県","新潟県","富山県","石川県","福井県","山梨県","長野県","岐阜県","静岡県","愛知県","三重県","滋賀県","京都府","大阪府","兵庫県","奈良県","和歌山県","鳥取県","島根県","岡山県","広島県","山口県","徳島県","香川県","愛媛県","高知県","福岡県","佐賀県","長崎県","熊本県","大分県","宮崎県","鹿児島県","沖縄県"]
code_of = {n: f"{i + 1:02d}" for i, n in enumerate(names47)}
unmatched_ins = []
covered = set()
for (pn, ins), v in den.items():
    p = code_of.get(unicodedata.normalize("NFKC", pn).replace(" ", ""))
    ms = [m for m in by_pref.get(p, []) if m["name"] == ins]
    if ms:
        covered.add(ms[0]["id"]); continue
    if (p, ins) in regions:
        for m in by_pref.get(p, []):
            if m.get("region") == ins:
                covered.add(m["id"])
        continue
    unmatched_ins.append((p, ins, v, num.get((pn, ins))))
print("KAIGO unmatched insurers", len(unmatched_ins))
for x in unmatched_ins:
    print("  KINS", x)
nocov = [(m["id"], m["name"]) for m in munis if m["id"] not in covered]
print("KAIGO munis without insurer row", len(nocov))
for i in range(0, len(nocov), 12):
    print("  KNOC", nocov[i:i + 12])

# ごみ
st, ct, b = fetch("https://www.env.go.jp/recycle/waste_tech/ippan/r6/data/shori/total/01.xlsx")
open("/tmp/w.xlsx", "wb").write(b)
wb = openpyxl.load_workbook("/tmp/w.xlsx", read_only=True, data_only=True)
ws = wb["ごみ処理概要"]
rows = list(ws.iter_rows(values_only=True))
for j in range(len(rows[1])):
    parts = [str(rows[i][j]).replace("\n", " ") for i in (1, 2, 3, 5) if j < len(rows[i]) and rows[i][j] is not None]
    print("WCOL", j, " / ".join(parts))
codes = [str(r[1]) for r in rows[6:] if r[1]]
print("WASTE codes", len(codes), "distinct", len(set(codes)), "first", codes[:3], "last", codes[-3:])
print("WASTE 13", [c for c in codes if c.startswith("13")][:70])
print("WASTE desig", [c for c in codes if c[2:] in ("100", "130", "150")])
ids = {m["id"][5:] for m in munis}
print("WASTE codes not map munis", [ (c, r[2]) for r in rows[6:] if r[1] and (c := str(r[1])) not in ids][:60])
print("WASTE map munis not in codes", [ (m["id"], m["name"]) for m in munis if m["id"][5:] not in set(codes)][:200])
