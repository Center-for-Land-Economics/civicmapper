"""Rochester pilot: run the MAftM test suite on the 2026 city roll.

Usage: python analyze.py <frame.parquet> <pilot_dir>

Writes <pilot_dir>/tables/*.csv and <pilot_dir>/results.json. figures.py draws
the charts from those outputs. All values are the city's assessed values (AV);
ratios are AV / price, so the median ratio is the roll's level of assessment.
"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import statsmodels.api as sm
from scipy import stats

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ors  # noqa: E402  openratiostudy.com VEI port

FRAME, PILOT = sys.argv[1], Path(sys.argv[2])
TAB = PILOT / "tables"
TAB.mkdir(parents=True, exist_ok=True)
R = {}                                    # everything quoted in the README
d = pd.read_parquet(FRAME)
d = d[d["T"] > 0].copy()

VAL_DATE = pd.Timestamp("2025-07-01")     # reference date for time adjustment (mid-2025)
LAST = d.sale_date.max()
R["last_sale"] = str(LAST.date())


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
d["land_share"] = d.L / d["T"]


# ---------------------------------------------------------------- statistics
def cod(x):
    m = np.median(x)
    return 100 * np.mean(np.abs(x - m)) / m


def prb(ratio, av, price):
    """IAAO 2013 PRB: % change in ratio per doubling of the value proxy."""
    med = np.median(ratio)
    proxy = 0.5 * av / med + 0.5 * price
    y = (ratio - med) / med
    X = sm.add_constant(np.log2(proxy))
    f = sm.OLS(y, X).fit()
    lo, hi = f.conf_int()[1]
    return f.params[1], lo, hi


def median_ci(x, conf=0.95):
    """Distribution-free CI on the median from binomial order statistics."""
    x = np.sort(x); n = len(x)
    if n < 6: return np.nan, np.nan
    k = stats.binom.ppf((1 - conf) / 2, n, 0.5)
    lo = int(max(k - 1, 0)); hi = int(min(n - k, n - 1))
    return x[lo], x[hi]


def iqr_trim(r, k=1.5):
    q1, q3 = np.percentile(r, [25, 75])
    return (r >= q1 - k * (q3 - q1)) & (r <= q3 + k * (q3 - q1))


def ratio_stats(s, num="T", price="price_adj"):
    r = (s[num] / s[price]).to_numpy()
    out = {"n": len(r)}
    if len(r) < 5: return out
    lo, hi = median_ci(r)
    p, plo, phi = prb(r, s[num].to_numpy(), s[price].to_numpy())
    out.update(median=np.median(r), median_lo=lo, median_hi=hi,
               wmean=s[num].sum() / s[price].sum(), mean=r.mean(), cod=cod(r),
               prd=r.mean() / (s[num].sum() / s[price].sum()), prb=p, prb_lo=plo, prb_hi=phi)
    return out


def study(s, label, num="T", price="price_adj", trim=True):
    rows = []
    for g, x in [("All", s)] + list(s.groupby("grp")):
        if trim:
            x = x[iqr_trim((x[num] / x[price]).to_numpy())]
        rows.append({"label": label, "group": g, **ratio_stats(x, num, price)})
    return rows


# ---------------------------------------------------------------- sales
s = d[d.sale_date.notna()].copy()
funnel = [("Parcels with a recorded last sale", len(s))]
s = s[s.sale_date > LAST - pd.DateOffset(months=24)]
funnel.append(("...sold in the 24 months to " + R["last_sale"], len(s)))
s = s[s.DEED_TYPE == "W"]; funnel.append(("...warranty deed", len(s)))
s = s[s.MultiSale == "0"]; funnel.append(("...single-parcel sale", len(s)))
vac = s[s.grp.str.startswith("Vacant") & (s.price >= 1000)].copy()
s = s[~s.grp.str.startswith("Vacant") & (s.price >= 30000)]
funnel.append(("...improved, price >= $30,000", len(s)))
built_after = s.YR_BUILT.fillna(0).ge(s.sale_date.dt.year) | s.C_YR.fillna(0).ge(s.sale_date.dt.year)
s = s[~built_after]; funnel.append(("...building not newer than the sale", len(s)))
pd.DataFrame(funnel, columns=["step", "n"]).to_csv(TAB / "sales_funnel.csv", index=False)
R["funnel"] = funnel
R["vacant_sales_n"] = len(vac)

# time trend: quarterly median ratio over all improved warranty single-parcel sales
allq = d[d.sale_date.notna() & (d.DEED_TYPE == "W") & (d.MultiSale == "0") & (d.price >= 30000)
         & d.grp.isin(["1-family", "2-family", "3-family"]) & (d.sale_date >= "2016-01-01")].copy()
allq["q"] = allq.sale_date.dt.to_period("Q")
allq["r"] = allq["T"] / allq.price
tq = (allq.groupby(["q", "grp"]).r.agg(["median", "size"]).reset_index())
tq["q"] = tq.q.astype(str)
tq.to_csv(TAB / "ratio_by_quarter.csv", index=False)

# time adjustment: ln(ratio) is linear in months over the 24-month window
# (IAAO sales-ratio trend analysis); prices are moved to the reference date
s["mo"] = (s.sale_date - VAL_DATE).dt.days / 30.4375
fit = sm.QuantReg(np.log(s["T"] / s.price), sm.add_constant(s.mo)).fit(q=0.5)
slope = fit.params["mo"]
R["monthly_price_trend_pct"] = -100 * slope
s["price_adj"] = s.price * np.exp(slope * s.mo)     # price as of VAL_DATE
vac["price_adj"] = vac.price
recent = s[s.sale_date > LAST - pd.DateOffset(months=12)].copy()
recent["price_adj"] = recent.price

rows = (study(recent, "12 months, unadjusted, IAAO-trimmed")
        + study(recent, "12 months, unadjusted, untrimmed", trim=False)
        + study(s, "24 months, time-adjusted to 2025-07-01, IAAO-trimmed"))
rs = pd.DataFrame(rows)
rs.to_csv(TAB / "ratio_study.csv", index=False)
R["ratio_study"] = rs.round(4).to_dict("records")

# land ratio study on vacant-land sales
vr = pd.DataFrame(study(vac, "vacant land, 24 months, untrimmed", num="L", trim=False)
                  + study(vac, "vacant land, 24 months, IAAO-trimmed", num="L"))
vr.to_csv(TAB / "vacant_land_ratio_study.csv", index=False)
R["vacant_land"] = vr.round(4).to_dict("records")
R["vacant_price_median"] = float(vac.price.median())

# ---------------------------------------------------------------- vertical equity
res = s[s.grp.isin(["1-family", "2-family", "3-family"])].copy()
res = res[iqr_trim((res["T"] / res.price_adj).to_numpy())]
res["r"] = res["T"] / res.price_adj
ve = []
for basis, col in [("sale price", "price_adj"), ("assessed value", "T")]:
    res["dec"] = pd.qcut(res[col], 10, labels=False) + 1
    for k, x in res.groupby("dec"):
        lo, hi = median_ci(x.r.to_numpy())
        ve.append({"basis": basis, "decile": k, "n": len(x), "lo_value": x[col].min(),
                   "hi_value": x[col].max(), "median_ratio": x.r.median(),
                   "ci_lo": lo, "ci_hi": hi, "cod": cod(x.r.to_numpy())})
pd.DataFrame(ve).to_csv(TAB / "vertical_equity_deciles.csv", index=False)
R["vertical"] = pd.DataFrame(ve).round(4).to_dict("records")

# ratio level by place (H3 res 8, ~0.7 km2) -- horizontal equity of level
res["h"] = res.h8
hx = res.groupby("h").agg(n=("r", "size"), median_ratio=("r", "median")).reset_index()
hx = hx[hx.n >= 15]
hx.to_csv(TAB / "ratio_by_h3r8.csv", index=False)
R["hex_level"] = {"hexes": len(hx), "p10": hx.median_ratio.quantile(.1),
                  "p50": hx.median_ratio.median(), "p90": hx.median_ratio.quantile(.9),
                  "min": hx.median_ratio.min(), "max": hx.median_ratio.max()}
# does level track neighbourhood price? (place-level regressivity)
hp = res.groupby("h").agg(n=("r", "size"), mr=("r", "median"), mp=("price_adj", "median"))
hp = hp[hp.n >= 15]
rho, pv = stats.spearmanr(hp.mp, hp.mr)
R["hex_level"]["spearman_price_vs_ratio"] = rho
R["hex_level"]["spearman_p"] = pv

# neighbourhood stratum study (MAftM): strata are neighbourhoods ranked by their
# median (time-adjusted) sale price, not individual sales. A sale's stratum is set
# by its neighbours' prices, so its own price error does not sort it, which removes
# most of the regressivity bias of sorting by the sale's own price. H3 hexes stand
# in for neighbourhoods; hexes need >= 15 sales for a stable median.
res["days"] = (LAST - res.sale_date).dt.days
nb_rows, nb_meta = [], {}
for res_h, ntiers in [("h8", 10), ("h8", 5), ("h7", 5)]:
    for model, x0 in [("1-3 family", res), ("1-family", res[res.grp == "1-family"])]:
        if model == "1-family" and (res_h, ntiers) != ("h8", 10):
            continue
        hp2 = x0.groupby(res_h).agg(n=("r", "size"), mp=("price_adj", "median"),
                                    days=("days", "median"))
        hp2 = hp2[hp2.n >= 15].copy()
        hp2["tier"] = pd.qcut(hp2.mp, ntiers, labels=False) + 1
        x = x0.merge(hp2[["tier", "mp"]], left_on=res_h, right_index=True)
        key = f"{model}, {res_h}, {ntiers} strata"
        rt = stats.spearmanr(hp2.mp, hp2.days)
        nb_meta[key] = {"hexes": len(hp2), "sales_used": len(x), "sales_eligible": len(x0),
                        "timing_spearman_price_vs_days_since_sale": rt[0], "timing_p": rt[1]}
        for t, g in x.groupby("tier"):
            r = g.r.to_numpy(); lo, hi = median_ci(r)
            nb_rows.append({"study": key, "stratum": t, "hexes": int((hp2.tier == t).sum()),
                            "sales": len(g), "nbhd_median_price_lo": hp2.mp[hp2.tier == t].min(),
                            "nbhd_median_price_hi": hp2.mp[hp2.tier == t].max(),
                            "median_ratio": np.median(r), "ci_lo": lo, "ci_hi": hi, "cod": cod(r),
                            "median_days_since_sale": g.days.median()})
nb = pd.DataFrame(nb_rows)
nb.to_csv(TAB / "vertical_equity_neighbourhood_strata.csv", index=False)
R["nbhd_strata"] = {"meta": nb_meta, "rows": nb.round(4).to_dict("records")}

# VEI and the neighbourhood price-level study (scripts/ors.py), both as IAAO's
# September 2025 exposure draft specifies ("iaao_ed1") and exactly as
# openratiostudy.com computes them ("site"). Run on the 24-month time-adjusted
# sample, untrimmed (the site does not trim) and IAAO-trimmed.
s13 = s[s.grp.isin(["1-family", "2-family", "3-family"])].copy()
samples = {"untrimmed": s13, "IAAO-trimmed": s13[iqr_trim((s13["T"] / s13.price_adj).to_numpy())]}
vsum, vstr = [], []


def add(test, model, trim, out, method):
    vsum.append({"method": method, "test": test, "model_group": model, "sample": trim,
                 "n": out.get("n"), "median": out.get("median"), "regions": out.get("regions"),
                 "VEI": out["VEI"], "VEI_significance": out.get("VEI_significance"),
                 "VEI_significance_inner_gap": out.get("VEI_significance_inner_gap"),
                 "conclusion": out["conclusion"]})
    for k, st in enumerate(out["strata"], 1):
        vstr.append({"method": method, "test": test, "model_group": model, "sample": trim,
                     "stratum": k, **{c: st[c] for c in st}})


for method in ["iaao_ed1", "site"]:
    for trim, x in samples.items():
        for model, xx in [("1-3 family", x)] + [(g, x[x.grp == g]) for g in ["1-family", "2-family", "3-family"]]:
            add("VEI (sale proxy)", model, trim, ors.vei(xx.price_adj, xx["T"], method), method)
        for reg in ["h7", "h8", "h9"]:
            add(f"Neighbourhood price level (H3 {reg})", "1-3 family", trim,
                ors.region_vei(x.price_adj, x["T"], x[reg], method), method)
        f1 = x[x.grp == "1-family"]
        add("Neighbourhood price level (H3 h8)", "1-family", trim,
            ors.region_vei(f1.price_adj, f1["T"], f1.h8, method), method)
    for g in ["Apartments", "Commercial"]:
        xx = s[s.grp == g]
        add("VEI (sale proxy)", g, "untrimmed", ors.vei(xx.price_adj, xx["T"], method), method)
vsum = pd.DataFrame(vsum); vstr = pd.DataFrame(vstr)
vsum.to_csv(TAB / "vei_summary.csv", index=False)
vstr.to_csv(TAB / "vei_strata.csv", index=False)
R["vei"] = vsum.round(4).to_dict("records")
# rows for a cross-check against the site's own JavaScript
s13[["price_adj", "T", "h8"]].to_csv(Path(FRAME).with_name("ors_check_rows.csv"), index=False)

# per-parcel sales ratios for the map (location, class and ratio only)
pts = s13.assign(ratio=s13["T"] / s13.price_adj)[["lat", "lon", "grp", "ratio", "price_adj"]]
pts.round({"lat": 5, "lon": 5, "ratio": 4, "price_adj": -2}).to_csv(TAB / "sales_ratio_points.csv", index=False)


# ---------------------------------------------------------------- HUS / CHD
def chd_table(x, keys, metric, min_n=15):
    g = x.groupby(keys)[metric]
    t = g.agg(n="size", median="median").reset_index()
    t["chd"] = g.apply(lambda v: cod(v.to_numpy())).to_numpy()
    return t[t.n >= min_n]


def chd_summary(t, total, label):
    return {"study": label, "clusters": len(t), "parcels_covered": int(t.n.sum()),
            "coverage": t.n.sum() / total, "min": t.chd.min(), "p25": t.chd.quantile(.25),
            "median": t.chd.median(), "p75": t.chd.quantile(.75), "max": t.chd.max()}


def tier(v, edges):
    return pd.cut(v, edges, labels=False, include_lowest=True)


hus = []
# land: location + site only (MAftM): H3 r9 x zoning x lot-size tier
ld = d[(d.L > 0) & (d.lot_sqft > 500)].copy()
ld["land_psf"] = ld.L / ld.lot_sqft
ld["lot_tier"] = tier(ld.lot_sqft, [0, 3000, 4500, 6000, 8000, 12000, 25000, 1e9])
for lab, keys in [("Land $/sqft, H3 r9 x zoning x lot tier", ["h9", "BISZONING", "lot_tier"]),
                  ("Land $/sqft, H3 r8 x zoning x lot tier", ["h8", "BISZONING", "lot_tier"])]:
    t = chd_table(ld, keys, "land_psf")
    hus.append(chd_summary(t, len(ld), lab))
    if "r9" in lab:
        t.to_csv(TAB / "hus_land_clusters.csv", index=False)
# land per front foot, same clusters, to see which unit the roll is built on
ld2 = ld[ld.front > 10].copy(); ld2["land_pff"] = ld2.L / ld2.front
t = chd_table(ld2, ["h9", "BISZONING", "lot_tier"], "land_pff")
hus.append(chd_summary(t, len(ld2), "Land $/front ft, H3 r9 x zoning x lot tier"))

# residential buildings (1-3 family) with living area
rb = d[d.grp.isin(["1-family", "2-family", "3-family"]) & (d.sqft > 400) & (d.I > 0)].copy()
rb["imp_psf"] = rb.I / rb.sqft
rb["tot_psf"] = rb["T"] / rb.sqft
rb["sz"] = tier(rb.sqft, [0, 1000, 1300, 1600, 2000, 2500, 1e9])
rb["age"] = tier(rb.YR_BUILT, [0, 1900, 1920, 1940, 1960, 1990, 3000])
phys = ["grp", "STYLE", "GRADE", "COND", "sz", "age"]
t_imp = chd_table(rb, phys, "imp_psf")
hus.append(chd_summary(t_imp, len(rb), "Improvement $/sqft, physical only (MAftM)"))
t_imp.to_csv(TAB / "hus_improvement_clusters.csv", index=False)
t = chd_table(rb, phys + ["h8"], "imp_psf")
hus.append(chd_summary(t, len(rb), "Improvement $/sqft, physical x H3 r8"))
t_tot = chd_table(rb, ["h8", "grp", "GRADE", "COND", "sz", "age"], "tot_psf")
hus.append(chd_summary(t_tot, len(rb), "Total $/sqft, H3 r8 x class x grade x cond x size x age"))
t_tot.to_csv(TAB / "hus_total_clusters.csv", index=False)
t = chd_table(rb[rb.grp == "1-family"], ["h8", "GRADE", "COND", "sz", "age"], "tot_psf")
hus.append(chd_summary(t, (rb.grp == "1-family").sum(), "Total $/sqft, 1-family only"))
hu = pd.DataFrame(hus)
hu.to_csv(TAB / "hus_summary.csv", index=False)
R["hus"] = hu.round(3).to_dict("records")

# how much of a building's improvement value is explained by location once
# physical traits are fixed? (MAftM: improvement value should not vary by place)
rb["cell"] = rb[phys].apply(lambda c: c.map(str)).agg("|".join, axis=1)
big = rb.groupby("cell").filter(lambda x: len(x) >= 30).copy()
big["ly"] = np.log(big.imp_psf)
big["dev"] = big.ly - big.groupby("cell").ly.transform("mean")
hm = big.groupby("h8").agg(n=("dev", "size"), dev=("dev", "mean"))
hm = hm[hm.n >= 15]
hm.reset_index().to_csv(TAB / "improvement_location_effect_h3r8.csv", index=False)
between = (big.groupby("h8").dev.transform("mean") ** 2).sum() / (big.dev ** 2).sum()
R["imp_location"] = {"share_of_within_cell_variance_explained_by_h8": between,
                     "hex_effect_p10": float(np.exp(hm.dev.quantile(.1))),
                     "hex_effect_p90": float(np.exp(hm.dev.quantile(.9)))}

# ---------------------------------------------------------------- land tests
lr = d[d.grp.isin(["1-family", "2-family", "3-family"]) & (d.L > 0) & (d.front > 10)
       & (d.depth > 20) & (d.lot_sqft > 500)].copy()


def within(df, y, xs, fe):
    z = df[[y] + xs + [fe]].dropna().copy()
    for c in [y] + xs:
        z[c] = z[c] - z.groupby(fe)[c].transform("mean")
    f = sm.OLS(z[y], z[xs]).fit(cov_type="cluster", cov_kwds={"groups": pd.factorize(z[fe])[0]})
    return f


# 1. which land unit? elasticity of land value to frontage, depth and area within H3 r9
lr["lL"], lr["lF"], lr["lD"], lr["lA"] = (np.log(lr.L), np.log(lr.front), np.log(lr.depth),
                                          np.log(lr.lot_sqft))
f1 = within(lr, "lL", ["lF", "lD"], "h9")
f2 = within(lr, "lL", ["lA"], "h9")
R["land_unit"] = {"n": int(f1.nobs), "frontage_elasticity": f1.params["lF"],
                  "depth_elasticity": f1.params["lD"], "r2_front_depth": f1.rsquared,
                  "area_elasticity": f2.params["lA"], "r2_area": f2.rsquared}

# 2. land independence: within land clusters, does land $/sqft move with the building?
li = lr[lr.sqft > 400].copy()
li["lpsf"] = np.log(li.L / li.lot_sqft)
li["cl"] = li.h9 + "|" + li.BISZONING.map(str) + "|" + tier(li.lot_sqft, [0, 3000, 4500, 6000, 8000, 12000, 25000, 1e9]).map(str)
li["lsq"] = np.log(li.sqft)
li["yb"] = (li.YR_BUILT - 1920) / 10
dummies = pd.get_dummies(li[["GRADE", "COND"]], drop_first=False, dtype=float)
dummies = dummies.drop(columns=["GRADE_Average", "COND_Normal"], errors="ignore")
li = pd.concat([li, dummies], axis=1)
xs = ["lsq", "yb"] + list(dummies.columns)
f3 = within(li, "lpsf", xs, "cl")
R["land_independence"] = {"n": int(f3.nobs), "r2_within": f3.rsquared,
                          "coef": f3.params.round(4).to_dict(),
                          "p": f3.pvalues.round(4).to_dict()}
pd.DataFrame({"coef": f3.params, "se": f3.bse, "p": f3.pvalues}).to_csv(TAB / "land_independence.csv")

# 3. land-share stratum study: price/AV by land-share quintile, raw and within place
ls = res.copy()
ls["inv"] = ls.price_adj / ls["T"]
ls["inv_loc"] = ls.inv / ls.groupby("h8").inv.transform("median")
ls["q"] = pd.qcut(ls.land_share, 5, labels=False) + 1
lsq = ls.groupby("q").agg(n=("inv", "size"), lo_share=("land_share", "min"),
                          hi_share=("land_share", "max"), price_to_av=("inv", "median"),
                          price_to_av_within_place=("inv_loc", "median")).reset_index()
lsq.to_csv(TAB / "land_share_strata.csv", index=False)
R["land_share_strata"] = lsq.round(4).to_dict("records")
# slope form: price/AV = b_I + (b_L - b_I) * land_share, median regression, place FE via inv_loc
f4 = sm.QuantReg(ls.inv_loc, sm.add_constant(ls.land_share)).fit(q=0.5)
bI = f4.params["const"]; bL = bI + f4.params["land_share"]
R["land_share_regression"] = {"b_I": bI, "b_L": bL, "bL_over_bI": bL / bI,
                              "ci": f4.conf_int().loc["land_share"].tolist()}

# 4. no-intercept land regression (MAftM / Fundamentals of Mass Appraisal), by H3 r7 area
lrr = []
for h, x in [("citywide", res)] + list(res.groupby("h7")):
    if len(x) < 60: continue
    f = sm.OLS(x.price_adj, x[["L", "I"]]).fit(cov_type="HC1")
    lrr.append({"area": h, "n": len(x), "b_L": f.params["L"], "b_L_se": f.bse["L"],
                "b_I": f.params["I"], "b_I_se": f.bse["I"], "ratio_bL_bI": f.params["L"] / f.params["I"],
                "median_land_share": x.land_share.median(),
                "roll_land_share": x.L.sum() / x["T"].sum(),
                "implied_land_share": f.params["L"] * x.L.sum()
                / (f.params["L"] * x.L.sum() + f.params["I"] * x.I.sum())})
lrr = pd.DataFrame(lrr)
lrr.to_csv(TAB / "land_regression_by_h3r7.csv", index=False)
R["land_regression"] = lrr.round(4).to_dict("records")

# land share and $/sqft overview
R["land_share"] = {g: {"median": x.land_share.median(), "p10": x.land_share.quantile(.1),
                       "p90": x.land_share.quantile(.9), "n": len(x)}
                   for g, x in d.groupby("grp")}
R["land_total_share"] = d.L.sum() / d["T"].sum()
ld.groupby("h9").agg(n=("land_psf", "size"), land_psf=("land_psf", "median")).reset_index() \
  .to_csv(TAB / "land_psf_by_h3r9.csv", index=False)
# land psf vs lot size (economies of scale in the schedule)
rl = ld[ld.grp.isin(["1-family", "2-family", "3-family"])]
R["land_psf_by_lot_tier"] = rl.groupby("lot_tier").agg(
    n=("land_psf", "size"), lot_lo=("lot_sqft", "min"), lot_hi=("lot_sqft", "max"),
    median_psf=("land_psf", "median")).round(3).to_dict("records")


# ---------------------------------------------------------------- sales chasing
# The 2024 reassessment set many recently sold parcels to their sale price times
# a time factor that falls 0.025 a quarter (1/120 a month) to 1.00 at 2023-07.
# Test every sale since 2019: is AV within $100 of price x factor (rounded to
# $100), or of the price itself?
sc = d[d.sale_date.notna() & (d.price >= 1000) & (d.sale_date >= "2019-01-01")].copy()
sc["m"] = sc.sale_date.dt.to_period("M")
months_to = (pd.Period("2023-07", "M") - sc.m).apply(lambda x: x.n)
sc["factor"] = 1 + np.clip(months_to, 0, None) / 120


def matches(f):
    return (sc["T"] - (sc.price * f / 100).round() * 100).abs() <= 100


sc["hit_trended"] = matches(sc.factor)
sc["hit_face"] = matches(1.0)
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
rb2["cl"] = rb2[["h8", "grp", "GRADE", "COND", "sz", "age"]].apply(lambda c: c.map(str)).agg("|".join, axis=1)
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


def clean(o):
    if isinstance(o, dict): return {str(k): clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)): return [clean(v) for v in o]
    if isinstance(o, (np.floating, float)): return None if not np.isfinite(o) else round(float(o), 5)
    if isinstance(o, np.integer): return int(o)
    return o


(PILOT / "results.json").write_text(json.dumps(clean(R), indent=1))
print(json.dumps(clean({k: R[k] for k in ["funnel", "monthly_price_trend_pct", "hex_level", "imp_location",
                                          "land_unit", "land_share_regression", "land_total_share"]}), indent=1))
print(rs.round(3).to_string()); print(hu.round(2).to_string()); print(vr.round(3).to_string())
print(lsq.round(3).to_string()); print(lrr.round(3).to_string())
print(pd.Series(R["land_independence"]["coef"]).to_string())
print(nb.round(3).to_string()); print(json.dumps(clean(nb_meta), indent=1))
print(vsum.round(3).to_string())
print(json.dumps(clean(R["chasing"]), indent=1)); print(hz.round(3).to_string()); print(R["chasing_cod"])
