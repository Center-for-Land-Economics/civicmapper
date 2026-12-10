#!/usr/bin/env python3
"""
Build the City of Syracuse, NY canonical parcel parquet, or all of Onondaga County (FIPS 36067).

New York assesses by city / town at each assessing unit's own level of assessment; values are
equalized to full market value as described in ny_rps.py (shared with run_rochester.py).

Source (both modes): NYS GIS Clearinghouse public tax-parcel layer
(https://gisservices.its.ny.gov/arcgis/rest/services/NYS_Tax_Parcels_Public/MapServer, layer
resolved live by ny_rps.resolve_nys_layer), which carries each sharing county's parcels with
SWIS, PROP_CLASS, ROLL_SECTION, LAND_AV, TOTAL_AV and ORPTS' FULL_MARKET_VAL.
- City mode (default): SWIS 311500 (the City of Syracuse assessing unit, which is the city
  itself: no boundary clip needed).
- County mode (build(county=True) / --county): every SWIS 31xxxx parcel (Onondaga County). No
  city clip: build_county clips to the Census county and tags jurisdictions.

Values: full_market_value = FULL_MARKET_VAL (TOTAL_AV / the roll's ORPTS equalization rate);
current_full_land_value = LAND_AV scaled by the same rate (ESTIMATED, land_value_estimated = 1);
improvement_value = the difference. Exempt = ROLL_SECTION 8 (wholly exempt), dropped; 8xx
public-service / utility parcels are not shipped. See ny_rps.py.

The shipped syracuse parquet came from the City of Syracuse open-data parcel layer (data.syr.gov:
Lvalue / Fvalue = city assessed land / total, LandUse categories, exempt rows kept with
exemption_flag); that host is not used here so the city and the county come from one roll.

No public per-parcel detail page with a stable URL is used, so `link` is empty.

Outputs:
- city:   data/jurisidictions/data/syracuse/syracuse-ny-parcels.parquet (+ _YYYY_MM_DD)
- county: data/jurisidictions/data/syracuse/onondaga-ny-county-parcels.parquet (+ _YYYY_MM_DD)
  geometry caches: syracuse-ny-geometry.parquet, onondaga-ny-county-geometry.parquet
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import geopandas as gpd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ny_rps  # noqa: E402
from ny_rps import log  # noqa: E402

DATA_DIR = HERE / "data" / "syracuse"
DATA_DIR.mkdir(parents=True, exist_ok=True)
GEOM_CACHE = DATA_DIR / "syracuse-ny-geometry.parquet"
COUNTY_GEOM_CACHE = DATA_DIR / "onondaga-ny-county-geometry.parquet"
COUNTY_STEM = "onondaga-ny-county-parcels"
CITY_STEM = "syracuse-ny-parcels"

SYRACUSE_SWIS = "311500"
ONONDAGA_SWIS_PREFIX = "31"


def build(county: bool = False, write: bool = True) -> gpd.GeoDataFrame:
    """City of Syracuse parcels (SWIS 311500); county=True pulls all of Onondaga County (36067),
    no city clip. write=False returns the frame without saving."""
    if county:
        raw = ny_rps.fetch_nys_parcels(ONONDAGA_SWIS_PREFIX, COUNTY_GEOM_CACHE)
        label = "Onondaga County"
    else:
        raw = ny_rps.fetch_nys_parcels(SYRACUSE_SWIS, GEOM_CACHE)
        label = "City of Syracuse"
    final = ny_rps.canonical_frame(ny_rps.normalize_nys(raw), label=label)
    if write:
        ny_rps.save(final, DATA_DIR, COUNTY_STEM if county else CITY_STEM)
    log("DONE")
    return final


def main() -> None:
    ap = argparse.ArgumentParser(description="Build the Syracuse, NY canonical parcel parquet.")
    ap.add_argument("--county", action="store_true",
                    help=f"All of Onondaga County (no city clip); writes {COUNTY_STEM}.")
    build(county=ap.parse_args().county)


if __name__ == "__main__":
    main()
