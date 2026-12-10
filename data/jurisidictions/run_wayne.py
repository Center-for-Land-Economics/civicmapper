#!/usr/bin/env python3
"""
Wayne County, MI (26163) parcels outside the City of Detroit, from Wayne County's own files.

Michigan cities and townships assess themselves; Wayne County Equalization collects every unit's
roll. county_registry's Wayne County uses two sources:
  * the City of Detroit's own build (run_detroit, `covers` = Detroit place 2622000): current
    2026 city parcel geometry and the city's 2026 roll, and
  * this module for the other 42 units (Hamtramck and Highland Park, the enclaves, included).

Inputs (manual downloads; raw_sources.py fetches them from the private container
civicmapper-raw-sources/us/us-mi/26163-wayne/2026/ when missing), read from data/wayne/:
- 2026-wayne-county-assessments-names-addresses-legal.zip: a BS&A Equalization export,
  "Wayne_County_2026_Post_March_Board_Of_Review", created 2026-06-04. Fixed-width text:
    VALUES.TXT  (2,004 chars/record, 926,241 records: real AND personal property, every unit)
    NAMES.TXT   owner names + mailing addresses. NOT READ.
    LEGALS.TXT  legal descriptions. NOT READ.
Geometry (live, not a manual download): Wayne County's hosted "Parcels_AssessmentData" layer
(POLYGONS_URL; data last edited 2026-10-26, 812,735 polygons, all 43 units). Only `pnum` (the
packed parcel number, the roll's key) and the geometry are requested for the 42 non-Detroit
units; the layer's owner name and address fields are never requested. Cached in data/wayne/.
(The 2018 county shapefile, wayne_county_all.zip, matched only 79% of the records.)
Personal data stays out: nothing from NAMES.TXT / LEGALS.TXT / the layer's owner fields is
read, so none of it can reach the output.

VALUES.TXT has no layout file in the zip. The fields used were located empirically
(2026-12, column occupancy + cross-checks against Detroit's own 2026 roll on 308k taxable
Detroit parcels), 0-based [start, end):
    [0:25]      parcel number as printed ("30 001 01 0001 002"; Detroit "22015035.")
    [25:30]     local unit code (01 = Detroit, 32 = Dearborn, 71 = Canton, ...)
    [35:56]     record status + tax status: "A" (active) / "I" / "S" + "TAXABLE" | "EXEMPT (...)"
    [99:104]    Michigan property class (401 residential improved, 251 commercial personal...)
    [390:400]   2026 SEV after the March Board of Review (= land SEV + building SEV at
                [981:991] + [991:1001] on all but 962 records). x2 matches Detroit's
                amt_estimated_true_cash_value: median ratio 1.000, total -0.3%.
    [1371:1381] land true cash value. Equal to Detroit's amt_land_value on 99.98% of Detroit
                parcels (total +0.01%), i.e. the same land field run_detroit uses.
    [1381:1391] lot acreage (assessor)

Value semantics (same as run_detroit): Michigan SEV = 50% of true cash value (equalization
factors are 1.000 for 2026), so full_market_value = 2 x SEV; land = land TCV;
improvement = market - land (>= 0).

Kept: active, TAXABLE, real-property classes 1xx-6xx with a 0 middle digit (x01..x08), with
some value. Dropped: exempt and inactive records, personal property (x51/x52...), the
special classes 001-007 / 210 (cell towers) / 310 / 410 (no parcel polygon in Detroit's own file
either), common-element records (x03, as run_detroit does), and records with no SEV and no land.

Geometry join (packed parcel number = printed number without spaces; Dearborn's polygons
carry "82" + 10 digits for "32 dd ddd dd ddd 00"): the 2018 polygon file is incomplete for
several units (Dearborn, Canton, Northville Twp, Brownstown, Plymouth Twp, Belleville ...), and
most condominium units (class 407) have no polygon at all, so ~21% of the non-Detroit taxable
real records (~28% of their value) find no polygon and are left out. Logged per unit each run.
Several polygons per parcel number are unioned (one roll record per number, so the values are
taken once, never summed).

Categories: Michigan classes have no multifamily split (apartments are commercial 201; duplexes
residential 401) and the local use codes differ by unit, so 401 = Single Family here.

Output (county mode is the only mode; build_county clips + tags):
- data/jurisidictions/data/wayne/wayne-mi-county-parcels.parquet (+ _YYYY_MM_DD) when write=True
"""
from __future__ import annotations

import argparse
import io
import sys
import time
import zipfile
from datetime import datetime
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
from shapely.ops import unary_union

ROOT = Path(__file__).resolve().parents[2]
sys.path.append(str(ROOT / "data"))
from parcel_calculations import add_improvement_ratio_fields, classify_property_refined, gis_area_sqft  # noqa: E402

DATA_DIR = ROOT / "data" / "jurisidictions" / "data" / "wayne"
ROLL_ZIP = DATA_DIR / "2026-wayne-county-assessments-names-addresses-legal.zip"
POLYGONS_URL = ("https://services1.arcgis.com/b6rkZNtCd6Mx2gvB/arcgis/rest/services/"
                "Parcels_AssessmentData/FeatureServer/0")
POLYGON_CACHE = DATA_DIR / "wayne-mi-parcel-polygons.parquet"
HEADERS = {"User-Agent": "civicmapper-etl/1.0"}
STEM = "wayne-mi-county-parcels"
DETROIT_UNIT = "01"
SQFT_PER_ACRE = 43560.0

# VALUES.TXT fields (0-based [start, end)); see the module docstring for how each was checked.
FIELDS = {
    "pin": (0, 25),
    "unit": (25, 30),
    "status": (35, 56),
    "property_class": (99, 104),
    "sev": (390, 400),
    "land_tcv": (1371, 1381),
    "roll_acres": (1381, 1391),
}
MIN_LEN = max(b for _, b in FIELDS.values())   # records are 2,003 chars + CRLF

COLUMNS = ["geometry", "exemption_flag", "property_land_use_category", "property_land_use_refined",
           "full_market_value", "full_market_value_per_sqft", "land_value", "land_value_per_sqft",
           "improvement_value", "improvement_value_per_sqft", "TLLDIMPROV", "IMPR_LAND_RATIO",
           "IMPR_LAND_PCT", "IMPR_PCT_TOTAL", "link", "land_area_acres", "area_source",
           "likely_remnant"]

CLASS_CATEGORY = {
    101: "Agricultural", 102: "Agricultural",
    201: "Commercial", 207: "Commercial", 202: "Vacant Commercial",
    301: "Industrial", 307: "Industrial", 302: "Vacant Industrial",
    401: "Single Family", 402: "Vacant Residential", 407: "Residential Condo",
}


def log(m):
    print(f"[{time.strftime('%H:%M:%S')}] {m}", flush=True)


def read_roll(path: Path = ROLL_ZIP) -> pd.DataFrame:
    """The fields in FIELDS from VALUES.TXT, one row per record (header line skipped)."""
    cols = {k: [] for k in FIELDS}
    with zipfile.ZipFile(path) as z, z.open("VALUES.TXT") as raw:
        f = io.TextIOWrapper(raw, encoding="latin-1", newline="")
        header = f.readline()
        if "Assessment Year=2026" not in header:
            raise SystemExit(f"{path.name}: unexpected VALUES.TXT header {header[:120]!r}")
        for line in f:
            line = line.rstrip("\r\n")
            if len(line) < MIN_LEN:
                continue
            for k, (a, b) in FIELDS.items():
                cols[k].append(line[a:b].strip())
    roll = pd.DataFrame(cols)
    for c in ("sev", "land_tcv", "roll_acres"):
        roll[c] = pd.to_numeric(roll[c], errors="coerce")
    roll["packed"] = roll["pin"].str.replace(" ", "", regex=False).str.upper()
    if roll["packed"].duplicated().any():
        raise SystemExit("VALUES.TXT: duplicate parcel numbers; the join below assumes one record each")
    log(f"VALUES.TXT: {len(roll):,} records")
    return roll


def _fetch_polygons() -> gpd.GeoDataFrame:
    """The 42 non-Detroit units from the county layer: pnum + geometry only, paged by OBJECTID."""
    import requests
    from concurrent.futures import ThreadPoolExecutor
    q = f"{POLYGONS_URL}/query"
    where = "Muni <> 'Detroit' OR Muni IS NULL"

    def get(params, tries=5):
        for i in range(tries):
            try:
                r = requests.post(q, data=params, headers=HEADERS, timeout=180)  # id lists exceed GET limits
                r.raise_for_status()
                d = r.json()
                if "error" in d:
                    raise RuntimeError(d["error"])
                return d
            except Exception:
                if i == tries - 1:
                    raise
                time.sleep(3 * (i + 1))

    ids = sorted(get({"where": where, "returnIdsOnly": "true", "f": "json"})["objectIds"])
    log(f"Polygon layer: {len(ids):,} non-Detroit polygons; fetching pnum + geometry ...")
    chunks = [ids[i:i + 1000] for i in range(0, len(ids), 1000)]

    def page(chunk):
        d = get({"objectIds": ",".join(map(str, chunk)), "outFields": "pnum",
                 "returnGeometry": "true", "outSR": "4326", "f": "geojson"})
        return gpd.GeoDataFrame.from_features(d["features"], crs=4326)

    with ThreadPoolExecutor(6) as ex:
        parts = list(ex.map(page, chunks))
    g = pd.concat(parts, ignore_index=True)
    g = gpd.GeoDataFrame(g[["pnum", "geometry"]], geometry="geometry", crs=4326)
    g.to_parquet(POLYGON_CACHE, index=False)
    log(f"  cached -> {POLYGON_CACHE.name} ({len(g):,} rows)")
    return g


def read_polygons() -> gpd.GeoDataFrame:
    """Polygons keyed by packed parcel number (owner/address fields never requested)."""
    g = gpd.read_parquet(POLYGON_CACHE) if POLYGON_CACHE.exists() else _fetch_polygons()
    g = g.rename(columns={"pnum": "packed"})
    g["packed"] = g["packed"].astype("string").str.strip().str.upper()
    # Dearborn's layer numbers are 82 + 10 digits; the roll's are 32 + the same 10 + "00".
    dearborn = g["packed"].str.fullmatch(r"82\d{10}", na=False)
    g.loc[dearborn, "packed"] = "32" + g.loc[dearborn, "packed"].str[2:] + "00"
    log(f"Polygons: {len(g):,} ({int(g['packed'].isna().sum()):,} without a parcel number, "
        f"{int(dearborn.sum()):,} Dearborn numbers remapped)")
    return g[g["packed"].notna() & g.geometry.notna()].copy()


def categorize(cls: pd.Series) -> pd.Series:
    out = cls.map(CLASS_CATEGORY)
    out = out.where(out.notna(), np.where(cls.between(600, 699), "Vacant Land", "Other"))
    return out


def build(county: bool = True, write: bool = False, detroit: bool = False) -> gpd.GeoDataFrame:
    """Wayne County's taxable real parcels outside Detroit (county=True is the only mode; the
    flag exists for the registry's uniform call). detroit=True returns the Detroit unit instead,
    for parity checks against run_detroit only (Detroit's own source is used in the bake)."""
    roll = read_roll()
    cls = pd.to_numeric(roll["property_class"], errors="coerce")
    status = roll["status"]
    real = cls.between(100, 699) & ((cls // 10) % 10 == 0) & (cls % 10).between(1, 8)
    common = (cls % 10) == 3
    active = status.str[:1].eq("A")
    taxable = status.str[1:].str.startswith("TAXABLE")
    valued = (roll["sev"] > 0) | (roll["land_tcv"] > 0)
    in_units = roll["unit"].eq(DETROIT_UNIT) if detroit else roll["unit"].ne(DETROIT_UNIT)
    scope = in_units & real
    log(f"Real-property records in scope: {int(scope.sum()):,}; dropping exempt "
        f"{int((scope & ~taxable).sum()):,}, inactive {int((scope & taxable & ~active).sum()):,}, "
        f"common element {int((scope & taxable & active & common).sum()):,}, no value "
        f"{int((scope & taxable & active & ~common & ~valued).sum()):,}")
    keep = scope & taxable & active & ~common & valued
    r = roll[keep].copy()
    r["property_class"] = cls[keep].astype(int)
    log(f"Taxable real records kept: {len(r):,} | SEV ${r['sev'].sum() / 1e9:,.2f}B | "
        f"land TCV ${r['land_tcv'].sum() / 1e9:,.2f}B")

    # ── geometry: one (unioned) footprint per parcel number ──────────────────────────────
    poly = read_polygons()
    poly = poly[poly["packed"].isin(set(r["packed"]))]
    multi = poly["packed"].duplicated(keep=False)
    log(f"Parcel numbers with >1 polygon: {poly.loc[multi, 'packed'].nunique():,} "
        f"({int(multi.sum()):,} rows) -> unioned")
    if multi.any():
        merged = (poly[multi].groupby("packed")["geometry"]
                  .apply(lambda gs: unary_union([x if x.is_valid else x.buffer(0) for x in gs])))
        poly = pd.concat([poly[~multi],
                          gpd.GeoDataFrame({"packed": merged.index}, geometry=list(merged.values),
                                           crs=poly.crs)], ignore_index=True)
    parcel = gpd.GeoDataFrame(r.merge(poly, on="packed", how="inner"), geometry="geometry", crs=poly.crs)

    m = r["packed"].isin(set(poly["packed"]))
    r["mkt"] = 2 * r["sev"]
    log(f"Matched to a polygon: {int(m.sum()):,} of {len(r):,} records ({m.mean():.1%}), "
        f"{r.loc[m, 'mkt'].sum() / r['mkt'].sum():.1%} of market value")
    by = r.assign(m=m).groupby("unit").agg(records=("m", "size"), matched=("m", "mean"))
    low = by[by["matched"] < 0.8].sort_values("records", ascending=False)
    if len(low):
        log("  units under 80% matched (polygon layer gaps): "
            + ", ".join(f"{u} {row.matched:.0%} of {row.records:,}" for u, row in low.iterrows()))
    unm = r.loc[~m, "property_class"].value_counts().head(6).to_dict()
    log(f"  unmatched by class: {unm}")

    # ── values (run_detroit semantics) ───────────────────────────────────────────────────
    parcel["full_market_value"] = 2.0 * parcel["sev"]
    parcel["land_value"] = parcel["land_tcv"]
    parcel["improvement_value"] = (parcel["full_market_value"] - parcel["land_value"]).clip(lower=0)
    parcel["property_land_use_category"] = categorize(parcel["property_class"])
    parcel["exemption_flag"] = 0
    parcel["property_land_use_refined"] = classify_property_refined(
        parcel, land_col="land_value", improvement_col="improvement_value",
        category_col="property_land_use_category", bld_ar_col="__none__",
        state_class_col="__none__", fetch_footprints=False)

    # ── area: assessor acreage when it agrees with the polygon (within 25%), else polygon ──
    parcel["geometry"] = parcel["geometry"].apply(lambda x: x if x is None or x.is_valid else x.buffer(0))
    log("Computing geodesic areas...")
    gis = parcel["geometry"].apply(gis_area_sqft)
    gis = gis.where(gis >= 1)
    rep = parcel["roll_acres"] * SQFT_PER_ACRE
    ok = (rep > 0) & gis.notna() & ((rep / gis) - 1).abs().le(0.25)
    parcel["land_area_sqft"] = np.where(ok, rep, gis)
    parcel["area_source"] = np.where(ok, "reported", "gis")
    parcel["land_area_acres"] = parcel["land_area_sqft"] / SQFT_PER_ACRE
    parcel["likely_remnant"] = (parcel["land_area_sqft"] < 500).astype(int)
    den = parcel["land_area_sqft"].replace(0, np.nan)
    for c in ("full_market_value", "land_value", "improvement_value"):
        parcel[f"{c}_per_sqft"] = parcel[c] / den
    parcel = add_improvement_ratio_fields(parcel, land_col="land_value", improvement_col="improvement_value")
    parcel["link"] = np.nan  # each unit runs its own BS&A portal; no county-wide deep link

    for c in COLUMNS:
        if c not in parcel.columns:
            parcel[c] = np.nan
    final = parcel[COLUMNS].rename(columns={"land_value": "current_full_land_value"})
    final = gpd.GeoDataFrame(final, geometry="geometry", crs=parcel.crs).to_crs(4326)
    assert not parcel["packed"].duplicated().any()

    if write:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        final.to_parquet(DATA_DIR / f"{STEM}.parquet", index=False)
        final.to_parquet(DATA_DIR / f"{STEM}_{datetime.now():%Y_%m_%d}.parquet", index=False)
        log(f"SAVED {DATA_DIR / f'{STEM}.parquet'}")
    log(f"rows {len(final):,} | land ${final['current_full_land_value'].sum():,.0f} | "
        f"market ${final['full_market_value'].sum():,.0f}")
    log(f"category: {final['property_land_use_category'].value_counts().to_dict()}")
    log(f"refined: {final['property_land_use_refined'].value_counts(dropna=False).to_dict()}")
    log(f"area_source: {final['area_source'].value_counts().to_dict()}")
    log(f"land_value_per_sqft: p50=${final['land_value_per_sqft'].median():.2f} "
        f"p99=${final['land_value_per_sqft'].quantile(.99):.2f} "
        f"max=${final['land_value_per_sqft'].max():.0f}")
    return final


def main() -> None:
    ap = argparse.ArgumentParser(description="Wayne County, MI parcels outside Detroit (county files).")
    ap.add_argument("--detroit", action="store_true",
                    help="build the Detroit unit from the county files instead (parity check only)")
    args = ap.parse_args()
    build(county=True, write=not args.detroit, detroit=args.detroit)


if __name__ == "__main__":
    main()
