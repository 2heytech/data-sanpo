import subprocess, sys, io, os, zipfile, urllib.request
subprocess.run([sys.executable, "-m", "pip", "install", "-q", "pyshp", "shapely"], check=True)
import shapefile
from shapely.geometry import shape, Point
os.makedirs("/tmp/shots", exist_ok=True)
UA = {"User-Agent": "Mozilla/5.0"}
url = "https://www.e-stat.go.jp/gis/statmap-search/data?dlserveyId=A002005212020&code=13&coordSys=1&format=shape&downloadType=5&datum=2011"
b = urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=180).read()
z = zipfile.ZipFile(io.BytesIO(b)); print("ZIP", z.namelist())
os.makedirs("/tmp/b13", exist_ok=True); z.extractall("/tmp/b13")
shp = next(f"/tmp/b13/{n}" for n in z.namelist() if n.endswith(".shp"))
r = shapefile.Reader(shp, encoding="cp932")
fields = [f[0] for f in r.fields[1:]]
print("FIELDS", fields)
pt = Point(140.30114, 30.48446)
for sr in r.iterShapeRecords():
    rec = dict(zip(fields, sr.record))
    g = shape(sr.shape.__geo_interface__)
    city = rec.get("CITY_NAME") or rec.get("CITY")
    if g.bounds[1] < 32.0 or str(rec.get("CITY")) in ("402", "421") or "所属未定" in str(rec):
        if g.bounds[1] < 33.5:
            print("FEAT", {k: rec[k] for k in fields if k in ("KEY_CODE", "PREF", "CITY", "S_AREA", "PREF_NAME", "CITY_NAME", "S_NAME", "HCODE", "AREA", "JINKO", "SETAI")},
                  [round(x, 3) for x in g.bounds], "contains" if g.contains(pt) else round(g.distance(pt), 3))
