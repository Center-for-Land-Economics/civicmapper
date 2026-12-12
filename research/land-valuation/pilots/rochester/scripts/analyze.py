"""Rochester pilot: adapter from the city roll to the shared suite, plus the
Rochester-only sales-chasing test.

Usage: python analyze.py <frame.parquet> <pilot_dir>

Writes <pilot_dir>/tables/*.csv and <pilot_dir>/results.json. figures.py draws
the charts from those outputs. All values are the city's assessed values (AV);
ratios are AV / price, so the median ratio is the roll's level of assessment.
The tests themselves live in research/land-valuation/suite/core.py.
"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from suite import core  # noqa: E402
from suite.core import cod, price_match  # noqa: E402

FRAME, PILOT = sys.argv[1], Path(sys.argv[2])
d = pd.read_parquet(FRAME)
d = d[d["T"] > 0].copy()


def group(c):
    if c == 210: return "1-family"
    if c == 220: return "2-family"
    if c == 230: return "3-family"
    if c == 411: return "Apartments"
    if 400 <= c < 500: return "Commercial"
    if c in (311, 312): return "Vacant residential"
    if 300 <= c < 400: return "Vacant other"
    if 200 <= c < 300: return "Other residential"
    return "Other"


d["grp"] = d.cls.map(group)
d = d.rename(columns={"PARCELID": "pid", "BISZONING": "zone", "YR_BUILT": "yr_built"})
d["PARCELID"] = d.pid

# standard sales frame: each parcel's last recorded sale
sales = d.loc[d.sale_date.notna(), ["pid", "sale_date", "price", "DEED_TYPE", "MultiSale", "C_YR"]].copy()
sales["new_bldg"] = (d.loc[sales.index, "yr_built"].fillna(0).ge(sales.sale_date.dt.year)
                     | sales.C_YR.fillna(0).ge(sales.sale_date.dt.year))
sales["f_w"] = sales.DEED_TYPE == "W"
sales["f_single"] = sales.MultiSale == "0"
sales = sales.drop(columns=["DEED_TYPE", "MultiSale", "C_YR"])

cfg = {"val_date": "2025-07-01", "res_groups": ["1-family", "2-family", "3-family"],
       "res_label": "1-3 family", "funnel_start": "Parcels with a recorded last sale",
       "sale_filters": [("warranty deed", "f_w"), ("single-parcel sale", "f_single")],
       "phys": ["STYLE", "GRADE", "COND"], "total_phys": ["GRADE", "COND"],
       "total_label": "Total $/sqft, H3 r8 x class x grade x cond x size x age",
       "indep_cats": {"GRADE": "Average", "COND": "Normal"},
       "ors_check_path": Path(FRAME).with_name("ors_check_rows.csv")}
R, ctx = core.run(d, sales, cfg, PILOT)
TAB, rb, allq = ctx["TAB"], ctx["rb"], ctx["allq"]

# ---------------------------------------------------------------- sales chasing
# The 2024 reassessment set many recently sold parcels to their sale price times
# a time factor that falls 0.025 a quarter (1/120 a month) to 1.00 at 2023-07.
# Test every sale since 2019: is AV within $100 of price x factor (rounded to
# $100), or of the price itself?
sc = d[d.sale_date.notna() & (d.price >= 1000) & (d.sale_date >= "2019-01-01")].copy()
sc["m"] = sc.sale_date.dt.to_period("M")
months_to = (pd.Period("2023-07", "M") - sc.m).apply(lambda x: x.n)
sc["factor"] = 1 + np.clip(months_to, 0, None) / 120


sc["hit_trended"] = price_match(sc["T"], sc.price, sc.factor)
sc["hit_face"] = price_match(sc["T"], sc.price)
sc["hit"] = sc.hit_trended | sc.hit_face
cm = sc.groupby("m").agg(n=("hit", "size"), factor=("factor", "first"),
                         share_trended=("hit_trended", "mean"), share_face=("hit_face", "mean"),
                         share_either=("hit", "mean")).reset_index()
cm["m"] = cm.m.astype(str)
cm.to_csv(TAB / "sales_chasing_by_month.csv", index=False)
win = sc[(sc.sale_date >= "2021-07-01") & (sc.sale_date < "2023-12-01")]
pre = sc[(sc.sale_date >= "2019-01-01") & (sc.sale_date < "2021-07-01")]
post = sc[sc.sale_date >= "2024-01-01"]
R["chasing"] = {
    "window": "2021-07 to 2023-11", "window_sales": len(win), "window_hits": int(win.hit.sum()),
    "window_share": win.hit.mean(), "pre_share": pre.hit.mean(), "post_share": post.hit.mean(),
    "window_share_by_group": win.groupby("grp").hit.agg(["mean", "size"]).round(4).to_dict("index"),
    "window_share_warranty": win[win.DEED_TYPE == "W"].hit.mean(),
    "parcels_on_roll_with_chased_value": int(win.hit.sum()),
    "share_of_1to3_family_parcels": win[win.grp.isin(["1-family", "2-family", "3-family"])].hit.sum()
    / d.grp.isin(["1-family", "2-family", "3-family"]).sum()}

# horizontal effect: chased homes vs. unsold look-alikes in the same total-HUS cluster
rb2 = rb.copy()
rb2["cl"] = core.keyjoin(rb2, ["h8", "grp", "GRADE", "COND", "sz", "age"])
flag = sc.set_index("PARCELID")
rb2["status"] = "not sold 2021-07..2023-11"
inwin = rb2.PARCELID.isin(win.PARCELID)
rb2.loc[inwin, "status"] = "sold, value not chased"
rb2.loc[rb2.PARCELID.isin(win[win.hit].PARCELID), "status"] = "sold, value = (trended) price"
ref = rb2[rb2.status == "not sold 2021-07..2023-11"].groupby("cl").tot_psf.agg(["median", "size"])
ref = ref[ref["size"] >= 10]
rb2 = rb2.merge(ref["median"].rename("ref"), left_on="cl", right_index=True)
rb2["dev"] = np.log(rb2.tot_psf / rb2.ref)
hz = rb2.groupby("status").dev.agg(
    n="size", median_dev=lambda x: np.exp(x.median()) - 1,
    mad=lambda x: np.exp(np.median(np.abs(x - x.median()))) - 1,
    p10=lambda x: np.exp(x.quantile(.1)) - 1, p90=lambda x: np.exp(x.quantile(.9)) - 1).reset_index()
hz.to_csv(TAB / "sales_chasing_horizontal.csv", index=False)
R["chasing_horizontal"] = hz.round(4).to_dict("records")
# ratio-study COD on chased-window sales vs others (what an oversight study would have seen)
q = allq.copy(); q["win"] = (q.sale_date >= "2021-07-01") & (q.sale_date < "2023-12-01")
R["chasing_cod"] = {"cod_2021_07_to_2023_11": cod((q[q.win].r * 1).to_numpy() / q[q.win].sale_date.map(
    lambda t: 1 + max((pd.Period("2023-07", "M") - t.to_period("M")).n, 0) / 120).to_numpy())}


core.write_results(R, PILOT)
core.summary_print(R, ctx)
print(json.dumps(core.clean(R["chasing"]), indent=1)); print(hz.round(3).to_string()); print(R["chasing_cod"])
