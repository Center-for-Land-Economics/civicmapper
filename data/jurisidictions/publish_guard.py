"""Last checks on a parcel frame before it is written to a public bake.

strip_pii    drops person-identifying columns (owner / taxpayer / mailing names and addresses).
             Some legacy per-city builds carried these through; bakes are published to a public
             container, so they are removed here whatever the source. `ownership_form` (Tallinn's
             public/private/municipal type) is not a name and is kept.

flag_slivers marks vacant scraps that the per-source remnant rule missed. Some sources set
             likely_remnant from the roll's own area, so a 1 sq ft polygon whose roll area is
             larger slips through, and its land value over that tiny polygon renders as a needle.
             A polygon under 500 sq ft is flagged when it has no building and its land $/sq ft is
             above the bake's p99, or when its $/sq ft is above 10x p99 at all. Real small lots
             (rowhouses) carry a building and sit near the city's own range, so they stay.
"""
from __future__ import annotations

import re

import numpy as np
import pandas as pd

PII_RE = re.compile(r"(^|_)(owner|owners|taxpayer|mail|mailing|grantee|grantor)(_|$|\d)"
                    r"|^(own_?)?name\d*$|^owner_?name", re.I)

SLIVER_SQFT = 500.0
SQFT_PER_M2 = 10.7639104


def pii_columns(columns) -> list[str]:
    return [c for c in columns if c != "geometry" and PII_RE.search(str(c))]


def strip_pii(df, log=print):
    cols = pii_columns(df.columns)
    if cols:
        log(f"  publish_guard: dropping person-identifying columns {cols}")
        df = df.drop(columns=cols)
    return df


def flag_slivers(gdf, log=print):
    if "land_value_per_sqft" not in gdf.columns or gdf.geometry is None or not len(gdf):
        return gdf
    area = gdf.to_crs(gdf.estimate_utm_crs()).geometry.area.to_numpy() * SQFT_PER_M2
    v = pd.to_numeric(gdf["land_value_per_sqft"], errors="coerce").to_numpy(float)
    old = (pd.to_numeric(gdf["likely_remnant"], errors="coerce").fillna(0).astype(int).to_numpy()
           if "likely_remnant" in gdf.columns else np.zeros(len(gdf), int))
    imp = (pd.to_numeric(gdf["improvement_value"], errors="coerce").fillna(0).to_numpy(float)
           if "improvement_value" in gdf.columns else np.zeros(len(gdf)))
    pos = np.isfinite(v) & (v > 0)
    if not pos.any():
        return gdf
    # p99 over every priced parcel, flagged or not, so a second pass finds nothing new.
    p99 = float(np.percentile(v[pos], 99))
    new = pos & (old == 0) & (area < SLIVER_SQFT) & (((imp <= 0) & (v > p99)) | (v > 10 * p99))
    if new.any():
        log(f"  publish_guard: flagged {int(new.sum())} vacant/extreme slivers under "
            f"{SLIVER_SQFT:g} sq ft as likely_remnant (p99 ${p99:,.2f}/sq ft)")
    gdf = gdf.copy()
    gdf["likely_remnant"] = (old.astype(bool) | new).astype("int8")
    return gdf
