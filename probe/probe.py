import subprocess, sys, re, json, time, urllib.request
subprocess.run([sys.executable, "-m", "pip", "install", "-q", "shapely"], check=True)
from shapely.geometry import shape, Point
UA = {"User-Agent": "Mozilla/5.0"}


def get(url, tries=4):
    for i in range(tries):
        try:
            return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=120).read()
        except Exception as e:
            print("RETRY", url, e)
            time.sleep(5 * (i + 1))
    raise RuntimeError(url)


rel = re.search(r"/data/(\d{8}-\d{4}-[0-9a-f]+)/", get("https://data-sanpo.com/map/").decode()).group(1)
B = f"https://data-sanpo.com/data/{rel}/"
print("RELEASE", rel)
cp13 = {p["id"]: p for p in json.loads(get(B + "places/cultural_properties/13.json"))["points"]}
t = cp13.get("cp-401-724")
print("TORISHIMA", t and {k: t.get(k) for k in ("name", "municipality_id", "coord", "address")})
print("AOGASHIMA_CP", [p["name"] for p in cp13.values() if p["municipality_id"] == "muni-13402"])
cp28 = {p["id"]: p for p in json.loads(get(B + "places/cultural_properties/28.json"))["points"]}
print("MANGANJI", cp28["cp-102-2377"]["name"], cp28["cp-102-2377"]["municipality_id"])
for layer, ids in (("station_passengers", ["station-001495-3afb24", "station-001503-3afb24"]), ("nursery_capacity", ["nursery-1550451000015"])):
    d = json.loads(get(B + f"places/{layer}/15.json"))
    lst = next(v for v in d.values() if isinstance(v, list))
    for it in lst:
        if it["id"] in ids:
            print("KARIWA", layer, it["name"], it["municipality_id"])
areas = json.loads(get(B + "areas.json"))
bv = areas["boundary_version"]
for pref, ids in (("13", ["muni-13402"]), ("15", ["muni-15205", "muni-15504"]), ("28", ["muni-28214", "muni-28217"])):
    gj = json.loads(get(B + f"boundaries/{bv}/municipalities/{pref}.geojson"))
    for f in gj["features"]:
        if f["properties"]["id"] in ids:
            g = shape(f["geometry"])
            print("SHAPE", f["properties"]["id"], [round(x, 3) for x in g.bounds],
                  "kariwa_station_inside" if g.contains(Point(138.61965, 37.42999)) else "",
                  "manganji_inside" if g.contains(Point(135.39341, 34.83896)) else "")
for path in ("/areas/muni-13402/", "/areas/muni-15504/", "/areas/muni-15205/"):
    html = get("https://data-sanpo.com" + path).decode()
    text = re.sub(r"<[^>]+>", " ", html)
    print("PAGE", path, "鳥島" in text, [m.group(0) for m in re.finditer(r"[^。 ]{0,40}(駅|鳥島)[^。 ]{0,30}", text)][:6])
