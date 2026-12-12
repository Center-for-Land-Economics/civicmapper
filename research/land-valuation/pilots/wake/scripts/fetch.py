"""Wake pilot: fetch inputs.

Usage: python fetch.py <raw_dir>

1. Tax Administration extracts (services.wake.gov/realdata_extracts): the
   current roll, the final rolls before the 2024 and 2020 reappraisals, the
   qualified-sales file (24 months) and the 2026 residential report. Saved as
   downloaded (.xlsx); xl2pq-style conversion to parquet is done in prep.py.
2. Parcel centroids (WGS84), computed from lightly simplified polygons, from Wake GIS
   (the layer ignores returnCentroid), keyed by REID and PIN_NUM. No owner
   fields are requested.
"""
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd
import requests

RAW = Path(sys.argv[1]); RAW.mkdir(parents=True, exist_ok=True)
EXTRACTS = "https://services.wake.gov/realdata_extracts/"
FILES = ["Qualified_Sales_Past_24Months.xlsx", "RealEstData12092026.xlsx",
         "Real_Est_Data_Final_Dec2023.xlsx", "Real_Est_Data_Final_Nov2019.xlsx",
         "2026_Residential_Report.xlsx"]
GIS = "https://maps.wake.gov/arcgis/rest/services/Property/Parcels/MapServer/0/query"


def get(method, url, **kw):
    for a in range(6):
        try:
            r = requests.request(method, url, timeout=300, **kw); r.raise_for_status(); return r
        except Exception as e:  # noqa: BLE001
            print("retry", a + 1, e, flush=True); time.sleep(5 * (a + 1))
    raise RuntimeError(url)


for f in FILES:
    if not (RAW / f).exists():
        (RAW / f).write_bytes(get("GET", EXTRACTS + f).content)

out = RAW / "centroids.parquet"
if not out.exists():
    ids = sorted(get("GET", GIS, params={"where": "1=1", "returnIdsOnly": "true",
                                         "f": "json"}).json()["objectIds"])
    chunks = [ids[i:i + 1000] for i in range(0, len(ids), 1000)]

    def centroid(g):
        """Area-weighted centroid of the polygon's rings (holes count negative)."""
        if not g or not g.get("rings"):
            return {"lon": None, "lat": None}
        A = cx = cy = 0.0
        for ring in g["rings"]:
            for (x0, y0), (x1, y1) in zip(ring, ring[1:]):
                c = x0 * y1 - x1 * y0
                A += c; cx += (x0 + x1) * c; cy += (y0 + y1) * c
        if abs(A) < 1e-14:
            xs = [p[0] for r in g["rings"] for p in r]; ys = [p[1] for r in g["rings"] for p in r]
            return {"lon": sum(xs) / len(xs), "lat": sum(ys) / len(ys)}
        return {"lon": cx / (3 * A), "lat": cy / (3 * A)}

    def one(c):
        js = get("POST", GIS, data={"objectIds": ",".join(map(str, c)),
                                    "outFields": "OBJECTID,REID,PIN_NUM,CALC_AREA",
                                    "returnGeometry": "true", "maxAllowableOffset": 0.00005,
                                    "geometryPrecision": 6, "outSR": 4326, "f": "json"}).json()
        return [{**x["attributes"], **centroid(x.get("geometry"))} for x in js["features"]]

    with ThreadPoolExecutor(6) as ex:
        rows = [r for part in ex.map(one, chunks) for r in part]
    pd.DataFrame(rows).to_parquet(out, index=False)
    print(len(rows), "centroids")
