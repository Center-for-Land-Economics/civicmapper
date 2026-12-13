"""King County pilot: adapter from the county extracts to the shared suite, plus King-only tests.

Usage: python analyze.py <frames_dir> <fred_dir> <pilot_dir>

<frames_dir> is prep.py's output; <fred_dir> holds the FRED PPI CSVs (WPUIP2311001,
WPUIP2311102). Writes <pilot_dir>/tables/*.csv and results.json.

King revalues every parcel every year. Values for tax year Y are as of Jan 1 of Y-1 and
are posted in Jul-Sep of Y-1. The value history keeps every year's values, so:
* the suite runs on the current values (tax year 2027, as of 2026-01-01) and the valid
  sales of Dec 2024 - Dec 2026, time-adjusted to 2026-01-01; the 2025 sales are the ones
  these values were built from, and the 2026 sales came after;
* for every tax year 2017-2027 the King extras run the same ratio statistics on the sales
  of the year before the valuation date (in-sample) and on the sales of the twelve months
  after the values were posted (out-of-sample), and look for sales chasing: exact copies
  of price, a spike of ratios at the median, and the IAAO sold-vs-unsold test on the
  year-on-year change in value;
* land, building and total value change year by year against construction costs;
* the MAftM land absorption study over 2019 -> 2023 and 2022 -> 2026, with the BLS PPI
  cost indices and the parcels that did not sell.
"""
import json
import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from suite import core, ors  # noqa: E402
from suite.core import cod, iqr_trim, price_match, ratio_stats  # noqa: E402

FR, FRED, PILOT = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
p = pd.read_parquet(FR / "parcels.parquet")
sales_all = pd.read_parquet(FR / "sales.parquet")
vint = pd.read_parquet(FR / "vintages.parquet")

ppi = {sid: pd.read_csv(FRED / f"{sid}.csv", parse_dates=["observation_date"]).set_index("observation_date").iloc[:, 0]
       for sid in ("WPUIP2311001", "WPUIP2311102")}
warnings.filterwarnings("ignore", category=RuntimeWarning)
np.seterr(divide="ignore", invalid="ignore")

RES = ["1-family", "Townhouse"]
sales = sales_all[sales_all.f_valid].copy()
cfg = {"val_date": "2026-01-01", "res_groups": RES, "res_label": "1-family and townhouse",
       "land_groups": RES,
       "other_vei_groups": ["2-4 family", "Several houses", "Manufactured", "Apartments", "Commercial"],
       "funnel_start": "Valid sales since 2014 (warranty deed, no sale reason, no sale warning)",
       "sale_filters": [("single-parcel excise affidavit", "f_single")],
       "trend_start": "2016-01-01", "area_label": "countywide",
       "phys": ["grade", "stories", "cond"], "total_phys": ["grade", "cond"],
       "total_label": "Total $/sqft, H3 r8 x class x grade x condition x size x age",
       "lot_tiers": [0, 3000, 5000, 7200, 10000, 15000, 43560, 1e9],
       "size_bins": [0, 1200, 1600, 2000, 2500, 3200, 4200, 1e9],
       "age_bins": [0, 1940, 1960, 1980, 2000, 2015, 2100],
       "indep_cats": {"grade_band": "7", "cond": "3"}}
CACHE = FR / "suite_ctx.pkl"                 # the suite takes minutes; reuse it while iterating
if CACHE.exists() and CACHE.stat().st_mtime > max((FR / f).stat().st_mtime for f in ["parcels.parquet", "sales.parquet"]):
    R, ctx = pd.read_pickle(CACHE)
else:
    R, ctx = core.run(p, sales, cfg, PILOT)
    pd.to_pickle((R, ctx), CACHE)
TAB, rb = ctx["TAB"], ctx["rb"]
d = ctx["d"].set_index("pid", drop=False)

# ---------------------------------------------------------------- the assessor's areas
s = ctx["s"]; sres = s[s.grp.isin(RES)]
rows = []
for method in ["iaao_ed1", "site"]:
    for trim, x in [("untrimmed", sres),
                    ("IAAO-trimmed", sres[iqr_trim((sres["T"] / sres.price_adj).to_numpy())])]:
        for reg in ["area", "subarea"]:
            o = ors.region_vei(x.price_adj, x["T"], x[reg], method)
            rows.append({"method": method, "regions": f"assessor {reg}", "sample": trim, "n": o["n"],
                         "n_regions": o.get("regions"), "VEI": o["VEI"],
                         "VEI_significance": o.get("VEI_significance"), "conclusion": o["conclusion"],
                         "strata_medians": [round(st["median"], 4) for st in o["strata"]]})
va = pd.DataFrame(rows)
va.to_csv(TAB / "vei_assessor_areas.csv", index=False)
R["vei_assessor_areas"] = va.to_dict("records")

# county-wide monthly price index (SPAR): median log(price / current value) of valid sales of
# 1-family houses and townhouses built before 2014 and not renovated since, 3-month centred
# mean. The current values (as of 2026-01-01) hold quality fixed: a price-per-sqft index
# swings 13% with the season here because larger and better houses sell in spring.
# Used to move every price to a valuation date.
AREA = "h8"
u = sales[sales.f_single & ~sales.new_bldg & (sales.price >= 30000)].copy()
u["grp"] = d.grp.reindex(u.pid).to_numpy(); u["sqft"] = d.sqft.reindex(u.pid).to_numpy()
u["yb"] = d.yr_built.reindex(u.pid).to_numpy(); u[AREA] = d[AREA].reindex(u.pid).to_numpy()
u["yr_reno"] = d.yr_reno.reindex(u.pid).to_numpy(); u["T_now"] = d["T"].reindex(u.pid).to_numpy()
u = u[u.grp.isin(RES) & (u.sqft > 400) & (u.yb < u.sale_date.dt.year)]
u["m"] = u.sale_date.dt.to_period("M")
q = u[(u.yb < 2014) & ~(u.yr_reno >= 2014) & (u.T_now > 0)]
idx = np.log(q.price / q.T_now).groupby(q.m).median().rolling(3, center=True, min_periods=1).mean()
pd.DataFrame({"month": idx.index.astype(str), "log_index": idx.to_numpy()}).to_csv(TAB / "price_index_monthly.csv", index=False)
u["lpps"] = np.log(u.price / u.sqft)
u["adj"] = u.lpps - idx.reindex(u.m).to_numpy()

# ---------------------------------------------------------------- every year, in and out of sample
v = vint.set_index(["tax_yr", "pid"]).sort_index()
base = sales[sales.f_single & ~sales.new_bldg & (sales.price >= 30000)].copy()
base["grp"] = d.grp.reindex(base.pid).to_numpy()
base["yb"] = d.yr_built.reindex(base.pid).to_numpy(); base["yr_reno"] = d.yr_reno.reindex(base.pid).to_numpy()
base = base[base.grp.isin(RES)]


def with_values(h, ty, vd):
    """Attach tax-year ty values and time-adjust prices to vd. Houses built or renovated
    after the year before the valuation date are dropped: the roll describes a different
    building from the one that sold."""
    vd = pd.Timestamp(vd)
    h = h[(h.yb < vd.year - 1) & ~(h.yr_reno >= vd.year - 1)].copy()
    vals = v.loc[ty].reindex(h.pid)
    h["L"] = vals.L.to_numpy(); h["I"] = vals.I.to_numpy(); h["T"] = h.L + h.I
    h = h[h["T"] > 0]
    at = idx.loc[[pd.Period(vd - pd.DateOffset(months=1), "M"), pd.Period(vd, "M")]].mean()
    li = idx.reindex(h.sale_date.dt.to_period("M")).to_numpy()
    h["price_adj"] = h.price * np.exp(at - li)
    h["ratio"] = h["T"] / h.price_adj
    return h, 100 * (np.exp(at - np.median(li)) - 1)


YEARS = range(2017, 2028)
yr_rows, ch_rows, samples = [], [], {}
for ty in YEARS:
    vd = pd.Timestamp(f"{ty - 1}-01-01")
    post = v.loc[ty].reval_date.dropna().quantile(0.95)              # values posted by then
    win = {"in-sample (12 months to the valuation date)": (vd - pd.DateOffset(years=1), vd),
           "out-of-sample (12 months after posting)": (post, post + pd.DateOffset(years=1))}
    for lab, (a, b) in win.items():
        h = base[(base.sale_date >= a) & (base.sale_date < b)]
        if len(h) < 500:
            continue
        h, tr = with_values(h, ty, vd)
        samples[(ty, lab)] = h
        for trim in [False, True]:
            xx = h[iqr_trim(h.ratio.to_numpy())] if trim else h
            yr_rows.append({"tax_year": ty, "values_as_of": str(vd.date()), "sales": lab,
                            "from": str(a.date()), "to": str(b.date()), "trimmed": trim,
                            "price_index_change_median_sale_to_val_date_pct": tr, **ratio_stats(xx)})
        r = h.ratio
        ch_rows.append({"tax_year": ty, "sales": lab, "n": len(h),
                        "exact_price_match_share": price_match(h["T"], h.price).mean(),
                        "within_1pct_share": ((r - r.median()).abs() / r.median() <= 0.01).mean(),
                        "within_2pct_share": ((r - r.median()).abs() / r.median() <= 0.02).mean(),
                        "median_ratio": r.median(), "cod": cod(r.to_numpy())})
yr = pd.DataFrame(yr_rows); yr.to_csv(TAB / "ratio_by_tax_year_in_vs_out.csv", index=False)
ch = pd.DataFrame(ch_rows); ch.to_csv(TAB / "sales_chasing_signatures.csv", index=False)
R["by_tax_year"] = yr.round(4).to_dict("records")
R["chasing_signatures"] = ch.round(4).to_dict("records")

# VEI on the in-sample and out-of-sample sales of the current values
vin = []
for (ty, lab), h in samples.items():
    if ty not in (2024, 2027):
        continue
    for trim, x in [("untrimmed", h), ("IAAO-trimmed", h[iqr_trim(h.ratio.to_numpy())])]:
        o = ors.vei(x.price_adj, x["T"], "iaao_ed1")
        hh = x.assign(h8=d.h8.reindex(x.pid).to_numpy()).dropna(subset=["h8"])
        o2 = ors.region_vei(hh.price_adj, hh["T"], hh.h8, "iaao_ed1")
        for test, oo in [("VEI (sale proxy)", o), ("Neighbourhood price level (H3 h8)", o2)]:
            vin.append({"tax_year": ty, "sales": lab, "sample": trim, "test": test, "n": oo["n"],
                        "VEI": oo["VEI"], "VEI_significance": oo.get("VEI_significance"),
                        "conclusion": oo["conclusion"],
                        "strata_medians": [round(st["median"], 4) for st in oo["strata"]]})
vin = pd.DataFrame(vin); vin.to_csv(TAB / "vei_in_vs_out.csv", index=False)
R["vei_in_vs_out"] = vin.to_dict("records")

# IAAO sold-vs-unsold: change in total value from tax year Y-1 to Y for houses that sold in
# the 12 months before Y's valuation date, against unsold look-alikes (same H3 r8 x group x
# grade x size x age cluster, >= 10 unsold). Houses built or renovated since are left out.
# A sale can also prompt a review that finds unrecorded improvements; the test cannot tell
# those apart from copying the price, so it bounds chasing from above.
sv, sv_ref = [], []
cl = rb[["pid", "h8", "grp", "grade", "sz", "age", "yr_built", "yr_reno"]].copy()
cl = cl[cl.grp.isin(RES)]
anysale = sales_all[sales_all.price > 0]
for ty in YEARS:
    vd = pd.Timestamp(f"{ty - 1}-01-01")
    b = cl[(cl.yr_built < vd.year - 2) & ~(cl.yr_reno >= vd.year - 2)].copy()
    t0 = v.loc[ty - 1].reindex(b.pid); t1 = v.loc[ty].reindex(b.pid)
    b["chg"] = np.log(((t1.L + t1.I) / (t0.L + t0.I)).to_numpy())
    b["chgL"] = np.log((t1.L / t0.L).to_numpy()); b["chgI"] = np.log((t1.I / t0.I).to_numpy())
    b = b[np.isfinite(b.chg)]
    win = base[(base.sale_date >= vd - pd.DateOffset(years=1)) & (base.sale_date < vd)]
    other = anysale[(anysale.sale_date >= vd - pd.DateOffset(years=2)) & (anysale.sale_date < vd)]
    b["sold"] = b.pid.isin(win.pid)
    b = b[b.sold | ~b.pid.isin(other.pid)]              # look-alikes: no transfer of any kind in 2 years
    b["cl"] = core.keyjoin(b, ["h8", "grp", "grade", "sz", "age"])
    ref = b[~b.sold].groupby("cl")[["chg", "chgL", "chgI"]].median()
    ref = ref[b[~b.sold].groupby("cl").size() >= 10]
    sv_ref += [(ty, k, r) for k, r in ref.chg.items()]
    ref.columns = [c + "_ref" for c in ref.columns]
    b = b.join(ref, on="cl", how="inner")
    for st, x in b.groupby("sold"):
        dev = x.chg - x.chg_ref
        sv.append({"tax_year": ty, "sold_in_year_before": bool(st), "n": len(x),
                   "median_value_change": np.exp(x.chg.median()) - 1,
                   "median_vs_lookalikes": np.exp(dev.median()) - 1,
                   "mean_vs_lookalikes": np.exp(dev.mean()) - 1,
                   "p25_vs_lookalikes": np.exp(dev.quantile(.25)) - 1,
                   "p75_vs_lookalikes": np.exp(dev.quantile(.75)) - 1,
                   "land_vs_lookalikes": np.exp((x.chgL - x.chgL_ref).median()) - 1,
                   "building_vs_lookalikes": np.exp((x.chgI - x.chgI_ref).median()) - 1,
                   "share_changed_over_5pct_vs_lookalikes": (dev.abs() > np.log(1.05)).mean()})
sv = pd.DataFrame(sv); sv.to_csv(TAB / "sales_chasing_sold_vs_unsold.csv", index=False)
R["chasing_sold_vs_unsold"] = sv.round(4).to_dict("records")

# where a sold house's value moved more than 5% away from its look-alikes, did it move
# towards the (time-adjusted) price? Under copying, nearly always; a review prompted by the
# sale that finds unrecorded work also moves values towards price, so this too is an
# upper bound on chasing.
tw = []
rb_cl = pd.Series(core.keyjoin(rb, ["h8", "grp", "grade", "sz", "age"]).to_numpy(), index=rb.pid)
for ty in YEARS:
    h = samples.get((ty, "in-sample (12 months to the valuation date)"))
    if h is None:
        continue
    t0 = v.loc[ty - 1].reindex(h.pid)
    x = h.assign(v0=(t0.L + t0.I).to_numpy(), cl=rb_cl.reindex(h.pid).to_numpy())
    ref = pd.DataFrame([r for r in sv_ref if r[0] == ty], columns=["ty", "cl", "ref"]).set_index("cl").ref
    x["ref"] = ref.reindex(x.cl).to_numpy()
    x = x[np.isfinite(x.ref) & (x.v0 > 0)]
    dev = np.log(x["T"] / x.v0) - x.ref
    gap = np.log(x.price_adj / (x.v0 * np.exp(x.ref)))        # price vs look-alike-trended old value
    big = dev.abs() > np.log(1.05)
    tw.append({"tax_year": ty, "n": len(x), "share_departing_over_5pct": float(big.mean()),
               "of_those_towards_price": float((np.sign(dev[big]) == np.sign(gap[big])).mean()),
               "median_share_of_gap_closed_if_departing": float((dev[big] / gap[big]).median()),
               "exact_price_match_share": float(price_match(x["T"], x.price).mean())})
tw = pd.DataFrame(tw); tw.to_csv(TAB / "sales_chasing_towards_price.csv", index=False)
R["chasing_towards_price"] = tw.round(4).to_dict("records")

# ---------------------------------------------------------------- land vs building, year by year
# MAftM: the building is a depreciating cost and should move with construction costs; the
# market's swings belong to land. Median year-on-year change of land, building and total
# value per unchanged 1-family house that did not transfer in any way since 2014, against
# the BLS PPI for residential construction inputs over the same twelve months.
yy = []
st = d[(d.grp == "1-family") & (d.yr_built < 2014) & ~(d.yr_reno >= 2014) & (d.sqft > 400)
       & ~d.pid.isin(sales_all[sales_all.sale_date >= "2014-01-01"].pid)].pid
for ty in YEARS:
    a0 = v.loc[ty - 1].reindex(st); a1 = v.loc[ty].reindex(st)
    ok = ((a0.L > 0) & (a0.I > 0) & (a1.L > 0) & (a1.I > 0)).to_numpy()
    a0, a1 = a0[ok], a1[ok]
    g = lambda x1, x0: float(np.exp(np.median(np.log(x1.to_numpy() / x0.to_numpy()))) - 1)
    yy.append({"tax_year": ty, "values_from": ty - 2, "values_to": ty - 1, "houses": int(ok.sum()),
               "land": g(a1.L, a0.L), "building": g(a1.I, a0.I), "total": g(a1.L + a1.I, a0.L + a0.I),
               "share_buildings_cut": float((a1.I.to_numpy() < a0.I.to_numpy()).mean()),
               **{f"PPI {k}": float(x.loc[f"{ty - 1}-01-01"] / x.loc[f"{ty - 2}-01-01"] - 1) for k, x in ppi.items()}})
yy = pd.DataFrame(yy); yy.to_csv(TAB / "land_vs_building_by_year.csv", index=False)
R["land_vs_building_by_year"] = yy.round(4).to_dict("records")
lg = np.log1p(yy[["land", "building", "total"] + [c for c in yy if c.startswith("PPI")]])
R["land_vs_building_summary"] = {
    "sd_yearly_log_change": lg.std().round(4).to_dict(),
    "corr_with_total": lg.corr()["total"].round(4).to_dict(),
    "cumulative_2016_2026": np.expm1(lg.sum()).round(4).to_dict()}

# ---------------------------------------------------------------- land share by year
ls = []
for ty in YEARS:
    x = v.loc[ty].reindex(rb[rb.grp.isin(RES)].pid)
    ls.append({"tax_year": ty, "values_as_of": ty - 1, "parcels": int(x.L.notna().sum()),
               "land_share_of_total": x.L.sum() / (x.L + x.I).sum(),
               "median_land_share": (x.L / (x.L + x.I)).median()})
ls = pd.DataFrame(ls); ls.to_csv(TAB / "land_share_by_tax_year.csv", index=False)
R["land_share_by_year"] = ls.round(4).to_dict("records")

# ---------------------------------------------------------------- MAftM land absorption
# As in the Rochester pilot (land_absorption.py): areas are H3 r8 hexes; the market index
# LPI is the change in median time-adjusted price per sqft of valid 1-family and townhouse
# sales in the 24 months to each valuation date; ATI and ACI are the change in median total
# and improvement value per sqft of houses that are unchanged and did not transfer in any
# way between two years before the first date and the second date; RACI = (ACI-1)/(ATI-1)
# is the share of the assessed change given to buildings; RMCI = (LCI-1)/(LPI-1) the share
# construction costs justify. LCI from the BLS PPI (FRED); the county-wide ACI is shown too
# but is circular.
MIN_N = 25
la = {}
for D0, D1 in [(pd.Timestamp("2019-01-01"), pd.Timestamp("2023-01-01")),
               (pd.Timestamp("2022-01-01"), pd.Timestamp("2026-01-01"))]:
    y0, y1 = D0.year + 1, D1.year + 1                            # tax years
    mk = []
    for lab, dd in [("0", D0), ("1", D1)]:
        w = u[(u.sale_date >= dd - pd.DateOffset(years=2)) & (u.sale_date < dd)]
        at = w.adj + idx.loc[pd.Period(dd - pd.DateOffset(months=1), "M")]
        mk.append(at.groupby(w[AREA]).agg(["median", "size"]).rename(columns={"median": "pps" + lab, "size": "n" + lab}))
    mk = pd.concat(mk, axis=1).dropna()
    mk = mk[(mk.n0 >= MIN_N) & (mk.n1 >= MIN_N)]
    mk["LPI"] = np.exp(mk.pps1 - mk.pps0)
    b = rb[rb.grp.isin(RES) & (rb.sqft > 400) & (rb.yr_built < D0.year - 1) & ~(rb.yr_reno >= D0.year - 1)][["pid", AREA, "sqft"]].copy()
    moved = sales_all[(sales_all.sale_date >= D0 - pd.DateOffset(years=2)) & (sales_all.sale_date < D1)].pid
    b["unsold"] = ~b.pid.isin(moved)
    a0 = v.loc[y0].reindex(b.pid); a1 = v.loc[y1].reindex(b.pid); sq = b.sqft.to_numpy()
    b["t0"] = ((a0.L + a0.I).to_numpy()) / sq; b["t1"] = ((a1.L + a1.I).to_numpy()) / sq
    b["i0"] = a0.I.to_numpy() / sq; b["i1"] = a1.I.to_numpy() / sq
    b = b[(b.i0 > 0) & (b.i1 > 0)]
    lci = {f"PPI {k}": float(x.loc[D1] / x.loc[D0]) for k, x in ppi.items()}
    out = {}
    for basis, bb in [("unsold", b[b.unsold]), ("all unchanged houses", b)]:
        ab = bb.groupby(AREA).agg(parcels=("t0", "size"), t0=("t0", "median"), t1=("t1", "median"),
                                  i0=("i0", "median"), i1=("i1", "median"))
        ab = ab[ab.parcels >= MIN_N].join(mk, how="inner")
        ab["ATI"] = ab.t1 / ab.t0; ab["ACI"] = ab.i1 / ab.i0
        ab["RACI"] = (ab.ACI - 1) / (ab.ATI - 1)
        L2 = {**lci, "assessor county-wide ACI (circular)": float((bb.i1 / bb.i0).median())}
        res = {"areas": len(ab), "parcels": int(ab.parcels.sum()), "LCI": L2,
               "countywide_LPI": float(np.exp(idx.loc[pd.Period(D1 - pd.DateOffset(months=1), "M")]
                                              - idx.loc[pd.Period(D0 - pd.DateOffset(months=1), "M")])),
               "median_LPI": float(ab.LPI.median()), "median_ATI": float(ab.ATI.median()),
               "median_ACI": float(ab.ACI.median()), "median_RACI": float(ab.RACI.median()),
               "corr_LPI_ATI": float(ab[["LPI", "ATI"]].corr().iloc[0, 1]),
               "corr_LPI_ACI": float(ab[["LPI", "ACI"]].corr().iloc[0, 1]),
               "slope_logATI_on_logLPI": float(np.polyfit(np.log(ab.LPI), np.log(ab.ATI), 1)[0]),
               "slope_logACI_on_logLPI": float(np.polyfit(np.log(ab.LPI), np.log(ab.ACI), 1)[0]),
               "sd_log_LPI": float(np.log(ab.LPI).std()), "sd_log_ATI": float(np.log(ab.ATI).std()),
               "sd_log_ACI": float(np.log(ab.ACI).std()), "by_LCI": {}}
        for name, c in L2.items():
            rm = (c - 1) / (ab.LPI - 1)
            ab["RMCI " + name] = rm
            res["by_LCI"][name] = {"median_RMCI": float(rm.median()),
                                   "share_areas_RACI_above_RMCI": float((ab.RACI > rm).mean()),
                                   "corr_RACI_RMCI": float(np.corrcoef(ab.RACI, rm)[0, 1])}
        out[basis] = res
        ab.reset_index().to_csv(TAB / f"land_absorption_{AREA}_{D0.year}_{D1.year}_{'unsold' if basis == 'unsold' else 'all'}.csv", index=False)
    la[f"{D0.date()} -> {D1.date()} (tax years {y0} -> {y1})"] = out
R["land_absorption"] = la

core.write_results(R, PILOT)
core.summary_print(R, ctx)
print(va.round(3).to_string())
print(yr[yr.trimmed].round(3)[["tax_year", "sales", "n", "median", "cod", "prd", "prb"]].to_string()
      if "median" in yr else yr.round(3).to_string())
for t in [ch, sv, tw, yy, ls]:
    print(t.round(3).to_string())
print(json.dumps(core.clean(R['land_vs_building_summary']), indent=1))
print(json.dumps(core.clean(la), indent=1))
