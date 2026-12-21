#!/usr/bin/env python3
"""Build the local examples behind the Prop 13 notice's "Why?" panel.

For every California view (viz/src/cities/*.json over a county bake) this takes the median
assessed land value per sqft of ordinary single-family lots (one assessor record per lot) in two
Prop 13 base-year groups: 1975-79 and 2020 onward. A group with fewer than MIN_LOTS lots is too
thin to quote, so that view gets no example; the app then shows the notice without the figures.

Output: viz/src/notices/prop13-examples.json, keyed by city key.

Re-run after a California bake is rebuilt or a view is added:
    python data/scripts/build_prop13_examples.py
    python data/scripts/build_prop13_examples.py --parquet lacounty=path/to/lacounty-ca-parcels.parquet
Without --parquet the bake's parcel file is downloaded (LA County is about 375 MB).
"""
from __future__ import annotations

import argparse
import json
import tempfile
import urllib.request
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "viz" / "src"
OUT = SRC / "notices" / "prop13-examples.json"
BLOB = "https://landeconomics.blob.core.windows.net/parquets-dev"
MIN_LOTS = 100
OLD = (1975, 1979)
NEW_FROM = 2020


def example(lots: pd.DataFrame) -> dict | None:
    old = lots.loc[lots["year"].between(*OLD), "land_value_per_sqft"]
    new = lots.loc[lots["year"] >= NEW_FROM, "land_value_per_sqft"]
    if min(len(old), len(new)) < MIN_LOTS:
        return None
    return {"old": round(float(old.median()), 2), "new": round(float(new.median()), 2),
            "oldLots": len(old), "newLots": len(new)}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--parquet", action="append", default=[], metavar="BAKE=PATH",
                    help="use a local parcel parquet for this bake instead of downloading it")
    local = dict(p.split("=", 1) for p in ap.parse_args().parquet)

    views: dict[str, dict[str, dict]] = {}
    for f in sorted((SRC / "cities").glob("*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        if d["state"] == "ca" and d.get("bake"):
            views.setdefault(d["bake"], {})[f.stem] = d

    out: dict[str, dict] = {}
    with tempfile.TemporaryDirectory() as tmp:
        for bake, defs in views.items():
            meta = json.loads((SRC / "bakes" / f"{bake}.json").read_text(encoding="utf-8"))
            path = local.get(bake)
            if not path:
                path = str(Path(tmp) / meta["filename"])
                print(f"Downloading {meta['filename']}...")
                urllib.request.urlretrieve(f"{BLOB}/{meta['filename']}", path)
            fields = sorted({d["focus"]["field"] for d in defs.values() if d.get("focus")})
            g = pd.read_parquet(path, columns=["land_base_year", "land_value_per_sqft", "assessor_records",
                                               "property_land_use_category", *fields])
            g["year"] = pd.to_numeric(g["land_base_year"], errors="coerce")
            g = g[(g["property_land_use_category"] == "Single Family") & (g["assessor_records"] == 1)
                  & (g["land_value_per_sqft"] > 0) & (g["year"] > 0)]
            roll_year = max(s["year"] for s in meta["sources"])
            for key, d in defs.items():
                focus = d.get("focus")
                ex = example(g[g[focus["field"]] == focus["value"]] if focus else g)
                if ex is None:
                    print(f"  {key}: too few lots, no example")
                    continue
                out[key] = {**ex, "place": d["displayName"], "rollYear": roll_year}
                print(f"  {key}: ${ex['old']:,.2f} vs ${ex['new']:,.2f}")
    OUT.write_text(json.dumps(dict(sorted(out.items())), indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {OUT.relative_to(ROOT)} ({len(out)} views)")


if __name__ == "__main__":
    main()
