# Legacy → county-bake migration audit, and release checklist

Snapshot of `develop` on 2026-12-09. See `docs/county-primitive.md` for the model.

## Where things stand

| | Count |
|---|---|
| City configs (`viz/src/cities/*.json`) | 132: 71 legacy + 61 views (`v-*`) over 3 bakes (`dfw`, `greaterhouston`, `dcmetro`) |
| + `greaterpittsburgh` (merged after the snapshot) | 10 more views |
| Legacy cities live on prod (main) | 50 |
| Legacy cities develop would add to prod | 20 (see the release checklist) |
| Legacy cities dev/local only | `neworleans` (stage dev), `dmv`, `harris` (devOnly) |
| Views on prod | 0: every view is `stage: dev` |

## Migration groups (71 legacy cities)

| Group | Cities | Work |
|---|---|---|
| **A. Covered by a bake** (15) | dallas, arlington, denton, fortworth, frisco, garland, grandprairie, irving, mckinney, plano (`dfw`); houston, harris (`greaterhouston`); washington, dmv, rockville (`dcmetro`) | promote the bake, drop `stage: dev` on the views, retire the legacy config |
| **B. Texas** (9) | amarillo (Potter + Randall), austin (Travis + Williamson + Hays), bcs (Brazos), brownsville (Cameron), corpuschristi (Nueces), elpaso, laredo (Webb), lubbock, sanantonio (Bexar) | register counties on the tx_pipeline path |
| **C. City = county-equivalent** (9) | baltimore, denver, stlouis, neworleans, richmond, charlottesville, harrisonburg, lynchburg, newportnews | wrap the city script as a finished-frame source (as `run_dc.build`) |
| **D. City inside one county** (29) | albuquerque, bellingham, chicago, cincinnati, cleveland, columbus, culvercity, detroit, duluth, flint, fortcollins, lakewood, lincoln, minneapolis, morgantown, olympia, omaha, portland, provo, pueblo, rochester, seattle, southbend, spokane, stpaul, syracuse, tacoma, tulsa, vancouver | per county: is the source county-wide or city-only? City-only sources leave the rest of the county empty (regions show partly loaded) |
| **E. Town/township states** (5) | boston (MA), hartfordmetro (CT, planning regions), somerset + princeton (NJ), providence (RI) | extend `JURISDICTION_FROM_COUSUB` (PA done) |
| **F. NYC** (2) | nyc, ibx | one 5-county bake; ibx becomes a view |
| **G. Non-US** (2) | copenhagen, tallinn | region tagging reads TIGER only; needs a non-US region source |

No `run_*.py` on develop for bellingham, cincinnati, morgantown, rochester, southbend, spokane,
syracuse, princeton (built in `run_somerset.py`), ibx (`run_nyc_market.py`). `run_stockholm.py` has
no frontend config.

## Release checklist: develop → main

`main` deploys on push (frontend and API). To release, merge a develop → main PR. Before that:

1. **Shared history** (once): develop must contain main's history, or GitHub cannot open the PR.
   Done by a `-s ours` merge of main into develop (no file changes).
2. **Prod data for new cities.** Every config that prod would list needs its blobs in
   `parquets-prod`. Run *Promote City To Prod* once with `overwrite: false` and:
   `amarillo, arlington, brownsville, corpuschristi, denton, elpaso, flint, fortworth, frisco,
   garland, grandprairie, irving, lakewood, laredo, lubbock, mckinney, minneapolis, plano,
   richmond, tacoma`
   (`overwrite: false` cannot touch a live city.)
3. **Newer data for live cities, at release time.** These have newer dev blobs than prod; their
   develop configs (version strings, notes) describe the dev data. Promote them with
   `overwrite: true` right before or after the merge, not earlier, since it changes the live site:
   `austin, baltimore, dallas, pueblo, stpaul`
4. **Re-check** with the snippet below (lists configs whose blobs are missing in prod or differ
   from dev), then open/merge the develop → main PR.
5. **API**: Express 4 → 5 and a dev-only labels route (off in prod: `NODE_ENV=production` in the
   Dockerfile, loopback-only besides). `cd api && npm test` passes (19/19).

```bash
# blobs per prod-listed config: missing in prod, or different from dev (needs the blob token or public list access)
python scripts/prod_data_check.py   # TODO if this becomes routine; today it is the audit snippet in the 2026-12-09 session
```
