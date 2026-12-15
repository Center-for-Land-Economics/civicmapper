"""Harris Central Appraisal District (HCAD) rows for Harris County (county_registry 48201).

Sources: HCAD's bulk downloads (download.hcad.org is not reachable from cloud builds; the
files sit in the private raw-sources container, fetched by raw_sources.py into
data/jurisidictions/data/hcad/):
- Parcels.zip: the parcel geometry. Since 2026 a FILE GEODATABASE (Parcels.gdb, layer
  `Parcels`, EPSG:2278, 1.55M polygons, account in HCAD_NUM_1). The older download was a
  shapefile with HCAD_NUM (run_houston_proto.py still reads that layout).
- Real_acct_owner.zip -> real_acct.txt (tab-delimited): the 2026 appraisal roll, one row per
  account: state_class, land_val, bld_val, x_features_val, tot_mkt_val, land_ar (sq ft),
  acreage, mailto, site_addr_1, lgl_1..4.

Mapping to tx_pipeline's standard columns mirrors run_houston_proto.py (the legacy Houston
build): improvement = building + extra features, market = tot_mkt_val, land area = land_ar
(else acreage). HCAD prefixes some state classes with a digit (1D1 = qualified ag land); the
prefix is stripped so the statewide class drives categories. NOTE: HCAD's C2/C3 are local
codes (likely vacant commercial / rural) but are categorised like the statewide C classes, as
the legacy build did; revisit with HCAD's code table.
"""
from __future__ import annotations

import zipfile
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely

from tx_common import fix_geometry, log

HCAD_DIR = Path(__file__).resolve().parent / "data" / "hcad"
GIS_ZIP = HCAD_DIR / "Parcels.zip"
ROLL_ZIP = HCAD_DIR / "Real_acct_owner.zip"
SQFT_PER_ACRE = 43560.0


def hcad_link(acct: str) -> str:
    return f"https://public.hcad.org/records/details.asp?crypt={acct}"


def _norm(s: pd.Series) -> pd.Series:
    return s.astype(str).str.strip().str.upper()


def hcad_rows(boundary, data_dir: Path, *, year: str = "2026"):
    """Standard tx_pipeline rows for HCAD accounts -> (raw, off_roll, coded, exempt_fn)."""
    cache = data_dir / f"hcad-rows-{year}.parquet"
    off_cache = data_dir / f"hcad-offroll-{year}.parquet"
    if cache.exists() and off_cache.exists():
        raw, off_roll = gpd.read_parquet(cache), gpd.read_parquet(off_cache)
    else:
        log("Reading HCAD parcel geometry (Parcels.gdb, EPSG:2278 -> 4326)...")
        geom = gpd.read_file(f"/vsizip/{GIS_ZIP}/Parcels.gdb", layer="Parcels",
                             columns=["HCAD_NUM_1", "StatedArea", "Acreage"])
        geom["geometry"] = shapely.force_2d(geom.geometry.values)
        geom = geom.to_crs(4326)
        geom["acct_raw"] = _norm(geom["HCAD_NUM_1"])
        geom = geom[(geom["acct_raw"].str.len() > 0) & geom.geometry.notna()]
        log(f"  {len(geom):,} parcel polygons")

        log(f"Reading HCAD {year} appraisal roll (real_acct.txt)...")
        cols = ["acct", "yr", "state_class", "land_val", "bld_val", "x_features_val", "tot_mkt_val",
                "land_ar", "acreage", "mailto", "site_addr_1", "lgl_1", "lgl_2", "lgl_3", "lgl_4"]
        with zipfile.ZipFile(ROLL_ZIP) as z, z.open("real_acct.txt") as fh:
            roll = pd.read_csv(fh, sep="\t", usecols=cols, dtype=str, encoding="latin-1",
                               on_bad_lines="skip")
        years = roll["yr"].value_counts().to_dict()
        assert set(years) == {year}, f"HCAD roll years {years}"
        roll["acct_raw"] = _norm(roll["acct"])
        roll = roll.drop_duplicates("acct_raw")
        log(f"  {len(roll):,} roll accounts")

        g = geom.merge(roll, on="acct_raw", how="left")
        has = g["tot_mkt_val"].notna()
        log(f"  polygons with a {year} roll record: {int(has.sum()):,} of {len(g):,}")
        off_roll = g[~has][["geometry"]].copy()
        raw = g[has].copy()
        num = lambda c: pd.to_numeric(raw[c], errors="coerce")  # noqa: E731
        raw["acct"] = "HARRIS:" + raw["acct_raw"]
        raw["COUNTYNAME"] = "Harris"
        raw["LAND_VAL"] = num("land_val")
        raw["IMPR_VAL"] = num("bld_val").fillna(0) + num("x_features_val").fillna(0)
        raw["MARKET_VALUE"] = num("tot_mkt_val")
        land_sqft = num("land_ar").where(lambda s: s > 0)
        acres = num("acreage").where(lambda s: s > 0)
        raw["LAND_ACRE"] = (land_sqft / SQFT_PER_ACRE).fillna(acres)
        cls = raw["state_class"].fillna("").str.strip().str.upper()
        raw["LOCAL_STATE_CODE"] = cls
        raw["STATE_USE_CODE"] = cls.str.replace(r"^\d(?=[A-Z])", "", regex=True)  # 1D1 -> D1
        raw["OWNER_NAME"] = raw["mailto"]
        raw["PARCEL_LEGAL_DESCRIPTION"] = (raw[["lgl_1", "lgl_2", "lgl_3", "lgl_4"]].fillna("")
                                           .agg(" ".join, axis=1).str.replace(r"\s+", " ", regex=True).str.strip())
        raw["SITUS_ADDR"] = raw["site_addr_1"]
        keep = ["acct", "COUNTYNAME", "LAND_VAL", "IMPR_VAL", "MARKET_VALUE", "LAND_ACRE",
                "STATE_USE_CODE", "LOCAL_STATE_CODE", "OWNER_NAME", "PARCEL_LEGAL_DESCRIPTION",
                "SITUS_ADDR", "geometry"]
        raw = fix_geometry(gpd.GeoDataFrame(raw[keep], geometry="geometry", crs=4326))
        raw.to_parquet(cache, index=False)
        off_roll.to_parquet(off_cache, index=False)
    log(f"HCAD rows: {len(raw):,} (off-roll polygons {len(off_roll):,})")
    coded = pd.Series(False, index=raw.index)  # county build: no taxing-unit cross-check
    # Exemptions: tx_pipeline's class X + public owner names; HCAD's roll has no separate
    # total-exemption flag in real_acct.txt.
    return raw, off_roll, coded, (lambda p: pd.Series(False, index=p.index))
