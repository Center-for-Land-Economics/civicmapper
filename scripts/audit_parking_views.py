"""Audit the Parking tab of every county-bake view (viz/src/cities/*.json with a `bake`).

The tab works for a view only when all of these hold:
  1. its bake (viz/src/bakes/<bake>.json, or the view itself) names a parkingFilename
  2. the bake's dictionary (viz/src/dictionaries/<key>.json) has _config.hasParkingData true
  3. parking/<parkingFilename> and its -metadata.json are on the parquets-dev blob
  4. the file holds lots in the view's focus region (focus.field == focus.value)
and the lots must be tagged with the right regions:
  5. few lots sit outside the bounds of the region they are tagged with (the stray-folding bug
     tagged Pomona's lots "Arcadia"; bounds come from the bake JSON)
and a combinedValueOnly view (Oslo: total value, no land value) must have no Parking tab: lots are
priced at land value per area, so total value would overstate every lot beside a building.

Checks 1-2 read the repo only. 3 makes small range requests. 4-5 download each parking parquet
(~40 MB for every bake); skip them with --no-download.

    python scripts/audit_parking_views.py                    # report; exit 1 on any FAIL
    python scripts/audit_parking_views.py --bake lacounty    # some bakes only
    python scripts/audit_parking_views.py --csv out.csv      # one row per view
    python scripts/audit_parking_views.py --no-download      # config + blob presence only
    python scripts/audit_parking_views.py --strict           # zero-lot views FAIL instead of WARN

Needs: requests; pyarrow + shapely for 4-5.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "viz" / "src"
BLOB = "https://landeconomics.blob.core.windows.net/parquets-dev/parking"
# The container is public; the version header only matters where a proxy adds a bearer token.
HEADERS = {"x-ms-version": "2023-11-03", "User-Agent": "civicmapper-parking-audit/1.0"}

# Check 5: a lot is "far" when its center is more than PAD degrees outside its region's bounds;
# a bake fails when more than MISTAG_SHARE of its lots (and at least MISTAG_MIN) are far.
PAD = 0.01
MISTAG_SHARE = 0.01
MISTAG_MIN = 10


def load_json(p: Path) -> dict:
    return json.loads(p.read_text(encoding="utf-8"))


def blob_exists(name: str) -> bool:
    try:
        r = requests.get(f"{BLOB}/{name}", headers={**HEADERS, "Range": "bytes=0-3"}, timeout=30)
        return r.status_code in (200, 206)
    except requests.RequestException:
        return False


def read_lots(name: str):
    import pyarrow.parquet as pq
    r = requests.get(f"{BLOB}/{name}", headers=HEADERS, timeout=300)
    r.raise_for_status()
    return pq.read_table(io.BytesIO(r.content))


def lot_centers(table):
    import shapely
    geoms = shapely.from_wkb(table.column("geometry").to_numpy(zero_copy_only=False))
    c = shapely.centroid(geoms)
    return shapely.get_x(c), shapely.get_y(c)


def mistagged(table, bake: dict) -> tuple[int, dict[str, int]]:
    """Lots far outside the bounds of their tagged region, over every region field the bake has
    bounds for (county excluded: lots are clipped to their county). Returns (count, by field)."""
    xs, ys = lot_centers(table)
    by_field: dict[str, int] = {}
    far_any = [False] * table.num_rows
    for field, bounds in bake.get("bounds", {}).items():
        if field == "county" or field not in table.schema.names:
            continue
        n = 0
        for i, (x, y, tag) in enumerate(zip(xs, ys, table.column(field).to_pylist())):
            bb = bounds.get(tag)
            if not bb:
                continue
            w, s, e, nn = bb
            if not (w - PAD <= x <= e + PAD and s - PAD <= y <= nn + PAD):
                n += 1
                far_any[i] = True
        if n:
            by_field[field] = n
    return sum(far_any), by_field


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bake", action="append", help="only views over this bake (repeatable)")
    ap.add_argument("--no-download", action="store_true", help="skip checks 4-5 (no parquet downloads)")
    ap.add_argument("--strict", action="store_true", help="a view with zero lots in its focus region FAILs")
    ap.add_argument("--csv", help="write one row per view here")
    args = ap.parse_args()

    views = {}
    for p in sorted((SRC / "cities").glob("*.json")):
        d = load_json(p)
        if d.get("bake") and (not args.bake or d["bake"] in args.bake):
            views[p.stem] = d
    if not views:
        print("No county-bake views matched.")
        return 1

    bakes = {k: load_json(SRC / "bakes" / f"{k}.json") for k in {v["bake"] for v in views.values()}}
    blob_cache: dict[str, bool] = {}
    lots_cache: dict[str, object] = {}
    bake_fail: dict[str, str] = {}
    rows = []

    for key, v in views.items():
        bake = bakes[v["bake"]]
        dict_key = v.get("dictionaryKey", v["bake"])
        dict_path = SRC / "dictionaries" / f"{dict_key}.json"
        flag = load_json(dict_path).get("_config", {}).get("hasParkingData") is True if dict_path.exists() else False
        fname = v.get("parkingFilename", bake.get("parkingFilename"))
        focus = v.get("focus") or {}
        row = {"view": key, "bake": v["bake"], "name": v.get("displayName", key),
               "parking_file": fname or "", "flag": flag, "lots_in_focus": "", "status": "", "detail": ""}

        combined = v.get("combinedValueOnly", bake.get("combinedValueOnly")) is True
        if combined:
            row["status"], row["detail"] = ("FAIL", "combinedValueOnly (no land value) but parking is on") \
                if (fname or flag) else ("NONE", "combinedValueOnly: no land value to price lots")
            rows.append(row)
            continue
        if not fname:
            row["status"], row["detail"] = ("FAIL", "flag on but no parkingFilename") if flag else \
                ("NONE", "no parking file baked")
            rows.append(row)
            continue
        if not flag:
            row["status"], row["detail"] = "FAIL", f"parking file set but {dict_path.name} hasParkingData is not true"
            rows.append(row)
            continue
        for name in (fname, fname.replace(".parquet", "-metadata.json")):
            if name not in blob_cache:
                blob_cache[name] = blob_exists(name)
        missing = [n for n in (fname, fname.replace(".parquet", "-metadata.json")) if not blob_cache[n]]
        if missing:
            row["status"], row["detail"] = "FAIL", "not on blob: " + ", ".join(missing)
            rows.append(row)
            continue
        if args.no_download:
            row["status"] = "OK"
            rows.append(row)
            continue

        if fname not in lots_cache:
            try:
                lots_cache[fname] = read_lots(fname)
            except Exception as e:  # noqa: BLE001 - report, don't crash the audit
                lots_cache[fname] = e
        table = lots_cache[fname]
        if isinstance(table, Exception):
            row["status"], row["detail"] = "FAIL", f"unreadable: {table}"
            rows.append(row)
            continue

        if v["bake"] not in bake_fail:
            far, by_field = mistagged(table, bake)
            share = far / max(table.num_rows, 1)
            bake_fail[v["bake"]] = (f"{far} of {table.num_rows} lots ({share:.0%}) far outside their tagged "
                                    f"region {by_field}: re-merge with bake_cluster.py --parking"
                                    if far >= MISTAG_MIN and share > MISTAG_SHARE else "")

        if focus:
            if focus["field"] not in table.schema.names:
                row["status"], row["detail"] = "FAIL", f"lots have no {focus['field']!r} column"
                rows.append(row)
                continue
            n = sum(1 for x in table.column(focus["field"]).to_pylist() if x == focus["value"])
        else:
            n = table.num_rows
        row["lots_in_focus"] = n
        if bake_fail[v["bake"]]:
            row["status"], row["detail"] = "FAIL", bake_fail[v["bake"]]
        elif n == 0:
            row["status"] = "FAIL" if args.strict else "WARN"
            row["detail"] = f"no lots with {focus['field']} = {focus['value']!r}"
        else:
            row["status"] = "OK"
        rows.append(row)

    # Report: grouped by status, then bake.
    by_status: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    for r in rows:
        by_status[r["status"]][r["bake"]].append(r)
    for status in ("FAIL", "WARN", "NONE", "OK"):
        group = by_status.get(status)
        if not group:
            continue
        print(f"\n{status}: {sum(len(x) for x in group.values())} views")
        for bake_key in sorted(group):
            rs = group[bake_key]
            names = ", ".join(f"{r['name']}" + (f" ({r['lots_in_focus']})" if r["lots_in_focus"] != "" else "")
                              for r in rs)
            details = Counter(r["detail"] for r in rs if r["detail"])
            print(f"  {bake_key}: {names}")
            for d in details:
                print(f"      {d}")
    counts = Counter(r["status"] for r in rows)
    print("\nSummary: " + ", ".join(f"{k} {counts[k]}" for k in ("OK", "WARN", "NONE", "FAIL") if counts[k]))

    if args.csv:
        with open(args.csv, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
        print(f"Wrote {args.csv}")
    return 1 if counts["FAIL"] else 0


if __name__ == "__main__":
    sys.exit(main())
