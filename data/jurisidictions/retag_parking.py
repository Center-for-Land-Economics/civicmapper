#!/usr/bin/env python3
"""Re-tag a bake's published parking lots with the regions of the parcels under them.

Needs no county files: it reads the bake's merged lots and its parcel parquet (which carries every
parcel's final region tags) from the parquets-dev blob, or from data/bakes/ when present locally.
Fixes parking merged with the old stray folding (lots of most suburbs tagged with a big neighbour:
LA's Pomona lots read "Arcadia"); see bake_cluster.tag_lots_from_parcels.

    python retag_parking.py lacounty chicagometro      # writes data/bakes/<key>-<st>-parking-lots.parquet
    python retag_parking.py --affected                 # every bake whose parking was merged 2026-12-10+
    python retag_parking.py lacounty --version 2026-12-11-retag   # ...and record parkingVersion

Then upload data/bakes/<file> to parquets-dev/parking/<file> (the metadata JSON does not change:
it holds no region figures) and commit viz/src/bakes/<key>.json.
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from pathlib import Path

import geopandas as gpd

from bake_cluster import BAKE_DATA, BAKES_SRC, check_lot_regions, tag_lots_from_parcels
from region_tagging import log

BLOB = "https://landeconomics.blob.core.windows.net/parquets-dev"
FOLDING_SINCE = "2026-12-10"   # region_tagging._fold_strays landed (7f46108)


def fetch(name: str, local: Path) -> Path:
    if local.exists():
        return local
    local.parent.mkdir(parents=True, exist_ok=True)
    log(f"  downloading {name}")
    req = urllib.request.Request(f"{BLOB}/{name}", headers={"x-ms-version": "2023-11-03"})
    with urllib.request.urlopen(req) as r, open(local, "wb") as f:
        while chunk := r.read(1 << 20):
            f.write(chunk)
    return local


def retag(key: str, version: str | None) -> bool:
    reg_path = BAKES_SRC / f"{key}.json"
    reg = json.loads(reg_path.read_text())
    pfile = reg.get("parkingFilename")
    if not pfile:
        log(f"{key}: no parkingFilename, skipped")
        return False
    fields = [g["field"] for g in reg["groups"] if g["field"] != "county"]
    if not fields:
        log(f"{key}: no region fields besides county, nothing to re-tag")
        return False
    log(f"=== {key}: {fields}")
    cache = BAKE_DATA / "retag-cache"
    lots = gpd.read_parquet(fetch(f"parking/{pfile}", cache / pfile))
    parcels = gpd.read_parquet(fetch(reg["filename"], cache / reg["filename"]),
                               columns=["geometry", *[f for f in fields]])
    before = len(check_lot_regions(lots, parcels, fields))
    changed = tag_lots_from_parcels(lots, parcels, fields)
    problems = check_lot_regions(lots, parcels, fields)
    if problems:
        raise SystemExit(f"{key}: lots still lose regions:\n  " + "\n  ".join(problems))
    log(f"  guard: {before} problems before, 0 after")
    if not any(changed.values()):
        log(f"{key}: no lot changed region; nothing to publish")
        return False
    out = BAKE_DATA / pfile
    lots.to_parquet(out, index=False)
    log(f"  wrote {out}")
    if version:
        reg["parkingVersion"] = version
        reg_path.write_text(json.dumps(reg, indent=1) + "\n")
        log(f"  {reg_path.name}: parkingVersion {version}")
    return True


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("bakes", nargs="*")
    ap.add_argument("--affected", action="store_true",
                    help=f"every bake with a parkingVersion from {FOLDING_SINCE} on")
    ap.add_argument("--version", help="parkingVersion to record in viz/src/bakes/<key>.json")
    args = ap.parse_args()
    keys = list(args.bakes)
    if args.affected:
        for p in sorted(BAKES_SRC.glob("*.json")):
            pv = json.loads(p.read_text()).get("parkingVersion", "")
            if pv >= FOLDING_SINCE and p.stem not in keys:
                keys.append(p.stem)
    if not keys:
        sys.exit("name bakes or pass --affected")
    done = [k for k in keys if retag(k, args.version)]
    log(f"Re-tagged {len(done)}/{len(keys)}: {' '.join(done)}")


if __name__ == "__main__":
    main()
