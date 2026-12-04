import re, io, csv, json, time, zipfile, unicodedata, urllib.request, concurrent.futures as cf
import shapefile

UA = {"User-Agent": "Mozilla/5.0"}
E = "https://www.e-stat.go.jp/stat-search/files?page=1&"
L = E + "layout=datalist&"


def fetch(url, tries=4):
    err = None
    for i in range(tries):
        try:
            r = urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=180)
            return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, b""
        except Exception as e:
            err = e
            time.sleep(5 * (i + 1))
    return 0, str(err).encode()


def list_1_2(pref):
    t3 = f"{1250570 + int(pref) - 1:012d}"
    url = L + f"toukei=00200521&tstat=000001230925&cycle=0&tclass1=000001230926&tclass2=000001250569&tclass3={t3}"
    st, b = fetch(url)
    s = b.decode("utf-8", "replace")
    prev = 0
    for m in re.finditer(r"statInfId=(\d+)&(?:amp;)?fileKind=(\d)", s):
        t = unicodedata.normalize("NFKC", re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s[prev:m.start()]))).replace("&nbsp;", " ")
        prev = m.end()
        tm = re.findall(r"表番号\s*(\S+)\s", t)
        if tm and m.group(2) == "1" and tm[-1] == "1-2":
            return m.group(1)
    return None


KAN = {"〇": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
KRE = re.compile("[〇一二三四五六七八九十]+")


def kan(m):
    t = m.group(0)
    if "十" not in t:
        return "".join(str(KAN[c]) for c in t)
    a, _, b = t.partition("十")
    if "十" in b or len(a) > 1 or len(b) > 1:
        return t
    return str((KAN[a] if a else 1) * 10 + (KAN[b] if b else 0))


def norm(s):
    s = unicodedata.normalize("NFKC", s or "")
    s = "".join(s.split()).replace("ヶ", "ケ").replace("ヵ", "カ")
    return KRE.sub(kan, s)


def num(x):
    x = (x or "").strip().replace(",", "")
    return int(x) if x.isdigit() else 0


def study(pref):
    out = []
    try:
        st, zb = fetch(f"https://www.e-stat.go.jp/gis/statmap-search/data?dlserveyId=A002005212020&code={pref}&coordSys=1&format=shape&downloadType=5&datum=2011")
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
            sn, city, jinko = str(d.get("S_NAME") or "").strip(), str(d.get("CITY_NAME") or "").strip(), int(d.get("JINKO") or 0)
            if k in b20:
                b20[k] = (sn, city, b20[k][2] + jinko)
            else:
                b20[k] = (sn, city, jinko)
        sid = list_1_2(pref)
        st, b = fetch(f"https://www.e-stat.go.jp/stat-search/file-download?statInfId={sid}&fileKind=1")
        rows = list(csv.reader(io.StringIO(b.decode("cp932", "replace"))))
        at = next(i for i, x in enumerate(rows) if "市区町村コード" in [c.strip() for c in x])
        h = [c.strip() for c in rows[at]]
        c = {n: i for i, n in enumerate(h)}
        t25, muni = {}, {}
        for x in rows[at + 1:]:
            if len(x) < len(h) or ("男女" in c and x[c["男女"]].strip() != "総数"):
                continue
            town = x[c["町丁字コード"]].strip()
            mc = x[c["市区町村コード"]].strip()
            pop = num(x[c["総数"]])
            if town in ("", "-"):
                if len(mc) == 5:
                    muni[mc] = (x[c["市区町村名"]].strip() if "市区町村名" in c else "", pop)
                continue
            a, j = x[c["大字・町名"]].strip(), x[c["字・丁目名"]].strip()
            t25[mc + town] = ((a if a != "-" else "") + (j if j != "-" else ""), pop)
        import gzip, base64
        blob = base64.b64encode(gzip.compress(json.dumps({"b20": b20, "t25": t25, "muni": muni}, ensure_ascii=False).encode(), 9)).decode()
        parts = [blob[i:i + 4000] for i in range(0, len(blob), 4000)]
        out.append(f"PREF {pref} b20={len(b20)} t25={len(t25)} munis={len(muni)} chunks={len(parts)}")
        for i, x in enumerate(parts):
            out.append(f"DATA {pref} {i} {x}")
    except Exception as e:
        out.append(f"PREF {pref} ERROR {e!r}")
    return out


with cf.ThreadPoolExecutor(4) as ex:
    for lines in ex.map(study, [f"{i:02d}" for i in range(1, 48)]):
        print("\n".join(lines), flush=True)
