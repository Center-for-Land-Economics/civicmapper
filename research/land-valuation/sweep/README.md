# Roll-only sweep (Phase 3 at scale)

Sales-free tests of the land roll for every county in the CivicMapper parquets that has at least 2,000
usable single-family parcels. Only one parquet carries sales and only nine carry year built, so these
tests use nothing but land, improvement and total value, lot area and location. They show how the
land roll is built. They do not show whether it is at market; that needs sales, as in the pilots.

## Pipeline
```
python -I reduce.py <audit/schemas.json> <workdir>        # reads each parquet once (read-only), writes <n>.sf.parquet + <n>.ctx.parquet
python -I run.py <workdir> tables/counties.csv             # one row per county
```
* Single-family rule: the value-basis audit's rule. Exempt, remnant and condo rows are dropped, and so are
  rows with land ≤ $1, improvements ≤ 0, or a lot under 500 sqft or over 5 acres. Where condo land was imputed, the assessor's land value is used.
* A county that appears in more than one parquet is taken from the parquet with the most parcels.
* Value-basis tiers come from `../value-basis-audit/README.md`. Tier C (Los Angeles Prop 13, Allegheny 2012
  base) and tier D (McLean/Bloomington-Normal, Lubbock) are kept in the table but flagged and left out of
  the summaries. Monroe and Onondaga (`C*`) are unequalized, but by a uniform ratio, which leaves shares
  and elasticities unchanged. They are kept and flagged.

## Metrics (`metrics.py`)
| column | what it measures | MAftM reading |
|---|---|---|
| `land_share_p10/p50/p90` | land ÷ total | — |
| `modal_share_mass` | share of parcels at the single most common land share (to 0.001) | a fixed land/building split applied by formula |
| `land_chd_p25/p50/p75` | COD of land $/sqft within H3 r9 × lot-size-tier clusters (≥ 15 parcels) | land HUS: location and site only, so it should be low |
| `land_lot_elast` | within-H3-r8 elasticity of land value to lot area | the schedule's pricing unit: ~0 per lot, ~1 per sqft |
| `loc_land_elast`, `loc_impr_elast` | across H3 r8 hexes (≥ 30 parcels): slope of log median land, and log median improvements, on log median total | where location is in the land, land carries most of the place-to-place difference: land elasticity above 1, improvements below 1 |
| `loc_share_slope` | slope of hex median land share on log hex median total | positive when land share rises with neighbourhood value |

**Calibration against the pilots**, where building characteristics are available to separate location from structure:

| | `loc_land_elast` | `loc_impr_elast` | leak of location into the building line (pilot, building-controlled) |
|---|---|---|---|
| Rochester (Monroe in the sweep) | 0.57 (0.59) | 1.03 | 61% |
| Wake (pilot frame; not in the sweep) | 0.89 | 1.01 | 12% |

The ordering matches. The sweep metric is cruder: bigger houses in pricier neighbourhoods legitimately
raise `loc_impr_elast`, and with no building data the sweep cannot remove that. Read it as a ranking,
not a measured leak.

## Findings: 59 counties (`tables/counties.csv`)
These are the tier A/B counties plus New York City (`B*`). Tarrant (`D*`) and the tier C/D rolls are in the table but
left out of the summaries.

| | min | p25 | median | p75 | max |
|---|---|---|---|---|---|
| median land share | 0.06 | 0.20 | 0.27 | 0.35 | 0.70 |
| land CHD (median cluster) | 0.4 | 5.3 | 6.6 | 7.9 | 11.8 |
| land–lot elasticity | 0.03 | 0.23 | 0.33 | 0.46 | 0.88 |
| location → land elasticity | 0.59 | 0.87 | 1.04 | 1.18 | 1.85 |
| location → improvements elasticity | 0.65 | 0.90 | 0.97 | 1.04 | 1.55 |

1. **Location does not reach the land line in nearly half the counties.** In 27 of 59, land values rise more
   slowly across neighbourhoods than total values (land elasticity < 1, below the improvements
   elasticity). That is the Rochester pattern, though usually milder. The weakest are Cameron 0.59,
   Clark WA 0.67, Denton 0.68, Arlington 0.74, Webb 0.74, Somerset 0.75, Prince George's 0.76, Bexar 0.77,
   Randall 0.79 and El Paso 0.81. Where land does carry location: Larimer 1.67, Ramsey 1.54, St. Louis County 1.50, Denver 1.48, Mercer 1.34,
   Tulsa 1.29. (Wayne's 1.85 is mostly the gap between Detroit, where single-family land is 3.7% of value, and its
   suburbs at 22.7%; within Detroit the figure is 1.06 and outside it 1.32. See assessing units below.)
2. **Land is priced per lot, not per square foot.** The median within-neighbourhood elasticity to lot size is 0.33.
   Gwinnett (0.03) and Prince George's (0.06) are close to a flat per-lot site value. Denver (0.88), Cook (0.86)
   and Webb (0.85) price by area. MAftM's own expectation is somewhere between: a smaller lot carries a higher
   rate per sqft.
3. **Rate-table land.** Cook (CHD 1.9), and Nueces, Webb and Cameron in Texas (0.4–0.8), have near-zero dispersion of
   land $/sqft within a block-sized cell: one rate per neighbourhood × lot type. That passes the HUS test
   by construction and says nothing about accuracy. Elsewhere, land CHD of 5–10 is normal. Bernalillo (11.8) and
   New York City (11.2) are the only rolls above 10.
4. **Formula splits are rare.** The most common land share covers at most 2–3% of parcels anywhere (Suffolk MA 2.3%,
   Harrisonburg 2.1%, Denver 2.0%). No county applies a single ratio to everyone. Los Angeles (11.6%)
   is the Prop 13 base-year artefact.

## Assessing units (`tables/assessing_units.csv`)
In Michigan, New Jersey, Massachusetts, Rhode Island and Connecticut, cities and towns assess, and so do most cities in
Hennepin County, MN. A county figure there pools several assessors. `run.py` also scores each jurisdiction with
at least 2,000 single-family parcels: 158 units, 54 of them with enough sales areas and place-to-place spread
(s.d. of log hex value ≥ 0.25) to read the location measures. Results are in `../scorecard/README.md`.

## Limits
* Coverage: 66 counties. The second pass fixed two problems:
  * **Condo rule.** It treated `n_condo_units > 0` as a condo, but the Twin Cities and Whatcom rolls put 1 on
    every house. It is now `> 1`, which brings in Hennepin, Ramsey and Whatcom; other rolls gained a few rows at most.
  * **City parquets with no county FIPS.** Dallas, Denton, Fort Worth (Tarrant) and New York City are mapped by
    name in `run.py`.

  Labels added per roll: Cuyahoga "1-Family Platted Lot"; Bernalillo "Residential Improved"; New York City
  "One & Two Family", which includes 2-family homes.

  **Still out, with no usable single-family label:**
  * Multnomah: "Rp Residential (A/B/C/W/X)" mixes types.
  * Pueblo: zoning codes, not use.
  * Hartford region: "Unclassified".
  * Orleans: only homesteads are labelled residential.

  Collin has no parquet of its own. Wake is not in the parquet set.
* No sales, so nothing here tests level or uniformity against market. Those come from pilots
  (Rochester, Wake) and from finding sale files per county.
* Hex medians mix lot size with location. A county whose expensive areas have small lots (cores) will
  understate `loc_land_elast`, and one whose expensive areas have large lots will overstate it.
