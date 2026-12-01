import subprocess, sys, re, json, time, urllib.request
from collections import Counter, defaultdict
subprocess.run([sys.executable, "-m", "pip", "install", "-q", "shapely"], check=True)
from shapely.geometry import shape, Point
from shapely.strtree import STRtree
UA = {"User-Agent": "Mozilla/5.0"}


def get(url, tries=4):
    for i in range(tries):
        try:
            return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=300).read()
        except Exception as e:
            print("RETRY", url, e)
            time.sleep(5 * (i + 1))
    raise RuntimeError(url)


rel = re.search(r"/data/(\d{8}-\d{4}-[0-9a-f]+)/", get("https://data-sanpo.com/map/").decode()).group(1)
B = f"https://data-sanpo.com/data/{rel}/"
areas = json.loads(get(B + "areas.json"))
bv = areas["boundary_version"]
names = {m["id"]: m["name"] for m in areas["municipalities"]}
print("RELEASE", rel, bv)
ids, geoms = [], []
for code in range(1, 48):
    gj = json.loads(get(B + f"boundaries/{bv}/municipalities/{code:02d}.geojson"))
    for f in gj["features"]:
        g = shape(f["geometry"])
        if not g.is_valid:
            g = g.buffer(0)
        ids.append(f["properties"]["id"]); geoms.append(g)
tree = STRtree(geoms)
print("MUNIS", len(ids))
for i, g in enumerate(geoms):
    for j in tree.query(g, predicate="intersects"):
        if j <= i:
            continue
        inter = g.intersection(geoms[j]).area
        if inter < 2e-7:
            continue
        small = min(g.area, geoms[j].area)
        print("OVERLAP", ids[i], names.get(ids[i]), ids[j], names.get(ids[j]), f"{inter * 1.1e4:.3f}km2", f"{inter / small:.3f} of smaller")

for layer, split in [("cultural_properties", 1), ("station_passengers", 1), ("school_enrollment", 1), ("nursery_capacity", 1),
                     ("land_price", 1), ("land_survey_price", 1), ("michi_no_eki", 0), ("port_passengers", 0),
                     ("airport_passengers", 0), ("weather_normals", 0)]:
    docs = []
    meta = json.loads(get(B + f"places/{layer}.json"))
    if split:
        docs = [json.loads(get(B + f"places/{layer}/{p}.json")) for p in meta["prefectures"]]
    else:
        docs = [meta]
    multi, wrong = 0, []
    for d in docs:
        for k, v in d.items():
            if not (isinstance(v, list) and v and isinstance(v[0], dict) and "municipality_id" in v[0]):
                continue
            for it in v:
                c = it.get("coord")
                if not c:
                    continue
                hits = [ids[h] for h in tree.query(Point(*c), predicate="intersects")]
                if len(hits) > 1:
                    multi += 1
                    wrong.append((it.get("id"), it.get("name"), it["municipality_id"], hits, it.get("address", "")))
    print("MULTI", layer, multi)
    for w in wrong[:300]:
        print("MROW", layer, *w)
