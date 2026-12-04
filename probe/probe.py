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
        # 葉の行（子の行がない）
        parents = {k[:9] for k in t25 if len(k) == 11}
        leaves = {k for k in t25 if not (len(k) == 9 and k in parents)}
        # 境界と同じコード・名前の町丁
        hits = {}
        for k, (sn, city, _) in b20.items():
            cand = [k] + ([k[:9]] if len(k) == 11 and k.endswith("00") else [])
            hit = next((x for x in cand if x in t25), None)
            if hit and norm(t25[hit][0] or city) == norm(sn or city):
                hits[k] = hit
        covered = set()
        for k, hit in hits.items():
            if len(hit) == 9 and hit in parents:
                covered |= {l for l in leaves if l[:9] == hit}
            else:
                covered.add(hit)
        b9 = {k[:9] for k in b20}
        unused = [l for l in leaves if l not in covered and t25[l][1] > 0]
        by_muni = {}
        for l in unused:
            in_b = l in b20 or l + "00" in b20 or (len(l) == 9 and any(k[:9] == l for k in b20))
            kind = "namediff" if in_b else ("newchome" if l[:9] in b9 else "newtown")
            by_muni.setdefault(l[:5], []).append((l, kind))
        # 町丁ごとの人口の変化（2020年の境界の人口 → 2025年の表）
        drops = {}
        n_drop_all = n_town_all = 0
        for k, hit in hits.items():
            p20 = b20[k][2]
            if len(hit) == 9 and hit in parents and len(k) == 11:
                continue
            p25 = t25[hit][1]
            if p20 >= 100:
                n_town_all += 1
                if p25 < 0.6 * p20:
                    n_drop_all += 1
                    drops.setdefault(k[:5], []).append((k, b20[k][0], p20, p25))
        n_muni = len(muni)
        perfect = sum(1 for m in muni if m not in by_muni)
        out.append(f"PREF {pref} b20={len(b20)} t25={len(t25)} hits={len(hits)} munis={n_muni} perfect={perfect} towns100={n_town_all} drops={n_drop_all}")
        for m, lst in sorted(by_muni.items()):
            name, P = muni.get(m, ("?", 0))
            cov = sum(t25[l][1] for l in covered if l[:5] == m)
            kinds = {}
            for l, kd in lst:
                kinds.setdefault(kd, [0, 0])
                kinds[kd][0] += 1
                kinds[kd][1] += t25[l][1]
            new9 = {l[:9] for l, kd in lst if kd == "newchome"}
            sib = [k for k in hits if k[:9] in new9]
            sib_pop = sum(b20[k][2] for k in sib)
            dr = drops.get(m, [])
            out.append(f"MUNI {m} {name} P={P} covered={cov} gap={P - cov} kinds={kinds} siblings={len(sib)}({sib_pop}) drops={len(dr)}")
            for l, kd in sorted(lst)[:6]:
                out.append(f"  UNUSED {l} {kd} {t25[l][0]} {t25[l][1]}")
            for d in dr[:6]:
                out.append(f"  DROP {d}")
        for m, dr in sorted(drops.items()):
            if m in by_muni:
                continue
            out.append(f"DROPONLY {m} {muni.get(m, ('?',))[0]} {len(dr)} " + " ".join(f"{d[1]}:{d[2]}>{d[3]}" for d in dr[:5]))
    except Exception as e:
        out.append(f"PREF {pref} ERROR {e!r}")
    return out


with cf.ThreadPoolExecutor(4) as ex:
    for lines in ex.map(study, [f"{i:02d}" for i in range(1, 48)]):
        print("\n".join(lines), flush=True)
