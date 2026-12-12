"""Rochester ratio studies on the state's own sales file (ORPTS Sales Web, RP-5217).

usage: python salesweb.py <salesweb.parquet> <frame.parquet> <city_sales.parquet> <state_rolls_dir> <pilot_dir>

1. Funnel: transfers -> arm's length -> usable for the state's COD study, by year.
2. City sales file vs state sales file on the same transfers: do they agree on validity?
3. Ratio study for each roll year 2021-2026 (1-3 family, state COD-usable sales), in two windows:
   the 12 months before the roll's valuation date (sales the assessor could see) and the
   12 months after it (out of sample). Valuation date taken as July 1 of the year before the roll.
4. Sales-chasing signatures in each window: assessed value equal to price (within $100 of the
   price rounded to $100), and the 2024 reassessment's sold-vs-unsold test rerun on state sales.
Untrimmed and IQR-trimmed results; no time adjustment within a 12-month window.
"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[3])); sys.path.insert(0, str(HERE.parent))
from suite import core  # noqa: E402
from printkey import canon  # noqa: E402

SW, FRAME, CITY, ROLLS, PILOT = sys.argv[1], sys.argv[2], sys.argv[3], Path(sys.argv[4]), Path(sys.argv[5])
TAB = PILOT / "tables"
RES = {"210": "1-family", "220": "2-family", "230": "3-family"}
R = {}

s = pd.read_parquet(SW)
s["pk"] = s.printKey.map(canon)
s["date"] = pd.to_datetime(s.saleDt.str[:10])
s["price"] = s.salePriceAmt.astype(float)
s["grp"] = s.prpClsAtSaleCd.map(RES)
s["year"] = s.date.dt.year

# 1. funnel ------------------------------------------------------------------------------
fun = s.groupby("year").agg(transfers=("pk", "size"), arms_length=("arms_length", "sum"),
                            cod_usable=("cod_usable", "sum"), rar_usable=("rar_usable", "sum"),
                            usable_1to3=("cod_usable", lambda v: (v & s.loc[v.index, "grp"].notna()).sum()))
fun.reset_index().to_csv(TAB / "salesweb_funnel.csv", index=False)
R["funnel"] = fun.reset_index().to_dict("records")

# 2. city vs state -----------------------------------------------------------------------
f = pd.read_parquet(FRAME)
f["cls_s"] = f.cls.astype("Int64").astype(str)
pid2pk = f.set_index("PARCELID").PRINTKEY.map(canon)
c = pd.read_parquet(CITY)
c = c[c.SALE_DATE.notna()].copy()
c["pk"] = c.PARCELID.map(pid2pk)
c["date"] = pd.to_datetime(c.SALE_DATE)
c = c[(c.date >= s.date.min()) & c.pk.notna()]
m = s[["pk", "date", "price", "saleTranNmbr", "arms_length", "cod_usable", "grp"]].merge(
    c[["pk", "date", "SALE_PRICE", "DEED_TYPE", "MultiSale"]].rename(columns={"date": "cdate"}), on="pk")
m = m[((m.cdate - m.date).dt.days.abs() <= 45) & ((m.SALE_PRICE - m.price).abs() <= 1)]
m = m.sort_values("saleTranNmbr").drop_duplicates("saleTranNmbr")
# the city file's VALID field is blank; the pilot's own filter is a warranty deed on a single-parcel sale
m["city_filter"] = np.where((m.DEED_TYPE == "W") & (m.MultiSale.fillna(0).astype(str).isin(["0", "N", "", "False", "0.0"])),
                            "city: warranty deed, single parcel", "city: other")
cvs = pd.crosstab(m.city_filter, m.cod_usable.map({True: "state usable", False: "state not usable"}))
cvs.to_csv(TAB / "salesweb_city_vs_state_validity.csv")
R["city_vs_state"] = {"state_transfers_since_start": int(len(s)),
                      "city_sales_since_start": int(len(c)),
                      "matched_same_parcel_price_within_45d": int(len(m)),
                      "crosstab": {str(k): {str(kk): int(vv) for kk, vv in v.items()} for k, v in cvs.to_dict().items()}}

# 3 + 4. ratio studies by roll and window -------------------------------------------------
roll = {y: pd.read_csv(ROLLS / f"roc_{y}.csv", dtype={"print_key_code": str, "property_class": str})
        for y in range(2021, 2026)}
for y in roll:
    roll[y]["pk"] = roll[y].print_key_code.map(canon)
roll[2026] = f.assign(pk=f.PRINTKEY.map(canon), assessment_total=f["T"], assessment_land=f["L"],
                      property_class=f.cls_s)[["pk", "assessment_total", "assessment_land", "property_class"]]
u = s[s.cod_usable & s.grp.notna() & (s.price >= 10000)]
rows, chase = [], []
for y, rl in roll.items():
    rl = rl.drop_duplicates("pk").set_index("pk")
    vd = pd.Timestamp(f"{y - 1}-07-01")
    for wname, a, b in [("before valuation date", vd - pd.DateOffset(years=1), vd),
                        ("after valuation date", vd, vd + pd.DateOffset(years=1))]:
        x = u[(u.date >= a) & (u.date < b) & u.pk.isin(rl.index)].copy()
        x["T"] = rl.assessment_total.reindex(x.pk).to_numpy().astype(float)
        x["cls_roll"] = rl.property_class.reindex(x.pk).to_numpy()
        x = x[(x["T"] > 0) & (x.cls_roll == x.prpClsAtSaleCd)]
        if len(x) < 30:
            continue
        r = (x["T"] / x.price).to_numpy()
        tr = core.iqr_trim(r)
        st_u = core.ratio_stats(x, "T", "price"); st_t = core.ratio_stats(x[tr], "T", "price")
        rows.append({"roll_year": y, "window": wname, "from": str(a.date()), "to": str(b.date()),
                     "n": st_u["n"], "median": st_u["median"], "cod_untrimmed": st_u["cod"],
                     "n_trim": st_t["n"], "cod": st_t["cod"], "prd": st_t["prd"], "prb": st_t["prb"]})
        med = np.median(r)
        chase.append({"roll_year": y, "window": wname, "n": len(x),
                      "av_equals_price": float(core.price_match(x["T"], x.price).mean()),
                      "within_1pct_of_median": float((np.abs(r / med - 1) <= .01).mean()),
                      "within_1to2pct_of_median": float(((np.abs(r / med - 1) > .01) & (np.abs(r / med - 1) <= .02)).mean())})
        if y == 2024 and wname == "before valuation date":
            nx = x[~core.price_match(x["T"], x.price).to_numpy()]
            nt = nx[core.iqr_trim((nx["T"] / nx.price).to_numpy())]
            R["roll2024_before_excluding_av_equals_price"] = {"n": len(nt), **{k: core.ratio_stats(nt, "T", "price")[k] for k in ["median", "cod", "prd"]}}
rs = pd.DataFrame(rows); ch = pd.DataFrame(chase)

# AV = price on the 2024 reassessment roll, by quarter of sale
r24k = roll[2024].drop_duplicates("pk").set_index("pk").assessment_total
q = u[u.pk.isin(r24k.index) & (u.date >= "2020-07-01") & (u.date < "2025-01-01")].copy()
q["T"] = r24k.reindex(q.pk).to_numpy().astype(float); q = q[q["T"] > 0]
q["hit"] = core.price_match(q["T"], q.price)
qt = q.groupby(q.date.dt.to_period("Q").astype(str)).agg(n=("hit", "size"), av_equals_price=("hit", "mean")).reset_index(names="quarter")
qt.to_csv(TAB / "salesweb_roll2024_av_equals_price_by_quarter.csv", index=False)
R["roll2024_av_equals_price_by_quarter"] = qt.to_dict("records")
rs.to_csv(TAB / "salesweb_ratio_by_roll.csv", index=False); ch.to_csv(TAB / "salesweb_chasing_by_roll.csv", index=False)
R["ratio_by_roll"] = rs.to_dict("records"); R["chasing_by_roll"] = ch.to_dict("records")

# sold vs unsold across the 2024 reassessment, sold = state COD-usable sale ----------------
r23 = roll[2023].drop_duplicates("pk").set_index("pk").assessment_total
r24 = roll[2024].drop_duplicates("pk").set_index("pk").assessment_total
x = f[f.cls_s.isin(list(RES)) & (f.sqft > 400)].copy()
x["pk"] = x.PRINTKEY.map(canon); x["grp"] = x.cls_s.map(RES)
x = x[x.pk.isin(r23.index) & x.pk.isin(r24.index)]
x["chg"] = np.log(r24.reindex(x.pk).to_numpy() / r23.reindex(x.pk).to_numpy())
x = x[np.isfinite(x.chg)]
x["sz"] = core.tier(x.sqft, core.DEFAULTS["size_bins"]); x["age"] = core.tier(x.YR_BUILT, core.DEFAULTS["age_bins"])
x["cl"] = core.keyjoin(x, ["h8", "grp", "GRADE", "COND", "sz", "age"])
win = u[(u.date >= "2021-07-01") & (u.date < "2023-12-01")].sort_values("date").drop_duplicates("pk", keep="last")
any_after = s[s.date >= "2021-07-01"].pk.unique()
x = x.drop(columns=["price"]).merge(win[["pk", "date", "price"]], on="pk", how="left")
months_to = ((pd.Timestamp("2023-07-01") - x.date).dt.days / 30.44).clip(lower=0).fillna(0)
T24 = r24.reindex(x.pk).to_numpy()
hit = x.price.notna() & (core.price_match(T24, x.price, 1 + months_to / 120) | core.price_match(T24, x.price))
x["status"] = np.select([hit, x.price.notna(), ~x.pk.isin(any_after)],
                        ["usable sale in window, value = (trended) price", "usable sale in window, other value",
                         "no transfer of any kind since 2021-07"], "other")
ref = x[x.status == "no transfer of any kind since 2021-07"].groupby("cl").chg.agg(["median", "size"])
ref = ref[ref["size"] >= 10]
x = x.merge(ref["median"].rename("ref"), left_on="cl", right_index=True)
x["dev"] = x.chg - x.ref
sv = x.groupby("status").agg(
    n=("chg", "size"), median_change=("chg", lambda v: np.exp(v.median()) - 1),
    median_vs_unsold_lookalikes=("dev", lambda v: np.exp(v.median()) - 1),
    p25=("dev", lambda v: np.exp(v.quantile(.25)) - 1), p75=("dev", lambda v: np.exp(v.quantile(.75)) - 1)).reset_index()
sv.to_csv(TAB / "salesweb_sold_vs_unsold_2023_2024.csv", index=False)
R["sold_vs_unsold"] = sv.to_dict("records")

# AV = sale price trended at 10%/yr to July 2023 (1/120 per calendar month), within 0.5% ---------
r24 = roll[2024].drop_duplicates("pk").set_index("pk").assessment_total.astype(float)
t = s[s.pk.isin(r24.index) & (s.price >= 1000)].copy()
t["T"] = r24.reindex(t.pk).to_numpy(); t = t[t["T"] > 0]
t["months"] = ((2023 - t.date.dt.year) * 12 + (7 - t.date.dt.month)).clip(lower=0)
t["ratio"] = t["T"] / t.price
t["hit"] = (t["T"] / (t.price * (1 + t.months / 120)) - 1).abs() <= 0.005
t["res"] = t.grp.notna()
t["kind"] = np.select([t.cod_usable & t.res, t.arms_length & t.res, t.res, t.cod_usable],
                      ["state-usable, 1-3 family", "arm's length but not usable, 1-3 family",
                       "not arm's length, 1-3 family", "state-usable, other classes"], "other")
periods = [("before window (2019-07 to 2021-06)", "2019-07-01", "2021-07-01"),
           ("window (2021-07 to 2023-11)", "2021-07-01", "2023-12-01"),
           ("after window (2023-12 to 2024-06)", "2023-12-01", "2024-07-01")]
tr = []
for lab, a, b in periods:
    w = t[(t.date >= a) & (t.date < b)]
    for k, g in w.groupby("kind"):
        tr.append({"period": lab, "sales": k, "n": len(g), "av_equals_trended_price": g.hit.mean()})
tr = pd.DataFrame(tr)
tr.to_csv(TAB / "salesweb_roll2024_trended_match.csv", index=False)
R["roll2024_trended_match"] = tr.to_dict("records")
mo = t[t.cod_usable & t.res & (t.date >= "2021-07-01") & (t.date < "2024-07-01")]
g = mo.groupby(mo.date.dt.to_period("M").astype(str))
mt = pd.DataFrame({"n": g.size(), "median_ratio": g.ratio.median(), "formula_ratio": g.months.first().map(lambda m: 1 + m / 120),
                   "av_equals_trended_price": g.hit.mean()}).reset_index(names="month")
mt.to_csv(TAB / "salesweb_roll2024_by_month.csv", index=False)
R["roll2024_by_month"] = mt.to_dict("records")
w = t[t.cod_usable & t.res & (t.date >= "2021-07-01") & (t.date < "2023-12-01")]
R["roll2024_window_summary"] = {"usable_1to3_family_sales": len(w), "av_equals_trended_price": int(w.hit.sum()),
                                "share": float(w.hit.mean()),
                                "value_changed_from_2023_roll": float((w[w.hit]["T"] != roll[2023].drop_duplicates("pk").set_index("pk")
                                                                       .assessment_total.astype(float).reindex(w[w.hit].pk).to_numpy()).mean())}

# figure: ratio on the 2024 roll against sale date --------------------------------------
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
INK, INK2, GRID, AXIS, BLUE, GRAY = "#191919", "#666666", "#e7e7e7", "#c2c2c2", "#257de0", "#8c8c8c"
plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 10, "text.color": INK, "axes.labelcolor": INK2,
                     "axes.edgecolor": AXIS, "xtick.color": INK2, "ytick.color": INK2, "axes.grid": True,
                     "grid.color": GRID, "grid.linewidth": 0.6, "axes.spines.top": False, "axes.spines.right": False,
                     "axes.titlesize": 11, "axes.titleweight": "bold", "axes.titlelocation": "left",
                     "savefig.dpi": 200, "savefig.bbox": "tight"})
pf = t[t.cod_usable & t.res & (t.date >= "2020-07-01") & (t.date < "2025-01-01")]
fig, ax = plt.subplots(figsize=(9, 4.6))
ax.scatter(pf.date[~pf.hit], pf.ratio[~pf.hit], s=6, color=GRAY, alpha=.35, lw=0, label="other sales")
ax.scatter(pf.date[pf.hit], pf.ratio[pf.hit], s=7, color=BLUE, alpha=.7, lw=0, zorder=3,
           label="2024 value = sale price trended 10%/yr to July 2023 (±0.5%)")
dd = pd.date_range("2020-07-01", "2024-12-31", freq="MS")
ff = [1 + max(0, (2023 - d.year) * 12 + (7 - d.month)) / 120 for d in dd]
ax.step(dd, ff, where="post", color=INK2, lw=0.6, ls=(0, (2, 2)), zorder=1)
ax.axvspan(pd.Timestamp("2021-07-01"), pd.Timestamp("2023-12-01"), color="#efefef", zorder=0)
ax.set_ylim(0.4, 1.8); ax.set_ylabel("2024 assessed value ÷ sale price")
ax.set_title("Rochester 2024 reassessment: 43% of sales in its window were valued at their own trended price")
ax.legend(loc="upper right", frameon=False, fontsize=8, markerscale=2.5)
fig.text(0.01, -0.02, "State-usable 1–3 family sales (ORPTS Sales Web). Shaded: July 2021–November 2023. "
         "Dashed line: 1 + months before July 2023 ÷ 120.", fontsize=8, color=INK2, ha="left", va="top")
fig.savefig(PILOT / "figures" / "salesweb_trended_price.png"); plt.close(fig)

# previous reassessment (values on the 2021-2023 rolls): AV = sale price exactly, by quarter ---------
r21 = roll[2021].drop_duplicates("pk").set_index("pk").assessment_total.astype(float)
p = s[s.pk.isin(r21.index) & (s.price >= 1000)].copy()
p["T"] = r21.reindex(p.pk).to_numpy(); p = p[p["T"] > 0]
p["hit"] = core.price_match(p["T"], p.price)
p["usable13"] = p.cod_usable & p.grp.notna()
pq = p[p.usable13].groupby(p.date.dt.to_period("Q").astype(str)).agg(
    n=("hit", "size"), av_equals_price=("hit", "mean"), median_ratio=("T", lambda v: float(np.median(v / p.loc[v.index, "price"])))).reset_index(names="quarter")
pq.to_csv(TAB / "salesweb_roll2021_av_equals_price_by_quarter.csv", index=False)
pw = p[(p.date >= "2017-04-01") & (p.date < "2019-07-01")]
R["roll2021_window_2017q2_2019q2"] = {k: {"n": int(len(g)), "av_equals_price": float(g.hit.mean())}
                                      for k, g in [("state-usable 1-3 family", pw[pw.usable13]), ("other transfers", pw[~pw.usable13])]}

(PILOT / "results_salesweb.json").write_text(json.dumps(core.clean(R), indent=1))
print(fun.to_string()); print(cvs.to_string()); print(json.dumps(core.clean(R["city_vs_state"]), indent=1))
print(tr.round(3).to_string()); print(R["roll2024_window_summary"]); print(qt.round(3).to_string()); print(R["roll2024_before_excluding_av_equals_price"]); print(rs.round(3).to_string()); print(ch.round(4).to_string()); print(sv.round(4).to_string())
