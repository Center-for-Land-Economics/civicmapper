// PROTOTYPE: manual hex-size control ("Hex: Auto ▾").
//
// Auto is the baked pyramid: one `parcels_low` layer whose features are zoom-gated per H3
// resolution. A manual pick swaps the hex layer onto the opt-in `<bake>-hexplus.pmtiles`
// archive (built by parquet_to_pmtiles.py --hex-plus), which holds one source-layer per
// resolution (`hex_r<res>`), each starting up to two zooms before Auto shows it. Nothing from
// that archive is fetched until someone picks a size. The layer keeps its id, so every paint /
// filter update elsewhere in main.ts keeps working; only its source and source-layer change.
import type * as maplibregl from 'maplibre-gl';

type Sidecar = {
  file: string;
  layers: Record<string, [number, number]>;     // res -> [minzoom, maxzoom] in the hexplus archive
  autoBands: Record<string, [number, number]>;  // res -> [minzoom, maxzoom] Auto uses
  hexAcres: Record<string, number>;
  parcelMinZoom: number;
};

const PLUS_SOURCE = 'hexplus-src';

function fmtAcres(a: number): string {
  if (a >= 100) return `${Number(a.toPrecision(2)).toLocaleString()} ac`;
  if (a >= 10) return `${Math.round(a)} ac`;
  return `${a.toFixed(1)} ac`;
}
function scaleHint(a: number): string {
  if (a >= 5000) return 'a small town';
  if (a >= 800) return 'a few neighborhoods';
  if (a >= 100) return 'a neighborhood';
  if (a >= 15) return 'a few blocks';
  if (a >= 2) return 'a block';
  return 'a few lots';
}

export function initHexSize(opts: {
  map: maplibregl.Map;
  sourceId: string;          // the main PMTiles source (Auto)
  layerId: string;           // the hex layer (LAYER_ID_LOW)
  sidecarUrl: string;        // <bake>-hexplus.json
  fileUrl: (file: string) => string;  // resolves the archive name to a fetchable URL
}) {
  const { map, sourceId, layerId } = opts;
  const btn = document.getElementById('btn-hex') as HTMLButtonElement | null;
  const menu = document.getElementById('hex-menu') as HTMLDivElement | null;
  const label = document.getElementById('btn-hex-label') as HTMLSpanElement | null;
  if (!btn || !menu || !label) return;

  let side: Sidecar | null = null;
  let choice: 'auto' | number = 'auto';
  let applied: 'auto' | number = 'auto';   // what the layer is currently drawing from

  const tileZ = () => Math.floor(map.getZoom());
  const pmz = () => side?.parcelMinZoom ?? 13;
  const resList = () => Object.keys(side?.layers ?? {}).map(Number).sort((a, b) => a - b);
  const autoRes = (z: number): number | null => {
    if (!side) return null;
    const bands = Object.entries(side.autoBands).map(([r, b]) => [Number(r), b] as const);
    for (const [r, [mn, mx]] of bands) if (z >= mn && z <= mx) return r;
    return bands.length ? bands[bands.length - 1][0] : null;
  };
  const available = (r: number, z: number) => !!side && z >= side.layers[String(r)][0];

  function rebuildLayer(target: 'auto' | number) {
    const style = map.getStyle();
    const idx = style.layers.findIndex(l => l.id === layerId);
    if (idx < 0) return;
    const old = style.layers[idx] as any;
    const beforeId = style.layers[idx + 1]?.id;
    if (target !== 'auto' && !map.getSource(PLUS_SOURCE)) {
      map.addSource(PLUS_SOURCE, { type: 'vector', url: `pmtiles://${opts.fileUrl(side!.file)}` });
    }
    const spec: any = {
      id: layerId,
      type: 'fill-extrusion',
      source: target === 'auto' ? sourceId : PLUS_SOURCE,
      'source-layer': target === 'auto' ? 'parcels_low' : `hex_r${target}`,
      maxzoom: pmz(),
      paint: old.paint,
      ...(old.layout ? { layout: old.layout } : {}),
      ...(old.filter ? { filter: old.filter } : {}),
    };
    if (target !== 'auto') spec.minzoom = side!.layers[String(target)][0];
    map.removeLayer(layerId);
    map.addLayer(spec, beforeId);
    applied = target;
  }

  function sync() {
    const z = tileZ();
    // A manual size only draws where the archive has it; zoomed out past that, Auto fills in.
    const want = choice !== 'auto' && available(choice, z) ? choice : 'auto';
    if (want !== applied) rebuildLayer(want);
    renderButton();
    if (!menu!.hidden) renderMenu();
  }

  function renderButton() {
    // Two lines so it fits a third of the row: a small caption (mode) over the hex size.
    const put = (mode: string, val: string) => {
      label!.innerHTML = `<span class="hx-top">Hex · ${mode}</span><span class="hx-val">${val}</span>`;
    };
    if (!side) { put('auto', '—'); return; }
    const z = tileZ();
    const pick = choice === 'auto' ? null : fmtAcres(side.hexAcres[String(choice)]);
    if (map.getZoom() >= pmz()) { put('parcels', pick ?? 'Auto'); return; }
    const shown = applied === 'auto' ? autoRes(z) : applied;
    const size = shown != null ? fmtAcres(side.hexAcres[String(shown)]) : '—';
    if (choice === 'auto') put('auto', size);
    else if (applied === 'auto') put('zoom in', pick!);
    else put('fixed', size);
  }

  function renderMenu() {
    if (!side) return;
    const z = tileZ();
    const items: string[] = [
      `<button type="button" class="hex-item${choice === 'auto' ? ' on' : ''}" data-res="auto">`
      + `<span>Auto</span><small>changes as you zoom</small></button>`,
      '<div class="hex-sep"></div>',
    ];
    for (const r of resList()) {
      const a = side.hexAcres[String(r)];
      const ok = available(r, z);
      items.push(
        `<button type="button" class="hex-item${choice === r ? ' on' : ''}${ok ? '' : ' dis'}" data-res="${r}"${ok ? '' : ' disabled'}>`
        + `<span>~${fmtAcres(a)}</span><small>≈ ${scaleHint(a)}${ok ? '' : ' · zoom in'}</small></button>`);
    }
    menu!.innerHTML = items.join('');
  }

  btn.addEventListener('click', (e) => {
    e.stopPropagation();
    if (!side) return;
    menu.hidden = !menu.hidden;
    btn.setAttribute('aria-expanded', String(!menu.hidden));
    if (!menu.hidden) renderMenu();
  });
  menu.addEventListener('click', (e) => {
    const item = (e.target as HTMLElement).closest('.hex-item') as HTMLButtonElement | null;
    if (!item || item.disabled) return;
    const r = item.dataset.res!;
    choice = r === 'auto' ? 'auto' : Number(r);
    menu.hidden = true;
    btn.setAttribute('aria-expanded', 'false');
    sync();
  });
  document.addEventListener('click', (e) => {
    if (!menu.hidden && !menu.contains(e.target as Node) && e.target !== btn) {
      menu.hidden = true;
      btn.setAttribute('aria-expanded', 'false');
    }
  });

  let lastZ = -1;
  map.on('zoom', () => {
    const z = map.getZoom();
    if (Math.floor(z) !== Math.floor(lastZ) || (z >= pmz()) !== (lastZ >= pmz())) { lastZ = z; sync(); }
  });

  fetch(opts.sidecarUrl)
    .then(r => (r.ok ? r.json() : Promise.reject(new Error(`HTTP ${r.status}`))))
    .then((s: Sidecar) => { side = s; btn.disabled = false; btn.title = 'Hex size'; sync(); })
    .catch(() => {
      btn.disabled = true;
      btn.title = 'Manual hex sizes are not baked for this map yet';
      renderButton();
    });
  renderButton();
}
