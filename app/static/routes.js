// The track, distance grid and elevation profile are drawn from the local
// recording. No basemap, location lookup, geolocation permission or tile cache.
import {dateTime, duration, esc, fmt, icon, request} from './ui.js';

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
    const points = route.map((point, index) => {
        const {lat, lon, alt, t} = point ?? {};
        if (!Number.isFinite(lat) || !Number.isFinite(lon) || Math.abs(lat) > 90 || Math.abs(lon) > 180) {
            throw new Error('This track contains invalid coordinates.');
        }
        if (index) {
            const prev = route[index - 1];
            // Unwrap at the antimeridian and accumulate great-circle distances.
            const dl = ((lon - prev.lon + 540) % 360) - 180;
            longitude += dl;
            const h = Math.sin((lat - prev.lat) * rad / 2) ** 2 +
                Math.cos(lat * rad) * Math.cos(prev.lat * rad) * Math.sin(dl * rad / 2) ** 2;
            total += 2 * R * Math.asin(Math.sqrt(Math.min(1, h)));
        }
        north = Math.max(north, lat);
        south = Math.min(south, lat);
        west = Math.min(west, longitude);
        east = Math.max(east, longitude);
        if (Number.isFinite(alt)) {
            low = Math.min(low, alt);
            high = Math.max(high, alt);
        }
        return {lat, lon, t, alt: Number.isFinite(alt) ? alt : null, x: longitude, d: total};
    });

    // Local equirectangular map, north up. Both axes share one metric scale.
    const mid = (north + south) / 2;
    const dx = R * rad * Math.cos(mid * rad);
    for (const [index, p] of points.entries()) {
        p.x = (p.x - (east + west) / 2) * dx;
        p.y = (mid - p.lat) * R * rad;
        p.fraction = total ? p.d / total : index / Math.max(1, points.length - 1);
    }
    return {points, low, high, total, width: (east - west) * dx, height: (north - south) * R * rad};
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
    const scale = Math.min(Math.max(1, width - 116) / Math.max(track.width, 20),
        Math.max(1, height - 92) / Math.max(track.height, 20));
    return {width, height, scale, zoom: 1, x: width / 2, y: height / 2};
}

// Keep the map location under the pointer(s) stationary during wheel or pinch.
export function moveView(view, from, to, ratio = 1) {
    const zoom = clamp(view.zoom * ratio, 1, 64);
    const k = zoom / view.zoom;
    const limit = (value, size) => clamp(value, size * (0.75 - zoom / 2), size * (0.25 + zoom / 2));
    return {...view, zoom, scale: view.scale * k,
        x: limit(to.x + (view.x - from.x) * k, view.width),
        y: limit(to.y + (view.y - from.y) * k, view.height)};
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

function drawMap(canvas, path, view) {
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
    ctx.translate(x, y);
    ctx.scale(scale, scale);
    ctx.lineCap = ctx.lineJoin = 'round';
    for (const [color, weight] of [['--card', 8], ['--accent', 4]]) {
        ctx.lineWidth = weight / scale;
        ctx.strokeStyle = style.getPropertyValue(color);
        ctx.stroke(path);
    }
    const bar = canvas.parentElement.querySelector('.route-scale');
    bar.textContent = metres >= 1000 ? metres / 1000 + ' km' : Number(metres.toPrecision(3)) + ' m';
    bar.style.width = step + 'px';
}

function chartY(p, track) {
    return track.high === track.low ? 50 : 94 - (p.alt - track.low) / (track.high - track.low) * 88;
}

export function profilePaths(track) {
    // Leave gaps where altitude wasn't recorded. Never treat missing samples as sea level.
    let run = '', start, last, line = '', area = '';
    function end() {
        if (!run) return;
        line += run;
        area += run + 'L' + last + ' 100H' + start + 'Z';
        run = '';
    }
    for (const p of track.points) {
        if (p.alt == null) { end(); continue; }
        last = (p.fraction * 1000).toFixed(2);
        if (!run) start = last;
        run += (run ? 'L' : 'M') + last + ' ' + chartY(p, track).toFixed(2);
    }
    end();
    return {line, area};
}

function renderViewer(track) {
    const {area, line} = profilePaths(track);
    const altRange = line ? elevation(track.low) + ' to ' + elevation(track.high) : 'No elevation recorded';
    return `<div class="route-map">
        <canvas tabindex="0" aria-label="GPS track. Arrow keys pan, plus and minus zoom, zero fits the route."></canvas>
        <div class="route-north" aria-hidden="true">N</div>
        <div class="route-scale"></div>
        <span class="route-marker route-start"></span><span class="route-marker route-finish"></span>
        <span class="route-probe"></span>
        <div class="route-tools">
            <button data-in aria-label="Zoom in" title="Zoom in">${icon('plus')}</button>
            <button data-out aria-label="Zoom out" title="Zoom out"><svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true"><path stroke="currentColor" stroke-width="1.8" d="M3 9H15"/></svg></button>
            <button data-fit aria-label="Fit route" title="Fit route">Fit</button>
        </div>
    </div>
    <div class="route-info">
        <div class="row route-key">
            <button data-start class="link"><span class="route-start"></span>Start</button>
            <small>${track.points.length === 1 ? 'One GPS point' : 'Drag to pan · Tap to inspect'}</small>
            <button data-finish class="link"><span class="route-finish"></span>Finish</button>
        </div>
        <div class="route-values">
            <div><small>Along route</small><strong data-distance></strong></div>
            <div><small>Elevation</small><strong data-alt></strong></div>
            <div><small>Local time</small><strong data-time></strong></div>
        </div>
        <div class="route-location">${icon('target')}<span data-coords></span></div>
        <div class="row route-label">
            <h3>${line ? 'Elevation profile' : 'Route position'}</h3><small>${altRange}</small>
        </div>
        <div class="route-profile${line ? '' : ' route-flat'}" tabindex="0" role="slider" aria-label="Inspect route position"
            aria-valuemin="1" aria-valuemax="${track.points.length}" aria-valuenow="1">
            <svg viewBox="0 0 1000 100" preserveAspectRatio="none" aria-hidden="true">
                <path d="${area}" fill="currentColor" opacity=".13"/>
                <path d="${line}" stroke="currentColor" fill="none" stroke-width="2" vector-effect="non-scaling-stroke"/>
            </svg>
            <span class="route-cursor"></span>
        </div>
        <div class="row route-axis"><small>0 m</small><small>${distance(track.total)} GPS</small></div>
    </div>`;
}

function mount(panel, track) {
    panel.innerHTML = renderViewer(track);
    const find = selector => panel.querySelector(selector);
    const canvas = find('canvas'), profile = find('.route-profile');
    const cursor = find('.route-cursor'), probe = find('.route-probe');
    const start = find('.route-marker.route-start'), finish = find('.route-marker.route-finish');
    const {points} = track;
    const path = new Path2D();
    path.moveTo(points[0].x, points[0].y);
    for (const p of points) path.lineTo(p.x, p.y);

    let view, frame = 0, selected = 0;
    const project = p => ({x: view.x + p.x * view.scale, y: view.y + p.y * view.scale});
    function position(el, point, shift = 0) {
        el.style.left = (point.x + shift) + 'px';
        el.style.top = point.y + 'px';
    }
    function renderMap() {
        frame = 0;
        drawMap(canvas, path, view);
        const a = project(points[0]), b = project(points.at(-1));
        // A loop often ends at its start. Keep both symbols legible.
        const shift = Math.hypot(a.x - b.x, a.y - b.y) < 24 ? (a.x <= b.x ? 12 : -12) : 0;
        position(start, a, -shift);
        position(finish, b, shift);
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
    function inspect(index, follow = true) {
        if (index < 0) return;
        selected = index;
        const p = points[index], pt = project(p);
        if (follow && (pt.x < 30 || pt.x > view.width - 58 || pt.y < 26 || pt.y > view.height - 26)) {
            redraw(moveView(view, pt, center()));
        }
        position(probe, project(p));
        const time = fmt(p.t, {hour: 'numeric', minute: '2-digit', second: '2-digit'});
        const coords = p.lat.toFixed(5) + '°, ' + p.lon.toFixed(5) + '°';
        find('[data-distance]').textContent = distance(p.d);
        find('[data-alt]').textContent = elevation(p.alt);
        find('[data-time]').textContent = time;
        find('[data-coords]').textContent = coords;
        cursor.style.left = (100 * p.fraction) + '%';
        cursor.style.setProperty('--dot', (p.alt == null ? 50 : chartY(p, track)) + '%');
        profile.setAttribute('aria-valuenow', String(index + 1));
        profile.setAttribute('aria-valuetext', `${distance(p.d)}, ${time}, ${p.alt == null ? 'no elevation' : elevation(p.alt)}, ${coords}`);
    }
    find('[data-start]').onclick = () => inspect(0);
    find('[data-finish]').onclick = () => inspect(points.length - 1);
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
        canvas.setPointerCapture(e.pointerId);
        pointers.set(e.pointerId, offset(e));
        tap = pointers.size === 1 ? offset(e) : null;
    };
    canvas.onpointermove = e => {
        const pt = offset(e);
        if (!pointers.has(e.pointerId)) {
            if (!pointers.size && e.pointerType === 'mouse') {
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
        if (pointers.delete(e.pointerId) && tap) inspect(nearestSample(points, view, offset(e)), false);
    };
    canvas.onpointercancel = canvas.onlostpointercapture = e => pointers.delete(e.pointerId);
    canvas.onwheel = e => {
        e.preventDefault();
        const at = offset(e);
        const delta = e.deltaY * (e.deltaMode ? 16 : 1);
        redraw(moveView(view, at, at, Math.exp(clamp(-delta / 400, -1, 1))));
    };
    canvas.ondblclick = e => redraw(moveView(view, offset(e), offset(e), 2));
    canvas.onkeydown = e => {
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
        profile.setPointerCapture(e.pointerId);
        scrub(e);
    };
    profile.onpointermove = e => {
        if (e.pointerType === 'mouse' || profile.hasPointerCapture(e.pointerId)) scrub(e);
    };
    profile.onkeydown = e => {
        const page = Math.ceil(points.length / 20);
        const steps = {ArrowRight: 1, ArrowUp: 1, ArrowLeft: -1, ArrowDown: -1,
            PageDown: -page, PageUp: page, Home: -points.length, End: points.length};
        if (!Object.hasOwn(steps, e.key)) return;
        e.preventDefault();
        inspect(clamp(selected + steps[e.key], 0, points.length - 1));
    };

    fit();
    inspect(0);
    const observer = new ResizeObserver(fit);
    observer.observe(canvas);
    return () => {
        observer.disconnect();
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
        const {route} = await request('/api/apple/routes/' + encodeURIComponent(apple.route_id));
        if (modal.open) dispose = mount(panel, prepareTrack(route));
    } catch {
        if (modal.open) panel.innerHTML = '<p class="empty danger" role="alert">Could not open this GPS track. Close and try again.</p>';
    }
}
