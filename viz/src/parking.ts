/**
 * parking.ts — Surface Parking Analysis module for CivicMapper.
 *
 * Standalone module: does NOT import from main.ts.
 * Loads a separate parking-lots GeoParquet (isolated from parcel files),
 * renders a 2D flat MapLibre fill layer colored by land value / sqft
 * and populates the parking summary panel.
 *
 * Feature gate: only runs if PARKING_ENABLED env var is true AND
 * the city dictionary has hasParkingData: true.
 */

import './analytics';
import './design-system.css';
import './components.css';
import 'maplibre-gl/dist/maplibre-gl.css';
import * as maplibregl from 'maplibre-gl';
import './maplibre-worker';
import { toGeoJson } from 'geoparquet';
import { compressors } from 'hyparquet-compressors';

import {
  PARKING_BASEMAP_STYLE,
  PARKING_DATASET_URL,
  LOCAL_PARKING_DATASET_PATH,
  resolveLocalFirst,
  PARKING_ENABLED,
  SELECTED_CITY,
  LAND_TOTALS_URL,
  METRIC_UNITS,
  PARKING_SOURCE as PARKING_DATA_SOURCE,
  PARKING_MODEL_AVAILABLE,
  PARKING_METADATA_URL,
} from './config';
import { formatCityLabel, CITIES } from './cities';
import { mountNoticeBanner, noticeForCity, popupNoticeHtml } from './notices';
import { createJurisdiction, OUTLINE_COLOR } from './jurisdiction';
import { loadDataDictionary, getCityConfig } from './utils.dictionary';
import { urlToAsyncBuffer, sanitizeFeaturesInPlace } from './utils.sanitize';
import { bbox, normalizeWindingInPlace } from './utils.geo';
import { quantileBreaks, percentile } from './utils.number';

// ---------------------------------------------------------------------------
// Layer / source IDs
// ---------------------------------------------------------------------------
const PARKING_SOURCE   = 'parking-source';
const FILL_LAYER       = 'parking-fill';
const OUTLINE_LAYER    = 'parking-outline';
const EXEMPT_FILL_LAYER    = 'parking-exempt-fill';
const EXEMPT_OUTLINE_LAYER = 'parking-exempt-outline';

// Region show/hide + boundary-overlay widget (own instance — separate from the parcel map's).
// Only activates when the parking features carry the region field(s) declared in cities.ts.
const parkingJur = createJurisdiction();
const P_OVERLAY_SRC   = 'parking-region-overlays';
const P_OVERLAY_FILL  = 'parking-region-overlays-fill';
const P_OVERLAY_HATCH = 'parking-region-overlays-hatch';
const P_OVERLAY_LINE  = 'parking-region-overlays-line';
const P_OVERLAY_LABEL = 'parking-region-overlays-label';
const overlayCache = new Map<string, any>();
let overlayGen = 0;

// ── Parking category selector ────────────────────────────────────────────
type ParkingCategory = 'all' | 'surface' | 'structure';
// Which parking_type values belong to each category (gas stations / 'excluded'
// are never shown). 'uncertain' rolls up into 'all' only.
const CATEGORY_TYPES: Record<ParkingCategory, string[]> = {
  all: ['surface', 'structure', 'uncertain'],
  surface: ['surface'],
  structure: ['structure'],
};
let selectedCategory: ParkingCategory = 'surface';
let loadedFeatures: GeoJSON.Feature[] = [];
let hasClassification = false;

// Per-city land-value denominators for the "parking share of taxable land value" metric.
// {citywide:{land,nonExemptLand}, groups:{field:{region:{land,nonExemptLand}}}}. Loaded from a
// small parcel-derived sidecar (config.LAND_TOTALS_URL); null when the city has no file yet, in
// which case the % line stays hidden (graceful rollout).
interface LandTotal { land: number; nonExemptLand: number; }
interface LandTotals { citywide: LandTotal; groups: Record<string, Record<string, LandTotal>>; }
let landTotals: LandTotals | null = null;

/** Fetch the land-totals sidecar once per city. Non-fatal: leaves landTotals null on any error. */
async function loadLandTotals(signal: AbortSignal): Promise<void> {
  landTotals = null;
  if (!LAND_TOTALS_URL) return;
  try {
    const res = await fetch(LAND_TOTALS_URL, { signal });
    if (!res.ok) return;
    const j = await res.json();
    if (j && j.citywide) landTotals = j as LandTotals;
  } catch { /* no land-totals file for this city yet -> % line hidden */ }
}

/** Total NON-EXEMPT parcel land value in the current scope: sum over the region widget's visible
 *  regions when active (matching the map + parking numerator), else citywide. 0 when unavailable. */
function nonExemptLandDenominator(): number {
  if (!landTotals) return 0;
  if (parkingJur.isActive()) {
    const field = parkingJur.getActiveField();
    const g = landTotals.groups?.[field];
    if (g) {
      let sum = 0;
      for (const r of parkingJur.getSelected()) sum += g[r]?.nonExemptLand ?? 0;
      return sum;
    }
  }
  return landTotals.citywide?.nonExemptLand ?? 0;
}

function featureType(p: any): string {
  // Legacy parquets without classification: treat every lot as surface.
  return (p?.parking_type as string) || 'surface';
}
function featureInCategory(p: any, cat: ParkingCategory): boolean {
  const t = featureType(p);
  if (t === 'excluded') return false;
  // Parcel-context filter: lots whose land use can't generate parking (bare/vacant
  // lots, materials/rail yards) are flagged `low` and excluded from the headline &
  // default view. Null/absent (legacy parquets, OSM-only) is treated as confident.
  if (p?.context_confidence === 'low') return false;
  return CATEGORY_TYPES[cat].includes(t);
}
// Per-feature display area/value: structures use the gross footprint + land value
// under them; surface/uncertain use the carve-out-adjusted effective surface.
function displayAreaSqft(p: any): number {
  if (featureType(p) === 'structure') return p?.parking_area_sqft ?? 0;
  return p?.surface_area_sqft ?? p?.parking_area_sqft ?? 0;
}
function displayValue(p: any): number {
  if (featureType(p) === 'structure') return p?.estimated_parking_land_value ?? 0;
  const eff = p?.effective_surface_land_value;
  return (eff !== undefined && eff !== null) ? eff : (p?.estimated_parking_land_value ?? 0);
}

interface CategoryStats {
  sqft: number; acres: number; value: number;
  taxableValue: number; exemptValue: number; meanPpsf: number; count: number;
  exemptCount: number;
}
function computeCategoryStats(features: GeoJSON.Feature[], cat: ParkingCategory): CategoryStats {
  let sqft = 0, value = 0, taxableValue = 0, exemptValue = 0, count = 0, exemptCount = 0;
  let ppsfSum = 0, ppsfN = 0;
  // Honor the region widget's visible set so the totals/headline match what the map shows.
  const regionActive = parkingJur.isActive();
  const regionField = regionActive ? parkingJur.getActiveField() : '';
  const visibleRegions = regionActive ? parkingJur.getSelected() : null;
  for (const f of features) {
    const p = f.properties ?? {};
    if (!featureInCategory(p, cat)) continue;
    if (visibleRegions && !visibleRegions.has(p[regionField])) continue;
    const a = displayAreaSqft(p), v = displayValue(p);
    sqft += a; value += v; count++;
    const isEx = p.is_exempt === true || p.is_exempt === 'true';
    if (isEx) { exemptValue += v; exemptCount++; } else taxableValue += v;
    const ppsf = p.land_value_per_sqft;
    if (typeof ppsf === 'number' && ppsf > 0) { ppsfSum += ppsf; ppsfN++; }
  }
  return {
    sqft, acres: sqft / 43560, value, taxableValue, exemptValue,
    meanPpsf: ppsfN ? ppsfSum / ppsfN : 0, count, exemptCount,
  };
}

// YlOrRd ramp (low → high land value)
const RAMP = ['#FFFFB2', '#FECC5C', '#FD8D3C', '#F03B20', '#BD0026'];

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

// Per-city currency symbol (e.g. '€' for Tallinn). Defaults to '$'.
const CURRENCY = (CITIES as any)[SELECTED_CITY]?.currencySymbol ?? '$';

// Metric unit helpers (Tallinn etc.). Parking data is denominated per sqft / in acres;
// for metric cities we convert at display: €/m² = €/sqft × 10.7639, ha = ac × 0.404686.
const SQFT_PER_SQM = 10.7639104167;
const AREA_UNIT = METRIC_UNITS ? 'm²' : 'sqft';
/** Format a €/sqft value as €/m² (metric) or €/sqft, with the currency symbol. */
function fmtPpsf(perSqft: number): string {
  const v = METRIC_UNITS ? perSqft * SQFT_PER_SQM : perSqft;
  return `${CURRENCY}${v.toFixed(2)} / ${AREA_UNIT}`;
}

/** Format a currency amount: €1.2M, $450K, €3.2B … */
function fmtCurrency(n: number): string {
  if (!isFinite(n) || n === 0) return `${CURRENCY}0`;
  const abs = Math.abs(n);
  if (abs >= 1e9) return `${CURRENCY}${(n / 1e9).toFixed(1)}B`;
  if (abs >= 1e6) return `${CURRENCY}${(n / 1e6).toFixed(1)}M`;
  if (abs >= 1e3) return `${CURRENCY}${(n / 1e3).toFixed(0)}K`;
  return `${CURRENCY}${n.toFixed(0)}`;
}

/** Parking area is stored in acres for every city. */
function fmtParkingArea(acres: number): string {
  const area = METRIC_UNITS ? acres * 0.40468564224 : acres;
  const number = area.toLocaleString(undefined, { minimumFractionDigits: 1, maximumFractionDigits: 1 });
  return number + (METRIC_UNITS ? ' hectares' : ' acres');
}

/** Format a ratio (0–1) as a percent: <1% shows 2 decimals, otherwise 1 decimal. */
function fmtPercent(r: number): string {
  if (!isFinite(r) || r <= 0) return '0%';
  const pct = r * 100;
  return `${pct < 1 ? pct.toFixed(2) : pct.toFixed(1)}%`;
}

// ---------------------------------------------------------------------------
// Loading overlay
// ---------------------------------------------------------------------------
const loadingOverlay = document.getElementById('parking-map-loading-overlay') as HTMLElement | null;
const loadingMessage = document.getElementById('parking-map-loading-message') as HTMLElement | null;
const parkingContent = document.getElementById('parking-content') as HTMLElement | null;
const noDataState = document.getElementById('no-data-state') as HTMLElement | null;
const parkingMapStage = document.getElementById('parking-map')?.parentElement ?? null;
const colorBySelect = document.getElementById('parking-color-by') as HTMLSelectElement | null;
const exemptToggle = document.getElementById('toggle-exempt') as HTMLInputElement | null;

// Metric cities: relabel the static "/ sqft" / "land ft²" copy in the shared markup to metric.
if (METRIC_UNITS) {
  const lvOpt = colorBySelect?.querySelector('option[value="land_value_per_sqft"]');
  if (lvOpt) lvOpt.textContent = 'Land value / m²';
  const ppsfLabel = document.getElementById('pt-ppsf')?.previousElementSibling;
  if (ppsfLabel && /land ft²|sqft/i.test(ppsfLabel.textContent || '')) ppsfLabel.textContent = 'Avg. land value / m²';
}

// Values held off market by law (notices.ts): banner over the map, and "assessed" in the static copy.
const VALUE_NOTICE = noticeForCity(SELECTED_CITY);
if (VALUE_NOTICE) {
  mountNoticeBanner(parkingMapStage, SELECTED_CITY);
  const relabel = (el: Element | null | undefined, text: string) => { if (el) el.textContent = text; };
  relabel(colorBySelect?.querySelector('option[value="land_value_per_sqft"]'), `Assessed land value / ${METRIC_UNITS ? 'm²' : 'sqft'}`);
  relabel(colorBySelect?.querySelector('option[value="estimated_parking_land_value"]'), 'Estimated assessed land value');
  relabel(document.getElementById('pt-ppsf')?.previousElementSibling, `Avg. assessed land value / ${METRIC_UNITS ? 'm²' : 'ft²'}`);
  relabel(document.getElementById('pt-value-exempt')?.previousElementSibling, 'Exempt assessed land value');
}
const WORTH = VALUE_NOTICE ? 'assessed at' : 'worth';

let parkingMap: maplibregl.Map | null = null;
let parkingInitPromise: Promise<void> | null = null;
let parkingResizeObserver: ResizeObserver | null = null;
let parkingLoadController: AbortController | null = null;
let parkingLoadToken = 0;
let loadedCityKey: string | null = null;
let controlsBound = false;
let currentColorField: ColorField = 'land_value_per_sqft';
let currentColorConfigs: Record<ColorField, { breaks: number[]; min: number; max: number; labelFn: (v: number) => string }> | null = null;

function showLoading(msg = 'Loading parking data…') {
  if (loadingMessage) loadingMessage.textContent = msg;
  loadingOverlay?.classList.add('show');
}

function hideLoading() {
  loadingOverlay?.classList.remove('show');
}

type ColorField = 'land_value_per_sqft' | 'parking_area_sqft' | 'estimated_parking_land_value';

function isAbortError(err: unknown): boolean {
  return err instanceof DOMException && err.name === 'AbortError';
}

function isLoadActive(token: number, controller: AbortController): boolean {
  return parkingLoadToken === token && parkingLoadController === controller && !controller.signal.aborted;
}

function destroyParkingMap() {
  parkingResizeObserver?.disconnect();
  parkingResizeObserver = null;
  parkingMap?.remove();
  parkingMap = null;
}

function applyColorField(field: ColorField) {
  currentColorField = field;
  if (!parkingMap || !currentColorConfigs || !parkingMap.getLayer(FILL_LAYER)) return;
  const cfg = currentColorConfigs[field];
  parkingMap.setPaintProperty(FILL_LAYER, 'fill-color',
    buildColorExpression(field, cfg.breaks, RAMP)
  );
  updateLegend(cfg.breaks, cfg.min, cfg.max, cfg.labelFn);
}

function updateExemptVisibility() {
  if (!parkingMap || !exemptToggle) return;
  const vis = exemptToggle.checked ? 'visible' : 'none';
  if (parkingMap.getLayer(EXEMPT_FILL_LAYER)) parkingMap.setLayoutProperty(EXEMPT_FILL_LAYER, 'visibility', vis);
  if (parkingMap.getLayer(EXEMPT_OUTLINE_LAYER)) parkingMap.setLayoutProperty(EXEMPT_OUTLINE_LAYER, 'visibility', vis);
}

function bindControlsOnce() {
  if (controlsBound) return;
  controlsBound = true;

  if (colorBySelect) {
    currentColorField = colorBySelect.value as ColorField;
    colorBySelect.addEventListener('change', () => {
      applyColorField(colorBySelect.value as ColorField);
    });
  }

  exemptToggle?.addEventListener('change', () => {
    updateExemptVisibility();
  });
}

// ---------------------------------------------------------------------------
// Build MapLibre step-color expression from quantile breaks
// ---------------------------------------------------------------------------
function buildColorExpression(
  field: string,
  breaks: number[],
  ramp: string[],
): maplibregl.ExpressionSpecification {
  // Build a 'step' expression: [ 'step', ['get', field], ramp[0], b0, ramp[1], b1, ... ]
  const expr: any[] = ['step', ['coalesce', ['get', field], 0], ramp[0]];
  for (let i = 0; i < breaks.length; i++) {
    expr.push(breaks[i], ramp[Math.min(i + 1, ramp.length - 1)]);
  }
  return expr as maplibregl.ExpressionSpecification;
}

// ---------------------------------------------------------------------------
// Populate legend bar
// ---------------------------------------------------------------------------
function updateLegend(_breaks: number[], min: number, max: number, labelFn: (v: number) => string) {
  const bar = document.getElementById('legend-bar');
  const minEl = document.getElementById('legend-min');
  const maxEl = document.getElementById('legend-max');
  if (!bar || !minEl || !maxEl) return;

  bar.innerHTML = RAMP.map(color =>
    `<div class="legend-bar-segment" style="background:${color};"></div>`
  ).join('');

  minEl.textContent = labelFn(min);
  maxEl.textContent = labelFn(max);
}

// ---------------------------------------------------------------------------
// Populate totals panel
// ---------------------------------------------------------------------------
const CATEGORY_COPY: Record<ParkingCategory, { areaLabel: string; phrase: string }> = {
  all:       { areaLabel: 'Total parking area',          phrase: 'is devoted to parking' },
  surface:   { areaLabel: 'Total surface parking area',  phrase: 'sits under surface parking' },
  structure: { areaLabel: 'Total parking-structure area', phrase: 'sits under parking structures' },
};

function updateTotalsPanel(s: CategoryStats) {
  const set = (id: string, val: string) => {
    const el = document.getElementById(id);
    if (el) el.textContent = val;
  };
  // The area total and the "value locked in parking" total now live only in the headline blurb
  // ("X acres … worth $Y sits under …"), so they're no longer shown as line-items. The per-sqft
  // label carries its unit ("/ land ft²"), so the value is just the dollar amount.
  // Total value is in the headline blurb and exempt is shown below, so taxable (= total − exempt)
  // is redundant and no longer displayed.
  set('pt-ppsf',          `${CURRENCY}${(METRIC_UNITS ? s.meanPpsf * SQFT_PER_SQM : s.meanPpsf).toFixed(2)}`);
  set('pt-value-exempt',  fmtCurrency(s.exemptValue));

  // "Parking share of taxable land value": non-exempt parking value (current category + visible
  // regions) over the non-exempt parcel land value in the same scope. Hidden when we have no
  // land-totals file for the city or the denominator is unusable.
  const denom = nonExemptLandDenominator();
  const shareLabel = document.getElementById('pt-parking-share-label');
  const shareVal = document.getElementById('pt-parking-share');
  const showShare = landTotals !== null && denom > 0;
  if (shareLabel) shareLabel.style.display = showShare ? '' : 'none';
  if (shareVal) {
    shareVal.style.display = showShare ? '' : 'none';
    if (showShare) shareVal.textContent = fmtPercent(s.taxableValue / denom);
  }

  // Hide the "Show exempt lots" toggle when there's nothing exempt to show — i.e. zero exempt
  // value AND no exempt lots in the current view.
  const noExempt = s.exemptValue === 0 && s.exemptCount === 0;
  const exemptRow = exemptToggle?.closest('.headline-exempt-toggle') as HTMLElement | null;
  if (exemptRow) exemptRow.style.display = noExempt ? 'none' : '';
}

// ---------------------------------------------------------------------------
// Build headline stat text
// ---------------------------------------------------------------------------
function pluralize(s: string): string {
  if (/(s|x|ch|sh)$/i.test(s)) return s + 'es';
  if (/[^aeiou]y$/i.test(s)) return s.replace(/y$/i, 'ies');
  return s + 's';
}

/** Qualifier appended to the blurb when a subset of regions is selected: " in <region>" for one,
 *  " across N <group-noun>" for several. Empty when the widget is off or all regions are shown
 *  (then the headline is the whole-city total, so no qualifier is needed). */
function regionScopeSuffix(): string {
  if (!parkingJur.isActive()) return '';
  const visible = parkingJur.getSelected();
  const total = parkingJur.getRegionCount();
  if (visible.size === total) return '';
  if (visible.size === 1) return ` in ${[...visible][0]}`;
  return ` across ${visible.size} ${pluralize(parkingJur.getActiveLabel().toLowerCase())}`;
}

function updateHeadlineStat(s: CategoryStats, cat: ParkingCategory) {
  const el = document.getElementById('headline-stat-text');
  if (!el) return;
  if (PARKING_DATA_SOURCE === 'satellite') {
    // The satellite layer is a deliberate undercount (precision first): say "at least", and point
    // to the corrected citywide estimate in the methodology card.
    el.innerHTML =
      `Satellite imagery shows <span class="highlight">at least ${fmtParkingArea(s.acres)}</span> of land ` +
      `${WORTH} <span class="highlight">${fmtCurrency(s.value)}</span> ` +
      `${CATEGORY_COPY[cat].phrase}${regionScopeSuffix()}.` +
      (satelliteEstimateAcres && cat === 'surface' && !regionScopeSuffix()
        ? `<div style="font-size:0.8em;font-weight:400;opacity:0.85;margin-top:6px;">Estimated total, including lots the model misses: ${satelliteEstimateRange
            ? `about ${(Math.round(satelliteEstimateRange[0] / 100) * 100).toLocaleString()}–${(Math.round(satelliteEstimateRange[1] / 100) * 100).toLocaleString()} acres`
            : `about ${Math.round(satelliteEstimateAcres).toLocaleString()} acres`}.</div>`
        : '');
    return;
  }
  el.innerHTML =
    `<span class="highlight">${fmtParkingArea(s.acres)}</span> of land ` +
    `${WORTH} <span class="highlight">${fmtCurrency(s.value)}</span> ` +
    `${CATEGORY_COPY[cat].phrase}${regionScopeSuffix()}.`;
}
let satelliteEstimateAcres: number | null = null;
let satelliteEstimateRange: [number, number] | null = null;
let satelliteConfidencePrecision: Record<string, number> | null = null;

// ---------------------------------------------------------------------------
// Filter the map layers to the selected category + visible regions
// ---------------------------------------------------------------------------
/** Build the combined fill/outline filter: parking-type category (when classified) AND the active
 *  region group's visible regions (when the region widget is active), plus is_exempt for the exempt
 *  layers. Returns null (= no filter) when nothing constrains the layer. */
function buildParkingFilter(cat: ParkingCategory, exemptOnly: boolean): any {
  const parts: any[] = [];
  if (hasClassification) {
    parts.push(['match', ['coalesce', ['get', 'parking_type'], 'surface'],
                CATEGORY_TYPES[cat], true, false]);
    // Drop parcel-context low-confidence lots (bare/vacant/yard FPs); null = confident.
    parts.push(['!=', ['coalesce', ['get', 'context_confidence'], 'high'], 'low']);
  }
  if (parkingJur.isActive()) parts.push(parkingJur.selectedClause());
  if (exemptOnly) parts.push(['==', ['coalesce', ['get', 'is_exempt'], false], true]);
  return parts.length ? ['all', ...parts] : null;
}

function applyParkingFilters() {
  if (!parkingMap) return;
  for (const id of [FILL_LAYER, OUTLINE_LAYER]) {
    if (parkingMap.getLayer(id)) parkingMap.setFilter(id, buildParkingFilter(selectedCategory, false));
  }
  for (const id of [EXEMPT_FILL_LAYER, EXEMPT_OUTLINE_LAYER]) {
    if (parkingMap.getLayer(id)) parkingMap.setFilter(id, buildParkingFilter(selectedCategory, true));
  }
}

// ---------------------------------------------------------------------------
// Region boundary overlays on the parking map: a very light tint + a thick border per region,
// in the region's palette color (no crosshatch — clean outlines read better on the parking map).
// ---------------------------------------------------------------------------
function removeParkingOverlayLayers(map: maplibregl.Map) {
  for (const id of [P_OVERLAY_LABEL, P_OVERLAY_LINE, P_OVERLAY_HATCH, P_OVERLAY_FILL]) {
    if (map.getLayer(id)) map.removeLayer(id);
  }
  if (map.getSource(P_OVERLAY_SRC)) map.removeSource(P_OVERLAY_SRC);
}

async function refreshParkingOverlays() {
  const map = parkingMap;
  if (!map) return;
  const gen = ++overlayGen;
  removeParkingOverlayLayers(map);
  let regions = parkingJur.getOverlayRegions();
  if (!regions.size) return;
  const file = parkingJur.getActiveOverlayUrl();
  if (!file) return;
  const url = `${import.meta.env.BASE_URL}${file}`;
  let gj = overlayCache.get(url);
  if (!gj) {
    try { gj = await (await fetch(url)).json(); } catch { return; }
    // Consistent winding so the inset line-offset goes INWARD for every region (source data has
    // mixed winding) — adjoining regions then each show their own boundary band.
    normalizeWindingInPlace(gj.features || []);
    overlayCache.set(url, gj);
  }
  // Re-read after the fetch — the set / active group may have changed; bail if stale.
  regions = parkingJur.getOverlayRegions();
  if (gen !== overlayGen || !regions.size || parkingJur.getActiveOverlayUrl() !== file) return;
  removeParkingOverlayLayers(map);
  const filter = ['in', ['get', 'name'], ['literal', Array.from(regions)]] as any;
  map.addSource(P_OVERLAY_SRC, { type: 'geojson', data: gj });
  map.addLayer({ id: P_OVERLAY_FILL, type: 'fill', source: P_OVERLAY_SRC, filter,
    paint: { 'fill-color': OUTLINE_COLOR, 'fill-opacity': 0.05 } });
  map.addLayer({ id: P_OVERLAY_LINE, type: 'line', source: P_OVERLAY_SRC, filter,
    layout: { 'line-join': 'round' },
    // Inset by half the width (winding normalized above) so adjoining regions each show their band.
    paint: { 'line-color': OUTLINE_COLOR, 'line-width': 2, 'line-offset': 1, 'line-opacity': 0.9 } });
  if (parkingJur.labelsEnabled()) {
    map.addLayer({ id: P_OVERLAY_LABEL, type: 'symbol', source: P_OVERLAY_SRC, filter,
      layout: { 'text-field': ['get', 'name'], 'text-font': ['Noto Sans Regular'],
        'text-size': 12, 'text-allow-overlap': false, 'text-padding': 2, 'symbol-placement': 'point' },
      paint: { 'text-color': '#1b1b1b', 'text-halo-color': '#ffffff', 'text-halo-width': 1.4 } });
  }
}

/** Configure + mount the region widget for the parking map. No-ops (returns) unless the parking
 *  features carry the region field(s) the active city declares in cities.ts. */
function setupParkingRegionWidget() {
  if (!parkingMap) return;
  const cityDef: any = (CITIES as any)[SELECTED_CITY];
  const groups: any[] = (cityDef?.jurisdictionGroups && cityDef.jurisdictionGroups.length)
    ? cityDef.jurisdictionGroups
    : cityDef?.jurisdictionField
      ? [{ field: cityDef.jurisdictionField, label: 'Region', primary: cityDef.primaryJurisdiction,
           defaultMode: cityDef.primaryJurisdiction ? 'primaryOnly' : 'all' }]
      : [];
  if (!groups.length) return;
  const configured = parkingJur.configure({
    groups,
    features: loadedFeatures,
    // Region visibility affects both the map AND the totals/headline, so recompute the whole UI.
    onChange: refreshCategoryUI,
    onOverlaysChange: refreshParkingOverlays,
  });
  if (!configured) return;
  parkingJur.buildPanel(parkingMap, {
    containerSelector: '.parking-summary',
    cardId: 'parking-jurisdiction-card',
    // The legend/controls card was merged into the hero box, so anchor below the hero.
    insertAfterSelector: '.headline-stat',
  });
}

/** The loaded lots inside the region widget's visible regions (all of them when it is inactive). */
function visibleRegionFeatures(): GeoJSON.Feature[] {
  if (!parkingJur.isActive()) return loadedFeatures;
  const field = parkingJur.getActiveField();
  const visible = parkingJur.getSelected();
  return loadedFeatures.filter(f => visible.has(f.properties?.[field]));
}

// Recompute every on-screen number + the map filter for the active category.
function refreshCategoryUI() {
  const stats = computeCategoryStats(loadedFeatures, selectedCategory);
  updateTotalsPanel(stats);
  updateHeadlineStat(stats, selectedCategory);
  applyParkingFilters();
}

// ---------------------------------------------------------------------------
// Main
// ---------------------------------------------------------------------------

// ── Aerial basemap (NAIP via Planetary Computer) ──────────────────────────
const AERIAL_SRC = 'aerial-naip';
const AERIAL_LAYER = 'aerial-naip-layer';
const PC_DATA = 'https://planetarycomputer.microsoft.com/api/data/v1';

/** Register (or reuse) a Planetary Computer mosaic of NAIP for `year` over `box` and return its
 *  XYZ tile template. Registrations expire, so the template is cached for 12 h per session. */
async function naipTileTemplate(year: number, box: [number, number, number, number]): Promise<string> {
  const key = `pc-naip-${year}-${box.map(v => v.toFixed(2)).join(',')}`;
  try {
    const hit = JSON.parse(sessionStorage.getItem(key) || 'null');
    if (hit && hit.t > Date.now() - 12 * 3600e3) return hit.url as string;
  } catch { /* storage unavailable */ }
  const [w, s, e, n] = box;
  const body = {
    collections: ['naip'],
    'filter-lang': 'cql2-json',
    filter: { op: 'and', args: [
      { op: '=', args: [{ property: 'collection' }, 'naip'] },
      { op: 'anyinteracts', args: [{ property: 'datetime' }, { interval: [`${year}-01-01T00:00:00Z`, `${year}-12-31T23:59:59Z`] }] },
      { op: 's_intersects', args: [{ property: 'geometry' }, { type: 'Polygon', coordinates: [[[w, s], [e, s], [e, n], [w, n], [w, s]]] }] },
    ] },
    sortby: [{ field: 'datetime', direction: 'desc' }],
  };
  const r = await fetch(`${PC_DATA}/mosaic/register`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  if (!r.ok) throw new Error(`NAIP mosaic registration failed (${r.status})`);
  const id = (await r.json()).id as string;
  const url = `${PC_DATA}/mosaic/${id}/tiles/WebMercatorQuad/{z}/{x}/{y}@2x?collection=naip&assets=image&asset_bidx=image%7C1%2C2%2C3&nodata=0&format=jpeg`;
  try { sessionStorage.setItem(key, JSON.stringify({ t: Date.now(), url })); } catch { /* ignore */ }
  return url;
}

function setParkingStyleForBasemap(map: maplibregl.Map, aerial: boolean) {
  if (!map.getLayer(FILL_LAYER)) return;
  map.setPaintProperty(FILL_LAYER, 'fill-opacity',
    ['case', ['boolean', ['feature-state', 'hover'], false], aerial ? 0.75 : 0.9, aerial ? 0.42 : 0.72]);
  map.setPaintProperty(OUTLINE_LAYER, 'line-color', aerial ? '#ffffff' : '#1a1a2e');
  map.setPaintProperty(OUTLINE_LAYER, 'line-opacity', aerial ? 0.9 : 0.55);
}

async function setBasemap(map: maplibregl.Map, mode: 'street' | 'aerial', box: [number, number, number, number]) {
  const cfg = (CITIES[SELECTED_CITY] as any)?.aerialImagery as { year: number; label?: string } | undefined;
  if (mode === 'aerial' && cfg) {
    if (!map.getSource(AERIAL_SRC)) {
      const tiles = await naipTileTemplate(cfg.year, box);
      map.addSource(AERIAL_SRC, {
        type: 'raster', tiles: [tiles], tileSize: 256, minzoom: 10, maxzoom: 20,
        bounds: box,
        attribution: `Imagery: USDA NAIP ${cfg.year} via Microsoft Planetary Computer`,
      });
    }
    if (!map.getLayer(AERIAL_LAYER)) {
      map.addLayer({ id: AERIAL_LAYER, type: 'raster', source: AERIAL_SRC, minzoom: 10 }, FILL_LAYER);
    }
    map.setLayoutProperty(AERIAL_LAYER, 'visibility', 'visible');
  } else if (map.getLayer(AERIAL_LAYER)) {
    map.setLayoutProperty(AERIAL_LAYER, 'visibility', 'none');
  }
  setParkingStyleForBasemap(map, mode === 'aerial' && !!cfg);
  const url = new URL(window.location.href);
  if (mode === 'aerial') url.searchParams.set('pbase', 'aerial'); else url.searchParams.delete('pbase');
  window.history.replaceState(null, '', url.toString());
}

/** Web-mercator tile (z, x, y) under a point. */
function tileAt(lng: number, lat: number, z: number): [number, number, number] {
  const n = 2 ** z;
  const x = Math.floor(((lng + 180) / 360) * n);
  const r = (lat * Math.PI) / 180;
  const y = Math.floor(((1 - Math.log(Math.tan(r) + 1 / Math.cos(r)) / Math.PI) / 2) * n);
  return [z, x, y];
}

/** Basemap switch: a square thumbnail beside the zoom buttons (top-aligned with them) showing a
 *  live preview of the OTHER view at the map centre, labelled "Aerial" or "Map"; one click swaps.
 *  Cities with aerialImagery only. */
function addBasemapToggle(map: maplibregl.Map, box: [number, number, number, number]) {
  const cfg = (CITIES[SELECTED_CITY] as any)?.aerialImagery as { year: number; label?: string } | undefined;
  if (!cfg || PARKING_DATA_SOURCE !== 'satellite') return;  // only with the satellite layer
  let mode: 'street' | 'aerial' = new URLSearchParams(window.location.search).get('pbase') === 'aerial' ? 'aerial' : 'street';
  let aerialTiles: string | null = null;

  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'maplibregl-ctrl parking-basemap-thumb';
  // Sit to the right of the zoom group instead of under it (MapLibre stacks top-left controls).
  Object.assign(btn.style, {
    clear: 'none', float: 'left', width: '58px', height: '58px', padding: '0', marginLeft: '8px',
    border: '2px solid #fff', borderRadius: '6px', boxShadow: '0 0 0 1px rgba(0,0,0,.15), 0 1px 4px rgba(0,0,0,.25)',
    backgroundColor: '#e9e7e2', backgroundSize: 'cover', backgroundPosition: 'center', cursor: 'pointer',
    position: 'relative', overflow: 'hidden',
  } as CSSStyleDeclaration);
  const label = document.createElement('span');
  Object.assign(label.style, {
    position: 'absolute', left: '0', right: '0', bottom: '0', padding: '1px 0',
    background: 'rgba(0,0,0,.55)', color: '#fff', font: '600 10px/1.4 system-ui, sans-serif', textAlign: 'center',
  } as CSSStyleDeclaration);
  btn.appendChild(label);

  const refresh = () => {
    const other = mode === 'aerial' ? 'street' : 'aerial';
    label.textContent = other === 'aerial' ? 'Aerial' : 'Map';
    btn.title = other === 'aerial' ? `Show ${cfg.label || `aerial imagery (${cfg.year})`}` : 'Show street map';
    btn.setAttribute('aria-label', btn.title);
    const c = map.getCenter();
    const [z, x, y] = tileAt(c.lng, c.lat, Math.max(12, Math.min(16, Math.round(map.getZoom()))));
    if (other === 'aerial') {
      btn.style.backgroundImage = aerialTiles
        ? `url("${aerialTiles.replace('{z}', String(z)).replace('{x}', String(x)).replace('{y}', String(y))}")` : '';
    } else {
      btn.style.backgroundImage = `url("https://basemaps.cartocdn.com/rastertiles/voyager/${z}/${x}/${y}.png")`;
    }
  };
  const apply = async (m: 'street' | 'aerial') => {
    try {
      await setBasemap(map, m, box);
      mode = m;
    } catch (err) {
      console.warn('[parking] aerial imagery unavailable', err);
      btn.style.display = 'none';
      return;
    }
    refresh();
  };
  btn.onclick = () => { void apply(mode === 'aerial' ? 'street' : 'aerial'); };
  map.addControl({ onAdd: () => btn, onRemove: () => btn.remove() } as any, 'top-left');
  map.on('moveend', refresh);
  // Register the imagery up front so the thumbnail can preview it.
  naipTileTemplate(cfg.year, box).then(t => { aerialTiles = t; refresh(); }).catch(() => { btn.style.display = 'none'; });
  void apply(mode);
}

// ── Source switch (OSM-mapped vs satellite-detected) ───────────────────────
function setupSourceSwitch() {
  const row = document.getElementById('parking-source-row');
  const sel = document.getElementById('parking-source-select') as HTMLSelectElement | null;
  if (!row || !sel) return;
  // Not shipped yet: the switch appears only when the URL opts in (?psrc=satellite or ?psrc=osm),
  // so the default parking page looks exactly as before.
  const optedIn = new URLSearchParams(window.location.search).has('psrc');
  row.style.display = PARKING_MODEL_AVAILABLE && optedIn ? '' : 'none';
  if (!PARKING_MODEL_AVAILABLE || !optedIn) return;
  sel.value = PARKING_DATA_SOURCE;
  if (new URLSearchParams(window.location.search).get('psrc_missing')) {
    const opt = sel.querySelector('option[value="satellite"]') as HTMLOptionElement | null;
    if (opt) opt.textContent = 'Satellite-detected lots (not uploaded yet)';
  }
  sel.onchange = () => {
    const url = new URL(window.location.href);
    url.searchParams.set('psrc', sel.value);
    window.location.href = url.toString();  // config reads ?psrc at load: reload keeps it simple
  };
}

function escapeHtml(v: unknown): string {
  return String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]!));
}

/** Methodology card for the satellite layer: method, validation and the calibrated total, from
 *  the layer's metadata JSON (falls back to a generic description). */
async function showSatelliteMethodology(signal: AbortSignal) {
  const el = document.getElementById('parking-methodology-copy');
  if (!el) return;
  const pct = (v: number | null | undefined) => (v == null ? '–' : `${Math.round(v * 100)}%`);
  let d: any = null;
  try {
    if (PARKING_METADATA_URL) {
      const local = LOCAL_PARKING_DATASET_PATH ? LOCAL_PARKING_DATASET_PATH.replace('.parquet', '-metadata.json') : null;
      const r = await fetch(await resolveLocalFirst(local, PARKING_METADATA_URL), { signal });
      if (r.ok) d = (await r.json())?.detection ?? null;
    }
  } catch { /* fall back to the generic text */ }
  satelliteConfidencePrecision = d?.validation?.by_confidence ?? null;
  const v = d?.validation?.overall;
  const c = d?.calibration;
  if (c?.calibrated_km2) {
    satelliteEstimateAcres = c.calibrated_km2 * 247.105;
    // When the survey-only and map-calibrated totals disagree by more than their combined errors,
    // say so with a range instead of one number.
    const so = c.survey_only_km2, sse = c.survey_only_se_km2 ?? 0, cse = c.calibrated_se_km2 ?? 0;
    satelliteEstimateRange = (so && Math.abs(so - c.calibrated_km2) > sse + cse)
      ? [Math.min(so, c.calibrated_km2) * 247.105, Math.max(so, c.calibrated_km2) * 247.105] : null;
    if (loadedFeatures.length) refreshCategoryUI();  // re-render the headline with the estimate line
  }
  const km2 = (x: number) => (METRIC_UNITS ? `${x.toFixed(1)} km²` : `${Math.round(x * 247.105).toLocaleString()} acres`);
  const pm = (x: number) => (METRIC_UNITS ? `${x.toFixed(1)} km²` : `${Math.round(x * 247.105).toLocaleString()} acres`);
  const nSq = String(d?.validation?.validation_set ?? '').match(/^\d+/)?.[0];
  const estimate = c
    ? (satelliteEstimateRange
      ? `${km2(Math.min(c.survey_only_km2, c.calibrated_km2))}–${km2(Math.max(c.survey_only_km2, c.calibrated_km2))}`
      : `${km2(c.calibrated_km2)} ± ${pm(c.calibrated_se_km2)}`)
    : null;
  // Short by default (one sentence + the key numbers); the rest behind "How we know".
  el.innerHTML = `
    <span style="display:inline-block;background:#fde68a;color:#7c2d12;border-radius:3px;padding:1px 6px;font-size:11px;font-weight:700;margin-bottom:6px;">SATELLITE-DETECTED · BETA</span><br>
    Found by a machine-learning model in 2022 aerial imagery${v ? `: <strong>${pct(v.precision)}</strong> of the mapped area is parking, and it finds about <strong>${pct(v.recall)}</strong> of all parking` : ''}.
    <details style="margin-top:6px;">
      <summary style="cursor:pointer;font-weight:600;">How we know</summary>
      <ul style="margin:6px 0 0 16px;padding:0;">
        <li>Imagery: USDA NAIP 2022, 0.6&nbsp;m. Lots are model output, not mapped by hand.</li>
        ${v ? `<li>Checked against ${nSq ? `${nSq} ` : ''}hand-labelled random squares the model never trained on.</li>` : ''}
        ${estimate ? `<li>Citywide estimate, including missed lots: <strong>${estimate}</strong>${satelliteEstimateRange ? ' (two methods disagree; both shown)' : ''}. Lots shown: ${km2(c.mapped_km2)}.</li>` : ''}
        <li>Click a lot for its evidence. Gravel vs paved is not distinguished; lots with no parcel are flagged exempt.</li>
      </ul>
    </details>`;
}

async function runParkingWorkspace() {
  bindControlsOnce();

  if (loadedCityKey === SELECTED_CITY && parkingMap) {
    parkingContent!.style.display = '';
    noDataState!.style.display = 'none';
    parkingMap.resize();
    if (cameraHint) parkingMap.jumpTo({ ...cameraHint, pitch: 0 });
    return;
  }

  if (parkingInitPromise) {
    return parkingInitPromise;
  }

  const controller = new AbortController();
  parkingLoadController?.abort();
  parkingLoadController = controller;
  const loadToken = ++parkingLoadToken;

  parkingInitPromise = (async () => {
    destroyParkingMap();

    // Load city dictionary (sets CITY_CONFIG)
    await loadDataDictionary();
    if (!isLoadActive(loadToken, controller)) return;

    const cityConfig = getCityConfig();
    const cityName = formatCityLabel(SELECTED_CITY);

    // Update city name in header + headline
    const cityNameEls = document.querySelectorAll('#cityName, #hs-city-name');
    cityNameEls.forEach(el => { el.textContent = cityName; });

    // Update "Back to Map" link to preserve city param
    const backLink = document.getElementById('back-to-map') as HTMLAnchorElement | null;
    if (backLink) {
      backLink.href = `app.html?city=${SELECTED_CITY}`;
    }

    // ── Feature gate check ─────────────────────────────────────────────────
    // Gate 1: VITE_PARKING_ENABLED env var must be true
    // Gate 2: City dictionary must have hasParkingData: true
    const hasParkingData = cityConfig?.hasParkingData === true;

    if (!PARKING_ENABLED || !hasParkingData || !PARKING_DATASET_URL) {
      parkingContent!.style.display = 'none';
      noDataState!.style.display = '';
      loadedCityKey = null;
      return;
    }

    // ── Show content, start loading ────────────────────────────────────────
    parkingContent!.style.display = '';
    noDataState!.style.display = 'none';
    setupSourceSwitch();
    if (PARKING_DATA_SOURCE === 'satellite') void showSatelliteMethodology(controller.signal);
    showLoading('Fetching parking lot data…');

    try {
      // Totals are computed client-side from the loaded features (so they can be
      // filtered by category), so the pre-computed metadata JSON is not needed here.

      // ── Load parking GeoParquet → GeoJSON ──────────────────────────────
      showLoading('Parsing parking lot geometries…');
      // Dev: prefer a local copy in viz/public/parking/ for the current city if present.
      const parkingUrl = await resolveLocalFirst(LOCAL_PARKING_DATASET_PATH, PARKING_DATASET_URL);
      const asyncBuffer = await urlToAsyncBuffer(
        parkingUrl,
        {},
        controller.signal
      );
      if (!isLoadActive(loadToken, controller)) return;
      const geojson = await toGeoJson({ file: asyncBuffer, compressors }) as GeoJSON.FeatureCollection;
      if (!isLoadActive(loadToken, controller)) return;

      if (!geojson?.features?.length) {
        throw new Error('Parking dataset is empty or could not be parsed.');
      }

      const features = geojson.features;
      // Coerce BigInt props (int64 parquet columns like a stray `__index_level_0__`)
      // to Number — MapLibre throws "Do not know how to serialize a BigInt" when it
      // hands the GeoJSON to its worker, which silently kills the fill layers while
      // the client-side stats (computed below) still render. Mirrors main.ts:938.
      sanitizeFeaturesInPlace(features);
      console.log(`[parking] Loaded ${features.length} parking lot features`);
      loadedFeatures = features;
      hasClassification = features.some(f => f.properties?.parking_type != null);

      // Land-value denominators for the parking-share metric (non-fatal; % line hides if absent).
      await loadLandTotals(controller.signal);
      if (!isLoadActive(loadToken, controller)) return;

      // ── Compute per-field statistics for color expressions ──────────────
      const lvValues    = features.map(f => f.properties?.land_value_per_sqft).filter(v => v > 0) as number[];
      const areaValues  = features.map(f => f.properties?.parking_area_sqft).filter(v => v > 0) as number[];
      const estValues   = features.map(f => f.properties?.estimated_parking_land_value).filter(v => v > 0) as number[];

      const lvBreaks    = quantileBreaks(lvValues, 4);    // 5 bins → 4 breaks
      const areaBreaks  = quantileBreaks(areaValues, 4);
      const estBreaks   = quantileBreaks(estValues, 4);

      const lvMin  = percentile(lvValues, 1);
      const lvMax  = percentile(lvValues, 99);

      // ── Initialize MapLibre map ─────────────────────────────────────────
      showLoading('Rendering map…');

      // Named hash param (#pmap=…) so shared parking links restore the camera.
      // When present at load, the visitor arrived via a share link — skip the
      // fit-to-data below so their camera survives.
      const restoredParkingCamera = /(^#|&)pmap=/.test(window.location.hash);
      // Otherwise open on the camera of the tab the user came from (no fit-to-data below).
      const startCamera = restoredParkingCamera ? null : cameraHint;
      const map = new maplibregl.Map({
        container: 'parking-map',
        style: PARKING_BASEMAP_STYLE,
        center: startCamera?.center ?? [0, 0],
        zoom: startCamera?.zoom ?? 2,
        bearing: startCamera?.bearing ?? 0,
        hash: 'pmap',
        canvasContextAttributes: { preserveDrawingBuffer: true },
      });
      parkingMap = map;
      parkingResizeObserver = (typeof ResizeObserver !== 'undefined' && parkingMapStage)
        ? new ResizeObserver(() => map.resize())
        : null;
      if (parkingResizeObserver && parkingMapStage) {
        parkingResizeObserver.observe(parkingMapStage);
      }

      map.addControl(new maplibregl.NavigationControl(), 'top-left');
      map.addControl(new maplibregl.ScaleControl({ maxWidth: 120, unit: METRIC_UNITS ? 'metric' : 'imperial' }), 'bottom-left');

      await new Promise<void>((resolve, reject) => {
        const handleAbort = () => reject(new DOMException('Parking load aborted', 'AbortError'));
        controller.signal.addEventListener('abort', handleAbort, { once: true });
        map.once('load', () => {
          controller.signal.removeEventListener('abort', handleAbort);
          resolve();
        });
      });
      if (!isLoadActive(loadToken, controller)) return;

      // ── Add GeoJSON source ─────────────────────────────────────────────
      map.addSource(PARKING_SOURCE, {
        type: 'geojson',
        data: geojson,
        generateId: true,
        // Parking classification uses Overture building footprints (ODbL) and OSM
        // parking/fuel tags (ODbL). ODbL requires attribution on display.
        attribution: '© OpenStreetMap contributors · Building footprints © Overture Maps Foundation (ODbL)',
      });

    // ── Fill layer (2D flat — NOT fill-extrusion) ──────────────────────
    map.addLayer({
      id: FILL_LAYER,
      type: 'fill',
      source: PARKING_SOURCE,
      paint: {
        'fill-color': buildColorExpression('land_value_per_sqft', lvBreaks, RAMP),
        'fill-opacity': [
          'case',
          ['boolean', ['feature-state', 'hover'], false], 0.9,
          0.72,
        ],
      },
    });

    // ── Outline layer ──────────────────────────────────────────────────
    map.addLayer({
      id: OUTLINE_LAYER,
      type: 'line',
      source: PARKING_SOURCE,
      paint: {
        'line-color': '#1a1a2e',
        'line-width': [
          'interpolate', ['linear'], ['zoom'],
          10, 0.3,
          14, 1.0,
          17, 2.0,
        ],
        'line-opacity': 0.55,
      },
    });

    // ── Exempt lots: grey fill + outline (shown by default, togglable) ─
    map.addLayer({
      id: EXEMPT_FILL_LAYER,
      type: 'fill',
      source: PARKING_SOURCE,
      filter: ['==', ['coalesce', ['get', 'is_exempt'], false], true],
      paint: {
        'fill-color': '#aaaaaa',
        'fill-opacity': [
          'case',
          ['boolean', ['feature-state', 'hover'], false], 0.7,
          0.45,
        ],
      },
    });

    map.addLayer({
      id: EXEMPT_OUTLINE_LAYER,
      type: 'line',
      source: PARKING_SOURCE,
      filter: ['==', ['coalesce', ['get', 'is_exempt'], false], true],
      paint: {
        'line-color': '#666666',
        'line-width': [
          'interpolate', ['linear'], ['zoom'],
          10, 0.3,
          14, 1.0,
          17, 1.5,
        ],
        'line-opacity': 0.4,
      },
    });

    addBasemapToggle(map, bbox(geojson) as [number, number, number, number]);

    // ── Hover state ────────────────────────────────────────────────────
    let hoveredId: number | null = null;
    map.on('mousemove', FILL_LAYER, e => {
      if (!e.features?.length) return;
      if (hoveredId !== null) {
        map.setFeatureState({ source: PARKING_SOURCE, id: hoveredId }, { hover: false });
      }
      hoveredId = e.features[0].id as number;
      map.setFeatureState({ source: PARKING_SOURCE, id: hoveredId }, { hover: true });
      map.getCanvas().style.cursor = 'pointer';
    });
    map.on('mouseleave', FILL_LAYER, () => {
      if (hoveredId !== null) {
        map.setFeatureState({ source: PARKING_SOURCE, id: hoveredId }, { hover: false });
      }
      hoveredId = null;
      map.getCanvas().style.cursor = '';
    });

    // ── Click popup ────────────────────────────────────────────────────
    map.on('click', FILL_LAYER, e => {
      if (!e.features?.length) return;
      const p = e.features[0].properties ?? {};

      const areaSqftRaw = Number(p.parking_area_sqft ?? 0);
      // Popup area: acres (imperial) or hectares (metric); primary figure in sqft or m².
      const areaBig   = METRIC_UNITS ? (areaSqftRaw / 43560 * 0.404686).toFixed(2) : (areaSqftRaw / 43560).toFixed(2);
      const areaBigUnit = METRIC_UNITS ? 'ha' : 'ac';
      const rawCat    = p.parcel_category;
      const cat       = (rawCat && rawCat !== 'nan' && rawCat !== 'null') ? rawCat : (p.land_use || '–');
      const ppsf      = Number(p.land_value_per_sqft ?? 0);
      const sqft      = Math.round(METRIC_UNITS ? areaSqftRaw / SQFT_PER_SQM : areaSqftRaw).toLocaleString();
      const isExempt  = p.is_exempt === true || p.is_exempt === 'true';

      // Surface-vs-structure classification (present when the classifier has run).
      // Falls back to the legacy "Surface Parking Lot" view for older parquets.
      const TYPE_LABEL: Record<string, string> = {
        surface: 'Surface Parking Lot',
        structure: 'Parking Structure',
        uncertain: 'Parking — type unverified',
        excluded: 'Gas Station',
      };
      const SOURCE_LABEL: Record<string, string> = {
        osm_tag: 'OpenStreetMap tag',
        overture_class: 'Overture building class',
        building_overlap: 'building-footprint overlap',
        osm_fuel: 'OpenStreetMap gas station',
      };
      const ptype = p.parking_type as string | undefined;
      const title = (ptype && TYPE_LABEL[ptype]) || 'Surface Parking Lot';
      // Value: pro-rated effective surface land value when classified, else legacy.
      const hasEff = p.effective_surface_land_value !== undefined && p.effective_surface_land_value !== null;
      const estValue = fmtCurrency((hasEff ? p.effective_surface_land_value : p.estimated_parking_land_value) ?? 0);

      const exemptBadge = isExempt
        ? `<div style="display:inline-block; background:#eee; color:#555; border-radius:3px; padding:1px 6px; font-size:11px; font-weight:600; margin-bottom:6px;">EXEMPT LAND</div><br>`
        : '';

      const isSatellite = p.detection_source === 'satellite_model';
      // Caption: "high confidence · OpenStreetMap tag" (mapped) or the satellite badge.
      const caption = isSatellite
        ? `<div style="margin-bottom:6px;"><span style="display:inline-block;background:#fde68a;color:#7c2d12;border-radius:3px;padding:1px 6px;font-size:11px;font-weight:700;">SATELLITE-DETECTED</span>
             <span style="color:#888; font-size:11px;"> ${escapeHtml(p.confidence)} confidence</span></div>`
        : ptype
        ? `<div style="color:#888; font-size:11px; margin-bottom:6px;">${p.confidence ?? ''} confidence · ${SOURCE_LABEL[p.classification_source as string] ?? p.classification_source ?? ''}</div>`
        : '';
      const yes = (b: unknown) => (b === true || b === 'true');
      const num = (x: unknown) => (x === null || x === undefined || x === '' || Number.isNaN(Number(x)) ? null : Number(x));
      const conf = num(p.model_confidence);
      const vp = num(p.validated_precision);
      const nb = num(p.nearest_building_m);
      const osmShare = num(p.osm_overlap_share);
      const evRow = (k: string, v: string) =>
        `<tr><td style="color:#666; padding: 2px 8px 2px 0;">${k}</td><td style="text-align:right; font-weight:500;">${v}</td></tr>`;
      const evidence = isSatellite ? `
        <div style="margin-top:8px; padding-top:6px; border-top:1px solid #eee; font-weight:600; font-size:12px;">Evidence</div>
        <table style="border-collapse: collapse; width: 100%; font-size:12px;">
          ${evRow('Model confidence', conf == null ? '–' : `${Math.round(conf * 100)}% (${escapeHtml(p.confidence)})`)}
          ${satelliteConfidencePrecision?.[p.confidence as string] != null
            ? evRow(`Checked accuracy, ${escapeHtml(p.confidence)}-confidence lots`, `${Math.round(satelliteConfidencePrecision[p.confidence as string] * 100)}% of area is parking`)
            : ''}
          ${evRow('Imagery', `NAIP ${escapeHtml(p.imagery_date || '2022')}, 0.6 m`)}
          ${evRow('Also in OpenStreetMap', yes(p.in_osm) ? `yes (${osmShare == null ? '' : Math.round(osmShare * 100) + '% overlap'})` : 'no')}
          ${evRow(`Measured accuracy, ${escapeHtml(p.land_use === '(no parcel)' ? 'public / exempt land' : (p.land_use || 'this land use'))}`, vp == null ? 'too few checked' : `${Math.round(vp * 100)}% of area is parking`)}
          ${evRow('Nearest building', nb == null ? '–' : (METRIC_UNITS ? `${Math.round(nb)} m` : `${Math.round(nb * 3.281)} ft`))}
        </table>
        <div style="color:#888; font-size:11px; margin-top:4px;">Model output, not a survey: outlines can be a few metres off, and some lots are missed.</div>` : '';

      // For structures/gas the surface land is developed — say so instead of "$0".
      const valueRow = (ptype === 'structure' || ptype === 'excluded')
        ? `<tr><td style="color:#666; padding: 2px 8px 2px 0;">Surface land value</td>
             <td style="text-align:right; font-weight:600; color:#888;">none (developed)</td></tr>`
        : `<tr><td style="color:#666; padding: 2px 8px 2px 0;">${VALUE_NOTICE ? (hasEff ? 'Assessed surface land value' : 'Est. assessed land value') : (hasEff ? 'Surface land value' : 'Est. land value')}</td>
             <td style="text-align:right; font-weight:600; color:${isExempt ? '#888' : '#BD0026'};">${estValue}</td></tr>`;

      new maplibregl.Popup({ maxWidth: '320px', closeButton: true })
        .setLngLat(e.lngLat)
        .setHTML(`
          <div style="font-family: system-ui, sans-serif; font-size: 13px; line-height: 1.5;">
            <div style="font-weight: 600; margin-bottom: 2px; font-size: 14px;">
              ${title}
            </div>
            ${caption}
            ${exemptBadge}
            ${popupNoticeHtml(SELECTED_CITY)}
            <table style="border-collapse: collapse; width: 100%;">
              <tr>
                <td style="color:#666; padding: 2px 8px 2px 0;">Parcel category</td>
                <td style="text-align:right; font-weight:500;">${cat}</td>
              </tr>
              <tr>
                <td style="color:#666; padding: 2px 8px 2px 0;">Area</td>
                <td style="text-align:right; font-weight:500;">${sqft} ${AREA_UNIT} (${areaBig} ${areaBigUnit})</td>
              </tr>
              <tr>
                <td style="color:#666; padding: 2px 8px 2px 0;">${VALUE_NOTICE ? 'Assessed land value' : 'Land value'} / ${AREA_UNIT}</td>
                <td style="text-align:right; font-weight:500;">${fmtPpsf(ppsf)}</td>
              </tr>
              ${valueRow}
            </table>
            ${evidence}
          </div>
        `)
        .addTo(map);
    });

      // ── Color-by radio controls ────────────────────────────────────────
      currentColorConfigs = {
        land_value_per_sqft: {
          breaks: lvBreaks,
          min: lvMin,
          max: lvMax,
          labelFn: v => `${CURRENCY}${(METRIC_UNITS ? v * SQFT_PER_SQM : v).toFixed(0)}/${AREA_UNIT}`,
        },
        parking_area_sqft: {
          breaks: areaBreaks,
          min: percentile(areaValues, 1),
          max: percentile(areaValues, 99),
          labelFn: v => METRIC_UNITS ? `${(v / SQFT_PER_SQM / 10000).toFixed(1)} ha` : `${(v / 43560).toFixed(1)} ac`,
        },
        estimated_parking_land_value: {
          breaks: estBreaks,
          min: percentile(estValues, 1),
          max: percentile(estValues, 99),
          labelFn: v => fmtCurrency(v),
        },
      };

      // Initialize legend / controls
      applyColorField(currentColorField);
      updateExemptVisibility();

      // ── Category selector + totals panel ────────────────────────────────
      const catSelect = document.getElementById('parking-category-select') as HTMLSelectElement | null;
      if (catSelect) {
        // Hide the selector for legacy datasets that lack classification.
        catSelect.style.display = hasClassification ? '' : 'none';
        if (hasClassification) {
          catSelect.value = selectedCategory;
          catSelect.onchange = () => {
            selectedCategory = (catSelect.value as ParkingCategory) || 'surface';
            refreshCategoryUI();
          };
        }
      }
      // Regions first: the totals, the filter and the opening camera all follow the visible regions.
      setupParkingRegionWidget();
      refreshCategoryUI();

      // ── Fit map to the visible lots (unless a shared link or the previous tab set the camera) ──
      if (!restoredParkingCamera && !startCamera) {
        const visible = visibleRegionFeatures();
        const box = bbox({ type: 'FeatureCollection', features: visible.length ? visible : loadedFeatures });
        if (box) map.fitBounds([[box[0], box[1]], [box[2], box[3]]], { padding: 40 });
      }

      // Keep the integrated map stable after the surrounding summary/table layout resolves.
      map.resize();
      requestAnimationFrame(() => map.resize());
      window.setTimeout(() => map.resize(), 120);

      loadedCityKey = SELECTED_CITY;
      hideLoading();

    } catch (err) {
      if (isAbortError(err) || !isLoadActive(loadToken, controller)) {
        return;
      }
      hideLoading();
      loadedCityKey = null;
      destroyParkingMap();
      console.error('[parking] Failed to load parking data:', err);
      if (PARKING_DATA_SOURCE === 'satellite') {
        // Satellite layer not uploaded (or unreadable): fall back to the OSM layer instead of
        // showing "no parking data", and say why.
        const url = new URL(window.location.href);
        url.searchParams.set('psrc', 'osm');
        url.searchParams.set('psrc_missing', '1');
        window.location.replace(url.toString());
        return;
      }
      parkingContent!.style.display = 'none';
      noDataState!.style.display = '';
    }
  })().finally(() => {
    if (parkingLoadController === controller) {
      parkingLoadController = null;
    }
    if (parkingLoadToken === loadToken) {
      parkingInitPromise = null;
      hideLoading();
    }
  });

  return parkingInitPromise;
}

export function getParkingMap(): maplibregl.Map | null {
  return parkingMap;
}

export function resizeParkingWorkspace() {
  parkingMap?.resize();
}

export function cancelParkingWorkspaceLoad() {
  parkingLoadController?.abort();
  parkingLoadController = null;
  parkingInitPromise = null;
  hideLoading();
}

/** Camera handed over from the tab the user is leaving, so the parking map opens where they
 *  were instead of zooming out to the whole dataset and back in. */
export type ParkingCameraHint = { center: [number, number]; zoom: number; bearing: number };
let cameraHint: ParkingCameraHint | null = null;

export function initParkingWorkspace(hint?: ParkingCameraHint | null) {
  cameraHint = hint ?? null;
  return runParkingWorkspace();
}
