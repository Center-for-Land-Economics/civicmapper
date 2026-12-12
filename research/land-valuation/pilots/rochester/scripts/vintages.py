"""Rochester across five state-filed rolls (2021-2025) plus the city's 2026 roll.

Usage: python vintages.py <frame.parquet> <state_rolls_dir> <pilot_dir>

Writes <pilot_dir>/tables/vintage_*.csv and <pilot_dir>/results_vintages.json.

1. Were the 2025 and 2026 rolls carried forward from the 2024 reassessment?
2. Sold vs unsold (IAAO): how much did the 2024 reassessment raise parcels that sold in
   its sales window, against unsold look-alikes in the same cluster? Split by whether
   the new value equals the (trended) sale price (analyze.py's chasing test).
3. Land vs buildings across the reassessment: land share by roll; change in land and
   building value by H3 r7 area.
"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from suite import core  # noqa: E402

FRAME, ROLLS, PILOT = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
TAB = PILOT / "tables"
d = pd.read_parquet(FRAME)
d = d[d["T"] > 0].copy()
RES = {210: "1-family", 220: "2-family", 230: "3-family"}
d["grp"] = d.cls.map(RES)
roll = {y: pd.read_csv(ROLLS / f"roc_{y}.csv", dtype={"print_key_code": str, "property_class": str})
        .set_index("print_key_code") for y in range(2021, 2026)}
roll[2026] = d.set_index("PRINTKEY").rename(columns={"L": "assessment_land", "T": "assessment_total"})
R = {}

# 1. carried forward? and land share by roll -------------------------------------------
cf, ls = [], []
for y in range(2022, 2027):
    a, b = roll[y - 1], roll[y]
    k = a.index.intersection(b.index)
    cf.append({"from": y - 1, "to": y, "parcels_on_both": len(k),
               "total_unchanged_share": float((a.loc[k, "assessment_total"] == b.loc[k, "assessment_total"]).mean()),
               "land_unchanged_share": float((a.loc[k, "assessment_land"] == b.loc[k, "assessment_land"]).mean()),
               "median_total_change": float((b.loc[k, "assessment_total"] / a.loc[k, "assessment_total"])
                                            .replace([np.inf, -np.inf], np.nan).median() - 1)})
for y, x in roll.items():
    r13 = x.index.isin(d.PRINTKEY[d.grp.notna()])
    ls.append({"roll_year": y, "parcels": len(x), "total_bn": x.assessment_total.sum() / 1e9,
               "land_share_all": x.assessment_land.sum() / x.assessment_total.sum(),
               "land_share_1to3_family": x.assessment_land[r13].sum() / x.assessment_total[r13].sum()})
cf = pd.DataFrame(cf); ls = pd.DataFrame(ls)
cf.to_csv(TAB / "vintage_carry_forward.csv", index=False)
ls.to_csv(TAB / "vintage_land_share.csv", index=False)
R["carry_forward"] = cf.to_dict("records"); R["land_share"] = ls.to_dict("records")

# 2. sold vs unsold across the 2024 reassessment ----------------------------------------
x = d[d.grp.notna() & (d.sqft > 400)].copy()
x = x[x.PRINTKEY.isin(roll[2023].index) & x.PRINTKEY.isin(roll[2024].index)]
t23 = roll[2023].assessment_total.reindex(x.PRINTKEY).to_numpy()
t24 = roll[2024].assessment_total.reindex(x.PRINTKEY).to_numpy()
x["chg"] = np.log(t24 / t23)
x = x[np.isfinite(x.chg)]
x["sz"] = core.tier(x.sqft, core.DEFAULTS["size_bins"])
x["age"] = core.tier(x.YR_BUILT, core.DEFAULTS["age_bins"])
x["cl"] = core.keyjoin(x, ["h8", "grp", "GRADE", "COND", "sz", "age"])
win = (x.sale_date >= "2021-07-01") & (x.sale_date < "2023-12-01") & (x.price >= 1000)
months_to = (pd.Period("2023-07", "M") - x.sale_date.dt.to_period("M")).apply(
    lambda p: p.n if pd.notna(p) else 0)
factor = 1 + np.clip(months_to, 0, None) / 120
hit = win & (core.price_match(x["T"], x.price, factor) | core.price_match(x["T"], x.price))
x["status"] = np.select([hit, win, x.sale_date.isna() | (x.sale_date < "2021-07-01")],
                        ["sold in window, value = (trended) price", "sold in window, other value",
                         "not sold since 2021-07"], "sold after window")
ref = x[x.status == "not sold since 2021-07"].groupby("cl").chg.agg(["median", "size"])
ref = ref[ref["size"] >= 10]
x = x.merge(ref["median"].rename("ref"), left_on="cl", right_index=True)
x["dev"] = x.chg - x.ref
sv = x.groupby("status").agg(
    n=("chg", "size"), median_change=("chg", lambda v: np.exp(v.median()) - 1),
    median_vs_unsold_lookalikes=("dev", lambda v: np.exp(v.median()) - 1),
    p25=("dev", lambda v: np.exp(v.quantile(.25)) - 1),
    p75=("dev", lambda v: np.exp(v.quantile(.75)) - 1)).reset_index()
sv.to_csv(TAB / "vintage_sold_vs_unsold_2023_2024.csv", index=False)
R["sold_vs_unsold"] = sv.to_dict("records")

# 3. land vs buildings across the reassessment, by H3 r7 --------------------------------
g = d[d.grp.notna()].copy()
g = g[g.PRINTKEY.isin(roll[2023].index) & g.PRINTKEY.isin(roll[2024].index)]
L0 = roll[2023].assessment_land.reindex(g.PRINTKEY).to_numpy()
T0 = roll[2023].assessment_total.reindex(g.PRINTKEY).to_numpy()
L1 = roll[2024].assessment_land.reindex(g.PRINTKEY).to_numpy()
T1 = roll[2024].assessment_total.reindex(g.PRINTKEY).to_numpy()
g["gL"] = np.log(L1 / L0); g["gI"] = np.log((T1 - L1) / (T0 - L0))
g = g[np.isfinite(g.gL) & np.isfinite(g.gI)]
hx = g.groupby("h7").agg(n=("gL", "size"), gL=("gL", "median"), gI=("gI", "median"))
hx = hx[hx.n >= 50]
hx.reset_index().to_csv(TAB / "vintage_value_growth_by_h3r7_2023_2024.csv", index=False)
R["growth_2023_2024"] = {
    "parcels": len(g), "areas": len(hx),
    "median_land_growth": float(np.exp(g.gL.median()) - 1),
    "median_building_growth": float(np.exp(g.gI.median()) - 1),
    "area_p10_land": float(np.exp(hx.gL.quantile(.1)) - 1), "area_p90_land": float(np.exp(hx.gL.quantile(.9)) - 1),
    "area_p10_building": float(np.exp(hx.gI.quantile(.1)) - 1),
    "area_p90_building": float(np.exp(hx.gI.quantile(.9)) - 1),
    "area_sd_log_land": float(hx.gL.std()), "area_sd_log_building": float(hx.gI.std()),
    "land_unchanged_share": float((g.gL == 0).mean())}

(PILOT / "results_vintages.json").write_text(json.dumps(core.clean(R), indent=1))
print(cf.round(4).to_string()); print(ls.round(4).to_string()); print(sv.round(4).to_string())
print(json.dumps(core.clean(R["growth_2023_2024"]), indent=1))
