import test from 'node:test';
import assert from 'node:assert/strict';

import {
    prepareTrack, profileIndex, profilePaths, fitView, resizeView, moveView, ruler, nearestSample, showRoute, renderViewer, privateRoutes, setPrivateRoutes,
} from '../app/static/routes.js';

const near = (a, b, epsilon = 1e-6) => assert.ok(Math.abs(a - b) < epsilon, `${a} ≉ ${b}`);
const point = (lat, lon, alt) => ({lat, lon, alt, t: '2024-03-12T13:30:00Z'});
const sample = [point(-30, 130, 38), point(-30, 130.001, 42), point(-29.997, 130.001, 40)];
const screen = (p, view) => ({x: view.x + p.x * view.scale, y: view.y + p.y * view.scale});

test('projects north up and east right, with real distances and a common metric scale', () => {
    const track = prepareTrack(sample);
    const [a, b, c] = track.points;
    near(a.x, -b.x);
    near(a.y, -c.y);
    assert.ok(b.x > a.x && c.y < b.y);
    near(b.d, 96.298, 0.01);
    near(track.height, 333.585, 0.01);
    near(track.total, 429.883, 0.01);
    near(track.width, b.d, 0.01);
    assert.equal(a.fraction, 0);
    assert.equal(c.fraction, 1);
    assert.equal(a.t, sample[0].t);
    assert.equal(sample[0].x, undefined);
});

test('crosses the date line by the short path in each direction', () => {
    const track = prepareTrack([point(0, 179.999), point(0, -179.999), point(0, 179.999)]);
    near(track.width, 222.39, 0.01);
    near(track.total, 444.78, 0.01);
    near(track.points[0].x, track.points[2].x);
    assert.ok(track.points[1].x > track.points[0].x);
});

test('map and elevation inspection land on the same recorded points at unequal intervals', () => {
    const track = prepareTrack(sample);
    const view = moveView(fitView(track, 390, 300), {x: 150, y: 135}, {x: 140, y: 165}, 2);
    for (const [i, sample] of track.points.entries()) {
        assert.equal(nearestSample(track.points, view, screen(sample, view)), i);
        assert.equal(profileIndex(track.points, sample.fraction), i);
    }
    assert.equal(profileIndex(track.points, -1), 0);
    assert.equal(profileIndex(track.points, 0.2), 1);
    assert.equal(profileIndex(track.points, 0.99), 2);
    assert.equal(profileIndex(track.points, 1.4), 2);
    assert.equal(nearestSample(track.points, view, {x: -100, y: -100}, 15), -1);
});

test('profile has gaps for missing elevation and keeps negative and zero readings', () => {
    const track = prepareTrack([point(0, 0, -6), point(0, 1, 0), point(0, 2), point(0, 3, 8), point(0, 4, 2)]);
    assert.equal(track.low, -6);
    assert.equal(track.high, 8);
    const {area, line} = profilePaths(track);
    assert.equal(area.split('Z').length, 3);
    assert.equal(line.split('M').length, 3);
    assert.doesNotMatch(line, /500\.00 /);
    assert.deepEqual(profilePaths(prepareTrack([point(1, 2), point(2, 3)])), {area: '', line: ''});
});

test('single points, repeated positions and constant elevation keep finite geometry', () => {
    for (const n of [1, 2, 3]) {
        const track = prepareTrack(Array(n).fill(point(90, 16, 12)));
        assert.equal(track.total, 0);
        assert.equal(track.points[0].fraction, 0);
        assert.equal(profileIndex(track.points, 1), n - 1);
        assert.ok(Number.isFinite(fitView(track, 320, 250).scale));
        assert.doesNotMatch(profilePaths(track).line, /NaN|Infinity/);
    }
});

test('gaps suppress the invented connecting distance, elevation line and isolated bad fix', () => {
    const route = [0, .0001, 10, .0003, .0004, .002, .0021].map((lon, i) => ({
        ...point(0, lon, i === 2 ? 999 : i),
        t: new Date(Date.UTC(2025, 0, 1, 0, i >= 5 ? 5 : 0, i)).toISOString(),
    }));
    const track = prepareTrack(route);
    assert.equal(track.gaps, 2);
    assert.equal(track.omitted, 1);
    assert.equal(track.points.length, 6);
    assert.equal(track.high, 6);
    near(track.total, 33.36, .03);
    assert.equal(profilePaths(track).line.split('M').length, 4);
    assert.equal(route[2].lon, 10);
});

test('dense profiles keep peaks and troughs without enormous SVG strings', () => {
    const rows = Array.from({length: 100000}, (_, i) =>
        point(3, i / 1e6, i === 62003 ? -99 : i === 501 ? 100 : 1));
    const track = prepareTrack(rows);
    const {line, area} = profilePaths(track, 360);
    assert.match(line, / 94\.00/);
    assert.match(line, / 6\.00/);
    assert.ok(line.length + area.length < 50000);
    assert.equal(track.points[62003].alt, -99);
});

test('zoom and map centre survive rotation and narrow routes stay reachable', () => {
    const track = prepareTrack([point(0, 0), point(.004, 0)]);
    const view = moveView(fitView(track, 390, 400), {x: 195, y: 200}, {x: 214, y: 214}, 2);
    const rotated = resizeView(track, view, 700, 340);
    assert.equal(rotated.zoom, 2);
    near((rotated.width / 2 - rotated.x) / rotated.scale, (195 - view.x) / view.scale);
    near((rotated.height / 2 - rotated.y) / rotated.scale, (200 - view.y) / view.scale);
    const moved = moveView(view, {x: 0, y: 0}, {x: 9999, y: 0});
    assert.ok(moved.x <= 390 - 60);
});

test('fits the whole track on portrait and landscape screens with a readable metre scale', () => {
    const track = prepareTrack(sample);
    for (const [width, height] of [[290, 210], [390, 460], [860, 280], [930, 460]]) {
        const view = fitView(track, width, height);
        for (const p of track.points) {
            const {x, y} = screen(p, view);
            assert.ok(x >= 57 && x <= width - 57);
            assert.ok(y >= 45 && y <= height - 45);
        }
        for (const k of [1, 2, 5, 10, 32, 64]) {
            const scale = k * view.scale;
            const pixels = ruler(scale) * scale;
            assert.ok(pixels >= 39.99 && pixels <= 100.01);
        }
    }
});

test('pan and pinch move a point under the gesture, with bounded wheel zoom', () => {
    const track = prepareTrack(sample);
    const view = fitView(track, 640, 480);
    const selected = track.points[1];
    const a = screen(selected, view);
    const b = {x: a.x + 37, y: a.y - 50};
    for (const factor of [1, 1.5, 4]) {
        const moved = moveView(view, a, b, factor);
        near(screen(selected, moved).x, b.x);
        near(screen(selected, moved).y, b.y);
        near(moved.scale, view.scale * factor);
        const undone = moveView(moved, b, a, 1 / factor);
        near(undone.scale, view.scale);
        near(undone.x, view.x);
        near(undone.y, view.y);
    }
    assert.equal(moveView(view, a, a, 1e6).zoom, 64);
    assert.equal(moveView(view, a, a, 0.01).zoom, 1);
});

test('accepts the full server limit and rejects invalid or oversized tracks', () => {
    for (const bad of [undefined, [], [null], [point(0, 181)], [point(-91, 0)], [point('1', 0)], [point(0, NaN)], Array(100001)]) {
        assert.throws(() => prepareTrack(bad));
    }
    const track = prepareTrack(Array.from({length: 100000}, (_, i) => point(0, i / 1e6, i % 10)));
    assert.equal(profileIndex(track.points, 1), 99999);
    assert.equal(track.high, 9);
});

// Verify that opening the dialog contacts only the local route endpoint, with
// no GPS coordinates or title in the URL. Closing must discard late responses.
test('loads the encoded route ID once and discards late replies on close', async t => {
    const calls = [];
    const panel = {};
    const modal = {
        setAttribute() {},
        querySelector: () => panel,
        showModal() { this.open = true; },
        close() { this.open = false; this.onclose(); },
        remove() { this.removed = true; },
    };
    const document = globalThis.document;
    t.after(() => {
        if (document) globalThis.document = document;
        else delete globalThis.document;
    });
    globalThis.document = {createElement: () => modal, body: {append() {}}};
    t.mock.method(globalThis, 'fetch', async (url, options) => {
        calls.push([url, options]);
        modal.close();
        return Response.json({route: sample});
    });
    await showRoute({activity: '<b>Ride</b>', route_id: 'id /?private&', started_at: sample[0].t});
    assert.deepEqual(calls, [['/api/apple/routes/id%20%2F%3Fprivate%26', {}]]);
    assert.ok(modal.removed);
    assert.equal(panel.innerHTML, undefined);
    assert.ok(modal.innerHTML.includes('&lt;b&gt;Ride&lt;/b&gt;'));
});

test('routes default to online maps with a persistent browser opt-out', t => {
    const previous = globalThis.localStorage;
    const store = new Map();
    globalThis.localStorage = {getItem: key => store.get(key), setItem: (k,v) => store.set(k,v)};
    t.after(() => {
        setPrivateRoutes(false);
        if (previous) globalThis.localStorage = previous;
        else delete globalThis.localStorage;
    });
    assert.equal(privateRoutes(), false);
    setPrivateRoutes(true);
    assert.equal(privateRoutes(), true);
    assert.equal(store.get('gym.offlineRoutes'), '1');
    setPrivateRoutes(false);
    assert.equal(store.get('gym.offlineRoutes'), '0');
});

test('route controls show recorded metrics only and a single fix stays inspectable', () => {
    const html = renderViewer(prepareTrack([point(1, 2)]), {});
    for (const layer of ['street', 'satellite', 'grid']) assert.ok(html.includes('data-layer="' + layer + '"'));
    assert.doesNotMatch(html, /data-plot=|undefined|Infinity|NaN/);
    assert.match(html, /data-play disabled/);
    const track = prepareTrack([sample[0], {...sample[1], t: '2024-03-12T13:30:10Z'}]);
    const rich = renderViewer(track, {}, {samples: [[sample[0].t, 146]]});
    for (const plot of ['alt', 'hr', 'speed']) assert.ok(rich.includes('data-plot="' + plot + '"'));
    assert.match(rich, /© Mapbox/);
    assert.match(rich, /© Maxar/);
    assert.match(rich, /© OpenStreetMap/);
    assert.match(rich, /EOxCloudless/);
    assert.doesNotMatch(rich, /access_token|api[.]mapbox[.]com/);
});
