# Value-basis audit of CivicMapper source parquets

Part of the internal research project *The State of Land Valuation in the USA*.
Status: **first pass, December 2026.** Internal working document.

## Why

Every CivicMapper parquet carries the same canonical columns, `current_full_land_value`
(alias `REALLANDVA`), `improvement_value` (`REALIMPROV`) and `full_market_value` (`TLLDIMPROV`).
Before any cross-jurisdiction comparison of land values we have to know what number each source
actually puts there: full market value, a capped value, a fractional assessed value, something
CivicMapper grossed up, or a CivicMapper estimate.

## Method

1. **Code pass.** Every assessment source in `data/jurisidictions/county_registry.py`, plus legacy-only
   parquets, was traced from raw field to canonical column by reading the ETL code. Four parallel
   readers (Texas, East, Midwest/South, West + international) followed the shared brief in
   [`code-audit/BRIEF.md`](code-audit/BRIEF.md). That produced 93 source records with line references
   ([`code-audit/*.jsonl`](code-audit/), flattened in [`sources.csv`](sources.csv)). Value-basis calls
   that rest on state assessment law rather than code are marked `INFERENCE:` in the evidence field.
2. **Data pass.** All 134 parcel parquets in the `parquets-dev` blob container were read, value,
   area and category columns only, and summarised in [`parquets.csv`](parquets.csv):
   - missing or ≤ $1 land;
   - additivity (land + improvements = total);
   - land above total;
   - land-share distribution;
   - single-family medians (total, land, lot size, land $/sqft, land share);
   - log-log elasticity of land value with respect to lot size (≈0 means priced per lot, ≈1 means per sqft).

   Scripts are in [`scripts/`](scripts/).
3. **Spot checks.** The highest-stakes claims were re-checked by hand: Travis ag land, the Cuyahoga
   field choice, Rochester equalization, and duplicate-merge aggregation. Where the code reading said
   "unknown", the data was used to settle the basis (Tulsa, Cuyahoga).

Not done yet: an outside benchmark (ACS median home value by county). The Census API now requires
a key.

## Headline

| value_basis (code pass) | records |
|---|---|
| market | 63 |
| grossed_up (fractional ÷ statutory ratio) | 7 |
| fractional (not grossed up) | 7 |
| mixed (basis differs by class) | 7 |
| market_capped | 1 |
| taxable | 1 |
| unknown | 7 |

Most sources are usable as market value. A minority need adjustment or exclusion before they can be
compared. The tiers below are for research use and are separate from the map.

### Tier A: market value, usable as is
DC, Montgomery and Prince George's (SDAT, full value), Fairfax, Arlington, Fairfax City, Richmond,
Charlottesville, Harrisonburg (proposed roll), Lynchburg, Newport News, Baltimore, Boston and the
MassGIS towns, Providence, Monongalia, Detroit city, Franklin, Hamilton, Minneapolis, Hennepin,
Ramsey, St. Louis City, Gwinnett, NYC (`run_nyc_market.py` build), the Texas CADs (Collin, Denton,
Dallas, Tarrant, Harris, El Paso, Nueces, San Patricio, Cameron, Potter, Randall, Webb, Ellis), King,
Pierce, Thurston, Clark, Whatcom, Spokane, Multnomah (RMV, not Measure 50 MAV), Denver, Jefferson,
Pueblo, Larimer, Utah, Salt Lake (market fields, not 55% taxable), Tulsa (confirmed by data:
single-family median $205k).

Even in this tier, farm and current-use land is usually not at market (see cross-cutting issues),
and condo land is often a CivicMapper estimate.

### Tier B: market by construction, with a known distortion
| Source | Issue |
|---|---|
| Cook (`chicago`, `chicagometro`) | Grossed up from assessed value at 10/20/25% by class. Incentive classes 6–8 divided by 10% flat, where by inference the level phases up to 15–25%, so they are overstated. Uses Assessor certified values rather than Board of Review values. Triad years 2023–25 are mixed. |
| Wayne outside Detroit, Flint | 2 × SEV. Assumes every local unit is assessed at exactly 50%. |
| Orleans | ÷ 0.10 for everything. Commercial and industrial improvements are at 15% by law, so they come out 1.5× too high. Land is fine except marsh and farm. |
| Somerset, Mercer NJ | Grossed up by county equalization ratio. Class 3B farmland is left at use value, so the basis is mixed. |
| Cuyahoga | Uses `certified_tax_*`, not `gross_certified_*`. The data shows market level (single-family median $135k), not 35% assessed. Abated improvements are probably understated; land is probably fine. |
| Travis (`austin`, `austinmetro`) | **Confirmed in data:** land = homestead + non-homestead land only, leaving out ag and timber market value. Among Agricultural/Rural parcels over 10 acres, 39% have land ≤ $1 and the median is about $1,450/acre. **Fixed in code** (`run_austin.py`, `austin.ipynb`): land now adds `ag_market` + `timber_market`, recovering $8.62B on 4,571 accounts. Checked on the certified 2026 export: land + improvements = market on all 453,783 real-property and mobile-home accounts. **The shipped parquets still need a rebuild.** |
| Bexar (`sanantonio*`) | A 2022 GIS snapshot from a third-party layer, four years older than the rest of Texas. The legacy city build also drops about 44k in-city parcels through an owner-mailing-city filter. |
| Brazos (`bcs`, `brazosvalley`) | Third-party layer, tax year not established in code. |
| Bernalillo | `LANDVALUE`/`IMPTVALUE` basis undocumented. By inference these are full values, but residential is under New Mexico's 3% cap and farm land may be in `AGVALUE`. |
| NYC (market build) | By inference, classes 2 and 4 are valued by the income approach and sit well below sale prices. |
| Connecticut Capitol region | Towns revalue in different years (2021–24). Stacked condo footprints collapsed with `first`. |
| Douglas, Lancaster NE; St. Louis County; St. Joseph IN; Tulsa | Farm land at statutory use or productivity value (NE 75%, MO productive value, IN base rate). |

### Tier C: not comparable without adjustment
| Source | Issue |
|---|---|
| **Los Angeles** (`culvercity`, `lacounty`) | Prop 13 factored base-year values, not market. The repo's own caveat: median single-family land is $11.91/sqft at a 1975–79 base year against $238/sqft at 2020+. Nothing imputes market value. |
| **Allegheny** (`greaterpittsburgh`) | 2012 base-year "fair market" values. Needs the state common-level ratio. |
| **Rochester, Syracuse** (and their county bakes) | Unequalized assessed values. Rochester's own sales check shows assessed value ÷ price of 0.82–0.88. **Fixed in code:** the Monroe and Onondaga registry sources now use the `ny_rps.py` county builds, which equalize with ORPTS's per-parcel `FULL_MARKET_VAL`, and `ny_rps.canonical_frame` now refuses to ship unequalized values unless told to. **Not yet rebuilt:** the NYS tax-parcel service drops connections from this cloud environment, so the rebuild has to run where that host is reachable. City-mode Rochester now uses an **estimated** rate of 0.80 (`EQ_RATES['261400']`), taken from the city's own residential sales around the state's July 1, 2025 full-value date (median assessed value ÷ price 0.79–0.82, n ≈ 1,800 a year, COD 21–24). Rows carry `equalization_source = civicmapper_sales_ratio_2026`. Replace it with the published ORPTS rate when available. Rebuilt locally (59,171 parcels, $13.49B market, $1.04B land), not yet uploaded. Sales against the 2026 roll sit near 1.00 in early 2023, so the roll reflects about 2023 market levels. |
| `nyc-ibx`, pre-October 2026 `nyc-ny` | Fractional assessed values (6% / 45%). Superseded. |

### Tier D: provenance unknown, so exclude until traced
`des-moines-ia`, `bloomingtonnormal-il`, `lexington-mo` (no ETL anywhere in the repo or its history),
`hartford-ct` (standalone legacy file), `vancouver-bc-ca` (on the blob, absent from the repo),
`southbend-in` (shipped schema differs from what `run_southbend.py` produces; use `southbendmetro`),
the non-Tarrant parts of `fortworth` (from the City of Fort Worth's layer, area-scaled), and Lubbock
(StratMap layer; improvements derived as market − land, so a $0 land row puts everything into
improvements).

## Cross-cutting issues that matter for land specifically

1. **Farm, timber and current-use land.** Almost every state keeps some land at use value: TX 1-d-1,
   NE 75%, MO productive value, IN base rate, CO agricultural, WA current use, OR farm/forest, NJ 3B.
   Texas PACS districts add ag *market* value back in; Tarrant, Dallas CAD, Collin and Harris rebuild
   land as market − improvements where land is $0 (`tx_pipeline.py:50-51`); elsewhere nothing is done.
   **Research rule: exclude agricultural/rural parcels from land-value comparisons until each source has
   a verified market-basis flag.**
2. **Condo land.** Handled at least four ways:
   - imputed by CivicMapper: Boston/MassGIS (k-nearest-neighbour $/sqft, capped at 70% of the lot
     total), St. Paul/Ramsey, St. Louis City, Lincoln;
   - left at the assessor's $0: Providence, Allegheny, Connecticut, Jefferson CO (about 5,200 parcels,
     marked in `land_value_basis`);
   - summed onto footprints: Texas;
   - copied from an older file: Gwinnett.

   The assessor's figure survives in `assessor_land_value` where we imputed. **Research rule: run land
   tests on the assessor's land value and drop condo footprints unless the test is about condos.**
3. **Duplicate-id merges that sum values.** Denver (`NUMS_CONCAT`, every numeric column,
   `run_denver.py:123`), Albuquerque (UPC), Portland (`parcel_id`) and Rockville (legacy) sum on
   collapse; Pueblo documents the bug and uses `first`. Whether this inflates values depends on whether
   the duplicates are copies or genuine splits. **Not yet verified against raw data.**
4. **Vintages.** Most sources are 2026. Exceptions: Bexar 2022, Allegheny 2012 base year, Connecticut
   2021–24, Cook triads 2023–25, Hennepin outside Minneapolis 2025, Flint 2025, Lincoln land 2025,
   Providence 2025, NJ 2025, Greater Boston FY2025–27, and Maryland triennial groups.
5. **Exempt property.** Most ETLs drop exempt parcels. Newport News and City of Fairfax drop only
   government or category-exempt parcels; `nyc-ibx` keeps all of them; legacy Morgantown kept about
   $2.6B of WVU property. Land tests should use a consistent "taxable private" universe.

## What the parquets carry for later phases

From the schemas of all 134 files:
- **Market area or neighborhood codes:** 15 files (`neighborhood`, `Nhood`, `subdivision`…). Nearly
  every source's raw data has them; the ETLs drop them.
- **Building characteristics:** year built in 7 files, building sqft in 3. Quality and condition: none.
- **Sales:** one file has a sales field. The City of Rochester's open-data parcel layer, already used by
  `run_rochester.py`, publishes `SALE_PRICE`, `SALE_DATE`, a `VALID` flag, `LOT_FRONTAGE` and `LOT_DEPTH`
  per parcel, so Rochester is a ready-made Phase 4 candidate. No Texas source has prices; Texas is a non-disclosure state,
  so that is expected.
- **Land detail:** front feet / depth in one file; no land-unit or schedule codes anywhere.

So the horizontal uniformity study (HUS) can run now only on the neutral H3 grid. The assessor
market-area HUS, the improvement HUS and every sales-based test need the ETLs to keep fields they
currently drop, or a separate research extract from the raw sources. Raw files are already archived
in the `civicmapper-raw-sources` container.

## Data anomalies found along the way

| File | Anomaly |
|---|---|
| `southbend-in` | 98% of rows fail land + improvements = total (legacy schema; see Tier D) |
| `portland-or`, `portlandmetro-or` | 17–18% of rows have land ≤ $1 |
| `vancouver-wa`, `clarkcountywa-wa` | 10–12% land ≤ $1 |
| `bellinghammetro-wa` | 10% fail additivity; 5% have land > total |
| `spokanemetro-wa` | 5% fail additivity; 5% have land > total |
| `syracuse-ny` | Single-family median lot is 701 sqft, against 5,759 in `syracusemetro`: an area-unit bug in the legacy file |
| `oslo-oslo-no` | 16% missing land (total value only, as designed) |
| `hartfordregion-ct` | Every parcel's category is "Unclassified" |
| `cleveland*`, `neworleans*`, `portland*`, `pueblo*`, `albuquerquemetro` | Assessor category labels never mapped to the canonical set ("1-Family Platted Lot", "Rp Residential (B)", "R-2"…) |

## Early land-value signals (hypotheses, not findings)

From single-family parcels on Tier A/B sources. These are the kind of patterns Phase 4 will test
properly.
- **Land value insensitive to lot size, consistent with per-lot pricing:** elasticity ≈ 0 in
  Gwinnett/Duluth (−0.00 to 0.05), Richmond (0.04), Greater Boston (0.06), Puget Sound (0.07), DC region
  (0.11).
- **Elasticity ≥ 0.85, consistent with per-sqft pricing or allocation:** Detroit (1.15), St. Louis
  (1.20), Laredo (1.01), Flint (0.93), Minneapolis (0.93), Omaha (0.86).
- **Very low single-family land shares, worth a look:** Detroit 3.7%, Rochester 6.8%, Amarillo 7.2%,
  Fort Collins 9.0%, Omaha 10%, Lubbock 11%.
- **High land shares:** Seattle 57%, LA 62% (inflated by Prop 13 improvements), Princeton 57%, DC 51%.

## Recommended next steps

1. Fix or flag the confirmed distortions before analysis. Travis ag land and Rochester/Syracuse
   equalization are fixed in code (December 2026) but still need rebuilds: run `build_county.py 48453`,
   then rebake `austinmetro` and rebuild the legacy `austin` city. Run `build_county.py 36055` and `36067`
   from a machine that can reach `gisservices.its.ny.gov`, then rebake `rochestermetro` and `syracusemetro`.
   Still open: the Cook incentive-class divisors, Orleans commercial improvements, and the Cuyahoga
   `gross_certified_*` fields.
2. Verify the four sum-on-merge ETLs against raw data.
3. Trace or retire the Tier D files.
4. Add a `value_basis` attribute to `Source` in `county_registry.py`, using this audit's vocabulary,
   so the basis travels with the data and the research code can filter on it.
5. Build a research extract that keeps market-area, building and sale fields from the raw archives,
   instead of widening the map parquets.
6. Get a Census API key for the outside benchmark, comparing median single-family total value with
   ACS county median home value, to catch basis errors the code reading missed.

## Files

| File | Contents |
|---|---|
| `sources.csv` | One row per assessment source: basis, raw fields, transforms, available fields |
| `parquets.csv` | One row per parcel parquet: data-quality and land-share signatures |
| `code-audit/*.jsonl` | Full code-pass records with line references |
| `code-audit/BRIEF.md` | The brief given to the code readers |
| `scripts/` | Data-pass scripts. They read the blob through the session proxy and expect a container listing (`list.xml`) and `audit/` working directory as in the original run; adapt paths to re-run. |
