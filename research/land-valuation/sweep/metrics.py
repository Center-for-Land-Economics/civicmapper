"""Roll-only sweep metrics: sales-free tests of the land roll, one assessing unit at a time.

Input: single-family parcels with L (land), I (improvements), T (total), A (lot sqft),
lat, lon. No sales and no building attributes needed, so these run on every roll.

  land_share_*        distribution of land / total
  modal_share_mass    share of parcels at the single most common land share (to 0.001):
                      a fixed land/total split applied by formula
  land_chd_*          MAftM land HUS: COD of land $/sqft within H3 r9 x lot-size tier
                      clusters of >= 15 parcels (location and site only)
  land_lot_elast      within-H3-r8 elasticity of land value to lot area (the schedule's unit:
                      ~0 per lot, ~1 per sqft)
  loc_land_elast      across H3 r8 hexes (>= 30 parcels): slope of log median land value on
  loc_impr_elast      log median total value, and the same for improvements. Where location
                      is capitalised into land, land carries most of the place-to-place
                      difference (loc_land_elast well above 1, loc_impr_elast below 1).
  loc_share_slope     slope of hex median land share on log hex median total value
"""
import h3
import numpy as np
import pandas as pd

LOT_TIERS = [0, 3000, 4500, 6000, 8000, 12000, 25000, 1e9]


def cod(x):
    m = np.median(x)
    return 100 * np.mean(np.abs(x - m)) / m if m > 0 else np.nan


def add_cells(d):
    d = d[np.isfinite(d.lat) & np.isfinite(d.lon)].copy()
    for r in (7, 8, 9):
        d[f"h{r}"] = [h3.latlng_to_cell(a, o, r) for a, o in zip(d.lat.to_numpy(), d.lon.to_numpy())]
    return d


def metrics(d):
    d = d[(d.L > 1) & (d.I > 0) & (d.A > 500) & (d["T"] > d.L)].copy()
    out = {"n_sf": len(d)}
    if len(d) < 500:
        return out
    share = d.L / d["T"]
    out.update(land_share_p10=share.quantile(.1), land_share_p50=share.median(),
               land_share_p90=share.quantile(.9))
    vc = share.round(3).value_counts(normalize=True)
    out["modal_share"] = float(vc.index[0]); out["modal_share_mass"] = float(vc.iloc[0])
    # land HUS
    d["psf"] = d.L / d.A
    d["tier"] = pd.cut(d.A, LOT_TIERS, labels=False)
    g = d.groupby(["h9", "tier"]).psf
    t = pd.DataFrame({"n": g.size(), "chd": g.apply(lambda v: cod(v.to_numpy()))})
    t = t[t.n >= 15]
    out.update(land_chd_clusters=len(t), land_chd_coverage=t.n.sum() / len(d),
               land_chd_p25=t.chd.quantile(.25), land_chd_p50=t.chd.median(),
               land_chd_p75=t.chd.quantile(.75))
    # pricing unit, within place
    lL, lA = np.log(d.L), np.log(d.A)
    dl = lL - lL.groupby(d.h8).transform("mean"); da = lA - lA.groupby(d.h8).transform("mean")
    out["land_lot_elast"] = float((dl * da).sum() / (da ** 2).sum())
    # location capture across hexes
    hx = d.groupby("h8").agg(n=("L", "size"), L=("L", "median"), I=("I", "median"),
                             T=("T", "median"), s=("L", lambda v: 0))
    hx["s"] = (d.L / d["T"]).groupby(d.h8).median()
    hx = hx[hx.n >= 30]
    out["loc_hexes"] = len(hx)
    if len(hx) >= 20:
        x = np.log(hx["T"]); x = x - x.mean()
        out["loc_land_elast"] = float((x * np.log(hx.L)).sum() / (x ** 2).sum())
        out["loc_impr_elast"] = float((x * np.log(hx.I)).sum() / (x ** 2).sum())
        out["loc_share_slope"] = float((x * hx.s).sum() / (x ** 2).sum())
        out["hex_value_spread_sd_log"] = float(x.std())
    return out
