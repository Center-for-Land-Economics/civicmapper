// PROTOTYPE: manual hex-size control ("Hex: Auto ▾").
//
// Auto is the baked pyramid: one `parcels_low` layer whose features are zoom-gated per H3
// resolution. A manual pick swaps the hex layer onto the opt-in `<bake>-hexplus.pmtiles`
// archive (built by parquet_to_pmtiles.py --hex-plus), which holds one source-layer per
// resolution (`hex_r<res>`), each starting up to two zooms before Auto shows it. Nothing from
// that archive is fetched until someone picks a size. The layer keeps its id, so every paint /
// filter update elsewhere in main.ts keeps working; only its source and source-layer change.
//
// A bake can also override Auto itself (`autoBands` option, from Bake.auto_hex_bands): in the
// listed tile zooms Auto draws the listed resolution from the Detail archive. The view's grey
// context layer follows the hex layer onto the same source, so the main archive is not fetched
// at those zooms at all (main.ts holds its other low-zoom user, the error outline, until parcels).
import type * as maplibregl from 'maplibre-gl';

type Sidecar = {
  file: string;
  // Optional: one archive per resolution (split from `file` with tile-join --layer). A tile of
  // `file` carries every resolution that starts by its zoom, so drawing one resolution from it
  // downloads all of them; a per-resolution file downloads only what is drawn.
  files?: Record<string, string>;
  layers: Record<string, [number, number]>;     // res -> [minzoom, maxzoom] in the hexplus archive
  autoBands: Record<string, [number, number]>;  // res -> [minzoom, maxzoom] Auto uses
  hexAcres: Record<string, number>;
  parcelMinZoom: number;
};

const PLUS_SOURCE = 'hexplus-src';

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
  plusFile: string;          // <bake>-hexplus.pmtiles, until the sidecar names it
  parcelMinZoom?: number;    // hex -> parcel handoff, until the sidecar gives it
  autoBands?: Record<string, [number, number]> | null;  // display-only Auto override (see top)
  ghostLayerId?: string;     // grey context layer drawn from the same hexes (views.ts)
}) {
  const { map, sourceId, layerId } = opts;
  // Auto override: [res, minzoom, maxzoom] rows. Dropped if the Detail archive turns out missing.
  let override = Object.entries(opts.autoBands ?? {}).map(([r, [mn, mx]]) => [Number(r), mn, mx] as const);
  const btn = document.getElementById('btn-hex') as HTMLButtonElement | null;
  const menu = document.getElementById('hex-menu') as HTMLDivElement | null;
  const label = document.getElementById('btn-hex-label') as HTMLSpanElement | null;
  if (!btn || !menu || !label) return;

  let side: Sidecar | null = null;
  let choice: 'auto' | number = 'auto';
  let applied: 'auto' | number = 'auto';   // what the layer is currently drawing from

  const tileZ = () => Math.floor(map.getZoom());
  const pmz = () => side?.parcelMinZoom ?? opts.parcelMinZoom ?? 13;
  const overrideRes = (z: number): number | null => {
    for (const [r, mn, mx] of override) if (z >= mn && z <= mx) return r;
    return null;
  };
  const resList = () => Object.keys(side?.layers ?? {}).map(Number).sort((a, b) => a - b);
  const autoRes = (z: number): number | null => {
    const o = overrideRes(z);
    if (o != null) return o;
    if (!side) return null;
    const bands = Object.entries(side.autoBands).map(([r, b]) => [Number(r), b] as const);
    for (const [r, [mn, mx]] of bands) if (z >= mn && z <= mx) return r;
    return bands.length ? bands[bands.length - 1][0] : null;
  };
  const available = (r: number, z: number) => !!side && !!side.layers[String(r)] && z >= side.layers[String(r)][0];
  // What Auto draws at zoom z: an override resolution from the Detail archive, else the pyramid.
  // Before the sidecar arrives an override is trusted (the bake was made with --hex-plus).
  const autoTarget = (z: number): 'auto' | number => {
    const o = overrideRes(z);
    return o != null && (!side || available(o, z)) ? o : 'auto';
  };
  // Which source a resolution draws from: its own archive when the sidecar lists one, else the
  // combined archive. Before the sidecar arrives an override resolution assumes the split name
  // (<bake>-hexplus-r<res>.pmtiles); sync() moves it if the sidecar says otherwise.
  const srcFor = (r: number): { id: string; file: string } => {
    const own = side ? side.files?.[String(r)] : (overrideRes(tileZ()) === r
      ? opts.plusFile.replace(/\.pmtiles$/, `-r${r}.pmtiles`) : undefined);
    return own ? { id: `${PLUS_SOURCE}-r${r}`, file: own } : { id: PLUS_SOURCE, file: side?.file ?? opts.plusFile };
  };
  const sourceOf = (target: 'auto' | number): string => {
    if (target === 'auto') return sourceId;
    const s = srcFor(target);
    if (!map.getSource(s.id)) map.addSource(s.id, { type: 'vector', url: `pmtiles://${opts.fileUrl(s.file)}` });
    return s.id;
  };
  const plusMinZoom = (r: number): number =>
    side?.layers[String(r)]?.[0] ?? override.find(([res]) => res === r)?.[1] ?? 0;

  function rebuildLayer(target: 'auto' | number) {
    const style = map.getStyle();
    const idx = style.layers.findIndex(l => l.id === layerId);
    if (idx < 0) return;
    const old = style.layers[idx] as any;
    const beforeId = style.layers[idx + 1]?.id;
    const src = sourceOf(target);
    const spec: any = {
      id: layerId,
      type: 'fill-extrusion',
      source: src,
      'source-layer': target === 'auto' ? 'parcels_low' : `hex_r${target}`,
      maxzoom: pmz(),
      paint: old.paint,
      ...(old.layout ? { layout: old.layout } : {}),
      ...(old.filter ? { filter: old.filter } : {}),
    };
    if (target !== 'auto') spec.minzoom = plusMinZoom(target);
    map.removeLayer(layerId);
    map.addLayer(spec, beforeId);
    applied = target;
    rebuildGhost(target, src);
  }

  // The grey context layer reads the same hexes; keep it on the hex layer's source, or it would
  // keep the other archive's tiles loading at these zooms.
  function rebuildGhost(target: 'auto' | number, src: string) {
    const gid = opts.ghostLayerId;
    if (!gid || !map.getLayer(gid)) return;
    const style = map.getStyle();
    const idx = style.layers.findIndex(l => l.id === gid);
    const old = style.layers[idx] as any;
    const beforeId = style.layers[idx + 1]?.id;
    const spec: any = {
      ...old,
      source: src,
      'source-layer': target === 'auto' ? 'parcels_low' : `hex_r${target}`,
    };
    delete spec.minzoom;
    if (target !== 'auto') spec.minzoom = plusMinZoom(target);
    map.removeLayer(gid);
    map.addLayer(spec, beforeId);
  }

  function sync() {
    const z = tileZ();
    // A manual size only draws where the archive has it; zoomed out past that, Auto fills in.
    const want = choice !== 'auto' && available(choice, z) ? choice : autoTarget(z);
    // Also rebuild when the sidecar moved this resolution to another archive (split vs combined).
    const onSrc = (map.getLayer(layerId) as any)?.source;
    if (want !== applied || (want !== 'auto' && onSrc !== srcFor(want).id)) rebuildLayer(want);
    renderButton();
    if (!menu!.hidden) renderMenu();
  }

  function renderButton() {
    // One line: "Detail: <H3 resolution>" for what is drawn now (higher = finer). Picked a size
    // that this zoom doesn't have yet -> the picked number, dimmed, while Auto fills in.
    // At parcel zoom real parcels draw: "Detail: Max".
    btn!.classList.remove('hex-pending');
    if (!side) { label!.textContent = 'Detail: Auto'; return; }
    if (map.getZoom() >= pmz()) { label!.textContent = 'Detail: Max'; return; }
    if (choice !== 'auto' && applied !== choice) {
      label!.textContent = `Detail: ${choice}`;
      btn!.classList.add('hex-pending');
      btn!.title = `Detail ${choice} shows from zoom ${side.layers[String(choice)][0]}; zoom in`;
      return;
    }
    btn!.title = choice === 'auto' ? 'Detail: automatic (changes as you zoom)' : 'Detail: fixed';
    const shown = applied === 'auto' ? autoRes(tileZ()) : applied;
    label!.textContent = `Detail: ${shown ?? '—'}`;
  }

  function renderMenu() {
    if (!side) return;
    const z = tileZ();
    const items: string[] = [
      `<button type="button" class="hex-item${choice === 'auto' ? ' on' : ''}" data-res="auto">`
      + `<span>Auto</span><small>follows zoom · now ${autoRes(z) ?? '—'}</small></button>`,
      '<div class="hex-sep"></div>',
    ];
    for (const r of resList()) {
      const a = side.hexAcres[String(r)];
      const ok = available(r, z);
      items.push(
        `<button type="button" class="hex-item${choice === r ? ' on' : ''}${ok ? '' : ' dis'}" data-res="${r}"${ok ? '' : ' disabled'}>`
        + `<span>${r}</span><small>≈ ${scaleHint(a)}${ok ? '' : ' · zoom in'}</small></button>`);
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
    .then((s: Sidecar) => { side = s; btn.disabled = false; sync(); })
    .catch(() => {
      // No Detail archive: drop the override and go back to the pyramid.
      override = [];
      if (applied !== 'auto') rebuildLayer('auto');
      btn.disabled = true;
      btn.title = 'Manual hex sizes are not baked for this map yet';
      renderButton();
    });
  // Apply an Auto override now rather than after the sidecar round-trip, so the main archive's
  // tiles at the override zooms are never requested.
  if (override.length) sync(); else renderButton();
}


/** The 3D / quality / detail row: equal-width buttons, one line each, one shared font size —
 *  the largest that fits every button's LONGEST label variant (so the row never reflows as
 *  labels change). Re-run on resize. */
const ROW_VARIANTS: Record<string, string[]> = {
  toggle3D: ['3D: On', '3D: Off'],
  'btn-quality': ['Quality: Fast', 'Quality: High'],
  'btn-hex': ['Detail: Auto', 'Detail: Max', 'Detail: 12'],
};
export function fitControlRow() {
  const row = document.querySelector('.control-row-3') as HTMLElement | null;
  if (!row) return;
  const canvas = document.createElement('canvas').getContext('2d')!;
  let size = 14;
  for (; size > 9; size -= 0.5) {
    const ok = Object.entries(ROW_VARIANTS).every(([id, variants]) => {
      const b = document.getElementById(id);
      if (!b) return true;
      const cs = getComputedStyle(b);
      canvas.font = `${cs.fontWeight} ${size}px ${cs.fontFamily}`;
      const caret = id === 'btn-hex' ? size * 0.65 + 4 : 0;
      const pad = parseFloat(cs.paddingLeft) + parseFloat(cs.paddingRight) + parseFloat(cs.borderLeftWidth) + parseFloat(cs.borderRightWidth);
      return variants.every(v => canvas.measureText(v).width + caret + pad + 2 <= b.clientWidth + parseFloat(cs.borderLeftWidth) + parseFloat(cs.borderRightWidth));
    });
    if (ok) break;
  }
  row.style.setProperty('--row-font', `${size}px`);
}
