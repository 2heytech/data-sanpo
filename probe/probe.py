import json, re, urllib.request
UA = {"User-Agent": "Mozilla/5.0"}


def get(url):
    try:
        r = urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60)
        return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, b""
    except Exception as e:
        return 0, str(e).encode()


st, home = get("https://data-sanpo.com/")
rel = re.search(rb"/data/(\d{8}-\d{4}-[0-9a-f]{7})/", home)
rel = rel.group(1).decode() if rel else None
print("HOME", st, "release", rel)
for p in ("indicators/waste_per_person_day/", "indicators/recycling_rate/", "indicators/care_certification_rate/"):
    st, b = get("https://data-sanpo.com/" + p)
    t = b.decode("utf-8", "replace")
    title = re.search(r"<title>(.*?)</title>", t)
    print("PAGE", p, st, title.group(1) if title else None)
    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", t, flags=re.S)[:4]
    for r in rows:
        print("   ", re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", r)).strip()[:120])
D = f"https://data-sanpo.com/data/{rel}/"
for ind in ("waste_per_person_day", "recycling_rate", "care_certification_rate"):
    for f in ("2024-04-01/municipalities.json", "2025-03-31/municipalities.json", "2024-04-01/prefectures.json", "2025-03-31/prefectures.json"):
        st, b = get(D + f"values/{ind}/{f}")
        if st == 200:
            rows = json.loads(b)["rows"]
            byid = {r["entity_id"]: r for r in rows}
            print("VAL", ind, f, len(rows), [byid.get(k) for k in ("muni-13215", "muni-01100", "muni-01101", "muni-13101", "pref-13")][:5])
for pref, ids in (("13", ["area-13215006005", "area-13215006001"]), ("12", ["area-12231000100"]), ("22", ["area-22216003200", "area-22216003201"])):
    st, b = get(D + f"values/population_total/2025-10-01/{pref}.json")
    if st != 200:
        print("TOWN", pref, st); continue
    rows = json.loads(b)["rows"]
    byid = {r["entity_id"]: r for r in rows}
    na = [r for r in rows if r.get("status") == "not_applicable"]
    notes = {}
    for r in na:
        notes[r.get("note", "")[:40]] = notes.get(r.get("note", "")[:40], 0) + 1
    print("TOWN", pref, len(rows), "na", len(na), notes)
    for i in ids:
        print("   ", i, byid.get(i))
    if pref == "12":
        print("   inzai", [r for r in rows if r["entity_id"].startswith("area-12231")][:2])
