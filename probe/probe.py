import subprocess, sys, io, os, re, json, zipfile, time, urllib.request
subprocess.run([sys.executable, "-m", "pip", "install", "-q", "shapely", "pyshp"], check=True)
import shapefile
from shapely.geometry import shape, Point
UA = {"User-Agent": "Mozilla/5.0"}
get = lambda u: urllib.request.urlopen(urllib.request.Request(u, headers=UA), timeout=300).read()
P = Point(135.39341, 34.83896)
rel = re.search(r"/data/(\d{8}-\d{4}-[0-9a-f]+)/", get("https://data-sanpo.com/map/").decode()).group(1)
B = f"https://data-sanpo.com/data/{rel}/"
gj = json.loads(get(B + "boundaries/census2020/municipalities/28.geojson"))
for f in gj["features"]:
    if f["properties"]["id"] in ("muni-28214", "muni-28217"):
        g = shape(f["geometry"])
        parts = list(getattr(g, "geoms", [g]))
        print("LIVE", f["properties"]["id"], "parts", len(parts), "holes", sum(len(p.interiors) for p in parts),
              "contains", g.contains(P), "dist", round(g.distance(P), 5))
        for p in parts:
            if p.distance(P) < 0.02:
                print("  PART", [round(x, 4) for x in p.bounds], round(p.area * 1e4, 4), "holes", [[round(x, 4) for x in r.bounds] for r in p.interiors if r.distance(P) < 0.02])
url = "https://www.e-stat.go.jp/gis/statmap-search/data?dlserveyId=A002005212020&code=28&coordSys=1&format=shape&downloadType=5&datum=2011"
z = zipfile.ZipFile(io.BytesIO(get(url))); z.extractall("/tmp/b28")
shp = next(f"/tmp/b28/{n}" for n in z.namelist() if n.endswith(".shp"))
r = shapefile.Reader(shp, encoding="cp932")
fields = [x[0] for x in r.fields[1:]]
for sr in r.iterShapeRecords():
    rec = dict(zip(fields, sr.record))
    g = shape(sr.shape.__geo_interface__)
    if g.distance(P) < 0.005:
        print("RAW", rec["KEY_CODE"], rec["CITY_NAME"], rec["S_NAME"], rec["HCODE"], [round(x, 4) for x in g.bounds], "contains" if g.contains(P) else round(g.distance(P), 5))
