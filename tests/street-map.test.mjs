import assert from 'node:assert/strict';
import test from 'node:test';
import {createStreetMap, visibleTiles} from '../app/static/street-map.js';

const DEG = 6371008.8 * Math.PI / 180;
function scene(lat = 0, lon = 0, zoom = 12, width = 512, height = 256) {
    const dx = DEG * Math.cos(lat * Math.PI / 180);
    return {
        track: {centerLat: lat, centerLon: lon, dx},
        view: {scale: 256 * 2 ** zoom / (360 * dx), width, height, x: width / 2, y: height / 2},
    };
}

function mockImages(t, track, layer = 'street') {
    const requests = [], draws = [], changes = [];
    const prev = globalThis.Image;
    t.after(() => {
        if (prev) globalThis.Image = prev;
        else delete globalThis.Image;
    });
    globalThis.Image = class {
        set src(url) {
            assert.equal(this.referrerPolicy, 'origin');
            if (layer === 'street') assert.match(url, /^https:\/\/tile\.openstreetmap\.org\/\d+\/\d+\/\d+\.png$/);
            this.url = url;
            requests.push(this);
        }
        removeAttribute(key) {
            assert.equal(key, 'src');
            this.cancelled = true;
        }
    };
    const map = createStreetMap(track, () => changes.push(1), layer);
    const draw = (view, scheme = 'light') => map.draw({drawImage: (...args) => draws.push(args)}, view, {colorScheme: scheme});
    t.after(() => map.destroy());
    return {requests, draws, changes, draw, map};
}

test('at a tile boundary only the four visible tiles are requested, with no adjacent buffer', () => {
    const {track, view} = scene();
    const tiles = visibleTiles(track, view);
    assert.deepEqual(tiles.map(t => t.key).sort(), ['12/2047/2047', '12/2047/2048', '12/2048/2047', '12/2048/2048']);
    assert.ok(tiles.every(tile => tile.left >= 0 && tile.right <= 512));
    assert.equal(tiles[0].screenY(2048), 128);
});

test('the GPS origin and tile projection agree at different latitudes and zooms', () => {
    for (const lat of [-70, -34, 0, 51, 80]) {
        for (const zoom of [9, 14, 19]) {
            const {track, view} = scene(lat, 117, zoom, 390, 360);
            const n = 2 ** zoom;
            const x = (track.centerLon + 180) / 360 * n;
            const y = (1 - Math.asinh(Math.tan(lat * Math.PI / 180)) / Math.PI) / 2 * n;
            const tile = visibleTiles(track, view).find(t => t.tx === Math.floor(x) && t.row === Math.floor(y));
            assert.ok(tile);
            assert.equal(tile.z, zoom);
            assert.ok(Math.abs(tile.left + (x - tile.tx) * 256 - view.x) <= 0.51);
            assert.equal(tile.screenY(y), view.y);
        }
    }
});

test('wraps at the date line, stays within zoom bounds and rejects unsupported areas', () => {
    const {track, view} = scene(0, 180);
    assert.deepEqual([...new Set(visibleTiles(track, view).map(t => t.tx))].sort(), [0, 4095]);
    assert.deepEqual(visibleTiles({...track, centerLat: 90}, view), []);
    assert.deepEqual(visibleTiles(track, {...view, scale: 0}), []);
    assert.deepEqual(visibleTiles(track, {...view, width: 100000}), []);
    assert.ok(visibleTiles(track, {...view, scale: 300}).every(t => t.z === 19));
    assert.ok(visibleTiles(track, {...view, scale: 128 / (360 * DEG)}).every(t => t.z === 0 && t.row === 0));
});

test('does no work before draw, reuses visible images, and never retries failures in a loop', t => {
    const {track, view} = scene();
    const {requests, draws, changes, draw} = mockImages(t, track);
    assert.equal(requests.length, 0);
    assert.equal(draw(view), 'loading');
    assert.equal(draw(view), 'loading');
    assert.equal(requests.length, 4);
    requests[0].onerror();
    for (const image of requests.slice(1)) image.onload();
    assert.equal(changes.length, 4);
    assert.equal(draw(view), 'error');
    assert.equal(draws.length, 3);
    assert.equal(draw(view), 'error');
    assert.equal(requests.length, 4);
});

test('draws the cached parent while zooming and only loads tiles for the final viewport', t => {
    t.mock.timers.enable({apis: ['setTimeout']});
    const {track, view} = scene();
    const {requests, draws, draw} = mockImages(t, track);
    draw(view);
    requests.forEach(image => image.onload());
    assert.equal(draw(view), 'ready');
    assert.equal(draws.length, 4);
    assert.equal(draw({...view, scale: view.scale * 2}), 'loading');
    assert.equal(draws.length, 8);
    assert.ok(draws.slice(4).every(args => args[3] === 128 && args[4] === 64));
    const final = {...view, scale: view.scale * 4};
    draw(final);
    assert.equal(requests.length, 4);
    t.mock.timers.tick(150);
    assert.equal(requests.length, 8);
    assert.ok(requests.slice(4).every(image => image.url.includes('/14/')));
    requests.slice(4).forEach(image => image.onload());
    assert.equal(draw(final), 'ready');
    assert.equal(draw(view), 'ready');
    assert.equal(requests.length, 8);
});

test('overzoom draws only the visible source on screen, never beyond z19', t => {
    const {track, view} = scene(-32, 121, 27, 320, 240);
    const {requests, draws, draw} = mockImages(t, track);
    draw(view);
    assert.ok(requests.length >= 1 && requests.every(image => image.url.includes('/19/')));
    requests.forEach(image => image.onload());
    assert.equal(draw(view), 'ready');
    let pixels = 0;
    for (const [, sx, sy, sw, sh, x, y, width, height] of draws) {
        assert.ok(sx >= 0 && sy >= 0 && sw > 0 && sh > 0 && sx + sw <= 256 && sy + sh <= 256);
        assert.ok(x >= 0 && y >= 0 && x + width <= view.width && y + height <= view.height);
        pixels += width * height;
    }
    assert.equal(pixels, view.width * view.height);
});

test('caps concurrent work, drops stale requests and cancels outstanding loads on close', t => {
    t.mock.timers.enable({apis: ['setTimeout']});
    const {track, view} = scene(0, 0, 14, 920, 490);
    const {requests, changes, draw, map} = mockImages(t, track);
    assert.ok(visibleTiles(track, view).length > 4);
    assert.equal(draw(view), 'loading');
    assert.equal(requests.length, 4);
    const callback = requests[0].onload;
    draw({...view, x: 4000});
    requests[1].onload();
    assert.equal(changes.length, 0);
    assert.equal(requests.length, 4);
    map.destroy();
    callback();
    t.mock.timers.tick(200);
    assert.equal(requests.length, 4);
    assert.equal(changes.length, 0);
    assert.equal(requests.filter(image => image.cancelled).length, 3);
    assert.equal(draw(view), 'error');
});

test('dark theme draws a filtered canvas once per image and preserves the original image', t => {
    const {track, view} = scene();
    const {requests, draws, draw} = mockImages(t, track);
    let tints = 0;
    const prev = globalThis.document;
    t.after(() => {
        if (prev) globalThis.document = prev;
        else delete globalThis.document;
    });
    globalThis.document = {createElement: () => ({
        getContext: () => ({filter: '', drawImage() { assert.match(this.filter, /invert/); tints++; }}),
    })};
    draw(view, 'dark');
    requests.forEach(image => image.onload());
    assert.equal(draw(view, 'dark'), 'ready');
    assert.equal(draw(view, 'dark'), 'ready');
    assert.equal(tints, 4);
    draw(view);
    assert.ok(draws.slice(-4).every(args => requests.includes(args[0])));
});

test('Mapbox uses authenticated local 512px tiles one zoom down without exposing the token', t => {
    const {track, view} = scene(0, 0, 17, 960, 768);
    const {requests, draw, draws} = mockImages(t, track, 'mapbox');
    assert.equal(draw(view, 'dark'), 'loading');
    assert.equal(requests.length, 4);
    assert.deepEqual(requests.map(r => r.url).sort(),
        visibleTiles(track, view, 19, 512).map(t => '/api/maps/satellite/' + t.key).sort());
    assert.ok(requests.every(r => r.url.startsWith('/api/maps/satellite/16/')));
    requests.forEach(img => img.onload());
    assert.equal(draw(view, 'dark'), 'ready');
    assert.equal(draws.length, 4);
    for (const [img, x, y, w, h, , , width, height] of draws) {
        assert.ok(requests.includes(img));
        assert.ok(x >= 0 && y >= 0 && x + w <= 512 && y + h <= 512);
        assert.equal(w, width);
        assert.equal(h, height);
    }
});

test('EOX uses row before column, preserves colour, caps at z14 and cancels on close', t => {
    const {track, view} = scene(-34, 135, 16, 800, 600);
    const {requests, draw, draws, map} = mockImages(t, track, 'eox');
    draw(view, 'dark');
    const expected = visibleTiles(track, view, 14);
    assert.ok(expected.length && expected.every(v => v.z === 14));
    assert.deepEqual(requests.map(r => r.url), expected.slice(0,4).map(v =>
        'https://tiles.maps.eox.at/wmts/1.0.0/s2cloudless-2025_3857/default/g/14/' + v.row + '/' + v.tx + '.jpg'));
    requests[0].onload();
    draw(view, 'dark');
    assert.equal(draws[0][0], requests[0]);
    map.destroy();
    assert.ok(requests.slice(1).every(r => r.cancelled));
});
