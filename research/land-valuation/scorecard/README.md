# Phase 4: best and worst practices, a first scorecard

This joins the project's three evidence bases, judged against MAftM and the IAAO standards:

| layer | what it says | where |
|---|---|---|
| **Law** (Phase 2) | what each state requires: revaluation cycle, value caps, sales disclosure, ratio standards, separate land value | `state_law_coding.csv`, coded from `../law-matrix/state_law_matrix.csv` |
| **Roll practice** (Phase 3, sales-free) | how each roll's land values are built | `../sweep/`: 66 counties and 158 assessing units |
| **Accuracy** (Phase 3, sales-based) | whether values match the market | the Rochester, Wake and King pilots (`pilot_results.csv`) |
| **Value basis** | whether the CivicMapper values are comparable at all | `../value-basis-audit/` tiers |

`build.py` writes:
- `scorecard_counties.csv`: one row per county, with roll signals and that state's law;
- `scorecard_units.csv`: one row per assessing city or town, for MI, NJ, MA, RI and Hennepin County, MN;
- `law_vs_practice.csv`.

**This is a research draft for internal use.** The roll signals show how a land roll is built, not
whether it is accurate. Only the two pilots test values against sales. The law coding inherits the
matrix's evidence tags, and many cells are [U] (unverified) or [gap]. Naming a jurisdiction as a
"worst practice" outside the Center needs its sales tested, and the assessor asked, first.

## How the roll signals are scored

Single-family parcels only (rules in `../sweep/README.md`).

| signal | rule | MAftM reading |
|---|---|---|
| **location** | elasticity of hex median land value to hex median total value: ≥ 1.10 *land carries location*; 0.90–1.10 *neutral*; < 0.90 *location in buildings*. Scored only with ≥ 20 hexes and enough place-to-place variation (s.d. of log hex value ≥ 0.25). | Location belongs in land. Calibrated on the pilots, where building data separate location from structure: Rochester 0.57 (61% of improvement variation is location) and Wake 0.89 (12%). King scores 1.14 with 24%: a high land elasticity does not mean buildings are free of location. |
| **land rates** | median within-cell COD of land $/sqft: < 2 *flat rate table*; 2–10 *within norms*; > 10 *dispersed* | A flat table passes the uniformity test by construction and says nothing about accuracy. |
| **lot pricing** | within-hex elasticity of land value to lot area: < 0.15 *flat per lot*; 0.15–0.75 *declining rate per sqft*; > 0.75 *close to flat per sqft* | MAftM expects a declining rate per sqft. |
| **formula split** | > 5% of parcels at one land/total ratio | One ratio applied to everyone. |

In states where towns assess (MI, NJ, MA, RI, CT) and in Hennepin County, a county pools several
assessors, so its location signal is replaced by *mixed assessors (see units)*. Wayne County's
1.85 shows why. Detroit's single-family land is 3.7% of value and the suburbs' 22.7%. Within
Detroit the elasticity is 1.06, and outside it 1.32; the county figure mostly measures the gap
between assessors.

## Results

### Counties (59 tier A/B and NYC; `scorecard_counties.csv`)

| location signal | counties |
|---|---:|
| land carries location | 19 |
| neutral | 17 |
| location in buildings | 15 |
| mixed assessors (scored by unit) | 7 |
| not measurable | 1 |

- **Land carries location:** Denver, Larimer, Ramsey, St. Louis County, Tulsa, Douglas NE,
  Providence, St. Joseph IN, Hamilton and Franklin OH, Baltimore city, Dallas, Travis, Nueces, Salt
  Lake, Fairfax, King, Thurston, Monongalia.
- **Location in buildings:** 8 of the 15 are Texas appraisal districts: Cameron, Denton, Webb,
  Randall, Bexar, El Paso, Brazos and Potter. The others are Clark WA, Arlington,
  Prince George's, St. Louis city, Spokane, Jefferson CO and Charlottesville.
- **Flat land rate tables:** Cook (Chicago), Nueces, Webb and Cameron. Detroit city is the same at the unit level.
- **Flat per-lot land:** Gwinnett, Prince George's, Larimer and Somerset. **Close to flat per sqft:**
  Denver, Cook, Webb and Genesee.
- **No county applies one land/total ratio to everyone.** The only case is Los Angeles, a Prop 13 artefact.

### Assessing units (`scorecard_units.csv`)

Of 158 cities and towns, 54 have enough sales areas and spread to score.

- **Massachusetts towns put within-town location in buildings.** 11 of 14 scorable towns fall below
  0.90: Canton 0.24, Walpole 0.45, Wellesley 0.60, Dedham, Milton, Weston and Newton 0.62–0.73.
  Brookline, Boston (1.01) and Cohasset are neutral. The counties looked fine only because land differs
  *between* towns. Within-town spread is small, so part of this is house quality that
  properly belongs in buildings. Still, even the high-spread towns (Newton, Westwood, Cambridge) stay
  below 0.85.
- **Hennepin's cities split.** Minneapolis (1.64), St. Louis Park, Golden Valley and the
  lake towns put location in land. Medina, Dayton and Eden Prairie do not. One county, different
  assessors, different practice.
- **New Jersey:** 6 of 10 scorable towns put location in buildings.
- **Michigan:** of 15 scorable units, 4 carry location in land, 4 put it in buildings and 7 are neutral. Dearborn
  carries it in land (1.27); Livonia does not (0.85).

### Law against practice (`law_vs_practice.csv`)

| group | counties | share with location in buildings | share with flat rate tables |
|---|---:|---:|---:|
| Texas | 13 | 62% | 23% |
| all other states | 46 | 18% | 2% |
| states with numeric ratio standards (IN, MA, MN, MO, NE, NJ, UT) | 14 | 12% | 0% |
| states where a standard exists but no number was found | 21 | 45% | 19% |

Almost every legal split reduces to **Texas against the rest**. Texas holds 13 of the 18
non-disclosure counties, 13 of the 18 with homestead caps, and all the "1–3 year" cycles. So this
sample cannot tell whether non-disclosure, caps or appraisal-district practice drives the Texas
pattern. Non-disclosure is the obvious hypothesis: without sale prices, appraisers lean on cost
tables, and cost tables put value in buildings. It needs a sales-based Texas test. MLS data,
or a district's own ratio study under a data agreement, are the only routes.

## Best and worst practices so far

Each item lists its evidence, with the strongest first.

**Worst**
1. **Sales chasing, twice, unseen by oversight.** *Rochester, pilot-confirmed.* In 2017–2019, 53% of the
   state-usable sales in the earlier reassessment's window carry an assessed value equal to their price.
   In 2021–2023, 43% carry their price trended to the valuation date. The 2024 roll scores a COD of 4.3
   on its own calibration sales and 18 on the next year's. New York's oversight logged both as a
   "Review of Reassessment" and published no COD.
2. **No market link at all.** Pennsylvania has no reassessment mandate (Allegheny is on 2012 base-year
   values). California's Prop 13 bases values on acquisition. Both are tier C here: the rolls cannot be read
   as market value.
3. **Location assigned to buildings.** This is pilot-confirmed in Rochester: 61% of within-cell improvement
   variation is location. In the 2024 reassessment buildings got 103% of the increase, where costs
   justify about half. The roll signal shows the same in 15 counties (8 in Texas) and most
   scorable Massachusetts and New Jersey towns.
4. **Uniformity by fiat.** Flat land rate tables in Cook, Detroit and three Texas border and coastal districts.
5. **Idle land under-assessed.** Wake's vacant lots sell at 0.74 of value, against 0.97 for homes.
6. **Oversight without numbers.** New York's equity reports list the largest upstate city with no COD or PRD.
   State ratio rules exist but carry no number in 6 of the sweep's states (see the matrix).

**Best**
1. **Wake County** (pilot): out-of-sample level 0.97 and COD 7.1, no chasing, and a land/building split that
   matches the market (b_L/b_I = 1.005). It also publishes the pre-reappraisal rolls, so anyone can test it.
   Its weak points are MAftM's own: regressive by neighbourhood two years after the valuation date, and vacant land.
2. **King County** (pilot): annual values whose level (0.88–0.94) and COD (7–9 in-sample, 9–11 out of sample)
   hold every year from 2016 to 2026, no copying of prices, a land/building split that matches the market at each
   date, and a published value history that makes all of it testable. Its weak point is MAftM's: building values act as
   the residual. They carry location (24% of within-cell variation) and the market cycle: on the same houses they rose
   89% against 55–57% for construction costs over 2015–2026. Sold houses also get a value change of their own about
   twice as often as unsold look-alikes (small; an upper bound on chasing).
3. **Land that carries location** (roll signal; sales test pending): Minneapolis, Denver, Ramsey, St. Louis
   County, Larimer, Tulsa. King's pilot is a warning about this signal: it reads the cross-section, and King passes
   there while failing on dynamics.
4. **Binding numeric ratio standards** (IN, MA, MN, MO, NE, NJ, UT) go with fewer "location in buildings" rolls
   (12% against 45%). That is an association in a small, Texas-confounded sample.
5. **Transparency that makes auditing possible:** New York's RP-5217 Sales Web and published rolls; Wake's
   historical rolls; King's full value history and sale warning codes. The Rochester findings exist only because the state publishes both. Disclosure of sale prices and
   archived rolls belong on the best-practice list in their own right.

## What would firm this up

| step | why |
|---|---|
| A sales-based pilot in a second "land carries location" county (Minneapolis/Hennepin or Denver) | King passed the cross-section and failed on dynamics; one county is not a pattern |
| Add the year-on-year land/building test to the roll sweep where value histories exist | the roll-only signal cannot see a building that carries the market cycle |
| A Texas test with sale prices | separates non-disclosure from appraisal-district practice |
| A Massachusetts town pilot (state-published sales exist) | tests the within-town finding with building controls |
| Verify the [U]/[gap] law cells for the sweep's 25 states | the law side is the weakest layer |
| Ask Rochester and ORPTS how sale prices entered the 2019 and 2024 values | before anything goes outside the Center |

## Reproduce

```bash
python -I ../sweep/reduce.py <audit/schemas.json> <workdir>     # read-only reads of parquets-dev
python -I ../sweep/run.py <workdir> ../sweep/tables/counties.csv  # also writes assessing_units.csv
python -I build.py
```
