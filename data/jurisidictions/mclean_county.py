#!/usr/bin/env python3
"""McLean County, IL (FIPS 17113) canonical parcels: the county source for the
`bloomingtonnormal` bake (City of Bloomington + Town of Normal).

County-first (docs/county-primitive.md): there is no legacy Bloomington or Normal build. Run
through the registry:

    python build_county.py 17113

Like Rochester and Providence, the county holds only its cities: the rest of McLean County
(the other townships, villages and farmland) is not loaded.

SOURCE: the parcel files assembled for the Bloomington-Normal land value work in the CLE
`landslide` repo (branch claude/tender-feynman-xa9bu5, cities/mclean_il_shared/README.md):

  cities/bloomington_il/data/parcels_2026.gpq  27,366 PINs, City of Bloomington Township
                                               Assessor parcel site
  cities/normal_il/data/parcels_2026.gpq       14,671 PINs inside Normal's corporate limits
                                               (Normal Township + annexed Towanda / Dry Grove),
                                               McLean County DevNet portal, checked against the
                                               Normal Township assessor
  geometry: McLean County GIS parcel layer. Owner names are not in these files.

The two .gpq files are stored in the private raw-sources container at
us/us-il/17113-mclean/2026/ (bloomington-il-parcels_2026.gpq, normal-il-parcels_2026.gpq, copied
from landslide @ f4db214 with its README); build_county.py fetches them to data/mclean/. Or set
MCLEAN_SRC to a landslide checkout.

VALUES: 2026 Supervisor of Assessments assessed value (AV), pre-Board of Review, before the
township multiplier. Illinois outside Cook assesses at one third of market, so market = AV x 3,
the same move run_chicago.py makes with Cook's class levels. Land and building:
  * Bloomington: land = land_av + farmland_av; building = building_av + farm_bldg_av.
  * Normal: land_av and bldg_av are already rolled up (homesite + farm land, dwelling + farm bldg).

CONDOS: the county map has one polygon per condo building (base PIN ending 000); every unit row
carries that polygon, keyed by `geo_pin`. Units are values for one footprint, so they are SUMMED
onto it (add-city skill §2a), condo_units = units merged.

EXEMPT: class 0090 (tax exempt) and Normal tax_status Exempt / State Assessed (the railroad) are
dropped, as are parcels with no assessed value at all.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
from shapely import make_valid

ROOT = Path(__file__).resolve().parents[2]
sys.path.append(str(ROOT / "data"))
from parcel_calculations import (  # noqa: E402
    add_improvement_ratio_fields,
    check_area_agreement,
    classify_property_refined,
    gis_area_sqft,
)

DATA_DIR = ROOT / "data" / "jurisidictions" / "data" / "mclean"
LEVEL_OF_ASSESSMENT = 1 / 3   # 35 ILCS 200/9-145: one third of fair cash value
SQFT_PER_ACRE = 43560.0


def log(msg: str) -> None:
    print(msg, flush=True)


def _src(name: str, landslide_path: str) -> Path:
    local = DATA_DIR / name
    if local.exists():
        return local
    root = os.environ.get("MCLEAN_SRC")
    if root and (Path(root) / landslide_path).exists():
        return Path(root) / landslide_path
    raise SystemExit(f"missing {local}: run `python raw_sources.py 17113` (raw-sources "
                     f"us/us-il/17113-mclean/2026/), or set MCLEAN_SRC to a landslide checkout "
                     f"({landslide_path})")


def link(pin: str) -> str:
    return f"https://mcleanil.devnetwedge.com/parcel/view/{pin}/2026"


def _num(s) -> pd.Series:
    return pd.to_numeric(s, errors="coerce").fillna(0.0)


def _class_code(raw: str) -> str:
    """'R 0040' / 'C20062' / '0040 - Improved Lots' / 'F10021' -> the 4-digit statewide code
    ('0040', '0062', '0040', '0021'). Bloomington's prefix letter is the assessor's group."""
    s = str(raw or "").strip()
    if " - " in s:
        s = s.split(" - ", 1)[0]
    digits = "".join(ch for ch in s if ch.isdigit())
    return digits[-4:] if len(digits) >= 4 else digits


def categorize(code: str, bld: float, condo: bool) -> str:
    if code in ("0011", "0021", "8021", "0027"):
        return "Agricultural / Rural" if code != "0027" else "Other"
    if code in ("0030", "0032", "0052", "0062"):
        return "Vacant Land"
    if code == "0080":
        return "Industrial"
    if bld <= 0:
        return "Vacant Land"
    if condo:   # Bloomington's R 0041 = condo; Normal's 0041 is a model home (35 ILCS 200/10-25)
        return "Condominium"
    if code in ("0042", "0043", "0050"):   # 2-6 unit and 7+ unit apartments
        return "Multifamily"
    if code in ("0060", "0065", "0070"):
        return "Commercial"
    if code in ("0040", "0044"):
        return "Single Family"
    return "Other"


def _bloomington() -> pd.DataFrame:
    g = gpd.read_parquet(_src("bloomington-il-parcels_2026.gpq",
                              "cities/bloomington_il/data/parcels_2026.gpq")).to_crs(4326)
    out = pd.DataFrame({
        "pin": g["PIN"].astype(str).str.zfill(10),
        "geo_pin": g["geo_pin"].astype(str).str.zfill(10),
        "code": g["use_code"].map(_class_code),
        "condo": g["use_code"].astype(str).str.endswith("0041") | g["sales_use"].eq("Condo - Residential"),
        "exempt": g["use_code"].map(_class_code).eq("0090"),
        "land_av": _num(g["land_av"]) + _num(g["farmland_av"]),
        "bldg_av": _num(g["building_av"]) + _num(g["farm_bldg_av"]),
        "reported_acres": pd.to_numeric(g["COMPUTED_AC"], errors="coerce"),
        "place": "Bloomington",
    })
    return gpd.GeoDataFrame(out, geometry=g.geometry.values, crs=4326)


def _normal() -> pd.DataFrame:
    g = gpd.read_parquet(_src("normal-il-parcels_2026.gpq",
                              "cities/normal_il/data/parcels_2026.gpq")).to_crs(4326)
    code = g["property_class"].map(_class_code)
    out = pd.DataFrame({
        "pin": g["PIN"].astype(str).str.zfill(10),
        "geo_pin": g["geo_pin"].astype(str).str.zfill(10),
        "code": code,
        "condo": g["condo_unit"].fillna(False).astype(bool),
        "exempt": code.isin(["0090", "4500"]) | g["tax_status"].ne("Taxable"),
        "land_av": _num(g["land_av"]),
        "bldg_av": _num(g["bldg_av"]),
        "reported_acres": pd.to_numeric(g["acres"], errors="coerce"),
        "place": "Normal",
    })
    return gpd.GeoDataFrame(out, geometry=g.geometry.values, crs=4326)


def build(write: bool = False) -> gpd.GeoDataFrame:
    raw = gpd.GeoDataFrame(pd.concat([_bloomington(), _normal()], ignore_index=True),
                           geometry="geometry", crs=4326)
    log(f"Rows: {len(raw):,} ({raw['place'].value_counts().to_dict()})")
    dup = raw["pin"].duplicated(keep=False)
    if dup.any():  # a PIN in both files (none expected: the corporate limits don't overlap)
        log(f"  WARNING {int(dup.sum())} PIN rows in both files; keeping the first")
        raw = raw[~raw["pin"].duplicated()]
    log(f"  AV land ${raw['land_av'].sum() / 1e6:,.1f}M | building ${raw['bldg_av'].sum() / 1e6:,.1f}M")

    # ── exempt / valueless ───────────────────────────────────────────────────
    novalue = raw["land_av"].add(raw["bldg_av"]).le(0)
    drop = raw["exempt"] | novalue
    log(f"Dropped: exempt {int(raw['exempt'].sum()):,}, no value {int((novalue & ~raw['exempt']).sum()):,}")
    p = raw[~drop].copy()

    # ── condo units -> one footprint (values SUMMED; §2a) ────────────────────
    # Every row of a geo_pin group must share one polygon; check before collapsing.
    wkb = p.geometry.to_wkb()
    shapes = pd.Series(wkb.values, index=p.index).groupby(p["geo_pin"]).nunique()
    if int((shapes > 1).sum()):
        log(f"  WARNING {int((shapes > 1).sum())} geo_pins with several shapes (unioned)")
    g = p.groupby("geo_pin", sort=False)
    parcel = g.agg(pin=("pin", "first"), land_av=("land_av", "sum"), bldg_av=("bldg_av", "sum"),
                   condo=("condo", "any"), units=("pin", "size"), place=("place", "first"),
                   reported_acres=("reported_acres", "max"),
                   code=("code", lambda s: s.value_counts().index[0])).reset_index()
    geom = g["geometry"].apply(lambda s: s.iloc[0] if s.nunique() == 1 else s.union_all())
    parcel = gpd.GeoDataFrame(parcel, geometry=geom.reindex(parcel["geo_pin"]).values, crs=4326)
    # The footprint's own PIN (the 000 base) is the link for a condo building.
    parcel["pin"] = np.where(parcel["units"] > 1, parcel["geo_pin"], parcel["pin"])
    merged = parcel["units"] > 1
    log(f"Condo collapse: {int(parcel.loc[merged, 'units'].sum()):,} unit rows -> "
        f"{int(merged.sum()):,} buildings ({len(p):,} -> {len(parcel):,} parcels)")

    # ── values: AV / level of assessment = market ────────────────────────────
    parcel["land_value"] = parcel["land_av"] / LEVEL_OF_ASSESSMENT
    parcel["improvement_value"] = parcel["bldg_av"] / LEVEL_OF_ASSESSMENT
    parcel["full_market_value"] = parcel["land_value"] + parcel["improvement_value"]

    # ── areas ────────────────────────────────────────────────────────────────
    parcel["geometry"] = parcel["geometry"].apply(
        lambda x: x if (x is None or x.is_valid) else make_valid(x))
    parcel["geom_area_sqft"] = parcel["geometry"].apply(gis_area_sqft)
    parcel.loc[parcel["geom_area_sqft"] < 1, "geom_area_sqft"] = np.nan
    rep = parcel["reported_acres"] * SQFT_PER_ACRE
    check_area_agreement(parcel["geom_area_sqft"], rep.where(rep > 0), label="assessor acres", log=log)
    parcel["land_area_sqft"] = parcel["geom_area_sqft"]
    parcel["area_source"] = "gis"
    parcel["land_area_acres"] = parcel["land_area_sqft"] / SQFT_PER_ACRE
    parcel["likely_remnant"] = (parcel["land_area_sqft"].fillna(0) < 500).astype(int)

    # ── classification ───────────────────────────────────────────────────────
    parcel["property_land_use_category"] = [
        categorize(c, b, k) for c, b, k in zip(parcel["code"], parcel["bldg_av"], parcel["condo"])]
    parcel["bld_ar"] = 0.0   # no building area in either roll; Overture is not consulted
    parcel["property_land_use_refined"] = classify_property_refined(
        parcel, sf_cutoff=0.67, other_cutoff=0.50,
        exclude_categories=("Other", "Agricultural / Rural"),
        category_col="property_land_use_category",
        land_col="land_value", improvement_col="improvement_value",
        bld_ar_col="bld_ar", fetch_footprints=False)

    den = parcel["land_area_sqft"].replace(0, np.nan)
    parcel["full_market_value_per_sqft"] = parcel["full_market_value"] / den
    parcel["land_value_per_sqft"] = parcel["land_value"] / den
    parcel["improvement_value_per_sqft"] = parcel["improvement_value"] / den
    parcel = add_improvement_ratio_fields(parcel, land_col="land_value", improvement_col="improvement_value")
    parcel["link"] = parcel["pin"].map(link)
    parcel["exemption_flag"] = 0
    parcel["condo_units"] = parcel["units"].where(parcel["units"] > 1)

    COLUMNS = ["geometry", "exemption_flag", "property_land_use_category", "property_land_use_refined",
               "full_market_value", "full_market_value_per_sqft", "land_value", "land_value_per_sqft",
               "improvement_value", "improvement_value_per_sqft", "TLLDIMPROV", "IMPR_LAND_RATIO",
               "IMPR_LAND_PCT", "IMPR_PCT_TOTAL", "link", "land_area_acres", "area_source",
               "likely_remnant", "condo_units"]
    for c in COLUMNS:
        if c not in parcel.columns:
            parcel[c] = np.nan
    final = gpd.GeoDataFrame(parcel[COLUMNS].rename(columns={"land_value": "current_full_land_value"}),
                             geometry="geometry", crs=4326)

    # ── post-flight checks + §6a smoke alarms ────────────────────────────────
    assert not parcel["geo_pin"].duplicated().any(), "duplicate footprints in output"
    assert abs(parcel["land_av"].sum() - p["land_av"].sum()) < 1, "land AV changed in the collapse"
    log(f"category: {final['property_land_use_category'].value_counts().to_dict()}")
    log(f"refined: {final['property_land_use_refined'].value_counts().to_dict()}")
    for place, sub in parcel.groupby("place"):
        log(f"  {place}: {len(sub):,} parcels | AV land ${sub['land_av'].sum() / 1e6:,.1f}M "
            f"building ${sub['bldg_av'].sum() / 1e6:,.1f}M | market land "
            f"${sub['land_value'].sum() / 1e9:,.2f}B total ${sub['full_market_value'].sum() / 1e9:,.2f}B")
    a = parcel["geom_area_sqft"]
    lv = pd.to_numeric(final["land_value_per_sqft"], errors="coerce")[final["likely_remnant"] == 0]
    log(f"  footprint sqft p1/p5/p50: {[round(a.quantile(q)) for q in (.01, .05, .50)]}")
    log(f"  sub-500 / sub-1000 sqft: {int((a < 500).sum()):,} / {int((a < 1000).sum()):,}")
    log(f"  land $/sqft p50/p95/p99/max: ${lv.median():,.2f} / ${lv.quantile(.95):,.2f} / "
        f"${lv.quantile(.99):,.2f} / ${lv.max():,.2f}")
    rp = final.geometry.representative_point()
    vc = (rp.x.round(5).astype(str) + "," + rp.y.round(5).astype(str)).value_counts()
    log(f"  stacked footprints: {int((vc > 1).sum()):,} clusters, max stack {int(vc.max())}")
    if write:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        out = DATA_DIR / "mclean-il-county-parcels.parquet"
        final.to_parquet(out, index=False)
        log(f"SAVED {out}")
    return final


if __name__ == "__main__":
    build(write=True)
