"""Non-US county analogues: the local unit a non-US "county" in county_registry stands for.

The county model (docs/county-primitive.md) is keyed by 5-digit US FIPS codes and tagged from
Census TIGER. Outside the US the unit is the country's lowest general-purpose government that
publishes one assessment roll, prefixed with its ISO 3166-1 code so ids never collide with FIPS:

    no-0301    Norway: kommune (municipality) 0301 Oslo, from Kartverket's municipality layer

A non-US unit carries the `county` region field (value: the unit's own name) and its County's
local_layers (Oslo's bydeler). The US-only fields (jurisdiction, congressional and legislative
districts, school districts) have no counterpart and are refused for non-US bakes.

Add a country by adding a PROVIDERS entry: a boundary file with one polygon per unit, the id
and name columns, and the group label the app shows ("Municipality (kommune)").
"""
from __future__ import annotations

import urllib.request
import zipfile
from pathlib import Path

import geopandas as gpd
import pandas as pd

HERE = Path(__file__).resolve().parent
REGION_DIR = HERE / "data" / "regions"

PROVIDERS = {
    "no": {
        # Kartverket, "Administrative enheter - kommuner" (Basisdata, whole country, EPSG:4258,
        # GeoJSON), CC BY 4.0. Updated when municipalities merge (last: 1 Jan 2024).
        "url": ("https://nedlasting.geonorge.no/geonorge/Basisdata/Kommuner/GeoJSON/"
                "Basisdata_0000_Norge_4258_Kommuner_GeoJSON.zip"),
        "filter": ("objtype", "Kommune"),   # the file also holds the boundary lines ("Grense")
        "id": "kommunenummer",
        "name": "kommunenavn",
        "label": "Municipality (kommune)",
        "credit": "Kartverket (CC BY 4.0)",
    },
}


def unit_country(uid: str) -> str:
    """ISO 3166-1 code of a county id: "us" for a 5-digit FIPS code, else its prefix."""
    return "us" if uid.isdigit() else uid.split("-", 1)[0]


def is_us(uid: str) -> bool:
    return unit_country(uid) == "us"


def units(country: str) -> gpd.GeoDataFrame:
    """Every unit of a country: GEOID ("no-0301"), name, geometry (EPSG:4326). Cached."""
    if country not in PROVIDERS:
        raise SystemExit(f"no local-unit provider for country {country!r} (regions_intl.PROVIDERS)")
    cache = REGION_DIR / f"{country}-units.parquet"
    if cache.exists():
        return gpd.read_parquet(cache)
    p = PROVIDERS[country]
    REGION_DIR.mkdir(parents=True, exist_ok=True)
    z = REGION_DIR / f"{country}-units.zip"
    if not z.exists():
        print(f"  downloading {p['url']}", flush=True)
        tmp = z.with_suffix(".part")
        with urllib.request.urlopen(p["url"]) as r, open(tmp, "wb") as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)
        tmp.rename(z)
    with zipfile.ZipFile(z) as zf:
        member = next(n for n in zf.namelist() if n.lower().endswith((".geojson", ".json")))
    g = gpd.read_file(f"zip://{z}!{member}")
    col, val = p["filter"]
    g = g[g[col] == val].to_crs(4326)
    name = g[p["name"]].astype(str)
    # Unit names repeat within some countries (two Våler, two Herøy in Norway): keep them
    # apart with the unit number, since a region name must be unique within a bake.
    dup = name.duplicated(keep=False)
    name = name.where(~dup, name + " (" + g[p["id"]].astype(str) + ")")
    out = gpd.GeoDataFrame({"GEOID": f"{country}-" + g[p["id"]].astype(str), "name": name},
                           geometry=g.geometry.values, crs=4326)
    out = out.dissolve(by="GEOID", aggfunc="first").reset_index()[["GEOID", "name", "geometry"]]
    out.to_parquet(cache)
    return out


def unit_row(uid: str) -> pd.Series:
    g = units(unit_country(uid))
    row = g[g["GEOID"] == uid]
    if row.empty:
        raise SystemExit(f"unit {uid} not in the {unit_country(uid)} provider's boundary file")
    return row.iloc[0]


def group_label(country: str) -> str:
    return PROVIDERS[country]["label"]
