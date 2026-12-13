"""Point locations for King County parcels from CivicMapper's pugetsound-wa parquet (read-only).

usage: python locations.py <frames_dir>
Writes <frames_dir>/locations.parquet: pid (Major+Minor, from the parcel's eRealProperty
link), lon, lat (a point on the surface of the parcel polygon).
"""
import sys
from pathlib import Path

import fsspec
import pandas as pd
import pyarrow.parquet as pq
import shapely

URL = "https://landeconomics.blob.core.windows.net/parquets-dev/pugetsound-wa-parcels.parquet"
fs = fsspec.filesystem("http", headers={"x-ms-version": "2023-11-03"}, block_size=8 * 2**20)
with fs.open(URL, "rb") as f:
    t = pq.read_table(f, columns=["link", "county_fips", "geometry"]).to_pandas()
t = t[t.county_fips.astype(str) == "53033"]
pt = shapely.point_on_surface(shapely.from_wkb(t.geometry.to_numpy()))
out = pd.DataFrame({"pid": t.link.str.extract(r"ParcelNbr=(\d+)")[0].to_numpy(),
                    "lon": shapely.get_x(pt), "lat": shapely.get_y(pt)})
out.to_parquet(Path(sys.argv[1]) / "locations.parquet", index=False)
print(len(out), "King parcels located")
