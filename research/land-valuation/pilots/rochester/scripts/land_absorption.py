"""MAftM land absorption study for Rochester's 2024 reassessment (values July 2019 -> July 2023).

usage: python land_absorption.py <salesweb.parquet> <frame.parquet> <state_rolls_dir> <fred_dir> <pilot_dir>

Base dates. The 2021-2023 rolls carry the previous reassessment, whose median ratio is exactly 1.00
for state-usable sales from 2017 Q2 to 2019 Q2 (falls after), so its values are taken as of July 2019.
The 2024 values are as of July 2023 (see salesweb.py).

Market side, by H3 r8 area: LPI = median time-adjusted price per sqft of state-usable 1-3 family
sales in the 24 months to each date (adjusted to the date with a citywide monthly index).
Assessor side, same areas: ATI and ACI = change in median total and building AV per sqft from
the 2023 roll to the 2024 roll, on 1-3 family houses built before 2019 with the same class on
both rolls and no recorded transfer since July 2016 (so no sale price fed either value).
RACI = (ACI - 1) / (ATI - 1): the share of the assessed change given to buildings.
RMCI = (LCI - 1) / (LPI - 1): the share the market implies, with LCI a construction cost index.
LCI three ways: BLS PPI net inputs to residential construction, goods (FRED WPUIP2311001);
services to single-family construction (WPUIP2311102); the assessor's own citywide ACI
(the handbook fallback, circular where location leaks into buildings).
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

SW, FRAME, ROLLS, FRED, PILOT = sys.argv[1], sys.argv[2], Path(sys.argv[3]), Path(sys.argv[4]), Path(sys.argv[5])
TAB = PILOT / "tables"
D0, D1 = pd.Timestamp("2019-07-01"), pd.Timestamp("2023-07-01")
RES = ["210", "220", "230"]
AREA, MIN_SALES, MIN_PARCELS = "h8", 25, 25
R = {}

f = pd.read_parquet(FRAME)
f["pk"] = f.PRINTKEY.map(canon); f["cls_s"] = f.cls.astype("Int64").astype(str)
f = f.drop_duplicates("pk").set_index("pk")

# market side -----------------------------------------------------------------------------
s = pd.read_parquet(SW)
s["pk"] = s.printKey.map(canon); s["date"] = pd.to_datetime(s.saleDt.str[:10])
u = s[s.cod_usable & s.prpClsAtSaleCd.isin(RES) & (s.salePriceAmt >= 10000) & s.pk.isin(f.index)].copy()
u["sqft"] = f.sqft.reindex(u.pk).to_numpy(); u[AREA] = f[AREA].reindex(u.pk).to_numpy()
u["yr"] = f.YR_BUILT.reindex(u.pk).to_numpy()
u = u[(u.sqft > 400) & (u.yr < u.date.dt.year)]
u["lpps"] = np.log(u.salePriceAmt / u.sqft)
u["m"] = u.date.dt.to_period("M")
idx = u.groupby("m").lpps.median().rolling(3, center=True, min_periods=1).mean()
u["adj"] = u.lpps - idx.reindex(u.m).to_numpy()
mk = []
for lab, d in [("0", D0), ("1", D1)]:
    w = u[(u.date >= d - pd.DateOffset(years=2)) & (u.date < d)]
    at = w.adj + idx.loc[pd.Period(d - pd.DateOffset(months=1), "M")]
    mk.append(at.groupby(w[AREA]).agg(["median", "size"]).rename(columns={"median": "pps" + lab, "size": "n" + lab}))
mk = pd.concat(mk, axis=1).dropna()
mk = mk[(mk.n0 >= MIN_SALES) & (mk.n1 >= MIN_SALES)]
mk["LPI"] = np.exp(mk.pps1 - mk.pps0)
R["citywide_LPI"] = float(np.exp(idx.loc[pd.Period(D1 - pd.DateOffset(months=1), "M")] - idx.loc[pd.Period(D0 - pd.DateOffset(months=1), "M")]))

# assessor side ---------------------------------------------------------------------------
roll = {}
for y in (2023, 2024):
    r = pd.read_csv(ROLLS / f"roc_{y}.csv", dtype={"print_key_code": str, "property_class": str})
    r["pk"] = r.print_key_code.map(canon)
    roll[y] = r.drop_duplicates("pk").set_index("pk")
k = f.index[f.cls_s.isin(RES) & (f.YR_BUILT < 2019) & (f.sqft > 400)]
k = k.intersection(roll[2023].index).intersection(roll[2024].index)
k = k[(roll[2023].property_class.reindex(k) == roll[2024].property_class.reindex(k)).to_numpy()]
sold = set(s[s.date >= "2016-07-01"].pk)
b = pd.DataFrame(index=k)
b["unsold"] = ~b.index.isin(sold)
b[AREA] = f[AREA].reindex(k).to_numpy(); sq = f.sqft.reindex(k).to_numpy()
for y, tag in [(2023, "0"), (2024, "1")]:
    L = roll[y].assessment_land.reindex(k).astype(float).to_numpy(); T = roll[y].assessment_total.reindex(k).astype(float).to_numpy()
    b["t" + tag] = T / sq; b["i" + tag] = (T - L) / sq
b = b[(b.i0 > 0) & (b.i1 > 0)]
out = {}
for basis, bb in [("unsold since 2016-07", b[b.unsold]), ("all unchanged houses", b)]:
    ab = bb.groupby(AREA).agg(parcels=("t0", "size"), t0=("t0", "median"), t1=("t1", "median"),
                              i0=("i0", "median"), i1=("i1", "median"))
    ab = ab[ab.parcels >= MIN_PARCELS].join(mk, how="inner")
    ab["ATI"] = ab.t1 / ab.t0; ab["ACI"] = ab.i1 / ab.i0
    ab["RACI"] = (ab.ACI - 1) / (ab.ATI - 1)
    lci = {}
    for sid in ("WPUIP2311001", "WPUIP2311102"):
        x = pd.read_csv(FRED / f"{sid}.csv", parse_dates=["observation_date"]).set_index("observation_date").iloc[:, 0]
        lci[f"PPI {sid}"] = float(x.loc[D1] / x.loc[D0])
    lci["assessor citywide ACI (circular)"] = float((bb.i1 / bb.i0).median())
    res = {"areas": len(ab), "parcels": int(ab.parcels.sum()), "LCI": lci,
           "median_LPI": float(ab.LPI.median()), "median_ATI": float(ab.ATI.median()),
           "median_ACI": float(ab.ACI.median()),
           "corr_LPI_ATI": float(ab[["LPI", "ATI"]].corr().iloc[0, 1]),
           "corr_LPI_ACI": float(ab[["LPI", "ACI"]].corr().iloc[0, 1]),
           "median_RACI": float(ab.RACI.median()), "sd_log_ATI": float(np.log(ab.ATI).std()),
           "sd_log_ACI": float(np.log(ab.ACI).std()), "by_LCI": {}}
    for name, c in lci.items():
        rm = (c - 1) / (ab.LPI - 1)
        ab["RMCI " + name] = rm
        res["by_LCI"][name] = {"median_RMCI": float(rm.median()), "share_areas_RACI_above_RMCI": float((ab.RACI > rm).mean()),
                               "corr_RACI_RMCI": float(np.corrcoef(ab.RACI, rm)[0, 1])}
    out[basis] = res
    ab.reset_index().to_csv(TAB / f"land_absorption_{AREA}_2019_2023_{'unsold' if 'unsold' in basis else 'all'}.csv", index=False)
R["land_absorption"] = out
R["design"] = {"area": AREA, "min_sales_each_period": MIN_SALES, "min_parcels": MIN_PARCELS,
               "base_dates": [str(D0.date()), str(D1.date())]}
(PILOT / "results_land_absorption.json").write_text(json.dumps(core.clean(R), indent=1))
print(json.dumps(core.clean(R), indent=1))
