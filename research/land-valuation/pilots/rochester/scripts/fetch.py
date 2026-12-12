"""Fetch City of Rochester parcel attributes, structure tables and parcel centroids.
Usage: python fetch.py <out_dir>"""
import sys, time, requests, pandas as pd
from pathlib import Path
OUT = Path(sys.argv[1]); OUT.mkdir(parents=True, exist_ok=True)
OPEN = "https://maps.cityofrochester.gov/server/rest/services/Open_Data/Tax_Parcels_Open_Data/FeatureServer/0/query"
APP = "https://maps.cityofrochester.gov/arcgis/rest/services/App_PropertyInformation/Tax_Parcels/MapServer"

def paged(url, params, page=2000):
    rows, off = [], 0
    while True:
        for a in range(5):
            try:
                d = requests.get(url, params={**params, "resultOffset": off, "resultRecordCount": page,
                                              "orderByFields": "OBJECTID", "f": "json"}, timeout=180).json(); break
            except Exception as e:
                time.sleep(10 * (a + 1))
        f = d.get("features", [])
        for x in f:
            r = dict(x["attributes"])
            g = x.get("centroid") or x.get("geometry")
            if g and "x" in g: r["lon"], r["lat"] = g["x"], g["y"]
            rows.append(r)
        off += len(f)
        if not f or (not d.get("exceededTransferLimit") and len(f) < page): return pd.DataFrame(rows)

parcels = paged(OPEN, {"where": "1=1", "outFields": "*", "returnGeometry": "false"})
# centroids (label points) in WGS84
cent = paged(OPEN, {"where": "1=1", "outFields": "OBJECTID,PARCELID", "returnGeometry": "false",
                    "returnCentroid": "true", "outSR": 4326, "geometryPrecision": 6})
parcels = parcels.merge(cent[["OBJECTID", "lon", "lat"]], on="OBJECTID", how="left")
parcels.to_parquet(OUT / "parcels.parquet", index=False)
for lid, name in [(2, "res_structure"), (3, "com_structure"), (5, "com_use")]:
    t = paged(f"{APP}/{lid}/query", {"where": "1=1", "outFields": "*"})
    t.to_parquet(OUT / f"{name}.parquet", index=False); print(name, len(t))
print("parcels", len(parcels))
