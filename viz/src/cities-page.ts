/**
 * City-picker page: a contained MapLibre map (OpenStreetMap basemap) with a dot per
 * supported city, plus a searchable, state-grouped list. Hovering a list row (or the
 * dot itself) pops a name pill above the dot; a list-row hover also makes the dot hop,
 * turn red, and rise above its neighbours. Nearby dots merge into numbered cluster
 * bubbles when zoomed out; clicking one zooms in until it splits. Dots and rows jump to
 * app.html?city=<key>.
 * City metadata (names, states, coords) all comes from the registry in cities.ts.
 */
import 'maplibre-gl/dist/maplibre-gl.css';
import * as maplibregl from 'maplibre-gl';
import './maplibre-worker';
import { CITIES, CITY_KEYS, CITY_COORDS, STATE_NAMES, cityAvailable, replacementFor, type CityKey } from './cities';

// The IBX dataset is an alternate NYC layer that overlaps the nyc dot — keep it out of the picker.
// devOnly cities (e.g. 'harris') are never listed; they're reachable only via ?city= on localhost.
// Stage-'dev' views (county-bake previews) are listed on localhost + the dev deployment only, in
// their own "Preview" group and WITHOUT a map dot: they sit on top of the legacy city they will
// replace (two "Plano" dots would be confusing), and the group makes clear what they are.
// A stage-'dev' city that is NOT a bake view (a new legacy city such as Oslo) has nothing under
// it, so it keeps its dot and its country/state group, on localhost + dev only.
// Where a legacy city has a county-bake view that may load here (replacementFor), the view takes
// its place: the legacy city is left out, and the view gets the dot and the state-group row.
// So on localhost + dev, Plano is the v-plano view; prod still lists the legacy city.
const REPLACING = new Set(
  CITY_KEYS.filter((k) => k !== 'ibx' && !CITIES[k].devOnly).map((k) => replacementFor(k)).filter(Boolean) as CityKey[]);
const PICKER_KEYS = CITY_KEYS.filter((k) => k !== 'ibx' && !CITIES[k].devOnly && !replacementFor(k)
  && (!CITIES[k].stage || (!CITIES[k].bake && cityAvailable(k)) || REPLACING.has(k)));
const PREVIEW_KEYS = CITY_KEYS.filter((k) => CITIES[k].stage === 'dev' && !!CITIES[k].bake && cityAvailable(k)
  && !REPLACING.has(k));

interface PickerCity {
  key: CityKey;
  name: string;
  state: string;
  lng: number;
  lat: number;
}

const toPicker = (key: CityKey): PickerCity => {
  const [lng, lat] = CITY_COORDS[key];
  return { key, name: CITIES[key].displayName, state: CITIES[key].state, lng, lat };
};
const PICKER_CITIES: PickerCity[] = PICKER_KEYS.map(toPicker);
const PREVIEW_CITIES: PickerCity[] = PREVIEW_KEYS.map(toPicker);
const PREVIEW_GROUP = '__preview';

const initials = (name: string): string =>
  name
    .replace(/[^A-Za-z /]/g, '')
    .split(/[ /]/)
    .filter(Boolean)
    .slice(0, name.includes('/') ? 1 : 2)
    .map((w) => w[0])
    .join('')
    .toUpperCase()
    .slice(0, 3);

const normalize = (s: string): string => s.toLowerCase().replace(/[^a-z0-9]/g, '');

const goTo = (key: string): void => {
  window.location.href = 'app.html?city=' + key;
};

// ---- Map (Carto Voyager vector basemap, with roads stripped) ----
const VOYAGER_STYLE_URL = 'https://basemaps.cartocdn.com/gl/voyager-gl-style/style.json';

const map = new maplibregl.Map({
  container: 'cityMap',
  style: VOYAGER_STYLE_URL,
  center: [-96.5, 38.5],
  zoom: 3.4,
  attributionControl: { compact: true }
});
map.addControl(new maplibregl.NavigationControl({ showCompass: false }), 'bottom-right');

// Strip roads (and rail) from the Voyager vector basemap: all road geometry/cases/bridges/
// tunnels/rail live on the "transportation" source-layer, and road labels on
// "transportation_name". Aeroway runways are a separate source-layer and are left intact.
map.on('load', () => {
  for (const layer of map.getStyle().layers ?? []) {
    const srcLayer = (layer as { 'source-layer'?: string })['source-layer'];
    if (srcLayer === 'transportation' || srcLayer === 'transportation_name') {
      map.removeLayer(layer.id);
    }
  }
});

// Dot marker: gradient circle with a white stroke. The .shape class lets the highlight
// rule recolor it red; the .mk-fx wrapper is what hops; the .mk-pill rides inside it.
const dotSVG =
  '<svg viewBox="0 0 26 26" xmlns="http://www.w3.org/2000/svg"><defs>' +
  '<linearGradient id="mkg" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#2563eb"/><stop offset="1" stop-color="#0f766e"/></linearGradient>' +
  '</defs><circle class="shape" cx="13" cy="13" r="8" fill="url(#mkg)" stroke="#fff" stroke-width="2.2"/></svg>';

// ---- Clustered markers ----
// Cities feed a clustered GeoJSON source (MapLibre's built-in supercluster). Nothing is
// drawn by GL: an invisible layer keeps the source's tiles loaded, and on every render we
// sync one HTML marker per visible feature, so single cities keep the dot/pill/hop styling
// above and clusters get a numbered bubble. Clusters split as you zoom in.
const CLUSTER_RADIUS = 38; // px; cities closer than this on screen merge
const CLUSTER_MAX_ZOOM = 8; // above this every city is its own dot

interface LiveMarker {
  marker: maplibregl.Marker;
  el: HTMLElement;
  /** City keys this marker stands for; null while a cluster's leaves are still loading. */
  keys: string[] | null;
  cluster: boolean;
  /** Which city the cluster pill currently names ('' = the default list); avoids DOM churn. */
  pillFor?: string;
}
const live = new Map<string, LiveMarker>();
const cityByKey = new Map(PICKER_CITIES.map((c) => [c.key as string, c]));
let hlKey: string | null = null;

const citySource = (): maplibregl.GeoJSONSource | undefined =>
  map.getSource('cities') as maplibregl.GeoJSONSource | undefined;

function setClusterPill(m: LiveMarker): void {
  const pill = m.el.querySelector('.mk-pill') as HTMLElement;
  const keys = m.keys ?? [];
  const focus = hlKey && keys.includes(hlKey) ? cityByKey.get(hlKey) : undefined;
  const pillFor = focus?.key ?? '';
  if (m.pillFor === pillFor) return;
  m.pillFor = pillFor;
  const small = document.createElement('small');
  if (focus) {
    pill.textContent = focus.name;
    small.textContent = `+ ${keys.length - 1} nearby · click to zoom`;
  } else {
    const names = keys.map((k) => cityByKey.get(k)?.name ?? k).sort((a, b) => a.localeCompare(b));
    pill.textContent = names.slice(0, 3).join(', ');
    small.textContent = names.length > 3 ? `and ${names.length - 3} more · click to zoom` : 'click to zoom';
  }
  pill.appendChild(small);
}

function createMarker(f: GeoJSON.Feature): LiveMarker {
  const p = f.properties as { cluster?: boolean; cluster_id?: number; point_count?: number; key?: string };
  const lngLat = (f.geometry as GeoJSON.Point).coordinates as [number, number];
  const el = document.createElement('div');

  if (p.cluster) {
    const n = p.point_count ?? 0;
    const d = Math.round(30 + Math.min(n, 24) * 1.1);
    el.className = 'mk mk-cluster';
    el.innerHTML = `<div class="mk-fx"><div class="mk-cl" style="width:${d}px;height:${d}px"></div><span class="mk-pill"></span></div>`;
    (el.querySelector('.mk-cl') as HTMLElement).textContent = String(n);
    const m: LiveMarker = { marker: new maplibregl.Marker({ element: el, anchor: 'center' }).setLngLat(lngLat), el, keys: null, cluster: true };
    el.addEventListener('click', async (e) => {
      e.stopPropagation();
      const src = citySource();
      if (!src || p.cluster_id == null) return;
      const z = await src.getClusterExpansionZoom(p.cluster_id);
      map.easeTo({ center: lngLat, zoom: z + 0.3, duration: 600 });
    });
    citySource()
      ?.getClusterLeaves(p.cluster_id!, Infinity, 0)
      .then((leaves) => {
        m.keys = leaves.map((l) => (l.properties as { key: string }).key);
        applyHighlight();
      })
      .catch(() => { /* cluster went away mid-zoom */ });
    return m;
  }

  const c = cityByKey.get(p.key!)!;
  el.className = 'mk';
  el.innerHTML = `<div class="mk-fx">${dotSVG}<span class="mk-pill"></span></div>`;
  (el.querySelector('.mk-pill') as HTMLElement).textContent = c.name;
  el.addEventListener('click', (e) => { e.stopPropagation(); goTo(c.key); });
  return { marker: new maplibregl.Marker({ element: el, anchor: 'center' }).setLngLat(lngLat), el, keys: [c.key], cluster: false };
}

function syncMarkers(): void {
  if (!citySource() || !map.isSourceLoaded('cities')) return;
  const seen = new Set<string>();
  for (const f of map.querySourceFeatures('cities')) {
    const p = f.properties as { cluster?: boolean; cluster_id?: number; key?: string };
    const id = p.cluster ? 'c' + p.cluster_id : 'k' + p.key;
    if (seen.has(id)) continue; // features repeat across tile boundaries
    seen.add(id);
    if (!live.has(id)) {
      const m = createMarker(f);
      m.marker.addTo(map);
      live.set(id, m);
    }
  }
  for (const [id, m] of live) {
    if (!seen.has(id)) { m.marker.remove(); live.delete(id); }
  }
  updateMarkerOrder();
  applyHighlight();
}

function buildMarkers(): void {
  map.addSource('cities', {
    type: 'geojson',
    data: {
      type: 'FeatureCollection',
      features: PICKER_CITIES.map((c) => ({
        type: 'Feature',
        properties: { key: c.key },
        geometry: { type: 'Point', coordinates: [c.lng, c.lat] }
      }))
    },
    cluster: true,
    clusterRadius: CLUSTER_RADIUS,
    clusterMaxZoom: CLUSTER_MAX_ZOOM
  });
  // Invisible: only here so the clustered source's tiles load and become queryable.
  map.addLayer({ id: 'cities-src', type: 'circle', source: 'cities', paint: { 'circle-radius': 1, 'circle-opacity': 0 } });

  const bounds = new maplibregl.LngLatBounds();
  for (const c of PICKER_CITIES) bounds.extend([c.lng, c.lat]);
  map.fitBounds(bounds, { padding: 56, maxZoom: 6 });

  map.on('render', syncMarkers);
}
map.on('load', buildMarkers);

// Painter's algorithm: stack markers by screen position so lower-right sits on top of
// upper-left. Recomputed on each sync (i.e. as the map pans/zooms).
function updateMarkerOrder(): void {
  [...live.values()]
    .map((m) => {
      const p = map.project(m.marker.getLngLat());
      return { m, score: p.y * 2000 + p.x };
    })
    .sort((a, b) => a.score - b.score)
    .forEach((e, i) => { e.m.el.style.zIndex = String(i + 1); });
}

// Highlight a city from the list: adds .hl to whichever marker holds it — its own dot,
// or the cluster bubble it is merged into (whose pill then names the city). Null clears.
function applyHighlight(): void {
  for (const m of live.values()) {
    const on = !!hlKey && !!m.keys?.includes(hlKey);
    m.el.classList.toggle('hl', on);
    if (m.cluster && m.keys) setClusterPill(m);
  }
}
function highlight(key: string | null): void {
  if (key === hlKey) return;
  hlKey = key;
  for (const m of live.values()) m.el.classList.remove('hl'); // restart the hop
  applyHighlight();
}

// ---- Searchable, state-grouped list ----
function byStateGroups(): { st: string; cities: PickerCity[] }[] {
  const groups: Record<string, PickerCity[]> = {};
  for (const c of PICKER_CITIES) (groups[c.state] ||= []).push(c);
  return Object.keys(groups)
    .sort((a, b) => (STATE_NAMES[a] ?? a.toUpperCase()).localeCompare(STATE_NAMES[b] ?? b.toUpperCase()))
    .map((st) => ({ st, cities: groups[st].sort((a, b) => a.name.localeCompare(b.name)) }));
}

function buildList(): void {
  const list = document.getElementById('cityList');
  const noResults = document.getElementById('noResults');
  const search = document.getElementById('citySearch') as HTMLInputElement | null;
  const count = document.getElementById('cityCount');
  if (!list || !noResults || !search) return;

  const groups = byStateGroups();
  if (PREVIEW_CITIES.length) {
    groups.unshift({ st: PREVIEW_GROUP, cities: [...PREVIEW_CITIES].sort((a, b) => a.name.localeCompare(b.name)) });
  }
  for (const { st, cities } of groups) {
    const wrap = document.createElement('div');
    wrap.className = 'state-group';
    const head = document.createElement('div');
    head.className = 'state-head';
    head.textContent = st === PREVIEW_GROUP ? 'Preview: county bakes (not on prod)' : (STATE_NAMES[st] ?? st.toUpperCase());
    wrap.appendChild(head);
    for (const c of cities) {
      const row = document.createElement('button');
      row.className = 'city-row';
      row.dataset.key = c.key;
      row.dataset.search = normalize(c.name + c.key + c.state + (STATE_NAMES[c.state] ?? ''));
      row.innerHTML = `<span class="chip">${initials(c.name)}</span><span class="label">${c.name}</span>`;
      row.addEventListener('click', () => goTo(c.key));
      if (st !== PREVIEW_GROUP) row.addEventListener('mouseenter', () => highlight(c.key));  // no dot to hop
      row.addEventListener('mouseleave', () => highlight(null));
      wrap.appendChild(row);
    }
    list.appendChild(wrap);
  }

  const groupEls = [...list.querySelectorAll<HTMLElement>('.state-group')];

  function applyFilter(): void {
    const q = normalize(search!.value);
    let total = 0;
    for (const group of groupEls) {
      let visible = 0;
      for (const row of group.querySelectorAll<HTMLElement>('.city-row')) {
        const match = !q || (row.dataset.search ?? '').includes(q);
        row.hidden = !match;
        if (match) visible++;
      }
      group.hidden = visible === 0;
      total += visible;
    }
    noResults!.hidden = total > 0;
  }

  search.addEventListener('input', applyFilter);
  search.addEventListener('keydown', (e) => {
    if (e.key !== 'Enter') return;
    const first = list.querySelector<HTMLElement>('.city-row:not([hidden])');
    if (first?.dataset.key) goTo(first.dataset.key);
  });

  if (count) count.textContent = String(PICKER_CITIES.length);
}

buildList();
