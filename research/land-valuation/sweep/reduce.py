"""Roll-only sweep, step 1: reduce every CivicMapper parcel parquet to what the sweep needs.

Usage: python reduce.py <schemas.json> <out_dir>

Reads parquets-dev read-only (values, area, use category, county, flags, geometry) and
writes one small parquet per source file to <out_dir>:
  single-family parcels: L, I, T, lot area (sqft), centroid lat/lon, county
and one row per (county, use category) with counts and value sums, for context.
<schemas.json> is the value-basis audit's column inventory of each parquet.
Owner and address fields are never read.
"""
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import fsspec
import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import shapely

BASE = "https://landeconomics.blob.core.windows.net/parquets-dev/"
S = json.load(open(sys.argv[1]))
OUT = Path(sys.argv[2]); OUT.mkdir(parents=True, exist_ok=True)
fs = fsspec.filesystem("http", headers={"x-ms-version": "2023-11-03"}, block_size=8 * 2**20)


def pick(cols, *c):
    for x in c:
        if x in cols:
            return x


def single_family(cat):
    """The value-basis audit's single-family rule (audit/sf_pass.py)."""
    c = cat.astype(str).str.lower()
    return (c.isin(["single family", "single family residential", "residential", "single-family", "sfr",
                    # per-roll labels added after the first pass (see README, Coverage)
                    "1-family platted lot",      # Cuyahoga
                    "residential improved",      # Bernalillo (townhouses, condos, patio homes coded apart)
                    "one & two family"])         # New York City class 1; includes 2-family
            | c.str.startswith("single family"))


def one(n):
    if (OUT / f"{n}.sf.parquet").exists():
        return n, "cached"
    cols = S[n]["cols"]
    lc = pick(cols, "current_full_land_value", "REALLANDVA")
    ic = pick(cols, "improvement_value", "REALIMPROV")
    tc = pick(cols, "full_market_value", "TLLDIMPROV")
    ac = pick(cols, "land_area_acres", "land_area_sqft", "area_sqft")
    pc = pick(cols, "land_value_per_sqft", "REALLANDVA_per_sqft")
    use = [c for c in [lc, ic, tc, ac, pc, "property_land_use_category", "county", "county_fips",
                       "exemption_flag", "likely_remnant", "condo_units", "n_condo_units",
                       "condo_land_imputed", "assessor_land_value", "jurisdiction", "geometry"] if c and c in cols]
    with fs.open(BASE + n, "rb") as f:
        df = pq.read_table(f, columns=list(dict.fromkeys(use))).to_pandas()
    L = df[lc].astype(float)
    I = df[ic].astype(float).fillna(0) if ic else None
    T = df[tc].astype(float) if tc else (L + I if I is not None else L)
    if I is None:
        I = T - L
    if "assessor_land_value" in df:          # research rule: the assessor's land, not our imputation
        imp = df.get("condo_land_imputed", pd.Series(False, index=df.index)).astype(str).str.lower().isin(["true", "1"])
        L = L.where(~imp, df.assessor_land_value.astype(float))
    if ac == "land_area_acres":
        A = df[ac].astype(float) * 43560
    elif ac:
        A = df[ac].astype(float)
    elif pc:
        A = L / df[pc].astype(float)
    else:
        A = pd.Series(np.nan, index=df.index)
    county = (df["county_fips"].astype(str) if "county_fips" in df
              else pd.Series("", index=df.index))
    cname = df["county"].astype(str) if "county" in df else pd.Series("", index=df.index)
    cat = df.get("property_land_use_category", pd.Series("", index=df.index)).astype(str)
    ex = (df["exemption_flag"].astype(str).str.lower().isin(["true", "1", "exempt", "yes"])
          if "exemption_flag" in df else pd.Series(False, index=df.index))
    rem = (df["likely_remnant"].astype(str).str.lower().isin(["true", "1"])
           if "likely_remnant" in df else pd.Series(False, index=df.index))
    condo = pd.Series(False, index=df.index)
    for c in ["condo_units", "n_condo_units"]:
        if c in df:
            condo |= pd.to_numeric(df[c], errors="coerce").fillna(0) > 1   # several rolls put 1 on every house
    # context: counts and value by county and category
    ctx = pd.DataFrame({"county_fips": county, "county": cname, "cat": cat, "L": L, "T": T,
                        "exempt": ex}).groupby(["county_fips", "county", "cat", "exempt"], dropna=False) \
        .agg(n=("L", "size"), L=("L", "sum"), T=("T", "sum")).reset_index()
    ctx.insert(0, "parquet", n)
    ctx.to_parquet(OUT / f"{n}.ctx.parquet", index=False)
    m = single_family(cat) & ~ex & ~rem & ~condo & (L > 1) & (I > 0) & (A > 500) & (A < 5 * 43560)
    g = shapely.from_wkb(df.loc[m, "geometry"].to_numpy())
    pt = shapely.point_on_surface(g)
    sf = pd.DataFrame({"county_fips": county[m].to_numpy(), "county": cname[m].to_numpy(),
                       "L": L[m].to_numpy(), "I": I[m].to_numpy(), "T": T[m].to_numpy(),
                       "A": A[m].to_numpy(), "lon": shapely.get_x(pt), "lat": shapely.get_y(pt)})
    sf["jurisdiction"] = (df.loc[m, "jurisdiction"].astype(str).to_numpy() if "jurisdiction" in df
                          else np.full(int(m.sum()), "", dtype=object))
    sf.insert(0, "parquet", n)
    sf.to_parquet(OUT / f"{n}.sf.parquet", index=False)
    return n, len(sf)


def safe(n):
    try:
        return one(n)
    except Exception as e:  # noqa: BLE001
        return n, f"error {e!r}"


names = [n for n in S if not n.endswith("boundary.parquet")]
with ThreadPoolExecutor(4) as ex:
    for n, r in ex.map(safe, names):
        print(n, r, flush=True)
