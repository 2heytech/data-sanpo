import subprocess, sys, io, os, re, json, zipfile, time, urllib.request
from collections import defaultdict, Counter
subprocess.run([sys.executable, "-m", "pip", "install", "-q", "pyshp", "shapely"], check=True)
import shapefile
from shapely.geometry import shape, Point
from shapely.strtree import STRtree
os.makedirs("/tmp/shots", exist_ok=True)
UA = {"User-Agent": "Mozilla/5.0"}


def get(url, tries=4, timeout=300):
    for i in range(tries):
        try:
            return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout).read()
        except Exception as e:
            print("RETRY", url, e)
            time.sleep(5 * (i + 1))
    raise RuntimeError(url)


rel = None
for page in ("https://data-sanpo.com/map/", "https://data-sanpo.com/"):
    m = re.search(r"/data/(\d{8}-\d{4}-[0-9a-f]+)/", get(page).decode())
    if m:
        rel = m.group(1)
        break
print("RELEASE", rel)
BASE = f"https://data-sanpo.com/data/{rel}/places/"

SPLIT = ["cultural_properties", "station_passengers", "land_price", "land_survey_price", "nursery_capacity", "school_enrollment"]
SINGLE = ["michi_no_eki", "airport_passengers", "port_passengers", "weather_normals"]
points = []


def take(layer, doc):
    for k, v in doc.items():
        if isinstance(v, list) and v and isinstance(v[0], dict) and "municipality_id" in v[0]:
            for it in v:
                c = it.get("coord")
                points.append((layer, it.get("id"), it.get("name"), it.get("municipality_id"),
                               c[0] if c else None, c[1] if c else None, it.get("address") or it.get("location_note") or ""))


for layer in SPLIT:
    try:
        meta = json.loads(get(BASE + f"{layer}.json"))
    except Exception as e:
        print("SKIP", layer, e)
        continue
    for pref in meta.get("prefectures", {}):
        take(layer, json.loads(get(BASE + f"{layer}/{pref}.json")))
for layer in SINGLE:
    try:
        take(layer, json.loads(get(BASE + f"{layer}.json")))
    except Exception as e:
        print("SKIP", layer, e)
print("POINTS", Counter(p[0] for p in points))

geoms, keys = [], []
unnamed = defaultdict(lambda: [0, 0.0, 0, None])
loose = []
for code in range(1, 48):
    pc = f"{code:02d}"
    url = f"https://www.e-stat.go.jp/gis/statmap-search/data?dlserveyId=A002005212020&code={pc}&coordSys=1&format=shape&downloadType=5&datum=2011"
    z = zipfile.ZipFile(io.BytesIO(get(url)))
    d = f"/tmp/b{pc}"
    os.makedirs(d, exist_ok=True)
    z.extractall(d)
    shp = next(f"{d}/{n}" for n in z.namelist() if n.endswith(".shp"))
    r = shapefile.Reader(shp, encoding="cp932")
    fields = [f[0] for f in r.fields[1:]]
    for sr in r.iterShapeRecords():
        rec = dict(zip(fields, sr.record))
        if rec.get("HCODE") == 8154:
            continue
        g = shape(sr.shape.__geo_interface__)
        if g.is_empty:
            continue
        city5 = f"{rec['PREF']}{rec['CITY']}"
        kc = str(rec["KEY_CODE"])
        geoms.append(g)
        keys.append((city5, kc, rec.get("CITY_NAME"), rec.get("S_NAME"), rec.get("JINKO")))
        if not kc.startswith(city5):
            loose.append((city5, rec.get("CITY_NAME"), kc, round(rec.get("AREA") or 0), [round(x, 3) for x in g.bounds]))
        elif not rec.get("S_NAME"):
            u = unnamed[(city5, rec.get("CITY_NAME"))]
            u[0] += 1; u[1] += rec.get("AREA") or 0; u[2] += rec.get("JINKO") or 0
            b = g.bounds
            u[3] = b if u[3] is None else (min(u[3][0], b[0]), min(u[3][1], b[1]), max(u[3][2], b[2]), max(u[3][3], b[3]))
    print("PREF", pc, len(geoms))
    subprocess.run(["rm", "-rf", d])

print("LOOSE", len(loose))
for x in loose:
    print("LOOSE", *x)
print("UNNAMED", len(unnamed))
for (c, n), u in sorted(unnamed.items()):
    print("UNNAMED", c, n, u[0], round(u[1] / 1e6, 3), "km2 pop", u[2], [round(x, 3) for x in u[3]])

tree = STRtree(geoms)
mis = defaultdict(list)
for layer, pid, name, muni, lon, lat, addr in points:
    if lon is None:
        continue
    p = Point(lon, lat)
    hits = tree.query(p, predicate="intersects")
    got = {keys[i][0] for i in hits}
    want = (muni or "").split("-", 1)[-1]
    if len(hits):
        for i in hits:
            k = keys[i]
            if k[0] == "13402" and (not k[3] or not k[1].startswith("13402")):
                mis["UNAFFILIATED"].append((layer, pid, name, muni, lon, lat, addr, k[1]))
        if want in got:
            continue
        mis[layer + ":other"].append((layer, pid, name, muni, lon, lat, addr, sorted(got)))
    else:
        j = int(tree.nearest(p))
        dist = geoms[j].distance(p)
        mis[layer + ":outside"].append((layer, pid, name, muni, lon, lat, addr, keys[j][0], round(dist, 4)))

for k in sorted(mis):
    rows = mis[k]
    print("MIS", k, len(rows))
    if k.endswith(":outside"):
        rows = sorted(rows, key=lambda r: -r[-1])
    for r in rows[:400]:
        print("ROW", k, *r)
with open("/tmp/shots/mis.json", "w") as f:
    json.dump({k: v for k, v in mis.items()}, f, ensure_ascii=False)
