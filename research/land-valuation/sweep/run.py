"""Roll-only national sweep: one row per county from the reduced single-family frames.

usage: python run.py <dir with *.sf.parquet> <out csv>
Each county is taken from the parquet holding the most single-family parcels for it.
Value-basis flags come from value-basis-audit/README.md (tiers C and D).
"""
import glob, sys
from concurrent.futures import ProcessPoolExecutor
import pandas as pd
import metrics as M

FLAGS = {  # parquet prefix -> (tier, why); everything else is tier A/B
    "lacounty": ("C", "Prop 13 base-year values"), "culvercity": ("C", "Prop 13 base-year values"),
    "greaterpittsburgh": ("C", "2012 base-year values"),
    "rochester": ("C*", "unequalized; uniform ratio, so shares and elasticities still valid"),
    "syracuse": ("C*", "unequalized; uniform ratio, so shares and elasticities still valid"),
    "bloomingtonnormal": ("D", "provenance unknown"), "lubbock": ("D", "improvements = market - land"),
    "southbend-in": ("D", "legacy schema"),
    "fortworth-tx": ("D*", "non-Tarrant parts from the city layer; Tarrant parts are TAD"),
    "nyc-ny": ("B*", "class 1 includes 2-family; market build"),
}


# city parquets carry no county FIPS; map those whose county no metro parquet covers
CITY_FIPS = {"dallas-tx-parcels.parquet": ("48113", "Dallas County"),
             "denton-tx-parcels.parquet": ("48121", "Denton County"),
             "fortworth-tx-parcels.parquet": ("48439", "Tarrant County"),
             "nyc-ny-parcels.parquet": ("36NYC", "New York City (5 boroughs)")}


def tier(p):
    for k, v in FLAGS.items():
        if p.startswith(k):
            return v
    return ("A/B", "")


# states where cities and towns assess (MI, NJ, MA, RI, CT), plus Hennepin County MN, whose cities
# mostly run their own assessors: also score each assessing unit (jurisdiction) on its own
MUNI_STATES = {"26", "34", "25", "44", "09"}
MUNI_COUNTIES = {"27053"}


def one(args):
    fips, d = args
    d = M.add_cells(d)
    r = M.metrics(d)
    r.update(county_fips=fips, unit=fips, county=d.county.mode().iat[0], parquet=d.parquet.iat[0])
    r["tier"], r["tier_note"] = tier(r["parquet"])
    return r


if __name__ == "__main__":
    src, out = sys.argv[1:3]
    d = pd.concat([pd.read_parquet(f) for f in glob.glob(f"{src}/*.sf.parquet")])
    for p, (fp, nm) in CITY_FIPS.items():
        m = (d.parquet == p) & (d.county_fips.fillna("").str.len() != 5)
        d.loc[m, "county_fips"] = fp; d.loc[m, "county"] = nm
    d = d[d.county_fips.fillna("").str.len() == 5]
    n = d.groupby(["county_fips", "parquet"]).size()
    keep = n[n >= 2000].reset_index().sort_values(0).groupby("county_fips").tail(1)
    d = d.merge(keep[["county_fips", "parquet"]])
    jobs = list(d.groupby("county_fips"))
    with ProcessPoolExecutor(4) as ex:
        rows = list(ex.map(one, jobs))
    t = pd.DataFrame(rows).drop(columns="unit")
    lead = ["county_fips", "county", "parquet", "tier", "n_sf"]
    t = t[lead + [c for c in t.columns if c not in lead]].sort_values("county_fips")
    t.round(4).to_csv(out, index=False)
    # assessing units
    m = (d.county_fips.str[:2].isin(MUNI_STATES) | d.county_fips.isin(MUNI_COUNTIES)) & (d.jurisdiction.fillna("") != "")
    u = d[m].copy(); u["unit"] = u.county_fips + "|" + u.jurisdiction
    nn = u.groupby("unit").size(); u = u[u.unit.isin(nn[nn >= 2000].index)]
    with ProcessPoolExecutor(4) as ex:
        ur = list(ex.map(one, list(u.groupby("unit"))))
    ut = pd.DataFrame(ur)
    ut["county_fips"] = ut.unit.str.split("|").str[0]; ut["jurisdiction"] = ut.unit.str.split("|").str[1]
    ut = ut[["county_fips", "county", "jurisdiction", "parquet", "tier", "n_sf"] + [c for c in t.columns if c not in lead + ["tier_note", "county_fips"]]]
    ut.round(4).sort_values(["county_fips", "jurisdiction"]).to_csv(out.replace("counties", "assessing_units"), index=False)
    print(ut[["county", "jurisdiction", "n_sf", "land_share_p50", "loc_land_elast", "loc_impr_elast", "land_chd_p50"]].round(3).to_string())
    print(t[["county", "tier", "n_sf", "land_share_p50", "land_chd_p50", "land_lot_elast",
             "loc_land_elast", "loc_impr_elast", "modal_share_mass"]].round(3).to_string())
