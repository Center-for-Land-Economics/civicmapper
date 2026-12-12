"""Phase 4 scorecard: law (state), roll practice (sweep, sales-free), value basis, pilot evidence.

usage: python build.py
Reads ../sweep/tables/{counties,assessing_units}.csv, state_law_coding.csv, pilot_results.csv.
Writes scorecard_counties.csv, scorecard_units.csv, law_vs_practice.csv.

Roll signals (single-family parcels; see ../sweep/README.md). Each is a signal of how the land roll
is built, not a verdict on accuracy, which needs sales.
  location: where neighbourhood value goes. loc_land_elast >= 1.10 "land carries location";
            0.90-1.10 "neutral"; < 0.90 "location in buildings". Only scored with >= 20 hexes and a
            hex value spread (s.d. of log) >= 0.25; otherwise "not measurable".
  land_rates: land_chd_p50 < 2 "flat rate table"; 2-10 "within norms"; > 10 "dispersed".
  lot_pricing: land_lot_elast < 0.15 "flat per lot"; 0.15-0.75 "declining rate per sqft";
               > 0.75 "close to flat per sqft".
  formula_split: modal_share_mass > 0.05 "fixed split".
"""
from pathlib import Path

import numpy as np
import pandas as pd

H = Path(__file__).resolve().parent
SW = H.parent / "sweep" / "tables"
FIPS_STATE = {"06": "CA", "08": "CO", "09": "CT", "11": "DC", "13": "GA", "17": "IL", "18": "IN", "22": "LA",
              "24": "MD", "25": "MA", "26": "MI", "27": "MN", "29": "MO", "31": "NE", "34": "NJ", "35": "NM",
              "36": "NY", "37": "NC", "39": "OH", "40": "OK", "41": "OR", "42": "PA", "44": "RI", "48": "TX",
              "49": "UT", "51": "VA", "53": "WA", "54": "WV"}


def signals(t):
    ok = (t.loc_hexes >= 20) & (t.hex_value_spread_sd_log >= 0.25) & t.loc_land_elast.notna()
    t["location"] = np.where(~ok, "not measurable", np.select(
        [t.loc_land_elast >= 1.10, t.loc_land_elast >= 0.90], ["land carries location", "neutral"],
        "location in buildings"))
    t["land_rates"] = np.select([t.land_chd_p50 < 2, t.land_chd_p50 <= 10], ["flat rate table", "within norms"], "dispersed")
    t["lot_pricing"] = np.select([t.land_lot_elast < 0.15, t.land_lot_elast <= 0.75],
                                 ["flat per lot", "declining rate per sqft"], "close to flat per sqft")
    t["formula_split"] = np.where(t.modal_share_mass > 0.05, "fixed split", "no")
    return t


law = pd.read_csv(H / "state_law_coding.csv")
c = pd.read_csv(SW / "counties.csv", dtype={"county_fips": str})
c["state"] = c.county_fips.str[:2].map(FIPS_STATE)
c = signals(c).merge(law, on="state", how="left")
pil = pd.read_csv(H / "pilot_results.csv", dtype={"county_fips": str})
c["pilot"] = c.county_fips.map(pil.groupby("county_fips").pilot.first()).fillna("")
uu = pd.read_csv(SW / "assessing_units.csv", dtype={"county_fips": str})
multi = uu.groupby("county_fips").jurisdiction.nunique()
multi = set(multi[multi > 1].index)
c.loc[c.county_fips.isin(multi), "location"] = "mixed assessors (see units)"
cols = ["state", "county_fips", "county", "tier", "n_sf", "land_share_p50", "loc_land_elast", "loc_impr_elast",
        "location", "land_chd_p50", "land_rates", "land_lot_elast", "lot_pricing", "modal_share_mass",
        "formula_split", "cycle", "value_caps", "sales_disclosure", "ratio_standard", "land_separate", "pilot"]
c[cols].sort_values(["state", "county"]).round(3).to_csv(H / "scorecard_counties.csv", index=False)

u = pd.read_csv(SW / "assessing_units.csv", dtype={"county_fips": str})
u["state"] = u.county_fips.str[:2].map(FIPS_STATE)
u = signals(u)
ucols = ["state", "county_fips", "county", "jurisdiction", "n_sf", "land_share_p50", "loc_land_elast",
         "loc_impr_elast", "hex_value_spread_sd_log", "location", "land_chd_p50", "land_rates",
         "land_lot_elast", "lot_pricing"]
u[ucols].sort_values(["state", "county", "jurisdiction"]).round(3).to_csv(H / "scorecard_units.csv", index=False)

# law vs practice: tier A/B (+ NYC) counties
a = c[c.tier.isin(["A/B", "B*"])].copy()
rows = []
for dim in ["sales_disclosure", "cycle", "value_caps", "ratio_standard"]:
    for k, g in a.groupby(dim):
        m = g[~g.location.isin(["not measurable", "mixed assessors (see units)"])]
        rows.append({"dimension": dim, "value": k, "counties": len(g), "states": g.state.nunique(),
                     "median_loc_land_elast": m.loc_land_elast.median(),
                     "share_location_in_buildings": (m.location == "location in buildings").mean(),
                     "share_flat_rate_table": (g.land_rates == "flat rate table").mean(),
                     "median_land_lot_elast": g.land_lot_elast.median()})
lp = pd.DataFrame(rows)
tx = a.state == "TX"
lp = pd.concat([lp, pd.DataFrame([{"dimension": "state", "value": v, "counties": int(g.sum()),
                                    "states": 1 if v == "TX" else a[g].state.nunique(),
                                    "median_loc_land_elast": a[g].loc_land_elast.median(),
                                    "share_location_in_buildings": (a[g & ~a.location.isin(["not measurable", "mixed assessors (see units)"])].location == "location in buildings").mean(),
                                    "share_flat_rate_table": (a[g].land_rates == "flat rate table").mean(),
                                    "median_land_lot_elast": a[g].land_lot_elast.median()}
                                   for v, g in [("TX", tx), ("all other", ~tx)]])])
lp.round(3).to_csv(H / "law_vs_practice.csv", index=False)
print(c[cols].round(2).to_string()); print(lp.round(2).to_string())
print(c.location.value_counts(), c.land_rates.value_counts(), c.lot_pricing.value_counts())
print(u.location.value_counts())
