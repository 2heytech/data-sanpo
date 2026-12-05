import json, re, urllib.request
UA = {"User-Agent": "Mozilla/5.0"}
def get(url):
    try:
        r = urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60)
        return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, b""
st, home = get("https://data-sanpo.com/")
rel = re.search(rb"/data/(\d{8}-\d{4}-[0-9a-f]{7})/", home).group(1).decode()
print("HOME", st, rel)
D = f"https://data-sanpo.com/data/{rel}/"
for pref, ids in (("19", ["area-192020090", "area-192020080"]), ("13", ["area-131040011", "area-13102038005"]), ("27", ["area-273010080"])):
    st, b = get(D + f"values/population_total/2025-10-01/{pref}.json")
    rows = {r["entity_id"]: r for r in json.loads(b)["rows"]}
    for i in ids:
        print("VAL", i, rows.get(i))
