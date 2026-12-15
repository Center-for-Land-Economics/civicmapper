#!/usr/bin/env python3
"""Per-region colour curves for a bake whose parcel parquet is gone, read from its PMTiles.

The normal route is refresh_metadata_percentiles.py --region-curves-only on the bake parquet.
Use this when only the tiles + metadata survive (dfw: its parquet was never uploaded). The
max-zoom `parcels` layer holds every shipped parcel with its values, lot acres and int-encoded
region ids, so the curves come out of the same numbers the map colours (remnants were already
dropped by the bake).

    python data/scripts/region_curves_from_pmtiles.py \
        --pmtiles dfw-tx-parcels.pmtiles --metadata dfw-tx-parcels-metadata.json

Writes <stem>-region-curves.json beside the metadata and adds metadata["regionCurvesUrl"]
(no other key changes). Checks, and refuses on failure:
  * decoded parcels per region == the metadata's group counts (a parcel crossing tile edges is
    deduplicated on its full property tuple);
  * the bake-wide curves recomputed from the tiles match the published ones.
Tiles baked with tippecanoe < 2.55 can hold a few swapped attribute values (string-pool bug, see
the add-city skill); non-numeric ones are dropped, and the curve check bounds the rest.
Needs: pip install pmtiles mapbox-vector-tile.
"""
from __future__ import annotations

import argparse
import gzip
import json
import sys
from multiprocessing import Pool
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from parquet_to_pmtiles import compute_region_curves, compute_render_curves  # noqa: E402

TEXT_COLS = {"link", "area_source", "property_land_use_category", "property_land_use_refined"}
CURVE_TOL = 0.02   # max relative gap allowed between recomputed and published bake-wide curves


def _props(data: bytes) -> list[tuple]:
    import mapbox_vector_tile as mvt
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    lay = mvt.decode(data).get("parcels")
    return [tuple(sorted(f["properties"].items())) for f in lay["features"]] if lay else []


def decode_parcels(pmtiles: Path, zoom: int | None = None, procs: int = 8) -> pd.DataFrame:
    from pmtiles.reader import MmapSource, Reader, all_tiles
    with open(pmtiles, "rb") as f:
        reader = Reader(MmapSource(f))
        z = zoom if zoom is not None else reader.header()["max_zoom"]
        tiles = [d for (tz, _, _), d in all_tiles(reader.get_bytes) if tz == z]
    seen, n = set(), 0
    with Pool(procs) as p:
        for rows in p.imap_unordered(_props, tiles, chunksize=4):
            n += len(rows)
            seen.update(rows)
    print(f"z{z}: {len(tiles):,} tiles, {n:,} features -> {len(seen):,} unique parcels")
    return pd.DataFrame([dict(t) for t in seen])


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pmtiles", required=True)
    ap.add_argument("--metadata", required=True)
    ap.add_argument("--zoom", type=int, help="parcel zoom to read (default: the archive's max zoom)")
    a = ap.parse_args()
    mpath = Path(a.metadata)
    meta = json.loads(mpath.read_text())
    groups = meta.get("groups") or {}

    df = decode_parcels(Path(a.pmtiles), a.zoom)
    for c in df.columns:
        if c in groups:
            ids = groups[c]["ids"]
            v = pd.to_numeric(df[c], errors="coerce")
            df[c] = v.map(lambda i: ids[int(i)] if pd.notna(i) and 0 <= i < len(ids) else None)
        elif c not in TEXT_COLS:
            raw = df[c]
            df[c] = pd.to_numeric(raw, errors="coerce")
            bad = int((df[c].isna() & raw.notna()).sum())
            if bad:
                print(f"  {c}: {bad:,} non-numeric values (tippecanoe pool swaps) dropped")

    ok = True
    for g, spec in groups.items():
        got = df[g].value_counts().to_dict() if g in df.columns else {}
        diff = {k: (n, got.get(k, 0)) for k, n in spec.get("counts", {}).items() if got.get(k, 0) != n}
        if diff:
            ok = False
            print(f"  FAIL {g}: {len(diff)} regions' parcel counts differ from the metadata, "
                  f"e.g. {list(diff.items())[:3]}")
    for field, c in compute_render_curves(df).items():
        pub = meta.get("shareCurve", {}).get(field)
        if pub and c["share"]:
            x, y = np.array(pub[1:100]), np.array(c["share"][1:100])
            gap = float(np.max(np.abs(y - x) / np.maximum(np.abs(x), 1e-9)))
            print(f"  {field}: bake-wide share curve vs published, max rel gap {gap:.4f}")
            if gap > CURVE_TOL:
                ok = False
                print(f"  FAIL {field}: tiles don't reproduce the published curve")
    if not ok:
        print("Refusing to write region curves.")
        return 1

    curves = compute_region_curves(df, list(groups))
    name = mpath.name.replace("-metadata.json", "-region-curves.json")
    out = mpath.with_name(name)
    out.write_text(json.dumps(curves, separators=(",", ":")))
    meta["regionCurvesUrl"] = name
    mpath.write_text(json.dumps(meta, indent=2))
    print(f"Wrote {out} ({sum(len(v) for v in curves.values())} regions, "
          f"{out.stat().st_size / 1e6:.2f} MB) and regionCurvesUrl in {mpath.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
