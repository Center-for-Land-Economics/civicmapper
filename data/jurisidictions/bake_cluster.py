#!/usr/bin/env python3
"""Bake a set of counties into one PMTiles archive + the frontend files its views share.

    python bake_cluster.py dfwnorth                 # concat county parquets, write frontend files
    python bake_cluster.py dfwnorth --tiles [--wsl]  # ...and run parquet_to_pmtiles on the result
    python bake_cluster.py dfwnorth --meta-only      # frontend files only (no parcel data needed)
    python bake_cluster.py dfw --mark-parking-lots --parking --tiles --version V --parking-version V

Parking (needs data/counties/<slug>/parking/*-parking-lots.parquet per county, from
data/scripts/parking_lot_extraction.py --overture-only --file <county parquet> --output-dir ...):
  --mark-parking-lots  tag parking-dominant parcels "Parking Lot" IN the county parquets
                       (apply_parking_category.py), so every later concat keeps them
  --parking            merge the counties' lots (each clipped to its own county, region-tagged
                       like the parcels) into data/bakes/<key>-<state>-parking-lots.parquet +
                       its metadata; the registry and dictionary then switch the Parking tab on

Inputs: data/counties/<slug>/<slug>-parcels.parquet for each county (build_county.py).

Outputs:
  data/bakes/<key>-<state>-parcels.parquet         the concatenated bake (input to the tile bake)
  viz/public/<key>-<field>-overlay.geojson         region outlines per group, clipped to the bake
  viz/public/county-index.geojson                  every county in every bake (the "jump to a
                                                   neighbouring county" layer), with its view key;
                                                   this bake's entries are refreshed, others kept
  viz/src/bakes/<key>.json                         bake registry the views read: tiles file +
                                                   version, groups, source credits, region bounds,
                                                   which regions are only partly loaded
  viz/src/dictionaries/<key>.json                  field labels + PMTiles _config (only if absent)

Views (viz/src/cities/<view>.json with `bake` + `focus`) are hand-written and cost nothing; one
bake serves every county, city and district view inside it.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

import geopandas as gpd
import pandas as pd

from county_registry import BAKES, COUNTIES, Bake
from county_registry import COUNTRY_DISPLAY
from region_tagging import (GROUP_LABELS, NONE, county_boundary, group_label, local_polygons, log,
                            region_polygons, tag_local)


def local_layer(b: Bake, field: str) -> tuple[str, str]:
    """(label, path) of a local field, from the first of the bake's counties that declares it."""
    for fips in b.counties:
        for f, label, path in COUNTIES[fips].local_layers:
            if f == field:
                return label, path
    raise SystemExit(f"bake {b.key}: no county declares local layer {field!r}")

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
BAKE_DATA = HERE / "data" / "bakes"
PUBLIC = ROOT / "viz" / "public"
BAKES_SRC = ROOT / "viz" / "src" / "bakes"
DICTS = ROOT / "viz" / "src" / "dictionaries"


def stem(b: Bake) -> str:
    return f"{b.key}-{b.state}-parcels"


def concat_counties(b: Bake, allow_missing: bool = False) -> Path:
    from build_county import parquet_path
    frames = []
    for fips in b.counties:
        p = parquet_path(COUNTIES[fips])
        if not p.exists():
            if allow_missing:
                log(f"  WARNING {COUNTIES[fips].label} not built yet ({p.name}); baking without it")
                continue
            raise SystemExit(f"Missing {p} — run: python build_county.py {fips}")
        g = gpd.read_parquet(p)
        missing = [f for f in b.region_fields if f not in g.columns]
        if missing:
            raise SystemExit(f"{p.name} lacks region columns {missing} — rebuild the county")
        log(f"  {COUNTIES[fips].label}: {len(g):,} parcels")
        frames.append(g)
    cols = sorted(set().union(*(f.columns for f in frames)) - {"geometry"})
    for f in frames:
        extra = set(f.columns) ^ set(frames[0].columns)
        if extra:
            log(f"  note: columns not shared by every county (filled empty): {sorted(extra)}")
            break
    out = gpd.GeoDataFrame(pd.concat([f.reindex(columns=cols + ["geometry"]) for f in frames],
                                     ignore_index=True), geometry="geometry", crs=4326)
    for f in b.local_fields:  # counties without that local layer
        out[f] = out[f].fillna(NONE) if f in out else NONE
    # The bake is published to a public container: never ship owner/mailing names, and catch
    # vacant scraps the per-source remnant rule missed (publish_guard.py).
    from publish_guard import flag_slivers, strip_pii
    out = flag_slivers(strip_pii(out, log=log), log=log)
    BAKE_DATA.mkdir(parents=True, exist_ok=True)
    path = BAKE_DATA / f"{stem(b)}.parquet"
    out.to_parquet(path, index=False)
    log(f"Wrote {path} ({len(out):,} parcels)")
    return path


def county_parking(fips: str) -> Path | None:
    from build_county import county_dir
    hits = sorted((county_dir(COUNTIES[fips]) / "parking").glob("*-parking-lots.parquet"))
    return hits[0] if hits else None


def mark_parking_lots(b: Bake) -> None:
    """Run apply_parking_category on each county parquet with that county's own lots."""
    from build_county import parquet_path
    for fips in b.counties:
        lots = county_parking(fips)
        if lots is None:
            raise SystemExit(f"No parking lots for {COUNTIES[fips].label}: run parking_lot_extraction.py first")
        cmd = [sys.executable, str(ROOT / "data" / "scripts" / "apply_parking_category.py"),
               "--city", COUNTIES[fips].slug, "--parcels", str(parquet_path(COUNTIES[fips])), "--parking", str(lots)]
        log("Running: " + " ".join(cmd))
        subprocess.run(cmd, check=True, cwd=ROOT)


def parking_stem(b: Bake) -> str:
    return f"{b.key}-{b.state}-parking-lots"


def bake_parking(b: Bake) -> Path:
    """Merge the counties' parking lots into one file for the bake (+ the page's metadata)."""
    sys.path.insert(0, str(ROOT))
    from data.scripts.parking_lot_extraction import _overture_release_tag, compute_parking_metadata
    from region_tagging import county_boundary, tag_regions
    frames = []
    for fips in b.counties:
        lots = county_parking(fips)
        if lots is None:
            raise SystemExit(f"No parking lots for {COUNTIES[fips].label}: run parking_lot_extraction.py first")
        g = gpd.read_parquet(lots).to_crs(4326)
        # Each extraction fetched its county's bounding box, which overlaps the neighbours: keep a
        # lot only in the county its representative point falls in, so no lot is counted twice.
        inside = g.geometry.representative_point().within(county_boundary(fips))
        g = g[inside].copy()
        tag_regions(g, fips, fields=b.region_fields)
        tag_local(g, [l for l in COUNTIES[fips].local_layers if l[0] in b.local_fields])
        g["county_fips"] = fips
        log(f"  {COUNTIES[fips].label}: {int(inside.sum()):,} lots ({int((~inside).sum()):,} outside the county dropped)")
        frames.append(g)
    p = gpd.GeoDataFrame(pd.concat(frames, ignore_index=True), geometry="geometry", crs=4326)
    for f in b.local_fields:
        p[f] = p[f].fillna(NONE) if f in p else NONE
    p["city"], p["state"] = b.key, b.state
    BAKE_DATA.mkdir(parents=True, exist_ok=True)
    path = BAKE_DATA / f"{parking_stem(b)}.parquet"
    p.to_parquet(path, index=False)
    meta = compute_parking_metadata(p, b.key, b.state, 0.6, "2021-01-01/2023-12-31")
    meta.setdefault("parkingTotals", {})["osm_delivery"] = _overture_release_tag()
    (BAKE_DATA / f"{parking_stem(b)}-metadata.json").write_text(json.dumps(meta, indent=2))
    log(f"Wrote {path} ({len(p):,} lots) + metadata")
    return path


def write_frontend(b: Bake, version: str | None, parking_version: str | None = None) -> None:
    PUBLIC.mkdir(parents=True, exist_ok=True)
    groups, bounds, partial = [], {}, {}
    for field in (*b.region_fields, *b.local_fields):
        if field in b.local_fields:
            label, path = local_layer(b, field)
            g = local_polygons(path, list(b.counties))
        else:
            label, g = group_label(field, b.counties), region_polygons(field, list(b.counties))
        url = f"{b.key}-{field}-overlay.geojson"
        (PUBLIC / url).write_text(g[["name", "partial", "geometry"]].to_json(drop_id=True))
        groups.append({"field": field, "label": label, "overlayUrl": url})
        bounds[field] = {r["name"]: [round(v, 4) for v in r.geometry.bounds] for _, r in g.iterrows()}
        partial[field] = sorted(g.loc[g["partial"], "name"])
        log(f"  {field}: {len(g)} regions, {len(partial[field])} partly outside the bake -> {url}")

    sources = []
    for fips in b.counties:
        for s in COUNTIES[fips].sources:
            sources.append({"label": s.label, "year": s.year, "county": COUNTIES[fips].label})

    reg_path = BAKES_SRC / f"{b.key}.json"
    prev = json.loads(reg_path.read_text()) if reg_path.exists() else {}
    reg = {
        "notes": [f"Generated by data/jurisidictions/bake_cluster.py {b.key}; edit county_registry.py, "
                  "not this file (pmtilesVersion is kept across re-runs unless --version is passed)."],
        "label": b.label,
        "state": b.state,
        # Outside the US: country, currency, units and value wording for every view of the bake.
        **({"country": b.country, **COUNTRY_DISPLAY.get(b.country, {})} if b.country != "us" else {}),
        **({"combinedValueOnly": True} if b.combined_value_only else {}),
        "filename": f"{stem(b)}.parquet",
        "pmtilesFilename": f"{stem(b)}.pmtiles",
        "pmtilesVersion": version or prev.get("pmtilesVersion") or f"{date.today()}-initial",
        **({"parkingFilename": f"{parking_stem(b)}.parquet",
            "parkingVersion": parking_version or prev.get("parkingVersion") or f"{date.today()}-initial"}
           if (BAKE_DATA / f"{parking_stem(b)}.parquet").exists() or prev.get("parkingFilename") else {}),
        "counties": [{"fips": f, "name": COUNTIES[f].label, "view": COUNTIES[f].view} for f in b.counties],
        "sources": sources,
        "groups": groups,
        "partial": partial,
        "bounds": bounds,
    }
    BAKES_SRC.mkdir(parents=True, exist_ok=True)
    reg_path.write_text(json.dumps(reg, indent=1) + "\n")
    log(f"Wrote {reg_path}")

    dict_path = DICTS / f"{b.key}.json"
    if dict_path.exists() and "parkingFilename" in reg:
        d = json.loads(dict_path.read_text())
        if not d.get("_config", {}).get("hasParkingData"):
            d.setdefault("_config", {})["hasParkingData"] = True
            dict_path.write_text(json.dumps(d, indent=2) + "\n")
            log(f"Parking on: {dict_path}")
    if not dict_path.exists():
        dict_path.write_text(json.dumps({
            "_config": {
                "usePmtiles": True,
                "pmtilesUrl": f"{stem(b)}.pmtiles",
                "pmtilesMetadataUrl": f"{stem(b)}-metadata.json",
                "lowZoomOpacityMultiplier": 1.0,
                "parcelMinZoom": 13,
                # A first bake with --parking creates the dictionary here, after the
                # "Parking on" check above, so set it from the registry directly.
                "hasParkingData": "parkingFilename" in reg,
            },
            **{g["field"]: g["label"] for g in groups},
            "exemption_flag": "Exemption Flag",
            "property_land_use_category": "Property Category (Original)",
            "property_land_use_refined": "Property Category (Refined)",
            "full_market_value": "Total Assessed Value",
            "full_market_value_per_sqft": "Total value/land ft²",
            "current_full_land_value": "Land Assessed Value",
            "land_value_per_sqft": "Land value/land ft²",
            "improvement_value": "Improvements Assessed Value",
            "improvement_value_per_sqft": "Improvements value/land ft²",
            "land_area_acres": "Land Area (acres)",
            "link": "Parcel Link",
        }, indent=2) + "\n")
        log(f"Wrote {dict_path}")


def write_county_index(b: Bake) -> None:
    """All counties of all bakes, so the map can offer 'jump to <neighbouring county>'.

    Refreshes this bake's counties and keeps every other bake's entries from the committed file
    (dropping bakes that are gone or frozen), so a bake needs only its own boundary files: one
    bake no longer pulls every state's TIGER layer."""
    path = PUBLIC / "county-index.geojson"
    live = {k for k, x in BAKES.items() if not x.frozen}
    keep = gpd.read_file(path) if path.exists() else gpd.GeoDataFrame(
        {"name": [], "fips": [], "view": [], "bake": []}, geometry=[], crs=4326)
    keep = keep[keep["bake"].isin(live - {b.key}) & ~keep["fips"].isin(b.counties)]
    rows = [{"name": COUNTIES[f].label, "fips": f, "view": COUNTIES[f].view, "bake": b.key,
             "geometry": county_boundary(f)}  # TIGER, or regions_intl outside the US
            for f in b.counties]
    new = gpd.GeoDataFrame(rows, crs=4326)
    new["geometry"] = new.to_crs(3857).simplify(60).to_crs(4326)
    gdf = gpd.GeoDataFrame(pd.concat([keep.to_crs(4326), new], ignore_index=True)[
        ["name", "fips", "view", "bake", "geometry"]], geometry="geometry", crs=4326)
    path.write_text(gdf.to_json(drop_id=True))
    log(f"Wrote {path} ({len(gdf)} counties; {len(new)} refreshed for {b.key})")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("bake", choices=sorted(BAKES))
    ap.add_argument("--meta-only", action="store_true", help="skip the parquet concat (frontend files only)")
    ap.add_argument("--tiles", action="store_true", help="run parquet_to_pmtiles.py on the bake parquet")
    ap.add_argument("--version", help="pmtilesVersion to record (bump on every re-bake you upload)")
    ap.add_argument("--mark-parking-lots", action="store_true",
                    help="tag parking-dominant parcels 'Parking Lot' in each county parquet first")
    ap.add_argument("--parking", action="store_true", help="merge the counties' parking lots for the bake")
    ap.add_argument("--parking-version", help="parkingVersion to record (bump on every parking upload)")
    ap.add_argument("--allow-missing", action="store_true",
                    help="bake whichever counties are built so far (dev/testing: a partial bake)")
    args, passthrough = ap.parse_known_args()
    b = BAKES[args.bake]
    if b.frozen:
        sys.exit(f"{b.key} is frozen (its published files must not change); see county_registry.py")
    log(f"=== Bake {b.key}: {b.label} ===")
    if args.mark_parking_lots:
        mark_parking_lots(b)
    path = None if args.meta_only else concat_counties(b, args.allow_missing)
    if args.parking:
        bake_parking(b)
    write_frontend(b, args.version, args.parking_version)
    write_county_index(b)
    if args.tiles and path is not None:
        cmd = [sys.executable, str(ROOT / "data" / "scripts" / "parquet_to_pmtiles.py"),
               "--file", str(path), "--drop-remnants", *passthrough]
        env = {**os.environ, "H3_LADDER": b.hex_ladder}
        if b.hex_fine_cap:
            env["H3_FINE_CAP_PARCELS"] = str(b.hex_fine_cap)
        log(f"Running (H3_LADDER={b.hex_ladder}"
            + (f", H3_FINE_CAP_PARCELS={b.hex_fine_cap}" if b.hex_fine_cap else "") + "): " + " ".join(cmd))
        subprocess.run(cmd, check=True, cwd=ROOT, env=env)  # repo root: a local data/ folder would shadow the `data` package
    print_upload_paths(b)


def print_upload_paths(b) -> None:
    """Where each output goes on the blob. Parking lives in the parking/ subfolder: the app reads
    /data/parking/<file>, so a parking file at the container root shows "not available yet"."""
    out = HERE / "data" / "bakes"
    rows = [(f, f) for f in (f"{b.key}-{b.state}-parcels.pmtiles", f"{b.key}-{b.state}-parcels-metadata.json",
                             f"{b.key}-{b.state}-parcels.parquet",
                             f"{b.key}-{b.state}-parcels-region-curves.json")]
    rows += [(f, f"parking/{f}") for f in (f"{b.key}-{b.state}-parking-lots.parquet",
                                           f"{b.key}-{b.state}-parking-lots-metadata.json")]
    log("Upload to parquets-dev (local file -> blob path):")
    for local, blob in rows:
        if (out / local).exists():
            log(f"  {out / local}  ->  parquets-dev/{blob}")


if __name__ == "__main__":
    main()
