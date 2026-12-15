#!/usr/bin/env python3
"""Parity check before a legacy city is retired in favour of a county-bake view.

    python compare_view_to_legacy.py dfwnorth jurisdiction=Plano data/plano/plano-tx-parcels.parquet

Compares the bake's parcels inside the focus region with the legacy city parquet: parcel count,
land / improvement / total value, land area, exempt share, and land value by refined category.
Prints each with the % difference and a verdict. Nothing is written or deleted.

Expect small differences, not zero: the legacy build clipped to city limits with the same
representative-point rule, but county builds can differ on parcels whose point sits right on the
line, on public-owner keyword lists (county-wide vs city-specific), and on data pulled on a
different day. Rule of thumb for "parity": counts and value totals within 1%, no category off by
more than 3%. Investigate anything bigger before flipping the legacy key to the view.
"""
from __future__ import annotations

import argparse
from pathlib import Path

import geopandas as gpd
import pandas as pd

from county_registry import BAKES

HERE = Path(__file__).resolve().parent
VALUE_COLS = [("land", ["current_full_land_value", "REALLANDVA", "land_value"]),
              ("improvement", ["improvement_value", "REALIMPROV"]),
              ("total", ["full_market_value", "TLLDIMPROV"]),
              ("acres", ["land_area_acres"])]
CAT = "property_land_use_refined"


def pick(df: pd.DataFrame, names: list[str]) -> pd.Series | None:
    for n in names:
        if n in df.columns:
            return pd.to_numeric(df[n], errors="coerce")
    return None


def summary(df: pd.DataFrame) -> dict[str, float]:
    out = {"parcels": float(len(df))}
    for key, names in VALUE_COLS:
        s = pick(df, names)
        if s is not None:
            out[key] = float(s.sum())
    if "exemption_flag" in df.columns:
        out["exempt share"] = float(df["exemption_flag"].astype(str).isin(["1", "True", "true", "Y"]).mean())
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("bake", choices=sorted(BAKES))
    ap.add_argument("focus", help="field=value, e.g. jurisdiction=Plano")
    ap.add_argument("legacy", type=Path, help="legacy city parquet")
    args = ap.parse_args()
    field, value = args.focus.split("=", 1)
    b = BAKES[args.bake]
    bake = gpd.read_parquet(HERE / "data" / "bakes" / f"{b.key}-{b.state}-parcels.parquet")
    view = bake[bake[field].astype(str) == value]
    legacy = gpd.read_parquet(args.legacy)
    print(f"view {field}={value}: {len(view):,} parcels | legacy {args.legacy.name}: {len(legacy):,}\n")

    worst = 0.0
    sv, sl = summary(view), summary(legacy)
    print(f"{'metric':<22}{'view':>22}{'legacy':>22}{'diff':>9}")
    for k in sv:
        if k not in sl:
            continue
        d = (sv[k] - sl[k]) / sl[k] * 100 if sl[k] else 0.0
        worst = max(worst, abs(d))
        print(f"{k:<22}{sv[k]:>22,.2f}{sl[k]:>22,.2f}{d:>8.2f}%")

    land_names = VALUE_COLS[0][1]
    if CAT in view.columns and CAT in legacy.columns and pick(view, land_names) is not None:
        print(f"\nland value by {CAT}:")
        cv = pick(view, land_names).groupby(view[CAT]).sum()
        cl = pick(legacy, land_names).groupby(legacy[CAT]).sum()
        for cat in sorted(set(cv.index) | set(cl.index)):
            a, b_ = float(cv.get(cat, 0)), float(cl.get(cat, 0))
            d = (a - b_) / b_ * 100 if b_ else float("inf") if a else 0.0
            flag = "  <-- check" if abs(d) > 3 and max(a, b_) > 0.005 * cl.sum() else ""
            print(f"  {str(cat):<28}{a:>22,.0f}{b_:>22,.0f}{d:>8.1f}%{flag}")

    print("\nVERDICT:", "parity (all headline metrics within 1%)" if worst <= 1
          else f"NOT at parity (worst headline diff {worst:.1f}%) — investigate before retiring the legacy city")


if __name__ == "__main__":
    main()
