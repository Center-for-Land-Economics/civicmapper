/**
 * Views over county bakes (docs/county-primitive.md): the frontend half of "counties are the data
 * primitive, cities / districts are views".
 *
 * A view (cities/<key>.json with `bake` + optional `focus`) loads its bake's single PMTiles archive
 * and differs from a legacy city only in what it emphasises. This module adds, for views only:
 *
 *   - focus bounds: the map opens on the focus region (bounds precomputed in src/bakes/<bake>.json),
 *   - ghost layers: regions switched off in the region panel draw as flat grey context instead of
 *     vanishing, so a city reads as "Plano, within its counties" (stats still cover only the lit
 *     regions; the ghost is purely visual),
 *   - the focus outline,
 *   - clickable places: counties plus every region of the active slice (cities, districts…),
 *     drawn as dashed outlines with names; click a name or hover / click a boundary to go there
 *     (see "Overlays" below),
 *   - the breadcrumb under the city name: which counties are loaded, a switcher listing every view
 *     in the bake, the value sources, and a notice when the focus is only partly loaded.
 *
 * ONE notion of "where you are": the region panel's state (active group + lit regions). The title,
 * the switcher's current marker, the focus outline, the jump labels and the URL are all derived
 * from it, and every way of moving (panel eyes, switcher, map labels, back/forward) changes it.
 * Moving to another view of the SAME bake happens in place (no reload): it just lights that
 * view's region and fits the map. The URL is ?city=<view> when the state is exactly a view's
 * focus, else ?city=<view>&g=<field>&r=<region>&r=… so any state can be shared and restored.
 *
 * Legacy cities (no `bake`) are untouched: every export is a no-op for them.
 */
import type * as maplibregl from 'maplibre-gl';
import { BAKES, CITIES, viewsInBake, type BakeDef, type CityKey } from './cities';
import { SELECTED_CITY } from './config';
import * as jurisdiction from './jurisdiction';

const GHOST_LOW = 'view-ghost-low';
const GHOST = 'view-ghost';
const FOCUS_SRC = 'view-focus';

const def = CITIES[SELECTED_CITY];
const bake: BakeDef | null = def?.bake ? BAKES[def.bake] ?? null : null;

export function isView(): boolean {
  return !!bake;
}

type Bounds = [[number, number], [number, number]];

/** Union of the precomputed bounds of `regions` in `field`; null if none are known. */
function regionsBounds(field: string, regions: string[]): Bounds | null {
  const bs = regions.map(r => bake?.bounds?.[field]?.[r]).filter(Boolean) as number[][];
  if (!bs.length) return null;
  return [[Math.min(...bs.map(x => x[0])), Math.min(...bs.map(x => x[1]))],
          [Math.max(...bs.map(x => x[2])), Math.max(...bs.map(x => x[3]))]];
}

/** The place the URL asks for: ?g=<field>&r=<region>… (g alone = every region of that group),
 *  over the view's own focus. */
function urlPlace(): { field: string; regions: string[] | 'all' } | null {
  const q = new URLSearchParams(window.location.search);
  const field = q.get('g');
  const regions = q.getAll('r');
  if (field && bake?.groups.some(g => g.field === field)) return { field, regions: regions.length ? regions : 'all' };
  return def?.focus ? { field: def.focus.field, regions: [def.focus.value] } : null;
}

function allRegions(field: string): string[] { return Object.keys(bake?.bounds?.[field] || {}); }

/** [[w,s],[e,n]] the map opens on: the URL's / view's place, else the whole bake. Null for
 *  legacy cities. */
export function focusBounds(): Bounds | null {
  if (!bake) return null;
  const p = urlPlace();
  return (p && regionsBounds(p.field, p.regions === 'all' ? allRegions(p.field) : p.regions))
    ?? regionsBounds('county', allRegions('county'));
}

/** Restore a shared ?g=&r= state. Call right after the region panel is configured. */
export function applyUrlState() {
  if (!bake) return;
  const q = new URLSearchParams(window.location.search);
  const p = urlPlace();
  if (p && q.get('g')) jurisdiction.setState(p.field, p.regions);
  refresh();
}

function viewUrl(key: CityKey): string {
  const u = new URL(window.location.href);
  u.searchParams.set('city', key);
  u.searchParams.delete('g');
  u.searchParams.delete('r');
  u.hash = '';  // the camera belongs to the old view
  return u.toString();
}

/** A one-county bake has no County group in the region panel (the panel drops groups with fewer
 *  than two regions), so there "the county" means the whole bake: every region of whichever group
 *  is active. True when (field, regions) names that. */
function isWholeBake(field: string, regions: string[] | 'all'): boolean {
  if (field !== 'county' || jurisdiction.getGroupFields().includes('county')) return false;
  const counties = allRegions('county');
  return regions === 'all' || (counties.length > 0 && counties.every(c => regions.includes(c)));
}

/** jurisdiction.setState, except that a whole-bake county place (see isWholeBake) lights every
 *  region of the active group instead of failing. */
function show(field: string, regions: string[] | 'all'): boolean {
  if (isWholeBake(field, regions)) return jurisdiction.setState(jurisdiction.getActiveField(), 'all');
  return jurisdiction.setState(field, regions);
}

/** Bounds of a place, the whole bake for a whole-bake county place. */
function placeBounds(field: string, regions: string[] | 'all'): Bounds | null {
  if (isWholeBake(field, regions)) return regionsBounds('county', allRegions('county'));
  return regionsBounds(field, regions === 'all' ? allRegions(field) : regions);
}

/** The view key whose focus is exactly this place (a single lit region of `field`, or everything
 *  lit when the view is a one-county bake's county), if any. */
function viewFor(field: string, regions: string[], all = false): CityKey | null {
  if (!def?.bake) return null;
  const views = viewsInBake(def.bake);
  if (all) {
    const whole = views.find(k => { const f = CITIES[k].focus; return !!f && isWholeBake(f.field, [f.value]); });
    if (whole) return whole;
  }
  if (regions.length !== 1) return null;
  return views.find(k => CITIES[k].focus?.field === field
    && CITIES[k].focus?.value === regions[0]) ?? null;
}

/** The current place: active group + its lit regions in panel order. */
function currentPlace(): { field: string; regions: string[]; all: boolean } | null {
  if (!bake || !jurisdiction.isActive()) return null;
  const lit = jurisdiction.getSelected();
  const ordered = jurisdiction.getActiveRegions();
  const regions = ordered.filter(r => lit.has(r));
  return { field: jurisdiction.getActiveField(), regions, all: regions.length === ordered.length };
}

/** "Plano" / "Plano + Frisco" / "Plano + 4 more" / the bake label when everything is lit. */
function placeTitle(p: { regions: string[]; all: boolean }): string {
  if (p.all || !bake) return bake?.label ?? '';
  const r = p.regions;
  if (!r.length) return 'No areas shown';
  if (r.length <= 3) return r.join(' + ');
  return `${r[0]} + ${r.length - 1} more`;
}

let mapRef: maplibregl.Map | null = null;
/** go() sets this so the refresh its setState() triggers records a NEW history entry (back works)
 *  instead of rewriting the current one. */
let pushNext = false;

/** Re-derive everything shown from the current place; push=true records a history entry. */
function refresh(push = false) {
  const p = currentPlace();
  if (!p) return;
  // Title (what the report/PDF code reads too) and the switcher.
  const nameEl = document.getElementById('cityName');
  if (nameEl) nameEl.textContent = `${placeTitle(p)}, ${def.displayRegion ?? def.state.toUpperCase()}`;
  const here = viewFor(p.field, p.regions, p.all);
  document.querySelectorAll<HTMLElement>('#viewCrumb .vc-item').forEach(el => {
    const on = el.dataset.view === here;
    el.classList.toggle('is-current', on);
    if (on) el.setAttribute('aria-current', 'page'); else el.removeAttribute('aria-current');
  });
  const crumbLabel = document.querySelector<HTMLElement>('#viewCrumb .vc-label');
  if (crumbLabel) crumbLabel.textContent = p.all ? 'Switch place' : `in ${bake!.label}`;
  const partialEl = document.getElementById('cityPartial');
  const partial = p.all ? [] : p.regions.filter(r => bake!.partial?.[p.field]?.includes(r));
  if (partialEl) {
    partialEl.hidden = !partial.length;
    const tip = partial.length
      ? `${partial.join(', ')} ${partial.length > 1 ? 'extend' : 'extends'} beyond ${bake!.label}; only the loaded part is shown and counted.`
      : '';
    partialEl.dataset.tip = tip;
    partialEl.setAttribute('aria-label', tip);
  }
  // URL: the matching view's own key, else the explicit state.
  const u = new URL(window.location.href);
  u.searchParams.delete('g');
  u.searchParams.delete('r');
  if (here) u.searchParams.set('city', here);
  else {
    u.searchParams.set('g', p.field);
    if (!p.all) for (const r of p.regions) u.searchParams.append('r', r);
  }
  push = push || pushNext;
  pushNext = false;
  if (u.toString() !== window.location.href) {
    if (push) history.pushState(null, '', u); else history.replaceState(null, '', u);
  }
  refreshMapOverlays(p);
}

/** Move to another place. Same bake: in place (light it, fit the map, history entry); another
 *  bake: a normal page load. */
function go(key: CityKey) {
  const v = CITIES[key];
  if (!v) return;
  if (v.bake !== def.bake || !v.focus) {
    window.location.href = viewUrl(key);
    return;
  }
  pushNext = true;
  if (!show(v.focus.field, [v.focus.value])) {
    pushNext = false;
    window.location.href = viewUrl(key);
    return;
  }
  fitTo(v.focus.field, [v.focus.value]);
}

function fitTo(field: string, regions: string[] | 'all') {
  const b = placeBounds(field, regions);
  if (b && mapRef) mapRef.fitBounds(b, { padding: 40, duration: 700 });
}

/** Back / forward: re-apply the place in the URL. */
function onPopState() {
  const q = new URLSearchParams(window.location.search);
  const key = q.get('city') || '';
  const v = CITIES[key];
  let field: string | null = q.get('g');
  let regions: string[] | 'all' = q.getAll('r');
  if (field && !regions.length) regions = 'all';
  if (!field && v?.bake === def.bake && v.focus) { field = v.focus.field; regions = [v.focus.value]; }
  if (!field || !regions.length) return;
  if (show(field, regions)) fitTo(field, regions);
}

// ── Ghost layers (context for hidden regions) ────────────────────────────────────────────────

/** Add flat grey fills under the value layers, drawing whatever the region filter hides. */
function addGhostLayers(map: maplibregl.Map, o: LayerIds) {
  if (map.getLayer(GHOST)) return;
  const low = map.getLayer(o.hexLayerId) as any;
  const hi = map.getLayer(o.parcelLayerId) as any;
  const paint = { 'fill-color': '#8b949e', 'fill-opacity': 0.32, 'fill-outline-color': 'rgba(0,0,0,0)' };
  const nothing = ['boolean', false] as any;  // until the first updateGhost()
  if (low) {
    map.addLayer({ id: GHOST_LOW, type: 'fill', source: o.sourceId, 'source-layer': 'parcels_low',
      ...(low.maxzoom != null && low.maxzoom < 24 ? { maxzoom: low.maxzoom } : {}), filter: nothing, paint } as any,
      o.hexLayerId);
  }
  map.addLayer({ id: GHOST, type: 'fill', source: o.sourceId, 'source-layer': 'parcels',
    ...(hi?.minzoom ? { minzoom: hi.minzoom } : {}), filter: nothing, paint } as any,
    low ? o.hexLayerId : o.parcelLayerId);
}

/** Point the ghost layers at the complement of the region filter `sel` (main's applyExtrusion). */
export function updateGhost(map: maplibregl.Map, sel: any | null) {
  if (!bake) return;
  const f = sel ? ['!', sel] : ['boolean', false];
  if (map.getLayer(GHOST)) map.setFilter(GHOST, f as any);
  if (map.getLayer(GHOST_LOW)) map.setFilter(GHOST_LOW, f as any);
}

// ── Overlays: focus outline + clickable places ───────────────────────────────────────────────
//
// Two tiers of places you can click to go to: COUNTIES (this bake's, plus counties of other bakes,
// at metro zoom) and the ACTIVE SLICE (whatever group the region panel is on: cities by default,
// or senate / congressional / school / council districts…). Every region of the slice is
// clickable, not only those with a view file: "go" just lights that region (the URL becomes its
// view key when one exists, else ?g=&r=). While the panel is on County, the slice tier keeps the
// last non-county group so the finer places stay clickable.
//
// Each tier draws a thin outline, a name label, and an invisible wide hit line along every
// boundary. Hovering a boundary highlights the region on the cursor's side of it (a shared edge
// belongs to two) and shows its name; click goes there, shift-click adds / removes it from the
// lit set. The name labels are the ONE label set on the map for views (the region panel's
// "Overlay labels" checkbox is hidden here; its coloured squares stay for comparing regions).

const PLACE_SRC = 'view-places';
const PLACE_LABEL_SRC = 'view-place-labels';
const TIERS = ['county', 'slice'] as const;
type Tier = typeof TIERS[number];
const NONE_REGION = '(None)';
interface PlaceProps { tier: Tier; field: string; name: string; label: string; view?: string }

const overlayCache = new Map<string, Promise<any>>();
function loadGeojson(file: string): Promise<any> {
  const url = `${import.meta.env.BASE_URL}${file}`;
  if (!overlayCache.has(url)) {
    overlayCache.set(url, fetch(url).then(r => (r.ok ? r.json() : { features: [] })).catch(() => ({ features: [] })));
  }
  return overlayCache.get(url)!;
}

function overlayFor(field: string): string | null {
  return bake?.groups.find(g => g.field === field)?.overlayUrl ?? null;
}

/** A label point for a (multi)polygon: the bbox centre of its largest part. Good enough for the
 *  pilot; swap for a pole-of-inaccessibility if labels land outside ragged shapes. */
function labelPoint(geom: any): [number, number] | null {
  let best: [number, number] | null = null;
  let bestArea = -1;
  for (const p of polygonsOf(geom)) {
    const ring = p[0] || [];
    let w = Infinity, s = Infinity, e = -Infinity, n = -Infinity;
    for (const [x, y] of ring) { w = Math.min(w, x); e = Math.max(e, x); s = Math.min(s, y); n = Math.max(n, y); }
    const a = (e - w) * (n - s);
    if (a > bestArea) { bestArea = a; best = [(w + e) / 2, (s + n) / 2]; }
  }
  return best;
}

function polygonsOf(geom: any): number[][][][] {
  return geom?.type === 'Polygon' ? [geom.coordinates] : geom?.type === 'MultiPolygon' ? geom.coordinates : [];
}
function inRing(pt: number[], ring: number[][]): boolean {
  let c = false;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const [xi, yi] = ring[i], [xj, yj] = ring[j];
    if ((yi > pt[1]) !== (yj > pt[1]) && pt[0] < ((xj - xi) * (pt[1] - yi)) / (yj - yi) + xi) c = !c;
  }
  return c;
}
function inGeom(pt: number[], geom: any): boolean {
  return polygonsOf(geom).some(p => inRing(pt, p[0]) && !p.slice(1).some(h => inRing(pt, h)));
}

function addFocusOutline(map: maplibregl.Map) {
  if (map.getSource(FOCUS_SRC)) return;
  map.addSource(FOCUS_SRC, { type: 'geojson', data: { type: 'FeatureCollection', features: [] } });
  map.addLayer({ id: 'view-focus-halo', type: 'line', source: FOCUS_SRC,
    paint: { 'line-color': '#ffffff', 'line-width': 5, 'line-opacity': 0.85 } });
  map.addLayer({ id: 'view-focus-line', type: 'line', source: FOCUS_SRC,
    paint: { 'line-color': '#111827', 'line-width': 2 } });
}

/** The group the slice tier shows: the panel's group, or (while it is on County) the last other. */
let sliceField: string | null = null;
let builtSlice: string | null = null;
const geomByKey = new Map<string, any>();
const placeKey = (p: { tier: string; name: string }) => `${p.tier}|${p.name}`;
let countyFeatures: any[] | null = null;

function defaultSlice(): string | null {
  const fields = bake?.groups.map(g => g.field).filter(f => f !== 'county' && overlayFor(f)) ?? [];
  return fields.includes('jurisdiction') ? 'jurisdiction' : fields[0] ?? null;
}

async function countyTier(): Promise<any[]> {
  if (countyFeatures) return countyFeatures;
  const out: any[] = [];
  const own = overlayFor('county');
  if (own) {
    for (const f of (await loadGeojson(own)).features || []) {
      const name = f.properties?.name;
      if (name && name !== NONE_REGION) out.push({ type: 'Feature', geometry: f.geometry,
        properties: { tier: 'county', field: 'county', name, label: name } as PlaceProps });
    }
  }
  // Counties of OTHER bakes (county-index.geojson lists every county of every bake): a page load.
  const idx = await loadGeojson('county-index.geojson');
  for (const c of idx.features || []) {
    const p = c.properties || {};
    if (p.bake === def.bake || !CITIES[p.view]) continue;
    out.push({ type: 'Feature', geometry: c.geometry,
      properties: { tier: 'county', field: '', name: `${p.bake}:${p.name}`, label: p.name, view: p.view } as PlaceProps });
  }
  return (countyFeatures = out);
}

async function sliceTier(field: string | null): Promise<any[]> {
  const file = field && overlayFor(field);
  if (!file) return [];
  return ((await loadGeojson(file)).features || [])
    .filter((f: any) => f.properties?.name && f.properties.name !== NONE_REGION)
    .map((f: any) => ({ type: 'Feature', geometry: f.geometry,
      properties: { tier: 'slice', field, name: f.properties.name, label: f.properties.name } as PlaceProps }));
}

let placesGen = 0;
/** (Re)fill the place sources when the slice group changes. */
async function rebuildPlaces(map: maplibregl.Map) {
  if (builtSlice === sliceField && map.getSource(PLACE_SRC)) return;
  const gen = ++placesGen;
  const want = sliceField;
  const feats = [...await countyTier(), ...await sliceTier(want)];
  if (gen !== placesGen) return;
  builtSlice = want;
  geomByKey.clear();
  for (const f of feats) geomByKey.set(placeKey(f.properties), f.geometry);
  const labels = feats.map(f => ({ type: 'Feature', properties: f.properties,
    geometry: { type: 'Point', coordinates: labelPoint(f.geometry) } })).filter(l => l.geometry.coordinates);
  (map.getSource(PLACE_SRC) as any)?.setData({ type: 'FeatureCollection', features: feats });
  (map.getSource(PLACE_LABEL_SRC) as any)?.setData({ type: 'FeatureCollection', features: labels });
}

let outlineGen = 0;
/** Outline the lit regions (none when everything is lit); keep the slice tier on the panel's
 *  group; hide labels / hit lines of regions already lit. */
async function refreshMapOverlays(p: { field: string; regions: string[]; all: boolean }) {
  const map = mapRef;
  if (!map) return;
  if (p.field !== 'county' && overlayFor(p.field)) sliceField = p.field;
  else if (!sliceField) sliceField = defaultSlice();
  rebuildPlaces(map).catch(err => console.warn('[views] places', err));
  const gen = ++outlineGen;
  const file = overlayFor(p.field);
  const gj = file && !p.all ? await loadGeojson(file) : { features: [] };
  if (gen !== outlineGen) return;  // a newer change won
  const lit = p.all ? [] : p.regions;
  const litSet = new Set(lit);
  const features = (gj.features || []).filter((x: any) => litSet.has(x.properties?.name));
  (map.getSource(FOCUS_SRC) as any)?.setData({ type: 'FeatureCollection', features });
  const notLit = ['!', ['all', ['==', ['get', 'field'], p.field], ['in', ['get', 'name'], ['literal', lit]]]];
  for (const tier of TIERS) {
    for (const id of [`view-place-label-${tier}`, `view-place-hit-${tier}`]) {
      if (map.getLayer(id)) map.setFilter(id, ['all', ['==', ['get', 'tier'], tier], notLit] as any);
    }
  }
}

/** The place under the cursor: a label wins; on a boundary, the region on the cursor's side
 *  (slice before county). Null when nothing clickable is there. */
function placeAt(map: maplibregl.Map, point: { x: number; y: number }, lngLat?: { lng: number; lat: number }): PlaceProps | null {
  const layers = TIERS.flatMap(t => [`view-place-label-${t}`, `view-place-hit-${t}`]).filter(id => map.getLayer(id));
  if (!layers.length) return null;
  let fs: any[] = [];
  try { fs = map.queryRenderedFeatures([point.x, point.y] as any, { layers }); } catch { return null; }
  if (!fs.length) return null;
  const ll = lngLat ? [lngLat.lng, lngLat.lat] : null;
  // Regions already lit are not destinations (their layer filter may lag a state change).
  const cur = currentPlace();
  const lit = cur && !cur.all ? new Set(cur.regions) : new Set<string>();
  fs = fs.filter(f => !(cur && f.properties?.field === cur.field && lit.has(f.properties?.name)));
  const label = fs.find(f => f.layer.id.startsWith('view-place-label'));
  if (label) return label.properties as PlaceProps;
  for (const tier of ['slice', 'county']) {
    const c = fs.filter(f => f.properties?.tier === tier);
    if (!c.length) continue;
    const inside = ll && c.find(f => inGeom(ll, geomByKey.get(placeKey(f.properties))));
    return (inside || c[0]).properties as PlaceProps;
  }
  return null;
}

/** For the parcel click handlers: true when this click is a place navigation, not a parcel. */
export function placeHitAt(map: maplibregl.Map, point: { x: number; y: number }): boolean {
  return !!(bake && map === mapRef && placeAt(map, point));
}

function goPlace(p: PlaceProps, add: boolean) {
  if (p.view) { window.location.href = viewUrl(p.view); return; }
  const cur = currentPlace();
  let regions = [p.name];
  if (add && cur && cur.field === p.field && !cur.all) {
    const s = new Set(cur.regions);
    if (s.has(p.name)) s.delete(p.name); else s.add(p.name);
    if (!s.size) return;
    regions = jurisdiction.getActiveRegions().filter(r => s.has(r));
  }
  pushNext = true;
  if (!show(p.field, regions)) { pushNext = false; return; }
  fitTo(p.field, regions);
}

function addPlaces(map: maplibregl.Map) {
  if (!bake || map.getSource(PLACE_SRC)) return;
  const empty = { type: 'FeatureCollection', features: [] } as any;
  map.addSource(PLACE_SRC, { type: 'geojson', data: empty });
  map.addSource(PLACE_LABEL_SRC, { type: 'geojson', data: empty });
  // Counties read at metro zoom; the slice from the whole bake down to the parcels.
  const zoomed = (tier: Tier) => (tier === 'county' ? { maxzoom: 11 } : { maxzoom: 14 });
  for (const tier of TIERS) {
    const isCounty = tier === 'county';
    map.addLayer({ id: `view-place-line-${tier}`, type: 'line', source: PLACE_SRC, ...zoomed(tier),
      filter: ['==', ['get', 'tier'], tier],
      paint: { 'line-color': '#475569', 'line-width': isCounty ? 1.6 : 1.1,
               'line-dasharray': [3, 2], 'line-opacity': isCounty ? 0.85 : 0.7 } } as any);
    map.addLayer({ id: `view-place-hover-${tier}`, type: 'line', source: PLACE_SRC, ...zoomed(tier),
      filter: ['==', ['get', 'name'], '\u0000'],
      paint: { 'line-color': '#2563eb', 'line-width': 3 } } as any);
    // Invisible wide strip along every boundary: the hover / click target.
    map.addLayer({ id: `view-place-hit-${tier}`, type: 'line', source: PLACE_SRC, ...zoomed(tier),
      filter: ['==', ['get', 'tier'], tier],
      paint: { 'line-color': '#000000', 'line-width': 12, 'line-opacity': 0 } } as any);
  }
  for (const tier of ['slice', 'county'] as Tier[]) {  // counties placed first (added last)
    map.addLayer({ id: `view-place-label-${tier}`, type: 'symbol', source: PLACE_LABEL_SRC, ...zoomed(tier),
      filter: ['==', ['get', 'tier'], tier],
      layout: { 'text-field': ['concat', ['get', 'label'], '  ›'], 'text-font': ['Noto Sans Regular'],
                'text-size': tier === 'county' ? 13 : 12, 'text-allow-overlap': false, 'text-padding': 4,
                'text-max-width': 9 },
      paint: { 'text-color': '#1e3a8a', 'text-halo-color': '#ffffff', 'text-halo-width': 2 } } as any);
  }

  const tip = document.createElement('div');
  tip.className = 'view-place-tip';
  tip.hidden = true;
  map.getContainer().appendChild(tip);
  let hovered = '';
  const setHover = (p: PlaceProps | null, pt?: { x: number; y: number }) => {
    const key = p ? placeKey(p) : '';
    if (key !== hovered) {
      hovered = key;
      for (const tier of TIERS) {
        map.setFilter(`view-place-hover-${tier}`, p && p.tier === tier
          ? ['all', ['==', ['get', 'tier'], tier], ['==', ['get', 'name'], p.name]] as any
          : ['==', ['get', 'name'], '\u0000'] as any);
      }
      map.getCanvas().style.cursor = p ? 'pointer' : '';
      if (p) {
        const cur = currentPlace();
        const canAdd = !p.view && cur && cur.field === p.field && !cur.all;
        tip.innerHTML = `<b>${esc(p.label)}</b> ›${canAdd ? '<span>shift-click to add</span>' : ''}`;
      }
      tip.hidden = !p;
    }
    if (p && pt) { tip.style.left = `${pt.x + 14}px`; tip.style.top = `${pt.y + 12}px`; }
  };
  let raf = 0;
  let last: any = null;
  map.on('mousemove', (e: any) => {
    last = e;
    if (raf) return;
    raf = requestAnimationFrame(() => {
      raf = 0;
      if (e.originalEvent?.buttons) { setHover(null); return; }  // dragging the map
      setHover(placeAt(map, last.point, last.lngLat), last.point);
    });
  });
  map.getCanvas().addEventListener('mouseleave', () => setHover(null));
  map.on('movestart', () => setHover(null));
  map.on('click', (e: any) => {
    if (e.originalEvent?.shiftKey) return;  // handled below
    const p = placeAt(map, e.point, e.lngLat);
    if (!p) return;
    if (raf) { cancelAnimationFrame(raf); raf = 0; }
    setHover(null);
    goPlace(p, false);
  });
  // Shift-click: MapLibre starts a box zoom on shift + mousedown and swallows the click, so
  // catch a shift press-and-release that didn't move on the canvas ourselves.
  const box = map.getCanvasContainer();
  let down: { x: number; y: number } | null = null;
  box.addEventListener('mousedown', (ev) => { down = ev.shiftKey && ev.button === 0 ? { x: ev.clientX, y: ev.clientY } : null; }, true);
  box.addEventListener('mouseup', (ev) => {
    const d = down; down = null;
    if (!d || !ev.shiftKey || Math.hypot(ev.clientX - d.x, ev.clientY - d.y) > 4) return;
    const r = map.getCanvas().getBoundingClientRect();
    const point = { x: ev.clientX - r.left, y: ev.clientY - r.top };
    const p = placeAt(map, point, map.unproject([point.x, point.y] as any));
    if (!p) return;
    if (raf) { cancelAnimationFrame(raf); raf = 0; }
    setHover(null);
    goPlace(p, true);
  }, true);
}

export interface LayerIds { sourceId: string; hexLayerId: string; parcelLayerId: string }

/** Call once the PMTiles value layers exist (and the region panel is configured). */
export function initMap(map: maplibregl.Map, ids: LayerIds) {
  if (!bake) return;
  mapRef = map;
  addGhostLayers(map, ids);
  // The region filter may already be applied (applyExtrusion ran before these layers existed).
  if (jurisdiction.isActive()) updateGhost(map, jurisdiction.selectedClause());
  addFocusOutline(map);
  addPlaces(map);
  bindPlaceLabels(map);
  refresh();
}

/** The region panel's "Aa" toggle shows/hides the clickable place names (remembered). The
 *  boundary lines stay clickable either way. */
function bindPlaceLabels(map: maplibregl.Map) {
  let on = true;
  try { on = localStorage.getItem('cm.mapLabels') !== '0'; } catch {}
  jurisdiction.bindMapLabels((show) => {
    for (const tier of TIERS) {
      const id = `view-place-label-${tier}`;
      if (map.getLayer(id)) map.setLayoutProperty(id, 'visibility', show ? 'visible' : 'none');
    }
    try { localStorage.setItem('cm.mapLabels', show ? '1' : '0'); } catch {}
  }, on);
}

// ── Breadcrumb + switcher ────────────────────────────────────────────────────────────────────

const KIND_TITLES: Record<string, string> = { county: 'Counties', city: 'Cities & towns', district: 'Districts' };

function esc(s: string) { return s.replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]!)); }

/** Insert the "Collin + Denton Counties ▾" line under the city name. */
export function buildBreadcrumb() {
  if (!bake) return;
  const nameEl = document.getElementById('cityName');
  if (!nameEl || document.getElementById('viewCrumb')) return;
  ensureStyle();

  const byKind: Record<string, CityKey[]> = { county: [], city: [], district: [] };
  for (const k of viewsInBake(def.bake!)) {
    const v = CITIES[k];
    const kind = v.kind || (v.focus?.field === 'county' ? 'county' : v.focus?.field === 'jurisdiction' ? 'city' : 'district');
    (byKind[kind] ||= []).push(k);
  }
  const sections = Object.entries(byKind).filter(([, ks]) => ks.length).map(([kind, ks]) => `
      <div class="vc-section">${esc(KIND_TITLES[kind] || kind)}</div>
      ${ks.map(k => `<a class="vc-item" data-view="${esc(k)}" href="${esc(viewUrl(k))}">${esc(CITIES[k].displayName)}</a>`).join('')}`).join('');
  const sources = bake.sources.map(s => `${esc(s.label)} (${s.year})`).join(' · ');
  const multiSource = new Set(bake.sources.map(s => s.label)).size > 1;

  const wrap = document.createElement('div');
  wrap.id = 'viewCrumb';
  wrap.className = 'view-crumb';
  wrap.innerHTML = `
    <button type="button" class="vc-btn" aria-expanded="false" aria-haspopup="true">
      <span class="vc-label">in ${esc(bake.label)}</span> <span aria-hidden="true">▾</span>
    </button>
    <div class="vc-menu" role="menu" hidden>
      ${sections}
      <div class="vc-foot">Values: ${sources}.${multiSource
        ? ' Appraisal districts value property independently, so compare across county lines with care.' : ''}</div>
    </div>`;
  // City name + ◐ marker share a row; the marker is a sibling (not a child) because other code
  // rewrites #cityName's textContent and reads it back for reports.
  const row = document.createElement('div');
  row.className = 'view-city-row';
  nameEl.insertAdjacentElement('beforebegin', row);
  row.appendChild(nameEl);
  const mark = document.createElement('span');
  mark.id = 'cityPartial';
  mark.className = 'view-city-partial';
  mark.textContent = '◐';
  mark.tabIndex = 0;
  mark.setAttribute('role', 'img');
  mark.hidden = true;
  row.appendChild(mark);
  row.insertAdjacentElement('afterend', wrap);

  const btn = wrap.querySelector<HTMLButtonElement>('.vc-btn')!;
  const menu = wrap.querySelector<HTMLElement>('.vc-menu')!;
  const setOpen = (open: boolean) => { menu.hidden = !open; btn.setAttribute('aria-expanded', String(open)); };
  btn.addEventListener('click', (e) => { e.stopPropagation(); setOpen(menu.hidden); });
  document.addEventListener('click', (e) => { if (!wrap.contains(e.target as Node)) setOpen(false); });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') setOpen(false); });
  // Same-bake entries move in place; plain clicks only (new-tab / modified clicks keep the href).
  menu.addEventListener('click', (e) => {
    const a = (e.target as HTMLElement).closest<HTMLAnchorElement>('a.vc-item');
    const me = e as MouseEvent;
    if (!a || me.button !== 0 || me.metaKey || me.ctrlKey || me.shiftKey || me.altKey) return;
    e.preventDefault();
    setOpen(false);
    go(a.dataset.view as CityKey);
  });
  jurisdiction.subscribe(() => refresh(false));
  window.addEventListener('popstate', onPopState);
}

function ensureStyle() {
  if (document.getElementById('view-crumb-style')) return;
  const st = document.createElement('style');
  st.id = 'view-crumb-style';
  st.textContent = `
    .view-crumb { position: relative; margin-top: -6px; }
    .view-crumb .vc-btn { border: none; background: none; padding: 0; cursor: pointer; font: inherit;
      font-size: var(--text-sm, 13px); color: var(--text-secondary, #475569); }
    .view-crumb .vc-btn:hover { color: var(--accent-primary, #2563eb); text-decoration: underline; }
    .view-city-row { display: flex; align-items: center; gap: 8px; min-width: 0; }
    .view-city-row > .view-city-name { min-width: 0; }
    .view-city-partial { position: relative; flex: none; font-size: 1.5rem; line-height: 1; color: #475569; cursor: help; outline: none; }
    .view-city-partial[hidden] { display: none; }
    .view-city-partial::after { content: attr(data-tip); position: absolute; left: 50%; top: calc(100% + 8px); transform: translateX(-50%);
      width: max-content; max-width: 260px; padding: 6px 9px; border-radius: 6px; background: #0f172a; color: #fff;
      font-size: 12px; font-weight: 500; line-height: 1.35; white-space: normal; z-index: 20; pointer-events: none;
      opacity: 0; transition: opacity .12s; }
    .view-city-partial:hover::after, .view-city-partial:focus-visible::after { opacity: 1; }
    .view-crumb .vc-menu { position: absolute; z-index: var(--z-dropdown, 1000); top: calc(100% + 4px); left: 0;
      min-width: 240px; max-height: 60vh; overflow-y: auto; padding: 6px 0;
      background: var(--bg-elevated, #fff); border: 1px solid var(--border-default, #d8dee9);
      border-radius: var(--radius-md, 8px); box-shadow: var(--shadow-lg, 0 8px 24px rgba(0,0,0,.15)); }
    .view-crumb .vc-section { font-size: var(--text-xs, 12px); font-weight: 600; text-transform: uppercase;
      letter-spacing: .04em; color: var(--text-tertiary, #64748b); padding: 8px 12px 2px; }
    .view-crumb .vc-item { display: block; padding: 4px 12px; font-size: var(--text-sm, 13px);
      color: var(--text-primary, #0f172a); text-decoration: none; }
    .view-crumb a.vc-item:hover { background: var(--bg-surface, #f1f5f9); }
    .view-crumb .vc-item.is-current { font-weight: 600; }
    .view-crumb .vc-item.is-current::before { content: '● '; color: var(--accent-primary, #2563eb); }
    .view-place-tip { position: absolute; z-index: 5; pointer-events: none; padding: 3px 8px;
      background: rgba(255,255,255,.96); border: 1px solid #cbd5e1; border-radius: 6px;
      font-size: 12px; color: #1e3a8a; box-shadow: 0 2px 6px rgba(0,0,0,.12); white-space: nowrap; }
    .view-place-tip[hidden] { display: none; }
    .view-place-tip span { display: block; font-size: 11px; color: #64748b; }
    .view-crumb .vc-foot { font-size: var(--text-xs, 12px); color: var(--text-tertiary, #64748b);
      border-top: 1px solid var(--border-default, #d8dee9); margin-top: 6px; padding: 8px 12px 2px; line-height: 1.35; }`;
  document.head.appendChild(st);
}
