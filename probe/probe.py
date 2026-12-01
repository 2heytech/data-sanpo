import subprocess, sys, io, os, re, json, zipfile, time, urllib.request
from collections import defaultdict
subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-e", "pipeline"], check=True)
sys.path.insert(0, "pipeline")
from shapely.geometry import Point
from shapely.strtree import STRtree
from tdm.db import connect, init_schema, load_geometry
from tdm.ingest import estat_boundary as eb
UA = {"User-Agent": "Mozilla/5.0"}


def get(url, tries=4):
    for i in range(tries):
        try:
            return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=300).read()
        except Exception as e:
            print("RETRY", url, e)
            time.sleep(5 * (i + 1))
    raise RuntimeError(url)


orig = eb._municipality_shapes
timing = {"old": 0.0, "new": 0.0}
before = {}


def wrapped(raw):
    t = time.time()
    old = {m: eb._without_holes(g) for m, g in raw.items()}
    timing["old"] += time.time() - t
    t = time.time()
    new = orig(raw)
    timing["new"] += time.time() - t
    for m in raw:
        d = old[m].area - new[m].area
        if d > 1e-9:
            print("TRIM", m, f"{d * 1.0e4:.4f}km2")
    before.update(old)
    return new


eb._municipality_shapes = wrapped
conn = connect(":memory:")
init_schema(conn)
conn.execute("PRAGMA foreign_keys = OFF")
for code in range(1, 48):
    pc = f"{code:02d}"
    url = f"https://www.e-stat.go.jp/gis/statmap-search/data?dlserveyId=A002005212020&code={pc}&coordSys=1&format=shape&downloadType=5&datum=2011"
    z = zipfile.ZipFile(io.BytesIO(get(url)))
    d = f"/tmp/b{pc}"
    os.makedirs(d, exist_ok=True)
    z.extractall(d)
    shp = next(f"{d}/{n}" for n in z.namelist() if n.endswith(".shp"))
    r = eb.ingest(conn, shp, "s", "v", "2020-10-01", pref_code=pc)
    print("PREF", pc, r, {k: round(v, 1) for k, v in timing.items()})
    subprocess.run(["rm", "-rf", d])

rows = conn.execute("""SELECT b.entity_id, b.geometry FROM boundaries b JOIN entities e ON e.entity_id = b.entity_id
                       AND e.entity_type = 'municipality' WHERE b.boundary_version = 'v'""").fetchall()
ids = [r[0] for r in rows]
geoms = [load_geometry(r[1]) for r in rows]
names = dict(conn.execute("SELECT entity_id, name FROM entities"))
tree = STRtree(geoms)
for i, g in enumerate(geoms):
    for j in tree.query(g, predicate="intersects"):
        if j <= i:
            continue
        a = g.intersection(geoms[j]).area
        if a > 1e-8:
            print("OVERLAP_AFTER", ids[i], names[ids[i]], ids[j], names[ids[j]], f"{a * 1.0e4:.4f}km2")
btree_ids = list(before)
btree = STRtree([before[m] for m in btree_ids])
for i, m in enumerate(btree_ids):
    g = before[m]
    for j in btree.query(g, predicate="intersects"):
        if j <= i:
            continue
        a = g.intersection(before[btree_ids[j]]).area
        if a > 1e-8:
            print("OVERLAP_BEFORE", m, names[m], btree_ids[j], names[btree_ids[j]], f"{a * 1.0e4:.4f}km2")
b = conn.execute("SELECT bbox_west, bbox_south, bbox_east, bbox_north FROM boundaries WHERE entity_id = 'muni-13402'").fetchone()
print("AOGASHIMA", tuple(b))

rel = re.search(r"/data/(\d{8}-\d{4}-[0-9a-f]+)/", get("https://data-sanpo.com/map/").decode()).group(1)
B = f"https://data-sanpo.com/data/{rel}/places/"
for layer, split in [("cultural_properties", 1), ("station_passengers", 1), ("school_enrollment", 1), ("nursery_capacity", 1),
                     ("land_price", 1), ("land_survey_price", 1), ("michi_no_eki", 0), ("port_passengers", 0),
                     ("airport_passengers", 0), ("weather_normals", 0)]:
    meta = json.loads(get(B + f"{layer}.json"))
    docs = [json.loads(get(B + f"{layer}/{p}.json")) for p in meta["prefectures"]] if split else [meta]
    for d in docs:
        for k, v in d.items():
            if not (isinstance(v, list) and v and isinstance(v[0], dict) and "municipality_id" in v[0]):
                continue
            for it in v:
                c = it.get("coord")
                if not c:
                    continue
                hits = [ids[h] for h in tree.query(Point(*c), predicate="intersects")]
                if len(hits) > 1 or (hits and it["municipality_id"] not in hits):
                    print("PT", layer, it.get("id"), it.get("name"), it["municipality_id"], hits, it.get("address", ""))
