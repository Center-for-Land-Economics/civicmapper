"""
Metadata-only percentile refresh for already-baked PMTiles cities.

Adds/updates each city's robust percentiles (p1 / p99 / p999), quantile breaks and the 101-point
colour curves (quantileCurve = count CDF, shareCurve = dollar-weighted CDF; the frontend's quantiles
and equal-share axes), plus the per-region curves sidecar (<stem>-region-curves.json, regionCurvesUrl) in its `<slug>-parcels-metadata.json` WITHOUT re-baking the tiles. This is cheap and correct because the
percentiles are derived from the SOURCE PARQUET, not the tiles — so patching the JSON is all that's
needed to give an existing PMTiles city the new p99.9 colour-domain top (frontend reads
percentiles[field].p999; older tiles without it fall back to max). The computation is imported from
parquet_to_pmtiles (compute_render_percentiles / apply_render_curves) — the single shared source of
truth with the full bake.

Run:
  python data/scripts/refresh_metadata_percentiles.py                  # every city with a local metadata JSON
  python data/scripts/refresh_metadata_percentiles.py --city austin    # specific city(ies)
  python data/scripts/refresh_metadata_percentiles.py --city austin --upload   # + push JSON to the dev blob

Any bake by path (county bakes under data/jurisidictions/data/bakes/ aren't registry cities). County
bakes are baked with --drop-remnants, so pass it here too or the curves include the dropped slivers:
  python data/scripts/refresh_metadata_percentiles.py --drop-remnants \
      --file data/jurisidictions/data/bakes/columbusmetro-oh-parcels.parquet
  (patches columbusmetro-oh-parcels-metadata.json next to it; --metadata IN.json / --out OUT.json to
   read / write elsewhere, e.g. a scratch copy.)

IMPORTANT after uploading: bump that city's `pmtilesVersion` in viz/src/cities.ts. The frontend
appends it as a cache-bust to the metadata URL, so without a bump the CDN keeps serving the stale JSON.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

import geopandas as gpd

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))              # data/scripts  → parquet_to_pmtiles
sys.path.insert(0, str(_HERE.parent))       # data/         → parquet_registry
from parquet_to_pmtiles import apply_render_curves, compute_render_percentiles, upload_file, write_region_curves  # noqa: E402  (shared logic)
from parquet_registry import CITY_PARQUETS, list_cities                  # noqa: E402

DATA_DIR = _HERE.parent / "jurisidictions" / "data"


def paths_for(city_key: str) -> tuple[Path, Path]:
    """(parquet_path, metadata_json_path) for a city, matching the bake's on-disk naming."""
    meta = CITY_PARQUETS[city_key]
    cdir = DATA_DIR / meta.city
    ppath = cdir / meta.canonical_filename
    if not ppath.exists():
        legacy = cdir / meta.legacy_filename
        if legacy.exists():
            ppath = legacy
    mpath = cdir / meta.canonical_filename.replace(".parquet", "-metadata.json")
    return ppath, mpath


def refresh_city(city_key: str, do_upload: bool, container: str, conn: str | None,
                 drop_remnants: bool = False) -> bool:
    ppath, mpath = paths_for(city_key)
    return refresh_paths(city_key, ppath, mpath, mpath, do_upload, container, conn, drop_remnants)


def refresh_paths(label: str, ppath: Path, mpath: Path, out_path: Path, do_upload: bool, container: str,
                  conn: str | None, drop_remnants: bool = False, region_only: bool = False) -> bool:
    if not mpath.exists():
        print(f"  ⏭  {label}: no metadata JSON ({mpath.name}) — skip (not a baked PMTiles city here, "
              f"or download/bake it first)")
        return False
    if not ppath.exists():
        print(f"  ⚠  {label}: metadata present but source parquet missing ({ppath}) — skip")
        return False

    meta = json.loads(mpath.read_text(encoding="utf-8"))
    gdf = gpd.read_parquet(ppath)
    if drop_remnants and "likely_remnant" in gdf.columns:
        gdf = gdf[gdf["likely_remnant"].fillna(0).astype(int) != 1]
    if region_only:
        return _region_only(label, gdf, meta, mpath, out_path, do_upload, container, conn)
    rows = compute_render_percentiles(gdf)
    if not rows:
        print(f"  ⚠  {label}: no render fields present in parquet — skip")
        return False

    meta.setdefault("percentiles", {})
    meta.setdefault("quantileBreaks", {})
    for field, pct, breaks in rows:
        meta["percentiles"][field] = pct
        meta["quantileBreaks"][field] = breaks
    curves = apply_render_curves(meta, gdf)
    region_path = write_region_curves(gdf, meta, out_path)

    if out_path == mpath:
        backup = mpath.with_name(mpath.name + ".prep999")
        if not backup.exists():
            shutil.copy2(mpath, backup)
    out_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    mpath = out_path
    print(f"  ✅ {label}: patched {len(rows)} field(s) + {len(curves)} curve(s) → {mpath}")
    for field, pct, _ in rows:
        print(f"       {field}: p99={pct['p99']:.1f}  p99.9={pct['p999']:.1f}")

    if do_upload:
        if not conn:
            print(f"     ↪ upload skipped (no AZURE_STORAGE_CONNECTION_STRING). Set it, or run "
                  f"`python data/upload_city_dev.py {label}` to push the patched metadata via the SAS uploader.")
        else:
            from azure.storage.blob import BlobServiceClient
            svc = BlobServiceClient.from_connection_string(conn, connection_timeout=120, read_timeout=300, retry_total=6)
            cc = svc.get_container_client(container)
            upload_file(cc, mpath, mpath.name, overwrite=True)
            if region_path:
                upload_file(cc, region_path, region_path.name, overwrite=True)
    return True


def _region_only(label, gdf, meta, mpath, out_path, do_upload, container, conn) -> bool:
    """Add ONLY the region-curves sidecar + metadata["regionCurvesUrl"]; every other key of the
    published metadata stays byte-for-byte as it was. Refuses when the parquet doesn't match the
    metadata (region counts differ), i.e. the tiles were re-baked from a parquet we don't have."""
    for field, g in (meta.get("groups") or {}).items():
        if field in gdf.columns:
            have = gdf[field].astype("string").value_counts().to_dict()
            bad = {k: (n, have.get(k, 0)) for k, n in g.get("counts", {}).items() if have.get(k, 0) != n}
            if bad:
                print(f"  ⚠  {label}: parquet does not match the metadata ({field}: "
                      f"{len(bad)} regions differ, e.g. {list(bad.items())[:2]}) — skip")
                return False
    region_path = write_region_curves(gdf, meta, out_path)
    if not region_path:
        print(f"  ⏭  {label}: no region groups — nothing to add")
        return False
    out_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    if do_upload and conn:
        from azure.storage.blob import BlobServiceClient
        cc = BlobServiceClient.from_connection_string(conn).get_container_client(container)
        upload_file(cc, out_path, out_path.name, overwrite=True)
        upload_file(cc, region_path, region_path.name, overwrite=True)
    return True


def _load_conn_string() -> str | None:
    conn = os.environ.get("AZURE_STORAGE_CONNECTION_STRING")
    if conn:
        return conn
    envf = _HERE.parent / ".env"
    if envf.exists():
        for line in envf.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.strip().startswith("AZURE_STORAGE_CONNECTION_STRING="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    return None


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--city", action="append", help="City key(s). Default: every city with a local metadata JSON.")
    ap.add_argument("--upload", action="store_true", help="Also upload the patched JSON (needs AZURE_STORAGE_CONNECTION_STRING).")
    ap.add_argument("--container", default="parquets-dev", help="Blob container (default: parquets-dev).")
    ap.add_argument("--file", help="Refresh one bake by parquet path instead of --city "
                                   "(metadata defaults to <stem>-metadata.json beside it).")
    ap.add_argument("--metadata", help="With --file: the metadata JSON to read.")
    ap.add_argument("--out", help="With --file: write the patched JSON here instead of in place.")
    ap.add_argument("--drop-remnants", action="store_true",
                    help="Drop likely_remnant=1 slivers first, matching a bake run with --drop-remnants "
                         "(every county bake).")
    ap.add_argument("--region-curves-only", action="store_true",
                    help="Only add the per-region curves sidecar (+ regionCurvesUrl); leave the "
                         "published percentiles / curves as they are.")
    args = ap.parse_args()

    conn = _load_conn_string() if args.upload else None
    if args.file:
        ppath = Path(args.file).expanduser()
        mpath = Path(args.metadata).expanduser() if args.metadata else ppath.with_name(ppath.stem + "-metadata.json")
        out = Path(args.out).expanduser() if args.out else mpath
        ok = refresh_paths(ppath.stem, ppath, mpath, out, args.upload, args.container, conn, args.drop_remnants,
                           region_only=args.region_curves_only)
        if ok and not args.upload:
            print("Next: upload the patched JSON and bump the bake's pmtilesVersion (cache-bust).")
        return

    targets = args.city or list_cities()
    print(f"Refreshing metadata percentiles for {len(targets)} candidate city(ies) "
          f"(patch only{' + upload' if args.upload else ''})…")

    patched = 0
    for c in targets:
        if c not in CITY_PARQUETS:
            print(f"  ⏭  {c}: unknown city key")
            continue
        if refresh_city(c, args.upload, args.container, conn, args.drop_remnants):
            patched += 1

    print(f"\nDone: {patched} city(ies) patched.")
    if patched and not args.upload:
        print("Next: upload the patched *-parcels-metadata.json (rerun with --upload, or via "
              "upload_city_dev.py) and BUMP that city's pmtilesVersion in viz/src/cities.ts "
              "(cache-bust) so the CDN serves the fresh metadata.")


if __name__ == "__main__":
    main()
