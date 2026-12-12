# Land valuation test suite

The tests from *Mass Appraisal for the Masses* (MAftM) and the IAAO Standard on Ratio
Studies, shared by every pilot under `../pilots/`. A pilot's `scripts/analyze.py` is an
adapter: it turns the county's roll and sales into two standard frames, calls `core.run()`,
then runs any tests that only that county's data allows.

| file | what |
|---|---|
| `core.py` | the suite: `run(parcels, sales, cfg, out)` writes `out/tables/*.csv` and returns the results dict and intermediate frames |
| `ors.py` | VEI and the neighbourhood price-level study, as IAAO's September 2025 exposure draft specifies (`method="iaao_ed1"`) and exactly as openratiostudy.com computes them (`method="site"`) |
| `test_ors.py`, `iaao_ed1_table1.csv` | checks `ors.py` against the exposure draft's worked example (Table 1 → Table 4) |

## Standard frames

The `core.py` docstring is the full specification. In short:

- **parcels**: one row per parcel. Columns:
  - `pid`, `grp` (use group);
  - `L`, `I`, `T` (assessed land, improvement, total);
  - `lot_sqft`, `zone`, `lat`, `lon`, `h7`, `h8`, `h9` (H3 cells);
  - `sqft`, `yr_built`, and the building descriptors named in `cfg["phys"]`;
  - optionally `front` and `depth`.
- **sales**: one row per trusted sale. Columns: `pid`, `sale_date`, `price`, `new_bldg`,
  and any boolean filter columns named in `cfg["sale_filters"]`.

## Tests run for every pilot

| family | tests | tables |
|---|---|---|
| Level and uniformity | ratio studies (12 months unadjusted, trimmed and untrimmed; 24 months time-adjusted, trimmed) with median CI, COD, PRD, PRB; quarterly trend; vacant-land ratio study | `ratio_study`, `ratio_by_quarter`, `vacant_land_ratio_study`, `sales_funnel` |
| Vertical equity | price and AV deciles; level by H3 r8 hex; neighbourhood stratum study (hexes ranked by median price); VEI and neighbourhood price-level VEI (IAAO ED1 and openratiostudy.com, untrimmed and trimmed); per-sale ratio points for a map | `vertical_equity_deciles`, `ratio_by_h3r8`, `vertical_equity_neighbourhood_strata`, `vei_summary`, `vei_strata`, `sales_ratio_points` |
| Horizontal uniformity (MAftM HUS) | land $/sqft clusters (location and site only); improvement $/sqft clusters, physical only and with location; total $/sqft clusters; location effect inside improvement values | `hus_*`, `improvement_location_effect_h3r8` |
| Land | land unit elasticities (frontage, depth, area); land independence from the building; land-share stratum study and b_L/b_I; no-intercept price ~ L + I by H3 r7 area | `land_independence`, `land_share_strata`, `land_regression_by_h3r7`, `land_psf_by_h3r9` |

Run the VEI check with `(cd research/land-valuation/suite && python test_ors.py)`.

## Adding a county

1. Write `pilots/<county>/scripts/fetch.py` and `prep.py` to produce the two frames.
   - Keep owner and mailing fields out.
   - Use the county's own validated-sales file where one exists.
   - Set `new_bldg` for any sale whose roll record no longer describes what sold.
2. In `analyze.py`, set the config:
   - `val_date`: the time-adjustment reference;
   - `res_groups`;
   - `land_groups`: leave out condos and any other group valued with no land;
   - `phys` and `total_phys`;
   - the bin edges.

   Then call `core.run()`.
3. Add county-specific tests after the call, using `ctx` (frames) and `R` (results).
   Examples are Rochester's sales-chasing factor test and Wake's in-sample and roll-vintage
   studies.
