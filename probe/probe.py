import json, glob, os
base = glob.glob("/tmp/rel/**/values/population_total/2025-10-01", recursive=True)
print("BASE", base)
b = base[0]
p20 = os.path.join(os.path.dirname(b), "2020-10-01")
for pref, ids in (("19", ["area-192020090", "area-192020080", "area-19202009101", "area-19202008101"]),
                  ("13", ["area-131040011", "area-131040012", "area-13104001002", "area-13104013005"]),
                  ("27", ["area-273010080"]), ("08", ["area-082320110"])):
    r25 = {r["entity_id"]: r for r in json.load(open(f"{b}/{pref}.json"))["rows"]}
    r20 = {r["entity_id"]: r for r in json.load(open(f"{p20}/{pref}.json"))["rows"]}
    for i in ids:
        print("VAL", i, "2020", (r20.get(i) or {}).get("value"), "2025", r25.get(i))
    big = [(e, r20[e]["value"], r["value"]) for e, r in r25.items() if r.get("value") is not None and e in r20
           and r20[e].get("value") is not None and r20[e]["value"] < 50 and r["value"] >= 200]
    print("BIG", pref, len(big), big[:12])
