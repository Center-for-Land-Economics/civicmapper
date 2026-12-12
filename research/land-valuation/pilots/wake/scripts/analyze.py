"""Wake pilot: adapter from the county roll to the shared suite, plus Wake-only tests.

Usage: python analyze.py <frames_dir> <pilot_dir>

<frames_dir> is prep.py's output. Writes <pilot_dir>/tables/*.csv and results.json.

Wake reappraised as of 2024-01-01 and has not reappraised since, so:
* the suite's ratio study runs on the county's qualified sales after the valuation date
  (Dec 2024 - Dec 2026): an out-of-sample check, with appreciation lowering the level;
* the Wake extras run the same statistics on the sales the 2024 (and 2020) values were
  built from, compare the two, and look for sales chasing: values that copy the price
  of the parcels that sold;
* three roll vintages (2016, 2020, 2024 values) show how land and building values moved.
"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import statsmodels.api as sm

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from suite import core, ors  # noqa: E402
from suite.core import cod, iqr_trim, price_match, ratio_stats  # noqa: E402

FR, PILOT = Path(sys.argv[1]), Path(sys.argv[2])
p = pd.read_parquet(FR / "parcels.parquet")
sales = pd.read_parquet(FR / "sales.parquet")
hist = pd.read_parquet(FR / "hist_sales.parquet")
vint = pd.read_parquet(FR / "vintages.parquet")

RES = ["1-family", "Townhouse", "Condo"]
cfg = {"val_date": "2025-12-01", "res_groups": RES, "res_label": "1-family, townhouse, condo",
       "land_groups": ["1-family", "Townhouse"],
       "other_vei_groups": ["2-4 family", "Manufactured", "Apartments", "Commercial"],
       "funnel_start": "Qualified sales, Dec 2024 - Dec 2026 (county file)",
       "sale_filters": [("single-parcel deed", "f_single")],
       "trend_start": "2024-12-01", "area_label": "countywide",
       "phys": ["style", "grade", "stories", "cond"], "total_phys": ["grade", "cond"],
       "total_label": "Total $/sqft, H3 r8 x class x grade x condition x size x age",
       "lot_tiers": [0, 3000, 6000, 9000, 13000, 20000, 43560, 1e9],
       "size_bins": [0, 1200, 1600, 2000, 2500, 3200, 4200, 1e9],
       "age_bins": [0, 1960, 1980, 1995, 2005, 2015, 2100],
       "indep_cats": {"grade_letter": "C", "cond": "71-78"}}
R, ctx = core.run(p, sales, cfg, PILOT)
TAB, rb = ctx["TAB"], ctx["rb"]
d = ctx["d"].set_index("pid", drop=False)

# ---------------------------------------------------------------- Wake's own neighbourhoods
# the neighbourhood price-level study with the county's valuation neighbourhoods (VCS)
s = ctx["s"]; sres = s[s.grp.isin(RES)]
vcs_rows = []
for method in ["iaao_ed1", "site"]:
    for trim, x in [("untrimmed", sres),
                    ("IAAO-trimmed", sres[iqr_trim((sres["T"] / sres.price_adj).to_numpy())])]:
        for model, xx in [(cfg["res_label"], x), ("1-family", x[x.grp == "1-family"])]:
            o = ors.region_vei(xx.price_adj, xx["T"], xx.vcs, method)
            vcs_rows.append({"method": method, "model_group": model, "sample": trim, "n": o["n"],
                             "regions": o.get("regions"), "VEI": o["VEI"],
                             "VEI_significance": o.get("VEI_significance"),
                             "conclusion": o["conclusion"],
                             "strata_medians": [round(st["median"], 4) for st in o["strata"]]})
vcs = pd.DataFrame(vcs_rows)
vcs.to_csv(TAB / "vei_county_neighbourhoods.csv", index=False)
R["vei_vcs"] = vcs.to_dict("records")

# ---------------------------------------------------------------- in-sample studies
# Sales that preceded each reappraisal, against the values it produced. Only parcels
# whose building did not change between the pre-reappraisal roll and the new values
# (same heated area and year built) and that are still in the same use group.
v = vint.set_index(["year", "pid"])


def unchanged(a, b, pids):
    x = v.loc[a].reindex(pids); y = v.loc[b].reindex(pids)
    return ((x.heated.fillna(0) == y.heated.fillna(0)) & (x.yr_built.fillna(0) == y.yr_built.fillna(0))
            & (x.tu.fillna("") == y.tu.fillna(""))).to_numpy()


def in_sample(roll, start, end, val_year, val_date):
    h = hist[(hist.roll == roll) & (hist.sale_date >= start) & (hist.sale_date <= end)].copy()
    h["f_single"] = ~h.deed.duplicated(keep=False)
    h = h[h.f_single & (h.price >= 30000)]
    h = h[unchanged(roll, val_year, h.pid)]
    vals = v.loc[val_year].reindex(h.pid)
    h["L"] = vals.L.to_numpy(); h["I"] = vals.I.to_numpy(); h["T"] = h.L + h.I
    h["grp"] = d.grp.reindex(h.pid).to_numpy()
    h = h[h.grp.isin(RES) & (h["T"] > 0)].copy()
    h["mo"] = (h.sale_date - pd.Timestamp(val_date)).dt.days / 30.4375
    f = sm.QuantReg(np.log(h["T"] / h.price), sm.add_constant(h.mo)).fit(q=0.5)
    h["price_adj"] = h.price * np.exp(f.params["mo"] * h.mo)
    h["ratio"] = h["T"] / h.price_adj
    return h, -100 * f.params["mo"]


samples = {}
ins = []
for lab, roll, a, b, vy, vd in [
        ("2024 values vs 2022-23 sales (in-sample)", 2020, "2022-01-01", "2023-12-31", 2024, "2024-01-01"),
        ("2020 values vs 2018-19 sales (in-sample)", 2016, "2018-01-01", "2019-12-31", 2020, "2020-01-01")]:
    h, tr = in_sample(roll, a, b, vy, vd)
    samples[lab] = h
    for g, x in [("All", h)] + list(h.groupby("grp")):
        for trim in [False, True]:
            xx = x[iqr_trim(x.ratio.to_numpy())] if trim else x
            ins.append({"study": lab, "group": g, "trimmed": trim, "monthly_trend_pct": tr,
                        **ratio_stats(xx)})
post = s[s.grp.isin(RES)].copy(); post["ratio"] = post["T"] / post.price_adj
for g, x in [("All", post)] + list(post.groupby("grp")):
    for trim in [False, True]:
        xx = x[iqr_trim(x.ratio.to_numpy())] if trim else x
        ins.append({"study": "2024 values vs Dec 2024 - Dec 2026 sales (out-of-sample)", "group": g,
                    "trimmed": trim, "monthly_trend_pct": R["monthly_price_trend_pct"],
                    **ratio_stats(xx)})
ins = pd.DataFrame(ins)
ins.to_csv(TAB / "in_vs_out_of_sample.csv", index=False)
R["in_vs_out"] = ins.round(4).to_dict("records")

# VEI on the in-sample sales (IAAO ED1)
vin = []
for lab, h in samples.items():
    for trim, x in [("untrimmed", h), ("IAAO-trimmed", h[iqr_trim(h.ratio.to_numpy())])]:
        o = ors.vei(x.price_adj, x["T"], "iaao_ed1")
        hh = x.assign(h8=d.h8.reindex(x.pid).to_numpy()).dropna(subset=["h8"])
        o2 = ors.region_vei(hh.price_adj, hh["T"], hh.h8, "iaao_ed1")
        o3 = ors.region_vei(x.price_adj, x["T"], d.vcs.reindex(x.pid).to_numpy(), "iaao_ed1")
        for test, oo in [("VEI (sale proxy)", o), ("Neighbourhood price level (H3 h8)", o2),
                         ("Neighbourhood price level (county VCS)", o3)]:
            vin.append({"study": lab, "sample": trim, "test": test, "n": oo["n"], "VEI": oo["VEI"],
                        "VEI_significance": oo.get("VEI_significance"), "conclusion": oo["conclusion"],
                        "strata_medians": [round(st["median"], 4) for st in oo["strata"]]})
vin = pd.DataFrame(vin)
vin.to_csv(TAB / "vei_in_sample.csv", index=False)
R["vei_in_sample"] = vin.to_dict("records")

# ---------------------------------------------------------------- sales chasing
# (a) exact copies: value within $100 of the price rounded to $100
# (b) a spike of ratios at 1.00: share within +-1% and +-2%, against the out-of-sample
#     sales, which no one could have copied
# (c) IAAO sold-vs-unsold: % change in value across the reappraisal for parcels that sold
#     before it vs unsold look-alikes in the same H3 r8 x class x grade x size x age cluster
ch = []
for lab, h in list(samples.items()) + [("Dec 2024 - Dec 2026 sales (out-of-sample)", post)]:
    r = h.ratio
    ch.append({"study": lab, "n": len(h),
               "exact_price_match_share": price_match(h["T"], h.price).mean(),
               "within_1pct_share": ((r - r.median()).abs() / r.median() <= 0.01).mean(),
               "within_2pct_share": ((r - r.median()).abs() / r.median() <= 0.02).mean(),
               "median_ratio": r.median(), "cod": cod(r.to_numpy())})
ch = pd.DataFrame(ch)
ch.to_csv(TAB / "sales_chasing_signatures.csv", index=False)
R["chasing_signatures"] = ch.round(4).to_dict("records")
# ratio histogram for the figure
bins = np.arange(0.5, 1.505, 0.01)
hist_rows = []
for lab, h in list(samples.items()) + [("out-of-sample", post)]:
    c, _ = np.histogram(h.ratio / h.ratio.median(), bins)
    hist_rows += [{"study": lab, "bin_lo": round(b, 2), "share": n / len(h)} for b, n in zip(bins[:-1], c)]
pd.DataFrame(hist_rows).to_csv(TAB / "ratio_histograms.csv", index=False)

sv = []
for lab, (y0, y1, a, b) in {"2020 -> 2024 reappraisal": (2020, 2024, "2022-01-01", "2023-12-31"),
                            "2016 -> 2020 reappraisal": (2016, 2020, "2018-01-01", "2019-12-31")}.items():
    base = rb[["pid", "h8", "grp", "grade", "sz", "age"]].copy()
    base = base[unchanged(y0, y1, base.pid) & unchanged(y1, 2024, base.pid)]
    t0 = v.loc[y0].reindex(base.pid); t1 = v.loc[y1].reindex(base.pid)
    base["chg"] = np.log(((t1.L + t1.I) / (t0.L + t0.I)).to_numpy())
    base = base[np.isfinite(base.chg)]
    sold = hist[(hist.roll == y0) & (hist.sale_date >= a) & (hist.sale_date <= b)].pid
    base["sold"] = base.pid.isin(sold)
    base["cl"] = core.keyjoin(base, ["h8", "grp", "grade", "sz", "age"])
    ref = base[~base.sold].groupby("cl").chg.agg(["median", "size"])
    ref = ref[ref["size"] >= 10]
    base = base.merge(ref["median"].rename("ref"), left_on="cl", right_index=True)
    base["dev"] = base.chg - base.ref
    for st, x in base.groupby("sold"):
        sv.append({"reappraisal": lab, "sold_before": bool(st), "n": len(x),
                   "median_value_change": np.exp(x.chg.median()) - 1,
                   "median_vs_unsold_lookalikes": np.exp(x.dev.median()) - 1,
                   "p25_vs_lookalikes": np.exp(x.dev.quantile(.25)) - 1,
                   "p75_vs_lookalikes": np.exp(x.dev.quantile(.75)) - 1})
sv = pd.DataFrame(sv)
sv.to_csv(TAB / "sales_chasing_sold_vs_unsold.csv", index=False)
R["chasing_sold_vs_unsold"] = sv.round(4).to_dict("records")
R["value_changed_after_sale_share"] = float(sales.value_changed_after_sale.mean())

# ---------------------------------------------------------------- roll vintages
# land share of residential value on each roll, and, for unchanged houses, how land and
# building values moved between reappraisals across places (MAftM: building value is
# physical and should move much the same everywhere; land carries location)
vv = []
for y in (2016, 2020, 2024):
    x = v.loc[y].reindex(rb.pid)
    vv.append({"values_as_of": y, "parcels": int(x.L.notna().sum()),
               "land_share_of_total": x.L.sum() / (x.L + x.I).sum(),
               "median_land_share": (x.L / (x.L + x.I)).median()})
allv = []
for y in (2016, 2020, 2024):
    x = vint[vint.year == y]
    x = x[x.billing.isin(["1", "2"])]
    allv.append({"values_as_of": y, "all_taxable_land_share": x.L.sum() / (x.L + x.I).sum()})
vv = pd.DataFrame(vv).merge(pd.DataFrame(allv))
vv.to_csv(TAB / "land_share_by_vintage.csv", index=False)
R["land_share_by_vintage"] = vv.round(4).to_dict("records")

grow = []
for y0, y1 in [(2016, 2020), (2020, 2024)]:
    b = rb[["pid", "h7", "grp"]].copy()
    b = b[b.grp.isin(cfg["land_groups"]) & unchanged(y0, y1, b.pid)]
    a0 = v.loc[y0].reindex(b.pid); a1 = v.loc[y1].reindex(b.pid)
    b["gL"] = np.log((a1.L / a0.L).to_numpy()); b["gI"] = np.log((a1.I / a0.I).to_numpy())
    b = b[np.isfinite(b.gL) & np.isfinite(b.gI)]
    hx = b.groupby("h7").agg(n=("gL", "size"), gL=("gL", "median"), gI=("gI", "median"))
    hx = hx[hx.n >= 50]
    hx.reset_index().assign(period=f"{y0}->{y1}").to_csv(TAB / f"value_growth_by_h3r7_{y0}_{y1}.csv",
                                                         index=False)
    grow.append({"period": f"{y0} -> {y1}", "parcels": len(b), "areas": len(hx),
                 "median_land_growth": np.exp(b.gL.median()) - 1,
                 "median_building_growth": np.exp(b.gI.median()) - 1,
                 "area_p10_land": np.exp(hx.gL.quantile(.1)) - 1, "area_p90_land": np.exp(hx.gL.quantile(.9)) - 1,
                 "area_p10_building": np.exp(hx.gI.quantile(.1)) - 1,
                 "area_p90_building": np.exp(hx.gI.quantile(.9)) - 1,
                 "area_sd_log_land": hx.gL.std(), "area_sd_log_building": hx.gI.std(),
                 "corr_area_land_vs_building": hx[["gL", "gI"]].corr().iloc[0, 1]})
grow = pd.DataFrame(grow)
grow.to_csv(TAB / "value_growth_land_vs_building.csv", index=False)
R["growth"] = grow.round(4).to_dict("records")

# MAftM land absorption study, 2020 -> 2024 values, by H3 r7 area. Market side: local
# price index LPI = change in median time-adjusted price per sqft between the sales each
# reappraisal was built from (2018-19 -> 2022-23). Assessor side: ATI and ACI = change in
# median total and improvement value per sqft of the same unchanged houses. RACI =
# (ACI - 1) / (ATI - 1) is the share of the assessed change given to buildings. No local
# construction cost index is available, so the market share RMCI uses the countywide ACI
# as the cost index (construction costs barely vary within a county): RMCI =
# (LCI - 1) / (LPI - 1). Where RACI > RMCI the assessor gave buildings more of the
# market's change than costs justify, so land absorbed too little.
lg = cfg["land_groups"]
ps = []
for lab, yr in [("2020 values vs 2018-19 sales (in-sample)", 2020), ("2024 values vs 2022-23 sales (in-sample)", 2024)]:
    h = samples[lab].copy()
    h["sqft"] = d.sqft.reindex(h.pid).to_numpy(); h["h7"] = d.h7.reindex(h.pid).to_numpy()
    h = h[h.grp.isin(lg) & (h.sqft > 400)]
    ps.append(h.assign(pps=h.price_adj / h.sqft).groupby("h7").pps.agg(["median", "size"])
              .rename(columns={"median": f"pps{yr}", "size": f"n{yr}"}))
lpi = pd.concat(ps, axis=1).dropna()
lpi = lpi[(lpi.n2020 >= 30) & (lpi.n2024 >= 30)]
b = rb[rb.grp.isin(lg)][["pid", "h7", "sqft"]].copy()
b = b[unchanged(2020, 2024, b.pid)]
a0 = v.loc[2020].reindex(b.pid); a1 = v.loc[2024].reindex(b.pid)
b["t0"] = ((a0.L + a0.I) / b.sqft.to_numpy()).to_numpy(); b["t1"] = ((a1.L + a1.I) / b.sqft.to_numpy()).to_numpy()
b["i0"] = (a0.I / b.sqft.to_numpy()).to_numpy(); b["i1"] = (a1.I / b.sqft.to_numpy()).to_numpy()
ab = b.groupby("h7").agg(parcels=("t0", "size"), t0=("t0", "median"), t1=("t1", "median"),
                         i0=("i0", "median"), i1=("i1", "median"))
ab = ab.join(lpi, how="inner")
ab["LPI"] = ab.pps2024 / ab.pps2020
ab["ATI"] = ab.t1 / ab.t0
ab["ACI"] = ab.i1 / ab.i0
LCI = float((b.i1 / b.i0).median())
ab["RACI"] = (ab.ACI - 1) / (ab.ATI - 1)
ab["RMCI"] = (LCI - 1) / (ab.LPI - 1)
ab["gap"] = ab.RACI - ab.RMCI
ab.reset_index().to_csv(TAB / "land_absorption_h3r7_2020_2024.csv", index=False)
R["land_absorption"] = {
    "areas": len(ab), "LCI_countywide_ACI": LCI,
    "median_LPI": ab.LPI.median(), "median_ATI": ab.ATI.median(),
    "corr_LPI_ATI": ab[["LPI", "ATI"]].corr().iloc[0, 1],
    "median_RACI": ab.RACI.median(), "median_RMCI": ab.RMCI.median(),
    "corr_RACI_RMCI": ab[["RACI", "RMCI"]].corr().iloc[0, 1],
    "share_areas_RACI_above_RMCI": float((ab.gap > 0).mean()),
    "sd_log_ACI_across_areas": float(np.log(ab.ACI).std()),
    "sd_log_ATI_across_areas": float(np.log(ab.ATI).std())}
print(json.dumps(core.clean(R["land_absorption"]), indent=1))

core.write_results(R, PILOT)
core.summary_print(R, ctx)
for t in [vcs, ins[ins.group == "All"], vin, ch, sv, vv, grow]:
    print(t.round(3).to_string())
