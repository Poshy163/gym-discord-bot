import {dateTime, duration, esc, fmt, icon, request} from './ui.js';
import {analyzeTrack, distanceMetres} from './track.js';
import {createStreetMap, mapboxCredit} from './street-map.js';
import {detailsMarkup, pace, pointMetrics, pulseLabel, speedLabel, workoutStats} from './route-stats.js';

const preference = 'gym.offlineRoutes';
let offline;
export function privateRoutes() {
    if (offline != null) return offline;
    try { return localStorage.getItem(preference) === '1'; } catch { return false; }
}
export function setPrivateRoutes(value) {
    offline = value;
    try { localStorage.setItem(preference, value ? '1' : '0'); } catch { /* session only */ }
}

const R = 6371008.8; // Mean Earth radius in metres
const rad = Math.PI / 180;
const clamp = (value, low, high) => Math.min(high, Math.max(low, value));
const distance = metres => metres < 1000 ? Math.round(metres) + ' m' : (metres / 1000).toFixed(2) + ' km';
const elevation = alt => alt == null ? '—' : Math.round(alt) + ' m';

export function prepareTrack(route) {
    if (!Array.isArray(route) || route.length < 1 || route.length > 100000) {
        throw new Error('This track has no usable route.');
    }
    let south = 90, north = -90, west = 0, east = 0, longitude = 0;
    let low = Infinity, high = -Infinity, total = 0;
    const {breaks, outliers, ascent, descent} = analyzeTrack(route);
    const points = [];
    let prev, gaps = 0;
    for (const [index, point] of route.entries()) {
        const {lat, lon, alt, t} = point ?? {};
        if (!Number.isFinite(lat) || !Number.isFinite(lon) || Math.abs(lat) > 90 || Math.abs(lon) > 180) {
            throw new Error('This track contains invalid coordinates.');
        }
        if (outliers.has(index)) continue;
        const gap = breaks.has(index);
        if (prev) {
            // Unwrap at the antimeridian and accumulate great-circle distances.
            const dl = ((lon - prev.lon + 540) % 360) - 180;
            longitude += dl;
            if (gap) gaps++;
            else total += distanceMetres(prev, point);
        }
        north = Math.max(north, lat);
        south = Math.min(south, lat);
        west = Math.min(west, longitude);
        east = Math.max(east, longitude);
        if (Number.isFinite(alt)) {
            low = Math.min(low, alt);
            high = Math.max(high, alt);
        }
        points.push({lat, lon, t, alt: Number.isFinite(alt) ? alt : null, x: longitude, d: total, gap});
        prev = point;
    }

    // Local equirectangular map, north up. Both axes share one metric scale.
    const mid = (north + south) / 2;
    const dx = R * rad * Math.cos(mid * rad);
    for (const [index, p] of points.entries()) {
        p.x = (p.x - (east + west) / 2) * dx;
        p.y = (mid - p.lat) * R * rad;
        p.fraction = total ? p.d / total : index / Math.max(1, points.length - 1);
    }
    return {points, low, high, total, ascent, descent, gaps, omitted: outliers.size,
        centerLat: mid, centerLon: points[0].lon + (east + west) / 2, dx,
        width: (east - west) * dx, height: (north - south) * R * rad};
}

// Select a real recorded sample, including at the ends of stationary intervals.
export function profileIndex(points, fraction) {
    let left = 0, right = points.length - 1;
    if (fraction >= 1) return right;
    while (left < right) {
        const mid = (left + right) >>> 1;
        if (points[mid].fraction < fraction) left = mid + 1;
        else right = mid;
    }
    return left && fraction - points[left - 1].fraction < points[left].fraction - fraction ? left - 1 : left;
}

export function fitView(track, width, height) {
    // Keep the top of a fitted route below the layer switch, and allow
    // for the zoom controls on the right and scale at the bottom.
    const scale = Math.min(Math.max(1, width - 140) / Math.max(track.width, 20),
        Math.max(1, height - 124) / Math.max(track.height, 20));
    return {width, height, scale, zoom: 1, x: width / 2, y: height / 2 + 12,
        spanX: track.width, spanY: track.height};
}

// Keep the map location under the pointer(s) stationary during wheel or pinch.
export function moveView(view, from, to, ratio = 1) {
    const zoom = clamp(view.zoom * ratio, 1, 64);
    const k = zoom / view.zoom;
    const limit = (value, size, span) => {
        const extent = span * view.scale * k / 2;
        const inset = Math.min(64, size / 3);
        return clamp(value, inset - extent, size - inset + extent);
    };
    return {...view, zoom, scale: view.scale * k,
        x: limit(to.x + (view.x - from.x) * k, view.width, view.spanX),
        y: limit(to.y + (view.y - from.y) * k, view.height, view.spanY)};
}

export function resizeView(track, view, width, height) {
    const next = fitView(track, width, height);
    if (!view || view.zoom === 1) return next;
    const x = (view.width / 2 - view.x) / view.scale;
    const y = (view.height / 2 - view.y) / view.scale;
    return moveView(next, {x: next.x + x * next.scale, y: next.y + y * next.scale},
        {x: width / 2, y: height / 2}, view.zoom);
}

export function ruler(scale) {
    const target = 100 / scale;
    const base = 10 ** Math.floor(Math.log10(target));
    return base * (target >= 5 * base ? 5 : target >= 2 * base ? 2 : 1);
}

export function nearestSample(points, view, position, radius = Infinity) {
    const x = (position.x - view.x) / view.scale;
    const y = (position.y - view.y) / view.scale;
    let best = (radius / view.scale) ** 2, index = -1;
    for (let i = 0; i < points.length; i++) {
        const d = (points[i].x - x) ** 2 + (points[i].y - y) ** 2;
        if (d < best) { best = d; index = i; }
    }
    return index;
}

function directions(ctx, points, view, style) {
    // Draw only a few chevrons, skipping intersections, gaps and endpoints.
    const used = [points[0], points.at(-1)];
    const {scale, width, height} = view;
    const separation = Math.max(65, Math.min(width, height) / 4);
    const count = Math.min(80, Math.floor(points.at(-1).d * scale / separation));
    for (let i = 1; i <= count; i++) {
        const k = profileIndex(points, i / (count + 1));
        const p = points[k], a = points[k - 1];
        if (!a || p.gap || p.d === a.d) continue;
        const x = view.x + scale * p.x, y = view.y + scale * p.y;
        if (x < 10 || x > width - 10 || y < 10 || y > height - 10) continue;
        if (used.some(o => Math.hypot(o.x - p.x, o.y - p.y) * scale < separation * .68)) continue;
        used.push(p);
        ctx.save();
        ctx.translate(x, y);
        ctx.rotate(Math.atan2(p.y - a.y, p.x - a.x));
        ctx.beginPath();
        ctx.moveTo(-3, -4);
        ctx.lineTo(2, 0);
        ctx.lineTo(-3, 4);
        ctx.lineWidth = 5;
        ctx.strokeStyle = style.getPropertyValue('--accent');
        ctx.stroke();
        ctx.strokeStyle = style.getPropertyValue('--ink');
        ctx.lineWidth = 2;
        ctx.stroke();
        ctx.restore();
    }
}

function drawMap(canvas, path, view, streetMap, track) {
    const {width, height, scale, x, y} = view;
    const dpr = Math.min(3, window.devicePixelRatio || 1);
    const w = Math.round(width * dpr), h = Math.round(height * dpr);
    if (canvas.width !== w || canvas.height !== h) {
        canvas.width = w;
        canvas.height = h;
    }
    const style = getComputedStyle(canvas);
    const ctx = canvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);
    const metres = ruler(scale), step = metres * scale;
    ctx.beginPath();
    for (let i = x % step; i < width; i += step) {
        ctx.moveTo(i, 0);
        ctx.lineTo(i, height);
    }
    for (let i = y % step; i < height; i += step) {
        ctx.moveTo(0, i);
        ctx.lineTo(width, i);
    }
    ctx.lineWidth = 1;
    ctx.strokeStyle = style.getPropertyValue('--grid');
    ctx.stroke();
    ctx.save();
    const status = streetMap?.draw(ctx, view, style);
    ctx.restore();
    ctx.save();
    ctx.translate(x, y);
    ctx.scale(scale, scale);
    ctx.lineCap = ctx.lineJoin = 'round';
    for (const [color, weight] of [['--card', 8], ['--accent', 4.5]]) {
        ctx.lineWidth = weight / scale;
        ctx.strokeStyle = style.getPropertyValue(color);
        ctx.stroke(path);
    }
    ctx.restore();
    ctx.lineCap = ctx.lineJoin = 'round';
    directions(ctx, track.points, view, style);
    const bar = canvas.parentElement.querySelector('.route-scale');
    bar.textContent = metres >= 1000 ? metres / 1000 + ' km' : Number(metres.toPrecision(3)) + ' m';
    bar.style.width = step + 'px';
    return status;
}

function chartY(p, track) {
    return track.high === track.low ? 50 : 94 - (p.alt - track.low) / (track.high - track.low) * 88;
}

export function profilePaths(track, columns = 720) {
    // Leave gaps where altitude wasn't recorded. Never treat missing samples as sea level.
    let run = '', start, last, line = '', area = '';
    function end() {
        if (!run) return;
        line += run;
        area += run + 'L' + last + ' 100H' + start + 'Z';
        run = '';
    }
    // Keep each pixel column's first, lowest, highest and last sample in
    // recording order. Selection always uses the full-resolution track.
    let first, min, max, tail, col;
    function append(p) {
        last = (p.fraction * 1000).toFixed(2);
        if (!run) start = last;
        run += (run ? 'L' : 'M') + last + ' ' + chartY(p, track).toFixed(2);
    }
    function flush() {
        if (!first) return;
        append(first);
        if (min !== first && min !== tail && min.fraction <= max.fraction) append(min);
        if (max !== first && max !== tail && max !== min) append(max);
        if (min !== first && min !== tail && min.fraction > max.fraction) append(min);
        if (tail !== first) append(tail);
        first = null;
    }
    for (const p of track.points) {
        if (p.gap || p.alt == null) { flush(); end(); }
        if (p.alt == null) continue;
        const next = Math.floor(p.fraction * columns);
        if (col !== next) flush();
        col = next;
        if (!first) first = min = max = p;
        if (p.alt < min.alt) min = p;
        if (p.alt > max.alt) max = p;
        tail = p;
    }
    flush();
    end();
    return {line, area};
}

export function renderViewer(track, apple, heart = {}) {
    const peak = pointMetrics(track.points, heart.samples);
    const {area, line} = profilePaths(track);
    const {points, gaps, omitted} = track;
    const height = !!line;
    const discrepancy = apple.distance_m > 0 && Math.abs(track.total - apple.distance_m) / apple.distance_m > .10;
    const changes = [
        gaps && `${gaps} recording gap${gaps === 1 ? '' : 's'} excluded`,
        omitted && `${omitted} isolated GPS spike${omitted === 1 ? '' : 's'} hidden`,
    ].filter(Boolean);
    return `<div class="route-map">
        <canvas tabindex="0" aria-label="GPS track. Arrow keys pan, plus and minus zoom, zero fits the route."></canvas>
        <div class="route-north" aria-hidden="true">N</div>
        <div class="route-layers" role="group" aria-label="Map layer">
            <button data-layer="street">Street</button>
            <button data-layer="satellite">Satellite</button>
            <button data-layer="grid" title="No online map">Grid</button>
        </div>
        <div class="route-scale"></div>
        <a class="route-credit" data-osm hidden href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener noreferrer">© OpenStreetMap contributors</a>
        <div class="route-credit satellite-credit" data-eox hidden>EOxCloudless <a href="https://cloudless.eox.at" target="_blank" rel="noopener noreferrer">https://cloudless.eox.at</a> by <a href="https://eox.at" target="_blank" rel="noopener noreferrer">EOX IT Services GmbH</a> (Contains modified Copernicus Sentinel data 2025) · <a href="https://creativecommons.org/licenses/by-nc-sa/4.0/" target="_blank" rel="noopener noreferrer">CC BY-NC-SA 4.0</a></div>
        ${mapboxCredit(true)}
        <div role="status" class="street-status" hidden><span></span>
            <button class="link" data-fallback hidden>Try EOX imagery</button></div>
        <span class="route-marker route-start"></span><span class="route-marker route-finish"></span>
        <span class="route-probe" hidden></span>
        <div class="route-tools">
            <button data-in aria-label="Zoom in" title="Zoom in">${icon('plus')}</button>
            <button data-out aria-label="Zoom out" title="Zoom out"><svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true"><path stroke="currentColor" stroke-width="1.8" d="M3 9H15"/></svg></button>
            <button data-fit aria-label="Fit route" title="Fit route">Fit</button>
        </div>
    </div>
    <div class="route-info">
        <div class="route-summary">
            <div><small>Workout<span> distance</span></small><strong>${apple.distance_m == null ? '—' : distance(apple.distance_m)}</strong></div>
            <div><small>GPS<span> distance</span></small><strong>${distance(track.total)}</strong></div>
            <div><small>Est. ascent</small><strong>${elevation(track.ascent)}</strong></div>
            <div><small>Est. descent</small><strong>${elevation(track.descent)}</strong></div>
        </div>
        ${discrepancy ? `<small class="route-caution">GPS is ${distance(Math.abs(track.total - apple.distance_m))} ${track.total < apple.distance_m ? 'shorter' : 'longer'} than the workout. ${points.length < 20 ? 'Only ' + points.length + ' GPS points were recorded.' : 'The recorded path may be incomplete or affected by drift.'}</small>` : ''}
        <div class="route-graph">
            <div class="profile-options" role="group" aria-label="Profile metric">
                ${height ? '<button data-plot="alt">Elevation</button>' : ''}
                ${points.some(p => p.hr != null) ? '<button data-plot="hr">Heart rate</button>' : ''}
                ${peak != null ? '<button data-plot="speed">Speed</button>' : ''}
            </div>
            <div class="row route-label"><h3>${height ? 'Elevation profile' : 'Route position'}</h3>
                <small>${height ? elevation(track.low) + ' to ' + elevation(track.high) : 'No altitude data'}</small></div>
            <div class="route-profile${height ? '' : ' route-flat'}" tabindex="0" role="slider" aria-label="Inspect route position"
                aria-valuemin="1" aria-valuemax="${points.length}" aria-valuenow="1">
                <svg viewBox="0 0 1000 100" preserveAspectRatio="none" aria-hidden="true">
                    <defs><linearGradient id="route-fill" x2="0" y2="1">
                        <stop offset="0%" stop-color="currentColor" stop-opacity=".32"/>
                        <stop offset="100%" stop-color="currentColor" stop-opacity=".02"/>
                    </linearGradient></defs>
                    <path d="${area}" fill="url(#route-fill)"/>
                    <path d="${line}" stroke="currentColor" fill="none" stroke-width="2" vector-effect="non-scaling-stroke"/>
                </svg>
                <span class="route-cursor"></span>
            </div>
            <div class="row route-key">
                <button data-start class="link"><span class="route-start"></span>Start</button>
                <button data-play ${points.length < 2 ? 'disabled' : ''}><span aria-hidden="true"></span>Replay</button>
                <button data-finish class="link">Finish<span class="route-finish"></span></button>
            </div>
        </div>
        <div class="route-values">
            <div><small>Selected point</small><strong data-distance></strong></div>
            <div><small>Elevation</small><strong data-alt></strong></div>
            <div><small>Local time</small><strong data-time></strong></div>
            <div><small>GPS speed</small><strong data-speed></strong></div>
            <div><small>Pace</small><strong data-pace></strong></div>
            <div><small>Nearby HR</small><strong data-hr></strong></div>
        </div>
        <div class="route-location">
            <button data-reveal class="link" aria-expanded="false">${icon('target')} <span>Show coordinates</span></button>
            <span data-coords hidden></span>
        </div>
        <div class="route-summary route-more">${workoutStats(apple, heart)}</div>
        ${detailsMarkup(track, apple, heart, peak)}
        <details class="route-notes">
            <summary>${points.length.toLocaleString()} GPS point${points.length === 1 ? '' : 's'}${changes.length ? ' · ' + changes.join(' · ') : ' · About this track'}</summary>
            <small>GPS distance sums recorded segments. Gaps can make it differ from the workout distance. Ascent and descent ignore small elevation changes. Replay follows distance, skipping gaps.</small>
            <small>Average pace and speed use workout distance and duration. Point speed and pace use a short GPS window. Heart rate shows the closest reading within 15 seconds. Missing values stay blank.</small>
            <small>Street and EOX maps share your IP, site origin and visible area. Mapbox sees the server IP and area. Only the journal draws the track. Grid stops new requests. Choose Open routes offline in Training to start on the grid.</small>
        </details>
    </div>`;
}

function mount(panel, track, apple, heart, satelliteProvider) {
    panel.innerHTML = renderViewer(track, apple, heart);
    const find = selector => panel.querySelector(selector);
    const canvas = find('canvas'), profile = find('.route-profile');
    const cursor = find('.route-cursor'), probe = find('.route-probe');
    const start = find('.route-marker.route-start'), finish = find('.route-marker.route-finish');
    const {points} = track;
    const path = new Path2D();
    for (const p of points) {
        if (p === points[0] || p.gap) path.moveTo(p.x, p.y);
        else path.lineTo(p.x, p.y);
    }

    let view, frame = 0, selected = 0, streetMap, playing = 0;
    const layers = panel.querySelectorAll('[data-layer]');
    const streetStatus = find('.street-status');
    const statusLabel = streetStatus.querySelector('span'), fallback = find('[data-fallback]');
    let layer, plot = 'alt', chart = track;
    const location = find('[data-coords]'), reveal = find('[data-reveal]');
    const play = find('[data-play]');
    const project = p => ({x: view.x + p.x * view.scale, y: view.y + p.y * view.scale});
    function position(el, point) {
        el.style.left = point.x + 'px';
        el.style.top = point.y + 'px';
    }
    function renderMap() {
        frame = 0;
        const status = drawMap(canvas, path, view, streetMap, track);
        const message = status === 'error' ? 'Some map tiles are unavailable' :
            status === 'loading' ? 'Loading map…' : '';
        if (statusLabel.textContent !== message) statusLabel.textContent = message;
        fallback.hidden = layer !== 'mapbox' || status !== 'error';
        streetStatus.hidden = !message;
        const a = project(points[0]), b = project(points.at(-1));
        // A loop often ends at its start. Keep both symbols legible.
        const loop = Math.hypot(a.x - b.x, a.y - b.y) < 21;
        start.classList.toggle('loop', loop && points.length > 1);
        finish.hidden = loop;
        position(start, a);
        position(finish, b);
        position(probe, project(points[selected]));
        find('[data-out]').disabled = view.zoom <= 1;
        find('[data-in]').disabled = view.zoom >= 64;
    }
    function redraw(next) {
        view = next;
        if (!frame) frame = requestAnimationFrame(renderMap);
    }
    const center = () => ({x: view.width / 2, y: view.height / 2});
    function fit() {
        redraw(fitView(track, canvas.clientWidth, canvas.clientHeight));
    }
    function setLayer(name) {
        if (name === 'satellite') name = satelliteProvider === 'mapbox' ? 'mapbox' : 'eox';
        if (layer === name) return;
        streetMap?.destroy();
        layer = name;
        streetMap = name === 'grid' ? null : createStreetMap(track, () => redraw(view), name);
        const satellite = name === 'mapbox' || name === 'eox';
        for (const button of layers) button.setAttribute('aria-pressed', String(button.dataset.layer === (satellite ? 'satellite' : name)));
        find('[data-osm]').hidden = name !== 'street';
        find('[data-eox]').hidden = name !== 'eox';
        find('[data-mapbox]').hidden = name !== 'mapbox';
        find('.route-map').classList.toggle('satellite', satellite);
        redraw(view);
    }
    fallback.onclick = () => setLayer('eox');
    for (const btn of layers) btn.onclick = () => setLayer(btn.dataset.layer);
    const plots = panel.querySelectorAll('[data-plot]');
    find('.profile-options').hidden = !plots.length;
    function chooseProfile(key) {
        for (const btn of plots) btn.setAttribute('aria-pressed', String(btn.dataset.plot === key));
        if (plot === key) return;
        plot = key;
        const series = points.map(p => ({fraction: p.fraction, gap: p.gap, alt: p[key]}));
        let low = Infinity, high = -Infinity;
        for (const p of series) {
            if (!Number.isFinite(p.alt)) continue;
            low = Math.min(low, p.alt);
            high = Math.max(high, p.alt);
        }
        chart = {points: series, low, high};
        const {line, area} = profilePaths(chart);
        const paths = profile.querySelectorAll('path');
        paths[0].setAttribute('d', area);
        paths[1].setAttribute('d', line);
        profile.classList.toggle('route-flat', !line);
        profile.dataset.series = key;
        const [title, label] = {alt:['Elevation profile',elevation],
            hr:['Heart rate',pulseLabel], speed:['GPS speed',speedLabel]}[key];
        find('.route-label h3').textContent = title;
        find('.route-label small').textContent = label(low) + ' to ' + label(high);
        inspect(selected, false);
    }
    for (const btn of plots) btn.onclick = () => chooseProfile(btn.dataset.plot);
    for (const btn of panel.querySelectorAll('[data-split]')) btn.onclick = () => {
        pause();
        inspect(Number(btn.dataset.split));
        const info = find('.route-info');
        if (info.scrollHeight > info.clientHeight) info.scrollTop = 0;
        else panel.closest('dialog').scrollTop = 0;
    };
    function inspect(index, follow = true) {
        if (index < 0) return;
        selected = index;
        const p = points[index], pt = project(p);
        if (follow && (pt.x < 30 || pt.x > view.width - 58 || pt.y < 26 || pt.y > view.height - 26)) {
            redraw(moveView(view, pt, center()));
        }
        position(probe, project(p));
        const time = fmt(p.t, {hour: 'numeric', minute: '2-digit', second: '2-digit'});
        const coords = location.hidden ? '' : p.lat.toFixed(5) + '°, ' + p.lon.toFixed(5) + '°';
        find('[data-distance]').textContent = distance(p.d);
        find('[data-alt]').textContent = elevation(p.alt);
        find('[data-time]').textContent = time;
        find('[data-speed]').textContent = speedLabel(p.speed);
        find('[data-pace]').textContent = pace(p.speed);
        find('[data-hr]').textContent = pulseLabel(p.hr);
        location.textContent = coords;
        cursor.style.left = (100 * p.fraction) + '%';
        const value = p[plot];
        cursor.classList.toggle('no-reading', value == null);
        cursor.style.setProperty('--dot', (value == null ? 50 : chartY({alt:value}, chart)) + '%');
        profile.setAttribute('aria-valuenow', String(index + 1));
        profile.setAttribute('aria-valuetext', [distance(p.d), time, p.alt == null ? 'no elevation' : elevation(p.alt), p.speed == null ? '' : speedLabel(p.speed), p.hr == null ? '' : pulseLabel(p.hr), coords].filter(Boolean).join(', '));
        probe.hidden = false;
    }
    reveal.onclick = () => {
        location.hidden = !location.hidden;
        reveal.setAttribute('aria-expanded', String(!location.hidden));
        reveal.querySelector('span').textContent = location.hidden ? 'Show coordinates' : 'Hide';
        inspect(selected, false);
    };
    function pause() {
        cancelAnimationFrame(playing);
        playing = 0;
        play.innerHTML = '<span aria-hidden="true"></span>' +
            (selected === 0 || selected === points.length - 1 ? 'Replay' : 'Resume');
    }
    play.onclick = () => {
        if (playing) return pause();
        if (selected === points.length - 1) inspect(0);
        const initial = points[selected].fraction;
        const begin = performance.now();
        play.innerHTML = '<span aria-hidden="true" class="pause"></span>Pause';
        function advance(now) {
            const fraction = initial + Math.max(0, now - begin) / 30000;
            const idx = profileIndex(points, fraction);
            if (idx !== selected) inspect(idx);
            if (fraction >= 1 || idx === points.length - 1) pause();
            else playing = requestAnimationFrame(advance);
        }
        playing = requestAnimationFrame(advance);
    };
    find('[data-start]').onclick = () => { inspect(0); pause(); };
    find('[data-finish]').onclick = () => { inspect(points.length - 1); pause(); };
    find('[data-fit]').onclick = fit;
    find('[data-in]').onclick = () => redraw(moveView(view, center(), center(), 2));
    find('[data-out]').onclick = () => redraw(moveView(view, center(), center(), 0.5));

    const pointers = new Map();
    let tap;
    const offset = e => {
        const rect = canvas.getBoundingClientRect();
        return {x: e.clientX - rect.left, y: e.clientY - rect.top};
    };
    function gesture() {
        const [a, b] = pointers.values();
        return b ? {x: (a.x + b.x) / 2, y: (a.y + b.y) / 2,
            span: Math.max(1, Math.hypot(a.x - b.x, a.y - b.y))} : {...a, span: 1};
    }
    canvas.onpointerdown = e => {
        if (e.button !== 0 || pointers.size >= 2) return;
        if (playing) pause();
        canvas.setPointerCapture(e.pointerId);
        pointers.set(e.pointerId, offset(e));
        tap = pointers.size === 1 ? offset(e) : null;
    };
    canvas.onpointermove = e => {
        const pt = offset(e);
        if (!pointers.has(e.pointerId)) {
            if (!playing && !pointers.size && e.pointerType === 'mouse') {
                const index = nearestSample(points, view, pt, 18);
                if (index !== selected) inspect(index, false);
            }
            return;
        }
        if (tap && Math.hypot(pt.x - tap.x, pt.y - tap.y) < 5) return;
        tap = null;
        const before = gesture();
        pointers.set(e.pointerId, pt);
        const after = gesture();
        redraw(moveView(view, before, after, after.span / before.span));
    };
    canvas.onpointerup = e => {
        if (pointers.delete(e.pointerId) && tap) inspect(nearestSample(points, view, offset(e), 40), false);
        tap = null;
    };
    canvas.onpointercancel = canvas.onlostpointercapture = e => pointers.delete(e.pointerId);
    canvas.onwheel = e => {
        if (e.ctrlKey || e.metaKey || e.altKey) return;
        e.preventDefault();
        const at = offset(e);
        const delta = e.deltaY * (e.deltaMode ? 16 : 1);
        redraw(moveView(view, at, at, Math.exp(clamp(-delta / 400, -1, 1))));
    };
    canvas.ondblclick = e => redraw(moveView(view, offset(e), offset(e), 2));
    canvas.onkeydown = e => {
        if (e.ctrlKey || e.metaKey || e.altKey) return;
        const pt = center();
        switch (e.key) {
        case '+': case '=': redraw(moveView(view, pt, pt, 2)); break;
        case '-': redraw(moveView(view, pt, pt, 0.5)); break;
        case '0': fit(); break;
        case 'ArrowLeft': redraw(moveView(view, pt, {...pt, x: pt.x + 40})); break;
        case 'ArrowRight': redraw(moveView(view, pt, {...pt, x: pt.x - 40})); break;
        case 'ArrowUp': redraw(moveView(view, pt, {...pt, y: pt.y + 40})); break;
        case 'ArrowDown': redraw(moveView(view, pt, {...pt, y: pt.y - 40})); break;
        default: return;
        }
        e.preventDefault();
    };
    function scrub(e) {
        const rect = profile.getBoundingClientRect();
        const index = profileIndex(points, (e.clientX - rect.left) / rect.width);
        if (index !== selected || e.type === 'pointerdown') inspect(index);
    }
    profile.onpointerdown = e => {
        if (!e.isPrimary || e.button !== 0) return;
        if (playing) pause();
        profile.setPointerCapture(e.pointerId);
        scrub(e);
    };
    profile.onpointermove = e => {
        if (!playing && (e.pointerType === 'mouse' || profile.hasPointerCapture(e.pointerId))) scrub(e);
    };
    profile.onkeydown = e => {
        if (e.ctrlKey || e.metaKey || e.altKey) return;
        const page = Math.ceil(points.length / 20);
        const steps = {ArrowRight: 1, ArrowUp: 1, ArrowLeft: -1, ArrowDown: -1,
            PageDown: -page, PageUp: page, Home: -points.length, End: points.length};
        if (!Object.hasOwn(steps, e.key)) return;
        if (playing) pause();
        e.preventDefault();
        inspect(clamp(selected + steps[e.key], 0, points.length - 1));
    };

    fit();
    setLayer(privateRoutes() ? 'grid' : 'street');
    if (plots.length) chooseProfile(plots[0].dataset.plot);
    inspect(0);
    probe.hidden = true;
    const observer = new ResizeObserver(() => {
        redraw(resizeView(track, view, canvas.clientWidth, canvas.clientHeight));
    });
    observer.observe(canvas);
    return () => {
        observer.disconnect();
        streetMap?.destroy();
        cancelAnimationFrame(playing);
        cancelAnimationFrame(frame);
    };
}

export async function showRoute(apple) {
    const modal = document.createElement('dialog');
    modal.className = 'route-viewer';
    modal.setAttribute('aria-labelledby', 'route-title');
    modal.innerHTML = `<div class="row route-head">
        <div><h2 id="route-title">${esc(apple.activity)} route</h2>
            <small>${esc(dateTime(apple.started_at))}${apple.duration_s ? ' · ' + esc(duration(apple.duration_s)) : ''}</small></div>
        <button class="icon" aria-label="Close route" autofocus>${icon('close')}</button>
    </div><div class="route-panel"><p class="empty" role="status">Opening GPS track…</p></div>`;
    const panel = modal.querySelector('.route-panel');
    let dispose;
    modal.querySelector('button').onclick = () => modal.close();
    modal.onclose = () => {
        dispose?.();
        modal.remove();
    };
    document.body.append(modal);
    modal.showModal();
    try {
        const {route, workout, heart_rate, satellite_provider} = await request('/api/apple/routes/' + encodeURIComponent(apple.route_id));
        if (modal.open) {
            const info = {...apple};
            for (const [key, value] of Object.entries(workout || {})) {
                if (value != null || key === 'source_name') info[key] = value;
            }
            dispose = mount(panel, prepareTrack(route), info, heart_rate, satellite_provider);
        }
    } catch {
        if (modal.open) panel.innerHTML = '<p class="empty danger" role="alert">Could not open this GPS track. Close and try again.</p>';
    }
}
