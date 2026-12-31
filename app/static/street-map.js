// Only the open route requests tiles. Use browser caching and no prefetch.
// https://operations.osmfoundation.org/policies/tiles/
// https://cloudless.eox.at/license-non-commercial
// https://docs.mapbox.com/api/maps/static-tiles/
const DEG = 6371008.8 * Math.PI / 180;
const LIMIT = 85.0511287798066;
const TILE = 256;
const MAX_VISIBLE = 40;
const CACHE_SIZE = 48;
const CONCURRENT = 4;
const wrap = (x, n) => ((x % n) + n) % n;
const tileY = (lat, n) => n * (1 - Math.asinh(Math.tan(lat * Math.PI / 180)) / Math.PI) / 2;
const latitude = (row, n) => Math.atan(Math.sinh(Math.PI * (1 - 2 * row / n))) * 180 / Math.PI;

// The unmodified logo comes from https://docs.mapbox.com/help/dive-deeper/attribution/
export function mapboxCredit(hidden = false) {
    return `<div class="route-credit satellite-credit" data-mapbox${hidden ? ' hidden' : ''}>
            <a href="https://www.mapbox.com/" target="_blank" rel="noopener noreferrer"><img src="/static/mapbox-logo.svg" alt="Mapbox" width="80" height="20"></a>
            <span><a href="https://www.mapbox.com/about/maps" target="_blank" rel="noopener noreferrer">© Mapbox</a>
            <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener noreferrer">© OpenStreetMap</a>
            <a href="https://www.maxar.com/" target="_blank" rel="noopener noreferrer">© Maxar</a>
            <a href="https://apps.mapbox.com/feedback/" target="_blank" rel="noopener noreferrer">Improve this map</a></span>
        </div>`;
}

// Keep the GPS overlay in its original local metric projection. Invert
// Mercator at row edges so the imagery lines up even at high latitudes.
export function visibleTiles(track, view, maxZoom = 19, tileSize = TILE) {
    const {width, height, scale, x, y} = view;
    const {dx, centerLat, centerLon} = track;
    const world = scale * dx * 360;
    if (![world, centerLat, centerLon, x, y, width, height].every(Number.isFinite) ||
        world <= 0 || width <= 0 || height <= 0 || scale <= 0) return [];

    const north = Math.min(LIMIT, centerLat + y / (scale * DEG));
    const south = Math.max(-LIMIT, centerLat + (y - height) / (scale * DEG));
    if (south >= north) return [];
    // ~200–400 CSS pixels per tile keeps labels readable and avoids
    // fetching a higher zoom just because a phone has a high pixel ratio.
    const z = Math.max(0, Math.min(maxZoom, Math.floor(Math.log2(world / 200 * TILE / tileSize))));
    const n = 2 ** z, size = world / n;
    const origin = x - world * (centerLon + 180) / 360;
    const first = Math.floor(-origin / size), end = Math.ceil((width - origin) / size);
    const top = Math.max(0, Math.floor(tileY(north, n)));
    const bottom = Math.min(n, Math.ceil(tileY(south, n)));
    if (!Number.isSafeInteger(first) || !Number.isSafeInteger(end) ||
        (end - first) * (bottom - top) > MAX_VISIBLE) return [];
    const screenY = row => Math.round(y + (centerLat - latitude(row, n)) * scale * DEG);
    const list = [];
    for (let row = top; row < bottom; row++) {
        for (let col = first; col < end; col++) {
            const left = Math.round(origin + col * size), right = Math.round(origin + (col + 1) * size);
            const upper = screenY(row), lower = screenY(row + 1);
            if (right <= 0 || left >= width || lower <= 0 || upper >= height) continue;
            const tx = wrap(col, n);
            list.push({z, tx, row, key: `${z}/${tx}/${row}`, left, right, screenY,
                rank: Math.hypot(left + right - width, upper + lower - height)});
        }
    }
    return list.sort((a, b) => a.rank - b.rank);
}

// Tint only the raster, once per tile. Foreground route colours and labels
// remain unchanged. No image pixels are read back or saved by the app.
function darkTile(image) {
    const canvas = document.createElement('canvas');
    canvas.width = canvas.height = TILE;
    const ctx = canvas.getContext('2d');
    if (!ctx) return image;
    if ('filter' in ctx) {
        ctx.filter = 'invert(1) hue-rotate(180deg) saturate(.7) contrast(.8)';
        ctx.drawImage(image, 0, 0);
    } else {
        // Some mobile Safari versions lack CanvasRenderingContext2D.filter.
        ctx.drawImage(image, 0, 0);
        ctx.globalCompositeOperation = 'difference';
        ctx.fillStyle = '#fff';
        ctx.fillRect(0, 0, TILE, TILE);
        ctx.globalCompositeOperation = 'color';
        ctx.fillStyle = '#435666';
        ctx.fillRect(0, 0, TILE, TILE);
    }
    return canvas;
}

function paint(ctx, cache, tile, view, dark, tileSize) {
    const {z, tx, row, left, right, screenY} = tile;
    // While zooming, reuse loaded ancestors, never request them speculatively.
    for (let level = 0; level <= Math.min(z, 3); level++) {
        const factor = 2 ** level;
        const key = `${z - level}/${Math.floor(tx / factor)}/${Math.floor(row / factor)}`;
        const entry = cache.get(key);
        if (entry?.state !== 'ready') continue;
        const image = dark ? (entry.dark ??= darkTile(entry.image)) : entry.image;
        const extent = tileSize / factor;
        // Past zoom 19 a tile may span tens of thousands of CSS pixels.
        // Limit the draw to the visible part of the decoded image.
        const x = Math.max(0, left), width = Math.min(right, view.width) - x;
        const sourceX = (tx % factor + (x - left) / (right - left)) * extent;
        // At regional and world zooms approximate curved Mercator spacing
        // with thin strips. Normal workout views need one draw per tile.
        const strips = 2 ** Math.max(0, 6 - z);
        for (let s = 0; s < strips; s++) {
            const y = screenY(row + s / strips), end = screenY(row + (s + 1) / strips);
            const top = Math.max(0, y), height = Math.min(end, view.height) - top;
            if (height <= 0 || width <= 0) continue;
            const sourceY = (row % factor + (s + (top - y) / (end - y)) / strips) * extent;
            ctx.drawImage(image, sourceX, sourceY, extent * width / (right - left),
                extent * height / (end - y) / strips, x, top, width, height);
        }
        return;
    }
}

export function createStreetMap(track, redraw, layer = 'street') {
    // A 512px Mapbox tile covers four 256px tiles at the next zoom.
    const tileSize = layer === 'mapbox' ? 512 : TILE;
    const cache = new Map();
    let visible = new Set(), queue = [], active = 0, timer, closed = false;

    function load() {
        if (closed || timer) return;
        while (queue.length && active < CONCURRENT) {
            const key = queue.shift();
            const image = new Image();
            const entry = {image, state: 'loading'};
            cache.set(key, entry);
            active++;
            function finish(state) {
                if (closed) return;
                image.onload = image.onerror = null;
                entry.state = state;
                active--;
                load();
                if (visible.has(key)) redraw();
            }
            image.onload = () => finish('ready');
            image.onerror = () => finish('error');
            image.referrerPolicy = 'origin';
            image.decoding = 'async';
            const [z, x, y] = key.split('/');
            if (layer === 'mapbox') image.src = '/api/maps/satellite/' + key;
            else if (layer === 'eox') {
                image.src = `https://tiles.maps.eox.at/wmts/1.0.0/s2cloudless-2025_3857/default/g/${z}/${y}/${x}.jpg`;
            } else image.src = `https://tile.openstreetmap.org/${key}.png`;
        }
    }

    function update(tiles) {
        const next = new Set(tiles.map(tile => tile.key));
        if (next.size === visible.size && [...next].every(key => visible.has(key))) return;
        const initial = !visible.size;
        visible = next;
        queue = [...visible].filter(key => !cache.has(key));
        // Evict only offscreen, completed tiles. Never duplicate in-flight work.
        for (const [key, entry] of cache) {
            if (cache.size + queue.length <= CACHE_SIZE) break;
            if (!visible.has(key) && entry.state !== 'loading') cache.delete(key);
        }
        clearTimeout(timer);
        timer = null;
        if (!queue.length) return;
        if (initial) load();
        else timer = setTimeout(() => { timer = null; load(); }, 120);
    }

    function draw(ctx, view, style) {
        if (closed) return 'error';
        const tiles = visibleTiles(track, view, layer === 'eox' ? 14 : 19, tileSize);
        update(tiles);
        if (!tiles.length) return 'error';
        const dark = layer === 'street' && style.colorScheme === 'dark';
        let ready = true, failed = false;
        for (const tile of tiles) {
            const state = cache.get(tile.key)?.state;
            if (state === 'error') failed = true;
            else if (state !== 'ready') ready = false;
            paint(ctx, cache, tile, view, dark, tileSize);
        }
        return ready ? (failed ? 'error' : 'ready') : 'loading';
    }

    function destroy() {
        closed = true;
        clearTimeout(timer);
        queue = [];
        for (const {image, state} of cache.values()) {
            image.onload = image.onerror = null;
            if (state === 'loading') image.removeAttribute('src');
        }
        cache.clear();
        visible.clear();
    }

    return {draw, destroy};
}
