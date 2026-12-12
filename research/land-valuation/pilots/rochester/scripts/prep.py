"""Build the Rochester pilot analysis frame from fetch.py output.

Usage: python prep.py <raw_dir> <out_parquet>

One row per parcel: values, lot geometry, the parcel's last recorded sale,
building attributes (residential and commercial structure tables) and H3 cells.
"""
import sys
import numpy as np
import pandas as pd
import h3

RAW, OUT = sys.argv[1], sys.argv[2]
p = pd.read_parquet(f"{RAW}/parcels.parquet")
res = pd.read_parquet(f"{RAW}/res_structure.parquet")
com = pd.read_parquet(f"{RAW}/com_structure.parquet")

p = p[p.PARCEL_SOURCE == "MCRPS"].copy()          # drop right-of-way and draft parcels
p["cls"] = pd.to_numeric(p.CLASSCD, errors="coerce")
p["L"] = p.CURRENT_LAND_VALUE.astype(float)
p["T"] = p.CURRENT_TOTAL_VALUE.astype(float)
p["I"] = p["T"] - p["L"]
p["lot_sqft"] = p.SHAPEACRES.astype(float) * 43560
p["front"] = p.LOT_FRONTAGE.astype(float)
p["depth"] = p.LOT_DEPTH.astype(float)
p["sale_date"] = pd.to_datetime(p.SALE_DATE, format="%m/%d/%Y", errors="coerce")
p["price"] = pd.to_numeric(p.SALE_PRICE, errors="coerce")

# residential structures: some parcels carry several buildings; keep the
# first record's descriptors and the summed living area
res = res.sort_values("OBJECTID")
res["RESFLRAREA"] = pd.to_numeric(res.RESFLRAREA, errors="coerce")
com["GROSS_SQ_FT"] = pd.to_numeric(com.GROSS_SQ_FT, errors="coerce")
ra = res.groupby("SBL").agg(
    n_bldg=("SBL", "size"), GRADE=("GRADE", "first"), COND=("OVER_COND", "first"),
    STYLE=("BLDGSTYLE", "first"), YR_BUILT=("YR_BUILT", "first"), STORIES=("STORIES", "first"),
    BEDS=("BEDS", "first"), BATHS=("BATHS", "first"), sqft=("RESFLRAREA", "sum"))
ca = com.sort_values("OBJECTID").groupby("SBL").agg(
    n_cbldg=("SBL", "size"), C_GRADE=("GRADE", "first"), C_COND=("OVER_COND", "first"),
    C_TYPE=("BUILDING_TYPE", "first"), C_YR=("YR_BUILT", "first"), c_sqft=("GROSS_SQ_FT", "sum"))
p = p.merge(ra, left_on="PARCELID", right_index=True, how="left")
p = p.merge(ca, left_on="PARCELID", right_index=True, how="left")
for c in ["YR_BUILT", "C_YR", "STORIES", "BEDS", "BATHS"]:
    p[c] = pd.to_numeric(p[c], errors="coerce").replace(0, np.nan)

for r in (7, 8, 9):
    p[f"h{r}"] = [h3.latlng_to_cell(la, lo, r) if np.isfinite(la) else None
                  for la, lo in zip(p.lat, p.lon)]

keep = ["PARCELID", "PRINTKEY", "SITEADDRESS", "cls", "CLASSDSCRP", "PROPERTYTYPE", "RESCOM",
        "BISZONING", "NORESUNITS", "OWNERSHIPCODE", "L", "I", "T", "lot_sqft", "front", "depth",
        "sale_date", "price", "DEED_TYPE", "MultiSale", "lat", "lon", "h7", "h8", "h9",
        "n_bldg", "GRADE", "COND", "STYLE", "YR_BUILT", "STORIES", "BEDS", "BATHS", "sqft",
        "n_cbldg", "C_GRADE", "C_COND", "C_TYPE", "C_YR", "c_sqft"]
p[keep].to_parquet(OUT, index=False)
print(len(p), "parcels written to", OUT)
