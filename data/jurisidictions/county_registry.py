"""County registry: the county is CivicMapper's data primitive.

Three layers, each with one job:

  COUNTY  (geography)  one parquet per county or county-equivalent, keyed by 5-digit FIPS,
                       covering exactly the Census county polygon. Outside the US the unit is
                       the country's local government, keyed "<iso3166-1>-<local id>"
                       ("no-0301" = Oslo kommune; regions_intl.py). Every parcel is tagged with
                       every region it falls in (region_tagging.py). Built by build_county.py.
  SOURCE  (assessment) the assessment dataset(s) that fill a county. Usually one (the county
                       appraisal district / assessor). When a city assesses itself, the county
                       lists a second source with `covers` = that city's place GEOID; build_county
                       gives each source only its own assessment area and checks for gaps/overlap.
  BAKE    (serving)    a set of counties concatenated into ONE PMTiles archive (bake_cluster.py).
                       Rule of thumb: each county belongs to exactly one bake, so nothing is
                       stored twice; a bake is roughly a metro. Views pick a bake + a focus.

Views (cities, counties, districts) are NOT here: they are frontend configs in
viz/src/cities/*.json with `bake` + `focus` and cost nothing to add. See docs/county-primitive.md.

Keep this module import-light (no geopandas, no source modules at import time) so tooling that
only needs the registry (bake_cluster, compare_view_to_legacy) stays fast.
"""
from __future__ import annotations

import re
import unicodedata
from pathlib import Path
from dataclasses import dataclass, field
from typing import Callable

STATE_FIPS = {"tx": "48", "dc": "11", "md": "24", "va": "51", "pa": "42", "co": "08", "mo": "29",
              "la": "22", "ga": "13"}  # extend as counties in new states are added
STATE_ABBR = {v: k for k, v in STATE_FIPS.items()}


@dataclass(frozen=True)
class Source:
    """One assessment dataset feeding a county.

    Two kinds:
      * Texas-style: `rows(boundary, data_dir)` returns tx_pipeline's (raw, off_roll, coded,
        exempt_fn) for the parcels around `boundary`; every row must carry a COUNTYNAME that is
        unique to this source (tx_pipeline dispatches exemptions + links on it). `link(acct)`
        builds the assessor URL.
      * Finished: `frame(data_dir)` returns canonical parcels already valued, categorised and
        stripped of exempt property (a city/state adapter such as run_dc.build or a run_dmv
        adapter). build_county skips tx_pipeline for these and only clips and tags them.
    """
    key: str                     # COUNTYNAME the rows carry, e.g. "Collin"
    label: str                   # human credit, e.g. "Collin CAD"
    year: int                    # valuation year shown in the UI ("values from ...")
    rows: Callable | None = None
    link: Callable[[str], str] | None = None
    frame: Callable | None = None
    covers: str | None = None    # None = the whole county (minus other sources' `covers`);
                                 # else a TIGER place GEOID this source alone assesses
    # Manually downloaded inputs, fetched from the private raw-sources container when missing
    # (raw_sources.py): {local filename the row module reads: blob name as published}, stored
    # locally under data/jurisidictions/data/<raw_dir>/.
    raw_dir: str = ""
    raw_files: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class County:
    fips: str                    # 5-digit state+county FIPS, e.g. "48085"; non-US "no-0301"
    name: str                    # "Collin"
    state: str                   # two-letter, lower-case (non-US: the ISO 3166-2 subdivision, "03")
    sources: tuple[Source, ...]
    view: str                    # frontend view key for this county (viz/src/cities/<view>.json)
    public_names: tuple[str, ...] = ()   # extra public-owner keywords (tx_common has the generic ones)
    country: str = "us"          # ISO 3166-1 alpha-2, lower-case
    # Local region layers beyond the Census ones (council districts, neighborhoods...):
    # (field, group label, repo-relative GeoJSON with a `name` property). Tagged by build_county;
    # a bake carries a field only if it lists it in Bake.local_fields.
    local_layers: tuple[tuple[str, str, str], ...] = ()
    # Display name when "<name> County" is wrong: "District of Columbia", "Fairfax (city)".
    full_name: str = ""
    # tx_pipeline: hide fee-simple strips under this size that carry a lot-size value. Raise it
    # for sources with no appraiser acreage (StratMap Lubbock: 2,500).
    strip_max_sqft: float = 1000.0

    @property
    def region_code(self) -> str:
        """ISO 3166-2 subdivision code, lower-case ("us-tx"). Top-level key for anything stored
        per county outside the repo, so non-US units slot in the same way ("ee-37", "dk-84")."""
        return f"{self.country}-{self.state}"

    @property
    def raw_prefix(self) -> str:
        """Where this county's raw source files live in the private `civicmapper-raw-sources`
        Azure container: <iso3166-1>/<iso3166-2>/<local unit id>-<name>/, then one folder per tax
        year. The country level keeps the top of the container short and browsable."""
        return f"{self.country}/{self.region_code}/{self.local_id}-{self.name.lower().replace(' ', '')}/"

    @property
    def local_id(self) -> str:
        """The unit's own id without the country prefix: "48085", "0301"."""
        return self.fips.split("-", 1)[1] if "-" in self.fips else self.fips

    @property
    def slug(self) -> str:
        # Transliterate before stripping (København -> koebenhavn), not drop letters.
        name = self.label.lower().translate(str.maketrans({"æ": "ae", "ø": "oe", "å": "aa"}))
        name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
        return f"{re.sub(r'[^a-z]', '', name)}-{self.state}"

    @property
    def label(self) -> str:
        if self.full_name:
            return self.full_name
        # Outside the US the unit is named as it is ("Oslo"), not "<name> County".
        return f"{self.name} County" if self.country == "us" else self.name


@dataclass(frozen=True)
class Bake:
    key: str                     # PMTiles stem: <key>-<state>-parcels.pmtiles
    state: str
    counties: tuple[str, ...]    # FIPS codes
    label: str
    region_fields: tuple[str, ...] = field(default=(
        "county", "jurisdiction", "congressional_district", "state_senate", "state_house",
        "school_district"))
    local_fields: tuple[str, ...] = ()   # County.local_layers fields this bake carries
    # Hex ladder for the tiles (parquet_to_pmtiles.py): "county" = screen-sized hexes (default;
    # keeps z9-z12 tiles light across whole counties), "city" = the finer city ladder. With
    # "city", hex_fine_cap raises H3_FINE_CAP_PARCELS so a bake over 1M parcels keeps r11.
    hex_ladder: str = "county"
    hex_fine_cap: int | None = None
    # Display-only override of the default ("Auto") hex size: H3 resolution -> [minzoom, maxzoom]
    # tile zooms where the viewer draws that resolution from the Detail (hexplus) archive instead
    # of the baked parcels_low pyramid. Needs --hex-plus. No re-bake: bake_cluster.py copies it into
    # viz/src/bakes/<key>.json, and the tiles are unchanged (the finer hexes stay one Detail pick away).
    # Split the Detail archive per resolution first, or the override downloads every resolution
    # in each tile: tile-join --layer=hex_r<res> -o <stem>-hexplus-r<res>.pmtiles <stem>-hexplus.pmtiles
    # for each resolution, then list them as "files" in <stem>-hexplus.json (see hexSize.ts).
    auto_hex_bands: dict[int, tuple[int, int]] | None = None
    # Frozen: an earlier bake whose published files (blobs, src/bakes/<key>.json) must stay as
    # they are, superseded by a bigger bake. bake_cluster.py refuses to re-bake it, and it is
    # skipped by bake_for_county() and the county index, so its counties can join the new bake.
    frozen: bool = False
    # Outside the US: the counties' country, and whether its value is TOTAL property value only
    # (no land/building split; the views then say "value", never "land value"). Both reach the
    # views through viz/src/bakes/<key>.json (COUNTRY_DISPLAY adds currency + units).
    country: str = "us"
    combined_value_only: bool = False


# Display defaults a non-US bake hands its views (cities.ts normalizeView).
COUNTRY_DISPLAY = {
    "ca": {"displayRegion": "Canada", "currencySymbol": "C$", "unitSystem": "metric"},
    "no": {"displayRegion": "Norway", "currencySymbol": "kr ", "unitSystem": "metric"},
    "dk": {"displayRegion": "Denmark", "currencySymbol": "kr. ", "unitSystem": "metric"},
    "ee": {"displayRegion": "Estonia", "currencySymbol": "€", "unitSystem": "metric"},
}


# ── Texas sources (lazy: the CAD modules pull in geopandas + network helpers) ────────────────

def _collin_rows(boundary, data_dir):
    from collin_county import ccad_rows
    # city_code only feeds a cross-check log line in city builds; a county build has none.
    return ccad_rows(boundary, data_dir, city_code="")


def _collin_link(acct: str) -> str:
    from collin_county import ccad_link
    return ccad_link(acct)


def _denton_rows(boundary, data_dir):
    from denton_county import denton_rows
    return denton_rows(boundary, data_dir, city="dentoncounty", state="tx", city_entity="")


def _denton_link(acct: str) -> str:
    from denton_county import denton_link
    return denton_link(acct)


def _dallas_rows(boundary, data_dir):
    from dcad_county import dcad_rows
    # city_juris only feeds a cross-check log line in city builds; a county build has none.
    return dcad_rows(boundary, data_dir, city_juris="")


def _dallas_link(acct: str) -> str:
    from dcad_county import dcad_link
    return dcad_link(acct)


def _tarrant_rows(boundary, data_dir):
    import tad_city as tc
    cfg = tc.TadCity(city="tarrantcounty", state="tx", load_boundary=lambda d: boundary,
                     city_codes={}, counties=("Tarrant",))
    return tc.tad_rows(cfg, boundary, data_dir)


def _tarrant_link(acct: str) -> str:
    from tad_city import tad_link
    return tad_link(acct)


def _harris_rows(boundary, data_dir):
    from harris_county import hcad_rows
    return hcad_rows(boundary, data_dir)


def _harris_link(acct: str) -> str:
    from harris_county import hcad_link
    return hcad_link(acct)


def _pacs_rows(city_module, county: str | None = None):
    """A PACS city's district (pacs_city.PacsCity CONFIG in run_<city>.py) for a whole county:
    the same certified-roll + GIS join as the city build, with the county outline as the
    boundary. `county` picks one of CONFIG.extra_counties (e.g. San Patricio for Corpus
    Christi); default is the city's home district."""
    def f(boundary, data_dir):
        import importlib
        import pacs_city as pc
        cfg = importlib.import_module(city_module).CONFIG
        stem = f"{cfg.city}-{cfg.state}"
        # The export lives where the city build reads it (data/<city>/, where raw_sources puts a
        # manual download: Source.raw_dir = the city key), else in the county folder.
        src_dir = Path(__file__).resolve().parent / "data" / cfg.city
        if county is None:
            c = pc.PacsCounty(cfg.county, cfg.gis_layer, f"{stem}-certified-export.zip",
                              cfg.city_entity, cfg.link, cfg.gis_values)
            tag, prefix = "", None
            export_url = cfg.export_url if cfg.export_url.endswith(".zip") else None
            gis_url = cfg.gis_url
        else:
            c = next(x for x in cfg.extra_counties if x.county == county)
            tag, prefix = "-" + county.lower().replace(" ", ""), county.upper().replace(" ", "")
            export_url = gis_url = None
        roll_dir = src_dir if (src_dir / c.export_file).exists() else data_dir
        raw, off, coded = pc._county_rows(
            cfg, c, boundary, data_dir, gcache=data_dir / f"{stem}{tag}-county-geometry.parquet",
            export_zip=roll_dir / c.export_file,
            roll_cache=roll_dir / f"{stem}{tag}-roll-{cfg.expected_year}.parquet",
            export_url=export_url, gis_url=gis_url, prefix=prefix)
        return raw, off, coded, (lambda p: p["roll_exempt"].fillna(False).astype(bool))
    return f


def _pacs_link(city_module, county: str | None = None):
    def f(acct):
        import importlib
        cfg = importlib.import_module(city_module).CONFIG
        if county is None:
            return cfg.link(acct)
        return next(x for x in cfg.extra_counties if x.county == county).link(acct)
    return f


def _prad_rows(county):
    def f(boundary, data_dir):
        from prad_county import prad_rows
        # city_entity only feeds a cross-check log line in city builds; a county build has none.
        return prad_rows(boundary, data_dir, county=county, city=f"{county.lower()}county",
                         state="tx", city_entity="")
    return f


def _prad_link(acct):
    from prad_county import prad_link
    return prad_link(acct)


def _webb_rows(boundary, data_dir):
    from webb_county import webb_rows
    # city_entity only feeds a cross-check log line in city builds; a county build has none.
    return webb_rows(boundary, data_dir, city="webbcounty", state="tx", city_entity="")


def _webb_link(acct):
    from webb_county import webb_link
    return webb_link(acct)


def _lubbock_rows(boundary, data_dir):
    import run_lubbock
    return run_lubbock.rows(boundary, data_dir)


def _lubbock_link(acct):
    import run_lubbock
    return run_lubbock.lubbock_link(acct)


# ── DC region (finished frames: each adapter values, categorises and drops exempt itself) ──────

def _dc_frame(data_dir):
    import run_dc
    return run_dc.build()


def _dmv_frame(key):
    def f(data_dir):
        import run_dmv
        return run_dmv.ADAPTERS[key](False)  # cached raw pulls under data/dmv/raw/
    return f


# ── Legacy city parquets as county sources ───────────────────────────────────────────────────────
# A legacy city's canonical parquet (run_<city>.py output, exempt already dropped, EPSG:4326) is a
# finished frame. Where the city IS the county (independent cities, consolidated city-counties) it
# covers the county exactly. legacy_frames.py reads it (local cache, else parquets-dev), fills
# land_area_acres and collapses stacked condo rows; rebuild the data with run_<city>.py.

def _legacy_frame(city_key, slim=False):
    def f(data_dir):
        import legacy_frames
        g = legacy_frames.build(city_key)
        if slim:  # drop raw roll columns (street numbers/names, ids): canonical fields only
            g = g[[c for c in _CANONICAL if c in g.columns]]
        return g
    return f


_CANONICAL = ("geometry", "exemption_flag", "property_land_use_category", "property_land_use_refined",
              "current_tax", "current_tax_per_sqft", "current_full_land_value", "land_value_per_sqft",
              "improvement_value", "improvement_value_per_sqft", "full_market_value",
              "full_market_value_per_sqft", "likely_remnant", "land_area_acres", "area_source", "condo_units")


def _ct_region_frame(fips):
    def f(data_dir):
        import subprocess
        import sys
        import geopandas as gpd
        here = Path(__file__).resolve().parent
        out = here / "data" / "hartfordmetro" / f"county{fips}-ct-parcels.parquet"
        if not out.exists():
            subprocess.run([sys.executable, str(here / "run_hartfordmetro.py"), "--county", fips], check=True)
        return gpd.read_parquet(out)
    return f


def _nj_mercer_frame(data_dir):
    import subprocess
    import sys
    import geopandas as gpd
    here = Path(__file__).resolve().parent
    out = here / "data" / "mercer" / "mercer-nj-parcels.parquet"
    if not out.exists():
        subprocess.run([sys.executable, str(here / "run_somerset.py"), "--county", "mercer"], check=True)
    return gpd.read_parquet(out)


def _sanantonio_frame(data_dir):
    import run_sanantonio
    return run_sanantonio.build(county=True, write=False)


# ── Allegheny County, PA (finished frame from run_allegheny.build; Center-for-Land-Economics/
# civicmapper#35). Values are the county's 2012 base-year FAIRMARKET land and building. ─────────

def _allegheny_frame(data_dir):
    import run_allegheny
    return run_allegheny.build()


# Owner keywords for public land that appear county-wide (cities, ISDs, the county itself).
# tx_common.PUBLIC_OWNER_KEYWORDS already carries the generic federal/state ones.
_TX_PUBLIC = ("CITY OF", "TOWN OF", "INDEPENDENT SCHOOL", "ISD", "TEXAS DEPARTMENT OF TRANSPORTATION",
              "STATE OF TEXAS", "UNITED STATES OF AMERICA", "NORTH TEXAS TOLLWAY AUTHORITY",
              "NORTH TEXAS MUNICIPAL WATER", "DALLAS AREA RAPID TRANSIT", "HOUSING AUTHORITY")

COUNTIES: dict[str, County] = {c.fips: c for c in [
    County("48085", "Collin", "tx",
           (Source("Collin", "Collin CAD", 2026, _collin_rows, _collin_link),),
           view="v-collincounty",
           public_names=_TX_PUBLIC + ("COLLIN COUNTY OF", "COUNTY OF COLLIN", "COLLIN COLLEGE",
                                      "COLLIN COUNTY COMMUNITY COLLEGE")),
    County("48121", "Denton", "tx",
           (Source("Denton", "Denton CAD", 2026, _denton_rows, _denton_link,
                   raw_dir="dentoncad",   # DENTON_DIR in denton_county.py
                   raw_files={"denton-2026-certified.zip": "2026 CERTIFIED DATA - ALL PROPERTIES.zip",
                              "nightly_geodatabase.gdb.zip": "nightly_geodatabase.gdb.zip"}),),
           view="v-dentoncounty",
           public_names=_TX_PUBLIC + ("DENTON COUNTY", "COUNTY OF DENTON", "UNIVERSITY OF NORTH TEXAS",
                                      "TEXAS WOMAN'S UNIVERSITY", "NORTH CENTRAL TEXAS COLLEGE")),
    County("48113", "Dallas", "tx",
           (Source("Dallas", "Dallas CAD", 2026, _dallas_rows, _dallas_link,
                   raw_dir="dcad",        # DCAD_DIR in dcad_county.py (dallascad.org: manual download)
                   raw_files={"DCAD2026_CURRENT.zip": "DCAD2026_CURRENT.ZIP",  # as uploaded (blob names are case-sensitive)
                              "PARCEL_GEOM.zip": "PARCEL_GEOM.zip"}),),
           view="v-dallascounty",
           public_names=_TX_PUBLIC + ("DALLAS COUNTY OF", "COUNTY OF DALLAS", "DALLAS COLLEGE",
                                      "DALLAS CO COMMUNITY COLLEGE", "DALLAS COUNTY COMMUNITY COLLEGE",
                                      "PARKLAND HEALTH", "PARKLAND MEMORIAL", "PARKLAND HOSPITAL",
                                      "DALLAS COUNTY HOSPITAL", "UNIVERSITY OF TEXAS", "UNIV OF TEXAS",
                                      "UNIVERSITY OF NORTH TEXAS", "DALLAS FORT WORTH INTERNATIONAL AIRPORT",
                                      "DFW INTERNATIONAL AIRPORT", "TRINITY RIVER AUTHORITY",
                                      "CARROLLTON FARMERS BRANCH", "WILMER HUTCHINS")),
    County("48201", "Harris", "tx",
           # HCAD bulk downloads (download.hcad.org is blocked from cloud builds: uploaded to the
           # private raw-sources container). See harris_county.py.
           (Source("Harris", "Harris Central Appraisal District", 2026, _harris_rows, _harris_link,
                   raw_dir="hcad",
                   raw_files={"Parcels.zip": "Parcels.zip", "Real_acct_owner.zip": "Real_acct_owner.zip"}),),
           view="v-harriscounty",
           # Houston's own groupings. The original GeoJSONs were supplied by hand for the legacy
           # build and are not in the repo; these are the overlays derived from them
           # (build_houston_overlays.py: ~5 m simplification, final region names), which is
           # plenty for tagging parcels by representative point.
           local_layers=(("council_district", "City Council District", "viz/public/houston-council_district-overlay.geojson"),
                         ("super_neighborhood", "Super Neighborhood", "viz/public/houston-super_neighborhood-overlay.geojson"),
                         ("civic_club", "Civic Club", "viz/public/houston-civic_club-overlay.geojson")),
           public_names=_TX_PUBLIC + ("CITY OF HOUSTON", "HARRIS COUNTY", "HARRIS CO ", "HOUSTON ISD",
                                      "HOUSTON IND SCH", "US GOVT", "METROPOLITAN TRANSIT",
                                      "UNIVERSITY OF HOUSTON", "TEXAS DEPT", "PORT OF HOUSTON",
                                      "HARRIS HEALTH", "HOUSTON COMMUNITY COLLEGE", "LONE STAR COLLEGE")),
    County("48439", "Tarrant", "tx",
           # Automated: the Fort Worth-hosted TAD layer + TAD's PropertyData export (tad_city.py).
           (Source("Tarrant", "Tarrant Appraisal District", 2026, _tarrant_rows, _tarrant_link),),
           view="v-tarrantcounty",
           public_names=_TX_PUBLIC + ("TARRANT COUNTY OF", "COUNTY OF TARRANT", "TARRANT COUNTY COLLEGE",
                                      "TARRANT REGIONAL WATER", "TRINITY METRO", "FORT WORTH TRANSPORTATION",
                                      "HOUSING AUTHORITY OF FTW", "DALLAS FORT WORTH INTERNATIONAL AIRPORT",
                                      "DFW INTERNATIONAL AIRPORT", "TRINITY RIVER AUTHORITY",
                                      "UNIVERSITY OF TEXAS", "UNIV OF TEXAS")),
    # ── DC region. Values are each jurisdiction's own (DC OTR, Maryland SDAT, Fairfax / Arlington /
    # City of Fairfax assessors). Not yet in: Alexandria, Falls Church, Loudoun, Prince William
    # (no values in their open GIS; see run_dmv.py).
    County("11001", "District of Columbia", "dc",
           (Source("DC", "DC Office of Tax and Revenue", 2026, frame=_dc_frame),),
           view="v-dc", full_name="District of Columbia"),
    County("24031", "Montgomery", "md",
           (Source("MONT", "Maryland SDAT", 2026, frame=_dmv_frame("mont")),),
           view="v-montgomerycounty"),
    County("24033", "Prince George's", "md",
           (Source("PRIN", "Maryland SDAT", 2026, frame=_dmv_frame("prin")),),
           view="v-princegeorgescounty"),
    County("51059", "Fairfax", "va",
           (Source("FFX", "Fairfax County DTA", 2026, frame=_dmv_frame("ffx")),),
           view="v-fairfaxcounty"),
    County("51013", "Arlington", "va",
           (Source("ARL", "Arlington County Real Estate Assessments", 2026, frame=_dmv_frame("arl")),),
           view="v-arlingtoncounty"),
    County("51600", "Fairfax city", "va",
           (Source("FCITY", "City of Fairfax Real Estate Assessment", 2026, frame=_dmv_frame("fairfaxcity")),),
           view="v-fairfaxcity", full_name="City of Fairfax"),
    # ── City = county-equivalent, from the legacy city build (_legacy_frame). One bake each.
    County("51760", "Richmond city", "va",
           (Source("RICHMOND", "City of Richmond Assessor", 2026, frame=_legacy_frame("richmond")),),
           view="v-richmond", full_name="Richmond city"),
    County("24510", "Baltimore city", "md",
           (Source("BALTIMORE", "Maryland SDAT", 2026, frame=_legacy_frame("baltimore")),),
           view="v-baltimore", full_name="Baltimore city"),
    County("08031", "Denver", "co",
           (Source("DENVER", "Denver Assessor", 2026, frame=_legacy_frame("denver")),),
           view="v-denver", full_name="City and County of Denver"),
    County("22071", "Orleans", "la",
           (Source("ORLEANS", "Orleans Parish Assessor", 2026, frame=_legacy_frame("neworleans")),),
           view="v-neworleans", full_name="Orleans Parish"),
    County("51540", "Charlottesville city", "va",
           (Source("CVILLE", "City of Charlottesville Assessor", 2026, frame=_legacy_frame("charlottesville")),),
           view="v-charlottesville", full_name="Charlottesville city"),
    County("51660", "Harrisonburg city", "va",
           (Source("HBURG", "City of Harrisonburg Assessor", 2026, frame=_legacy_frame("harrisonburg")),),
           view="v-harrisonburg", full_name="Harrisonburg city"),
    # St. Louis: the independent City (29510) and St. Louis County (29189) share one legacy build
    # (run_stlouis.py, appraised = market values); each county keeps its own part of that frame
    # (build_county clips a source to its county). Not the legacy stem "stlouis".
    County("29510", "St. Louis city", "mo",
           (Source("STLCITY", "City of St. Louis Assessor", 2026, frame=_legacy_frame("stlouis")),),
           view="v-stlouis", full_name="St. Louis city"),
    County("29189", "St. Louis", "mo",
           (Source("STLCO", "St. Louis County Assessor", 2026, frame=_legacy_frame("stlouis")),),
           view="v-stlouiscounty"),
    # ── Group E: town/township states. Jurisdictions are county subdivisions (region_tagging
    # JURISDICTION_FROM_COUSUB): MA/CT/RI towns and cities, NJ boroughs and townships.
    # Greater Boston: Boston from the legacy `boston` build (the city's FY2026 roll + Parcels26);
    # every other town from the MassGIS statewide L3 tax parcels (run_boston.build_county: DOR use
    # codes for exemption, $0 condo land estimated as in the legacy build), each town's latest FY.
    County("25025", "Suffolk", "ma",
           (Source("BOSTON", "City of Boston Assessing", 2026, covers="2507000", frame=_legacy_frame("boston")),
            Source("MASSGIS_SUFFOLK", "MassGIS tax parcels (town assessors)", 2026,
                   frame=lambda d: __import__("run_boston").build_county("25025", skip=("Boston",)))),
           view="v-suffolkcounty"),
    County("25017", "Middlesex", "ma",
           (Source("MASSGIS_MIDDLESEX", "MassGIS tax parcels (town assessors)", 2026,
                   frame=lambda d: __import__("run_boston").build_county("25017")),),
           view="v-middlesexcounty"),
    County("25021", "Norfolk", "ma",
           (Source("MASSGIS_NORFOLK", "MassGIS tax parcels (town assessors)", 2026,
                   frame=lambda d: __import__("run_boston").build_county("25021")),),
           view="v-norfolkcounty"),
    # Hartford: every town of the Capitol Planning Region from the statewide CT CAMA layer
    # (run_hartfordmetro.py --county 09110, the legacy metro build widened). Exemption is the
    # legacy owner-keyword heuristic (the layer has no use codes): the Owner field is read for
    # that test only and never written out (an agreed exception to "no owner fields").
    County("09110", "Capitol Planning Region", "ct",
           (Source("CAPITOL", "CT CAMA and Parcel Layer (town assessors)", 2024, frame=_ct_region_frame("09110")),),
           view="v-capitolregion", full_name="Capitol Planning Region"),
    # Providence: the city's own roll only (no county-wide Rhode Island source); the county's
    # other towns stay empty.
    County("44007", "Providence", "ri",
           (Source("PROVIDENCE", "City of Providence Tax Assessor", 2025, frame=_legacy_frame("providence")),),
           view="v-providence"),
    # Rochester / Syracuse: the cities' own rolls only (the statewide NYS Tax Parcels layer that
    # would cover the rest of Monroe / Onondaga is not reachable from here); other towns stay empty.
    # Values are the city assessments (land + improvement; no full-market column in either roll).
    County("36055", "Monroe", "ny",
           (Source("ROCHESTER", "City of Rochester Assessment", 2026, frame=_legacy_frame("rochester", slim=True)),),
           view="v-rochester"),
    County("36067", "Onondaga", "ny",
           (Source("SYRACUSE", "City of Syracuse Assessment", 2026, frame=_legacy_frame("syracuse", slim=True)),),
           view="v-syracuse"),
    # Somerset: the legacy `somerset` build (NJOGIS MOD-IV composite, all 21 municipalities, tax
    # year 2025 / county equalization ratios).
    County("34035", "Somerset", "nj",
           (Source("SOMERSET", "NJ MOD-IV (Somerset County Board of Taxation)", 2025, frame=_legacy_frame("somerset")),),
           view="v-somerset"),
    # Mercer (Princeton): the same MOD-IV composite, all 12 municipalities (run_somerset.py
    # --county mercer; 2025 Mercer equalization ratios).
    County("34021", "Mercer", "nj",
           (Source("MERCER", "NJ MOD-IV (Mercer County Board of Taxation)", 2025, frame=_nj_mercer_frame),),
           view="v-mercercounty"),
    County("51680", "Lynchburg city", "va",
           (Source("LYNCH", "City of Lynchburg Assessor", 2026, frame=_legacy_frame("lynchburg")),),
           view="v-lynchburg", full_name="Lynchburg city"),
    County("51700", "Newport News city", "va",
           (Source("NNEWS", "City of Newport News Assessor", 2026, frame=_legacy_frame("newportnews")),),
           view="v-newportnews", full_name="Newport News city"),
    # ── Pittsburgh region. Municipalities are tagged from TIGER county subdivisions
    # (region_tagging.JURISDICTION_FROM_COUSUB): PA townships are not Census places.
    County("42003", "Allegheny", "pa",
           (Source("ALLEGHENY", "Allegheny County Office of Property Assessments", 2026,
                   frame=_allegheny_frame),),
           view="v-alleghenycounty"),
    # ── Texas legacy cities as counties. San Antonio: run_sanantonio.build(county=True) pulls
    # the whole Bexar Appraisal District GIS snapshot (TAX_YEAR 2022) instead of clipping to
    # the City of San Antonio boundary.
    County("48029", "Bexar", "tx",
           (Source("BEXAR", "Bexar Appraisal District (2022 GIS snapshot)", 2022,
                   frame=_sanantonio_frame),),
           view="v-bexarcounty"),
    County("48041", "Brazos", "tx",
           (Source("BRAZOS", "Brazos Central Appraisal District", 2026,
                   frame=lambda d: __import__("run_bcs").build(county=True, write=False)),),
           view="v-brazoscounty"),
    County("48141", "El Paso", "tx",
           (Source("El Paso", "El Paso Central Appraisal District (certified 2026)", 2026,
                   rows=_pacs_rows("run_elpaso"), link=_pacs_link("run_elpaso"),
                   raw_dir="elpaso",
                   raw_files={"elpaso-tx-certified-export.zip": "2026_Certified_Export_Files.zip"}),),
           view="v-elpasocounty",
           public_names=('CITY OF EL PASO', 'EL PASO CITY OF', 'EL PASO COUNTY OF', 'COUNTY OF EL PASO', 'EL PASO WATER', 'PUBLIC SERVICE BOARD', 'EL PASO INDEPENDENT SCHOOL', 'YSLETA INDEPENDENT SCHOOL', 'SOCORRO INDEPENDENT SCHOOL', 'EL PASO ISD', 'UNIVERSITY OF TEXAS AT EL PASO', 'EL PASO COMMUNITY COLLEGE', 'HOUSING AUTHORITY OF THE CITY OF EL PASO', 'UNIVERSITY MEDICAL CENTER', 'EL PASO COUNTY HOSPITAL DISTRICT', 'FORT BLISS', 'UNITED STATES OF AMERICA')),
    County("48355", "Nueces", "tx",
           (Source("Nueces", "Nueces Appraisal District (certified 2026)", 2026,
                   rows=_pacs_rows("run_corpuschristi"), link=_pacs_link("run_corpuschristi"),
                   raw_dir="corpuschristi",
                   raw_files={"corpuschristi-tx-certified-export.zip": "Certified-Public-Export-2026.zip"}),),
           view="v-nuecescounty",
           public_names=('CITY OF CORPUS CHRISTI', 'CORPUS CHRISTI CITY OF', 'NUECES COUNTY', 'COUNTY OF NUECES', 'PORT OF CORPUS CHRISTI', 'PORT OF CORPUS CHRISTI AUTHORITY', 'CORPUS CHRISTI INDEPENDENT SCHOOL', 'CORPUS CHRISTI ISD', 'FLOUR BLUFF INDEPENDENT SCHOOL', 'TULOSO MIDWAY INDEPENDENT SCHOOL', 'CALALLEN INDEPENDENT SCHOOL', 'WEST OAKS INDEPENDENT SCHOOL', 'LONDON INDEPENDENT SCHOOL', 'DEL MAR COLLEGE', 'TEXAS A&M UNIVERSITY', 'TEXAS A & M UNIVERSITY', 'CORPUS CHRISTI HOUSING AUTHORITY', 'HOUSING AUTHORITY OF THE CITY OF CORPUS CHRISTI', 'NUECES COUNTY HOSPITAL', 'STATE OF TEXAS', 'UNITED STATES OF AMERICA', 'UNITED STATES GOVERNMENT', 'SAN PATRICIO COUNTY', 'COUNTY OF SAN PATRICIO')),
    County("48453", "Travis", "tx",
           (Source("TRAVIS", "Travis Central Appraisal District (certified 2026)", 2026,
                   frame=lambda d: __import__("run_austin").build(county=True, write=False),
                   raw_dir="austin",
                   raw_files={"tcad-appraisal-export.zip":
                              "2026 Certified Appraisal Export Supp 0_07182026.zip"}),),
           view="v-traviscounty"),
    # Potter-Randall Appraisal District: one district, one certified export per county, one GIS
    # shapefile for both (prad_county.py; raw files in data/prad/).
    County("48375", "Potter", "tx",
           (Source("Potter", "Potter-Randall Appraisal District (certified 2026)", 2026,
                   rows=_prad_rows("Potter"), link=_prad_link),),
           view="v-pottercounty", public_names=('CITY OF AMARILLO', 'AMARILLO CITY OF', 'AMARILLO INDEPENDENT SCHOOL', 'AMARILLO ISD', 'CANYON INDEPENDENT SCHOOL', 'CANYON ISD', 'RIVER ROAD INDEPENDENT', 'HIGHLAND PARK INDEPENDENT', 'BUSHLAND INDEPENDENT', 'POTTER COUNTY OF', 'COUNTY OF POTTER', 'RANDALL COUNTY OF', 'COUNTY OF RANDALL', 'AMARILLO COLLEGE', 'AMARILLO JUNIOR COLLEGE', 'AMARILLO HOSPITAL DISTRICT', 'AMARILLO HOUSING AUTHORITY', 'TEXAS TECH UNIVERSITY', 'WEST TEXAS A&M', 'TEXAS DEPARTMENT OF TRANSPORTATION', 'STATE OF TEXAS', 'UNITED STATES OF AMERICA', 'AMARILLO ECONOMIC DEVELOPMENT', 'CITY OF CANYON')),
    County("48381", "Randall", "tx",
           (Source("Randall", "Potter-Randall Appraisal District (certified 2026)", 2026,
                   rows=_prad_rows("Randall"), link=_prad_link),),
           view="v-randallcounty", public_names=('CITY OF AMARILLO', 'AMARILLO CITY OF', 'AMARILLO INDEPENDENT SCHOOL', 'AMARILLO ISD', 'CANYON INDEPENDENT SCHOOL', 'CANYON ISD', 'RIVER ROAD INDEPENDENT', 'HIGHLAND PARK INDEPENDENT', 'BUSHLAND INDEPENDENT', 'POTTER COUNTY OF', 'COUNTY OF POTTER', 'RANDALL COUNTY OF', 'COUNTY OF RANDALL', 'AMARILLO COLLEGE', 'AMARILLO JUNIOR COLLEGE', 'AMARILLO HOSPITAL DISTRICT', 'AMARILLO HOUSING AUTHORITY', 'TEXAS TECH UNIVERSITY', 'WEST TEXAS A&M', 'TEXAS DEPARTMENT OF TRANSPORTATION', 'STATE OF TEXAS', 'UNITED STATES OF AMERICA', 'AMARILLO ECONOMIC DEVELOPMENT', 'CITY OF CANYON')),
    # Webb CAD certified export (2026-08-06) on TxGIO StratMap 2026 parcels (webb_county.py).
    County("48479", "Webb", "tx",
           (Source("Webb", "Webb County Appraisal District (certified 2026)", 2026,
                   rows=_webb_rows, link=_webb_link, raw_dir="webbcad",
                   raw_files={"stratmap26-landparcels_48479_lp.zip": "stratmap26-landparcels_48479_lp.zip"}),),
           view="v-webbcounty", public_names=('CITY OF LAREDO', 'LAREDO CITY OF', 'LAREDO INDEPENDENT SCHOOL', 'LAREDO ISD', 'UNITED INDEPENDENT SCHOOL', 'UNITED ISD', 'WEBB COUNTY OF', 'COUNTY OF WEBB', 'LAREDO COLLEGE', 'LAREDO COMMUNITY COLLEGE', 'TEXAS A&M INTERNATIONAL', 'TEXAS A & M INTERNATIONAL', 'LAREDO HOUSING AUTHORITY', 'HOUSING AUTHORITY OF THE CITY OF LAREDO', 'WEBB COUNTY APPRAISAL', 'TEXAS DEPARTMENT OF TRANSPORTATION', 'STATE OF TEXAS', 'UNITED STATES OF AMERICA', 'LAREDO MUNICIPAL HOUSING', 'WEBB COUNTY', 'CITY OF RIO BRAVO', 'CITY OF EL CENIZO')),
    # PROVISIONAL like the legacy city: TxGIO StratMap 2026 parcels (from Lubbock CAD), no state
    # class or exemption flag. Classes come from the City of Lubbock's zoning, which covers the
    # city only: improved parcels outside it read as "Other" (run_lubbock.py, stratmap_county.py).
    County("48303", "Lubbock", "tx",
           (Source("Lubbock", "Lubbock Central Appraisal District via TxGIO StratMap 2026", 2026,
                   rows=_lubbock_rows, link=_lubbock_link, raw_dir="lubbock-stratmap",
                   raw_files={"stratmap26-landparcels_48303_lp.zip": "stratmap26-landparcels_48303_lp.zip"}),),
           view="v-lubbockcounty", public_names=('CITY OF LUBBOCK', 'LUBBOCK CITY OF', 'LUBBOCK COUNTY', 'COUNTY OF LUBBOCK', 'LUBBOCK INDEPENDENT SCHOOL', 'LUBBOCK ISD', 'FRENSHIP INDEPENDENT', 'FRENSHIP ISD', 'LUBBOCK-COOPER', 'LUBBOCK COOPER', 'ROOSEVELT INDEPENDENT', 'IDALOU INDEPENDENT', 'TEXAS TECH UNIVERSITY', 'TEXAS TECH UNIV', 'BOARD OF REGENTS', 'SOUTH PLAINS COLLEGE', 'LUBBOCK CHRISTIAN UNIVERSITY', 'UNIVERSITY MEDICAL CENTER', 'LUBBOCK COUNTY HOSPITAL', 'LUBBOCK HOUSING AUTHORITY', 'URBAN RENEWAL', 'HOUSING AUTHORITY OF THE CITY OF LUBBOCK', 'LUBBOCK RESERVOIR', 'STATE OF TEXAS', 'TEXAS DEPARTMENT OF TRANSPORTATION', 'UNITED STATES OF AMERICA', 'CHURCH', 'BAPTIST', 'METHODIST', 'CATHOLIC DIOCESE', 'DIOCESE OF LUBBOCK', 'LUTHERAN', 'PRESBYTERIAN', 'EPISCOPAL', 'CONGREGATION', 'ASSEMBLY OF GOD', 'MINISTRIES', 'CEMETERY', 'CITY OF WOLFFORTH', 'CITY OF SLATON', 'CITY OF IDALOU', 'CITY OF SHALLOWATER', 'CITY OF ABERNATHY', 'CITY OF NEW DEAL', 'TOWN OF RANSOM CANYON', 'CITY OF BUFFALO SPRINGS'), strip_max_sqft=2500),
    County("48409", "San Patricio", "tx",
           (Source("San Patricio", "San Patricio County Appraisal District (certified 2026)", 2026,
                   rows=_pacs_rows("run_corpuschristi", "San Patricio"),
                   link=_pacs_link("run_corpuschristi", "San Patricio"), raw_dir="corpuschristi",
                   raw_files={"sanpatricio-certified-export.zip": "ALL-ENTITIES.zip"}),),
           view="v-sanpatriciocounty",
           public_names=("CITY OF CORPUS CHRISTI", "PORT OF CORPUS CHRISTI", "SAN PATRICIO COUNTY",
                         "COUNTY OF SAN PATRICIO", "CITY OF PORTLAND", "CITY OF INGLESIDE",
                         "CITY OF ARANSAS PASS", "CITY OF SINTON", "CITY OF TAFT", "CITY OF MATHIS",
                         "CITY OF GREGORY", "CITY OF ODEM", "INDEPENDENT SCHOOL", "STATE OF TEXAS",
                         "UNITED STATES OF AMERICA")),
    County("48061", "Cameron", "tx",
           (Source("Cameron", "Cameron Appraisal District (certified 2026)", 2026,
                   rows=_pacs_rows("run_brownsville"), link=_pacs_link("run_brownsville")),),
           view="v-cameroncounty",
           public_names=("CITY OF BROWNSVILLE", "BROWNSVILLE CITY OF", "BROWNSVILLE PUBLIC UTILITY",
                         "BROWNSVILLE PUB UTIL", "BROWNSVILLE NAVIGATION DISTRICT", "PORT OF BROWNSVILLE",
                         "CAMERON COUNTY OF", "COUNTY OF CAMERON", "BROWNSVILLE INDEPENDENT SCHOOL",
                         "BROWNSVILLE ISD", "TEXAS SOUTHMOST COLLEGE", "UNIVERSITY OF TEXAS RIO GRANDE",
                         "BROWNSVILLE HOUSING AUTHORITY", "BROWNSVILLE COMMUNITY IMPROVEMENT CORP",
                         "CITY OF HARLINGEN", "CITY OF SAN BENITO", "CITY OF PORT ISABEL",
                         "CITY OF SOUTH PADRE ISLAND", "CITY OF LOS FRESNOS")),
    # ── Group D legacy cities as counties: each run_<city>.build(county=True) pulls the whole
    # county from the source the city script already used and skips the city-limits clip.
    County("53033", "King", "wa",
           (Source("KING", "King County Assessor", 2026, frame=lambda d: __import__("run_seattle").build(county=True, write=False)),),
           view="v-kingcounty"),
    County("53053", "Pierce", "wa",
           (Source("PIERCE", "Pierce County Assessor-Treasurer", 2026, frame=lambda d: __import__("run_tacoma").build(county=True, write=False)),),
           view="v-piercecounty"),
    County("53067", "Thurston", "wa",
           (Source("THURSTON", "Thurston County Assessor", 2026, frame=lambda d: __import__("run_olympia").build(county=True, write=False)),),
           view="v-thurstoncounty"),
    County("53011", "Clark", "wa",
           (Source("CLARK", "Clark County Assessor", 2026, frame=lambda d: __import__("run_vancouver").build(county=True, write=False)),),
           view="v-clarkcounty"),
    County("08059", "Jefferson", "co",
           (Source("JEFFERSON", "Jefferson County Assessor", 2026, frame=lambda d: __import__("run_lakewood").build(county=True, write=False)),),
           view="v-jeffersoncounty"),
    County("08101", "Pueblo", "co",
           (Source("PUEBLO", "Pueblo County Assessor", 2026, frame=lambda d: __import__("run_pueblo").build(county=True, write=False)),),
           view="v-pueblocounty"),
    County("08069", "Larimer", "co",
           (Source("LARIMER", "Larimer County Assessor", 2026, frame=lambda d: __import__("run_fort_collins").build(county=True, write=False)),),
           view="v-larimercounty"),
    County("49049", "Utah", "ut",
           (Source("UTAH", "Utah County Assessor", 2026, frame=lambda d: __import__("run_provo").build(county=True, write=False)),),
           view="v-utahcounty"),
    # County-first (no legacy city): UGRC's LIR sheet for Salt Lake County (saltlake_county.py).
    County("49035", "Salt Lake", "ut",
           (Source("SALTLAKE", "Salt Lake County Assessor (via UGRC LIR)", 2026,
                   frame=lambda d: __import__("saltlake_county").build(write=False)),),
           view="v-saltlakecounty"),
    County("31055", "Douglas", "ne",
           (Source("DOUGLAS", "Douglas County Assessor", 2026, frame=lambda d: __import__("run_omaha").build(county=True, write=False)),),
           view="v-douglascounty"),
    County("31109", "Lancaster", "ne",
           (Source("LANCASTER", "Lancaster County Assessor", 2026, frame=lambda d: __import__("run_lincoln").build(county=True, write=False)),),
           view="v-lancastercounty"),
    County("13135", "Gwinnett", "ga",
           (Source("GWINNETT", "Gwinnett County Tax Assessor", 2026, frame=lambda d: __import__("run_duluth").build(county=True, write=False)),),
           view="v-gwinnettcounty"),
    # Atlanta spans Fulton and DeKalb, so both are in the atlantametro bake (no city split
    # across bakes). Gwinnett stays in its own gwinnettmetro bake: the only city crossing in is
    # Doraville (2% of its area in Gwinnett). College Park is 25% in Clayton (not loaded).
    County("13121", "Fulton", "ga",
           (Source("FULTON", "Fulton County Board of Assessors", 2027,
                   frame=lambda d: __import__("fulton_county").build(write=False)),),
           view="v-fultoncounty"),
    # DeKalb's 2025 roll snapshot (Tax Parcels 2025): its "current" layer has 2026 totals but no
    # land/building split, so DeKalb ships one tax year behind until DeKalb publishes 2026
    # (dekalb_county.py; user decision 2026-12-18).
    County("13089", "DeKalb", "ga",
           (Source("DEKALB", "DeKalb County Board of Assessors", 2025,
                   frame=lambda d: __import__("dekalb_county").build(write=False)),),
           view="v-dekalbcounty"),
    County("35001", "Bernalillo", "nm",
           (Source("BERNALILLO", "Bernalillo County Assessor", 2026, frame=lambda d: __import__("run_albuquerque").build(county=True, write=False)),),
           view="v-bernalillocounty"),
    County("39035", "Cuyahoga", "oh",
           (Source("CUYAHOGA", "Cuyahoga County Fiscal Officer", 2026, frame=lambda d: __import__("run_cleveland").build(county=True, write=False)),),
           view="v-cuyahogacounty"),
    County("39061", "Hamilton", "oh",
           (Source("HAMILTON", "Hamilton County Auditor (CAGIS)", 2026, frame=lambda d: __import__("run_cincinnati").build(county=True, write=False)),),
           view="v-hamiltoncounty"),
    County("53073", "Whatcom", "wa",
           (Source("WHATCOM", "Whatcom County Assessor", 2026, frame=lambda d: __import__("run_bellingham").build(county=True, write=False)),),
           # The City of Bellingham's 25 neighborhoods (augment_bellingham_regions.py overlay).
           local_layers=(("neighborhood", "Neighborhood", "viz/public/bellingham-neighborhood-overlay.geojson"),),
           view="v-whatcomcounty"),
    County("53063", "Spokane", "wa",
           (Source("SPOKANE", "Spokane County Assessor", 2026, frame=lambda d: __import__("run_spokane").build(county=True, write=False)),),
           view="v-spokanecounty"),
    County("41051", "Multnomah", "or",
           (Source("MULTNOMAH", "Multnomah County Assessment & Taxation", 2026, frame=lambda d: __import__("run_portland").build(county=True, write=False)),),
           view="v-multnomahcounty"),
    County("06037", "Los Angeles", "ca",
           (Source("LOSANGELES", "Los Angeles County Assessor", 2026, frame=lambda d: __import__("run_culvercity").build(county=True, write=False)),),
           view="v-lacounty"),
    # Minneapolis has its own assessor and a newer roll (2026) than Hennepin's county layer (2025),
    # so the city's own build covers the Minneapolis place and Hennepin covers the rest.
    County("27053", "Hennepin", "mn",
           (Source("MINNEAPOLIS", "City of Minneapolis Assessor", 2026, covers="2743000",
                   frame=lambda d: __import__("run_minneapolis").build(county=False, write=False)),
            Source("HENNEPIN", "Hennepin County Assessor", 2025, frame=lambda d: __import__("run_minneapolis").build(county=True, write=False))),
           view="v-hennepincounty"),
    County("27123", "Ramsey", "mn",
           (Source("RAMSEY", "Ramsey County Assessor", 2026, frame=lambda d: __import__("run_stpaul").build(county=True, write=False)),),
           view="v-ramseycounty"),
    # Michigan assesses by city/township. Wayne: the City of Detroit's own build (current city
    # geometry + 2026 roll) covers the Detroit place; Wayne County Equalization's 2026 roll
    # (BS&A export) joined on parcel number to the county's live Parcels_AssessmentData polygons
    # (edited 2026-10) covers the other 42 units (run_wayne.py; 96% of records matched).
    County("26163", "Wayne", "mi",
           (Source("DETROIT", "City of Detroit Assessor", 2026, covers="2622000",
                   frame=lambda d: __import__("run_detroit").build(county=True, write=False)),
            Source("WAYNE", "Wayne County Equalization (local assessors' rolls)", 2026,
                   frame=lambda d: __import__("run_wayne").build(county=True, write=False),
                   raw_dir="wayne",
                   raw_files={"2026-wayne-county-assessments-names-addresses-legal.zip":
                              "2026-wayne-county-assessments-names-addresses-legal.zip"})),
           view="v-waynecounty"),
    # Genesee and Kent: county-wide TOTAL value (2 x SEV); neither county publishes land values
    # (michigan_sev.py). Both bakes are combined_value_only until a land roll is obtained.
    County("26049", "Genesee", "mi",
           (Source("GENESEE", "Genesee County parcels (local assessors' SEV) and City of Flint Assessor", 2025,
                   frame=lambda d: __import__("michigan_sev").build_genesee(d)),),
           view="v-geneseecounty"),
    County("26081", "Kent", "mi",
           (Source("KENT", "Kent County Bureau of Equalization (local assessors' SEV)", 2026,
                   frame=lambda d: __import__("michigan_sev").build_kent(d)),),
           view="v-kentcounty"),
    County("39049", "Franklin", "oh",
           (Source("FRANKLIN", "Franklin County Auditor (via City of Columbus GIS)", 2026, frame=lambda d: __import__("run_columbus").build(county=True, write=False)),),
           view="v-franklincounty"),
    County("40143", "Tulsa", "ok",
           (Source("TULSA", "Tulsa County Assessor (INCOG)", 2026, frame=lambda d: __import__("run_tulsa").build(county=True, write=False)),),
           view="v-tulsacounty"),
    # St. Joseph County IN. The live layer's value year is unclear (PAYYEAR 2028, TAXPAYYR
    # "2025 Payable 2026"); house improvement values run ~13% below the published South Bend file.
    County("18141", "St. Joseph", "in",
           (Source("STJOSEPH", "St. Joseph County Auditor", 2026, frame=lambda d: __import__("run_southbend").build(county=True, write=False)),),
           view="v-stjosephcounty"),
    # Monongalia WV: appraised values (100%). Land use comes from the WV IAS API in the notebook;
    # without it, published Morgantown categories by parcel id, else Vacant/Other by building value.
    County("54061", "Monongalia", "wv",
           (Source("MONONGALIA", "Monongalia County Assessor", 2026, frame=lambda d: __import__("run_morgantown").build(county=True, write=False)),),
           view="v-monongaliacounty"),
    # Cook IL: assessed values / class level of assessment (10/20/25%), newest certified year
    # per PIN (one triad reassessed a year). Geometry is the Assessor's current parcel layer
    # (CookViewer3_Parcel on services2.arcgis.com, CUR='Y'); the Socrata portal only has 2021.
    County("17031", "Cook", "il",
           (Source("COOK", "Cook County Assessor", 2025, frame=lambda d: __import__("run_chicago").build(county=True, write=False)),),
           view="v-cookcounty"),
    # Wake NC, county-first (no legacy city; replaces the unmerged single-city run_raleigh.py):
    # Wake County GIS parcels + the Tax Administration roll for polygon-less condo units and
    # leaseholds (wake_county.py). Values are the Jan 1 2024 reappraisal (NC assesses at 100%
    # of market); the next reappraisal is effective Jan 1 2027, then every two years.
    County("37183", "Wake", "nc",
           (Source("WAKE", "Wake County Tax Administration", 2024,
                   frame=lambda d: __import__("wake_county").build(write=False),
                   raw_dir="wake",
                   # Both pinned so the parcels match the roll they are joined to; each build
                   # still checks Wake for newer versions (wake_county.check_upstream).
                   raw_files={"wake-nc-realestdata.zip": "RealEstData12092026.zip",
                              "wake-nc-parcels-gis.parquet":
                                  "wake-nc-parcels-gis-2026-12-11.parquet"}),),
           view="v-wakecounty"),
    # McLean IL, county-first (no legacy city): only the City of Bloomington and the Town of
    # Normal are loaded, like Rochester / Providence (mclean_county.py). 2026 Supervisor of
    # Assessments AV, one third of market, so values = AV x 3. Inputs are the parcel files from
    # the CLE landslide repo (cities/mclean_il_shared, branch claude/tender-feynman-xa9bu5 @ f4db214),
    # stored in raw-sources us/us-il/17113-mclean/2026/ and fetched to data/mclean/.
    County("17113", "McLean", "il",
           (Source("MCLEAN", "McLean County Supervisor of Assessments (Bloomington and Normal only)", 2026,
                   frame=lambda d: __import__("mclean_county").build(write=False),
                   raw_dir="mclean",
                   raw_files={"bloomington-il-parcels_2026.gpq": "bloomington-il-parcels_2026.gpq",
                              "normal-il-parcels_2026.gpq": "normal-il-parcels_2026.gpq"}),),
           view="v-bloomingtonnormal"),
    County("02020", "Anchorage", "ak",
           (Source("MOA", "Municipality of Anchorage, taxable accounts at full appraisal. Most condos report no separate land value.", 2026,
                   frame=lambda d: __import__("anchorage").build(d)),),
           view="v-anchorage", full_name="Anchorage Municipality"),
    County("ca-5915022", "Vancouver", "bc",
           (Source("VANBC", "City of Vancouver, positive-levy folios. Contains information licensed under the Open Government Licence – Vancouver", 2026,
                   frame=lambda d: __import__("vancouver_bc").build(d)),),
           view="v-vancouverbc", country="ca"),
    # ── Outside the US (regions_intl.py): the unit is the country's municipality. Oslo kommune is
    # also its own county (fylke 03), like Denver. Values: the 2026 property-tax list, TOTAL value
    # at market basis (run_oslo.py), so the bake is combined_value_only.
    County("no-0301", "Oslo", "03",
           (Source("OSLO", "Oslo kommune, eiendomsskattelisten", 2026,
                   frame=lambda d: __import__("run_oslo").build(overlay=False, write=False)),),
           view="v-oslo", country="no",
           local_layers=(("district", "City district (bydel)", "viz/public/oslo-district-overlay.geojson"),)),
    # Copenhagen: København (0101) and Frederiksberg (0147) kommuner, Region Hovedstaden. Both take
    # the legacy `copenhagen` build (run_copenhagen.py: Vurderingsstyrelsen's public valuations,
    # newest published per property, condo units summed onto the master property); each kommune
    # keeps the parcels inside it. Parishes (sogn) are a local layer dissolved from that build.
    *[County(f"dk-{k}", n, "hovedstaden",
             (Source("COPENHAGEN", "Vurderingsstyrelsen (Danish property valuations)", 2025,
                     frame=_legacy_frame("copenhagen")),),
             view=v, country="dk",
             local_layers=(("district", "Parish (sogn)", "viz/public/copenhagen-parish-overlay.geojson"),))
      for k, n, v in (("0101", "København", "v-copenhagen"), ("0147", "Frederiksberg", "v-frederiksberg"))],
    # Tallinn: the legacy `tallinn` build (run_tallinn.py: Maa-amet national cadastre, maksustamishind
    # = assessed LAND value; Estonia has no building value), with its city districts (linnaosad).
    County("ee-0784", "Tallinn", "harju",
           (Source("TALLINN", "Maa-amet (Estonian cadastre, land tax value)", 2026,
                   frame=_legacy_frame("tallinn")),),
           view="v-tallinn", country="ee",
           local_layers=(("district", "City district (linnaosa)", "viz/public/tallinn-district-overlay.geojson"),)),
]}

BAKES: dict[str, Bake] = {b.key: b for b in [
    # One bake for the metro, so no DFW city is split across bakes (Dallas spans Dallas, Collin and
    # Denton; Fort Worth spans Tarrant and Denton). Replaced the Collin + Denton pilot `dfwnorth`.
    # Not yet included: Ellis (Grand Prairie's south end), Rockwall/Kaufman (Dallas lake slivers),
    # Parker/Wise/Johnson (Fort Worth edges): those regions show as partly loaded.
    Bake("dfw", "tx", ("48113", "48439", "48085", "48121"), "Dallas–Fort Worth"),
    # Harris alone for now; Fort Bend / Montgomery / Galveston etc. join when requested.
    # Not "houston": that stem is the legacy city's blob (houston-tx-parcels.pmtiles).
    # City ladder with r11 kept (fine cap above its 1.39M parcels) and r12 dropped (600k cap):
    # r7 z0-6, r8 z7-8, r10 z9, r11 z10-12, the same hexes as the legacy `houston` city.
    Bake("greaterhouston", "tx", ("48201",), "Harris County",
         local_fields=("council_district", "super_neighborhood", "civic_club"),
         hex_ladder="city", hex_fine_cap=2_000_000,
         # Auto draws r9 at z9 and r10 at z10 (Detail archive) instead of the city ladder's
         # r10 / r11 there: the county-wide default view reads too fine (2026-12-18).
         auto_hex_bands={9: (9, 9), 10: (10, 10)}),
    # DC + its inner Maryland and Virginia counties. Not "dmv": that stem is the legacy city's blob.
    Bake("dcmetro", "dc", ("11001", "24031", "24033", "51059", "51013", "51600"), "Washington DC region"),
    # Allegheny alone for now. Not "pittsburgh"/"allegheny": those stems were #35's city blobs.
    Bake("greaterpittsburgh", "pa", ("42003",), "Allegheny County"),
    # City = county-equivalent bakes. "<city>metro": the surrounding counties join later; not the
    # legacy stems (richmond-va-parcels...).
    Bake("richmondmetro", "va", ("51760",), "Richmond"),
    Bake("baltimoremetro", "md", ("24510",), "Baltimore"),
    # Frozen: its blobs are on the release path. Denver's v- views use denverregion instead.
    Bake("denvermetro", "co", ("08031",), "Denver", frozen=True),
    Bake("neworleansmetro", "la", ("22071",), "New Orleans"),
    Bake("charlottesvillemetro", "va", ("51540",), "Charlottesville"),
    Bake("harrisonburgmetro", "va", ("51660",), "Harrisonburg"),
    Bake("lynchburgmetro", "va", ("51680",), "Lynchburg"),
    Bake("newportnewsmetro", "va", ("51700",), "Newport News"),
    Bake("stlouismetro", "mo", ("29510", "29189"), "St. Louis"),
    # Not "boston" / "hartfordmetro" / "providence" / "somerset": the legacy stems.
    Bake("bostonmetro", "ma", ("25025", "25017", "25021"), "Greater Boston"),
    Bake("hartfordregion", "ct", ("09110",), "Capitol Planning Region"),
    Bake("providencemetro", "ri", ("44007",), "Providence"),
    Bake("rochestermetro", "ny", ("36055",), "Rochester"),
    Bake("syracusemetro", "ny", ("36067",), "Syracuse"),
    Bake("centralnj", "nj", ("34035", "34021"), "Central New Jersey"),
    # Bexar alone for now (Comal/Guadalupe slivers of San Antonio not yet included).
    # Not "sanantonio": that stem is the legacy city's blob.
    Bake("sanantoniometro", "tx", ("48029",), "San Antonio region"),
    Bake("brownsvillemetro", "tx", ("48061",), "Cameron County"),
    # Not "elpaso" / "corpuschristi": the legacy city stems.
    Bake("elpasometro", "tx", ("48141",), "El Paso County"),
    # Travis alone for now (Austin's Williamson and Hays parts not yet included).
    Bake("austinmetro", "tx", ("48453",), "Travis County"),
    # Not "amarillo": the legacy city stem.
    Bake("amarillometro", "tx", ("48375", "48381"), "Amarillo region"),
    # Webb is 3,375 sq mi of mostly ranch land: r11 tiles the whole parcel footprint (3.4M hexes
    # for 93k parcels) and the tile step ran out of memory. Capping fine hexes drops r11 (r10 max).
    Bake("laredometro", "tx", ("48479",), "Webb County", hex_fine_cap=50_000),
    Bake("lubbockmetro", "tx", ("48303",), "Lubbock County"),
    Bake("corpuschristimetro", "tx", ("48355", "48409"), "Corpus Christi region"),
    # Not "bcs": that stem is the legacy Bryan-College Station blob.
    Bake("brazosvalley", "tx", ("48041",), "Brazos County"),
    # Group D. New stems, not the legacy city blobs (seattle-wa-parcels...). Big rural/mountain
    # counties cap fine hexes (no r11) like laredometro: Pueblo alone tiled 2M r11 hexes and the
    # tile step was OOM-killed.
    # ~900k parcels: under the 1M default fine cap, and r11 (2.4M hexes) OOM-killed the tile step.
    Bake("pugetsound", "wa", ("53033", "53053"), "Puget Sound", hex_fine_cap=500_000),
    # Thurston: tconline.co.thurston.wa.us resets connections from the build host (Dec 2026).
    # Its own bake so it can land later without re-uploading pugetsound.
    Bake("olympiametro", "wa", ("53067",), "Thurston County"),
    Bake("clarkcountywa", "wa", ("53011",), "Clark County"),
    # Denver + Jefferson (Lakewood). A new stem so the frozen denvermetro blobs stay untouched.
    Bake("denverregion", "co", ("08031", "08059"), "Denver region"),
    Bake("pueblometro", "co", ("08101",), "Pueblo County", hex_fine_cap=50_000),
    Bake("larimermetro", "co", ("08069",), "Larimer County", hex_fine_cap=50_000),
    Bake("provometro", "ut", ("49049",), "Utah County", hex_fine_cap=50_000),
    # Its own metro (Salt Lake City MSA), not provometro: ~390k parcels.
    Bake("saltlakemetro", "ut", ("49035",), "Salt Lake County", hex_fine_cap=500_000),
    Bake("omahametro", "ne", ("31055",), "Douglas County"),
    Bake("lincolnmetro", "ne", ("31109",), "Lancaster County"),
    Bake("gwinnettmetro", "ga", ("13135",), "Gwinnett County"),
    Bake("atlantametro", "ga", ("13121", "13089"), "Atlanta (Fulton + DeKalb)", hex_fine_cap=500_000),
    Bake("albuquerquemetro", "nm", ("35001",), "Bernalillo County"),
    Bake("clevelandmetro", "oh", ("39035",), "Cuyahoga County"),
    Bake("cincinnatimetro", "oh", ("39061",), "Hamilton County"),
    Bake("spokanemetro", "wa", ("53063",), "Spokane County", hex_fine_cap=50_000),
    Bake("bellinghammetro", "wa", ("53073",), "Whatcom County", hex_fine_cap=50_000,
         local_fields=("neighborhood",)),
    Bake("portlandmetro", "or", ("41051",), "Multnomah County"),
    # California splits many areas into elementary + high-school districts (like Illinois).
    Bake("lacounty", "ca", ("06037",), "Los Angeles County", hex_fine_cap=500_000,
         region_fields=("county", "jurisdiction", "congressional_district", "state_senate",
                        "state_house", "school_district", "school_district_secondary")),
    Bake("twincities", "mn", ("27053", "27123"), "Twin Cities", hex_fine_cap=500_000),
    Bake("detroitmetro", "mi", ("26163",), "Wayne County"),
    # Frozen: the City of Flint's own roll, the only part of Genesee with published LAND values.
    # v-flint keeps using it; the county-wide geneseemetro has total value only.
    Bake("flintmetro", "mi", ("26049",), "Flint", frozen=True),
    Bake("geneseemetro", "mi", ("26049",), "Genesee County", combined_value_only=True),
    Bake("grandrapidsmetro", "mi", ("26081",), "Kent County", combined_value_only=True),
    Bake("columbusmetro", "oh", ("39049",), "Franklin County"),
    Bake("tulsametro", "ok", ("40143",), "Tulsa County"),
    Bake("southbendmetro", "in", ("18141",), "St. Joseph County"),
    Bake("morgantownmetro", "wv", ("54061",), "Monongalia County", hex_fine_cap=50_000),
    # Illinois splits most suburban land into elementary + high-school districts, so the bake
    # carries both: school_district (unified, else elementary) and school_district_secondary
    # (unified, else high school). Chicago is one unified district in both groups.
    Bake("chicagometro", "il", ("17031",), "Cook County",
         region_fields=("county", "jurisdiction", "congressional_district", "state_senate",
                        "state_house", "school_district", "school_district_secondary")),
    # Wake County, NC (~420k parcels, like saltlakemetro: keep r11 hexes).
    Bake("raleighmetro", "nc", ("37183",), "Wake County", hex_fine_cap=500_000),
    # Bloomington + Normal only (the rest of McLean is not loaded). Both are unified school
    # districts (District 87, Unit 5), so no school_district_secondary as in chicagometro.
    Bake("bloomingtonnormal", "il", ("17113",), "Bloomington–Normal"),
    Bake("anchorage", "ak", ("02020",), "Anchorage", hex_ladder="city"),
    Bake("vancouverbc", "bc", ("ca-5915022",), "Vancouver", region_fields=("county",),
         hex_ladder="city", country="ca"),
    # The first non-US bake. Not "oslo": that stem is the legacy city's blob (oslo-oslo-no-...).
    # Only `county` from the region fields (the rest are US layers) plus Oslo's bydeler.
    Bake("oslometro", "no", ("no-0301",), "Oslo", region_fields=("county",),
         local_fields=("district",), hex_ladder="city", country="no", combined_value_only=True),
    # Not "copenhagen"/"tallinn": the legacy cities' blob stems.
    Bake("copenhagenmetro", "dk", ("dk-0101", "dk-0147"), "Copenhagen", region_fields=("county",),
         local_fields=("district",), hex_ladder="city", country="dk"),
    Bake("tallinnmetro", "ee", ("ee-0784",), "Tallinn", region_fields=("county",),
         local_fields=("district",), hex_ladder="city", country="ee"),
]}


def _check() -> None:
    for b in BAKES.values():
        countries = {COUNTIES[f].country for f in b.counties}
        if countries != {b.country}:
            raise ValueError(f"bake {b.key}: counties are in {sorted(countries)}, bake says {b.country!r}")
        if b.country != "us" and set(b.region_fields) - {"county"}:
            raise ValueError(f"bake {b.key}: non-US bakes carry only the `county` region field")


_check()


def bake_for_county(fips: str) -> Bake | None:
    """The bake a county belongs to (each county should be in exactly one)."""
    hits = [b for b in BAKES.values() if fips in b.counties and not b.frozen]
    if len(hits) > 1:
        raise ValueError(f"county {fips} is in several bakes: {[b.key for b in hits]}")
    return hits[0] if hits else None
