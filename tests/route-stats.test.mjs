import assert from 'node:assert/strict';
import test from 'node:test';
import {
    detailsMarkup, kilometreSplits, pace, pointMetrics, pulseLabel, speedLabel, workoutStats,
} from '../app/static/route-stats.js';
import {prepareTrack} from '../app/static/routes.js';

const iso = seconds => new Date(Date.UTC(2025, 0, 1, 23, 59, 50) + seconds * 1000).toISOString();
const point = (seconds, d, gap = false) => ({t: iso(seconds), d, gap});

test('pace rounds across a minute and preserves zeros only for valid readings', () => {
    assert.equal(pace(12), '5:00 /km');
    assert.equal(pace(3600 / 359.6), '6:00 /km');
    assert.equal(pace(3600 / 605), '10:05 /km');
    assert.equal(speedLabel(0), '0.0 km/h');
    assert.equal(pulseLabel(129.6), '130 bpm');
    for (const value of [null, undefined, NaN, Infinity]) {
        assert.equal(pulseLabel(value), '—');
        assert.equal(speedLabel(value), '—');
        assert.equal(pace(value), '—');
    }
    assert.equal(pace(0), '—');
    assert.equal(pace(-1), '—');
});

test('rolling GPS speed starts after five seconds and resets at a pause or a break', () => {
    const points = [
        point(0, 0), point(0, 0), point(4, 8), point(5, 10), point(10, 20),
        point(15, 35), point(20, 35), point(25, 35),
        point(70, 35), point(75, 45), point(76, 45, true), point(81, 55),
    ];
    assert.equal(pointMetrics(points), 9);
    assert.deepEqual(points.map(p => p.speed),
        [null, null, null, 7.2, 7.2, 9, 5.4, 0, null, 7.2, null, 7.2]);
    assert.ok(points.every(p => p.hr === null));
    assert.equal(pointMetrics([point(0, 0), point(0, 5)]), null);
});

test('a fresh speed estimate can resume after sparse fixes', () => {
    const points = [point(0, 0), point(25, 50), point(31, 62)];
    assert.equal(pointMetrics(points), 7.2);
    assert.deepEqual(points.map(p => p.speed), [null, null, 7.2]);
});

test('heart rate uses the nearest real sample within fifteen seconds, including ties and offsets', () => {
    const points = [0, 1, 16, 28, 28.5, 40, 55, 56].map(t => point(t, 0));
    const samples = [['2025-01-02T09:30:06+09:30', 115], [iso(40), 152]];
    const before = structuredClone(samples);
    assert.equal(pointMetrics(points, samples), 0);
    assert.deepEqual(points.map(p => p.hr), [null, 115, 115, 115, 152, 152, 152, null]);
    assert.deepEqual(samples, before);
});

test('kilometre times interpolate unevenly spaced samples and retain the final partial split', () => {
    const points = [point(0, 0), point(120, 600), point(360, 1400), point(450, 1850), point(570, 2450)];
    const before = structuredClone(points);
    assert.deepEqual(kilometreSplits(points), [
        {index: 2, distance: 1000, time: 240, speed: 15},
        {index: 4, distance: 1000, time: 240, speed: 15},
        {index: 4, distance: 450, time: 90, speed: 18},
    ]);
    assert.deepEqual(points, before);
});

test('a stationary pause at a split boundary counts exactly once', () => {
    const points = [point(0, 0), point(200, 1000), point(320, 1000), point(520, 2000)];
    const splits = kilometreSplits(points);
    assert.deepEqual(splits.map(s => s.time), [200, 320]);
    assert.equal(splits[1].speed, 11.25);
    assert.deepEqual(kilometreSplits([point(0, 0), point(100, 999)]), []);
});

test('a GPS break invalidates only the affected split and equal timestamps give no speed', () => {
    const points = [point(0, 0), point(160, 800), point(260, 800, true),
        point(360, 1300), point(500, 2000), point(560, 2300)];
    const splits = kilometreSplits(points);
    assert.deepEqual(splits.map(s => s.time), [null, 200, 60]);
    assert.deepEqual(splits.map(s => s.speed), [null, 18, 18]);
    assert.deepEqual(kilometreSplits([point(0, 0), point(0, 1000)]),
        [{index: 1, distance: 1000, time: null, speed: null}]);
});

test('a kilometre crossed during a long pause has no reliable time on either side', () => {
    // The GPS resumes ten metres away. The map can keep this small drift,
    // but no sample tells us when during the stop the kilometre was reached.
    const route = [[0, 0], [60, 995], [290, 1005], [350, 2005], [410, 3005]];
    const {points, total} = prepareTrack(route.map(([seconds, metres]) =>
        ({t: iso(seconds), lat: 0, lon: metres / 111195.08})));
    assert.equal(points[2].gap, false);
    const splits = kilometreSplits(points);
    assert.deepEqual(splits.slice(0, 2).map(s => [s.time, s.speed]), [[null, null], [null, null]]);
    assert.ok(Math.abs(splits[2].time - 60) < 0.001);
    assert.ok(Math.abs(splits.reduce((d, s) => d + s.distance, 0) - total) < 0.001);
});

test('a large relocation at an equal timestamp cannot inflate peak or split speed', () => {
    const points = [point(0, 0), point(10, 20), point(10, 1020), point(20, 1040),
        point(80, 2000), point(140, 3000)];
    assert.equal(pointMetrics(points), 7.2);
    assert.equal(points[2].speed, null);
    assert.equal(points[3].speed, 7.2);
    assert.deepEqual(kilometreSplits(points).map(s => s.time), [null, null, 60]);
});

test('workout averages use active duration and reported heart rate before falling back to samples', () => {
    const workout = {duration_s: 1500, elapsed_s: 2100, distance_m: 5000, active_kcal: 0, avg_heart_rate: 144};
    const html = workoutStats(workout, {mean: 127});
    for (const value of ['12.0 km/h', '5:00 /km', '0 kcal', '144 bpm']) assert.ok(html.includes(value));
    assert.doesNotMatch(html, /127 bpm/);
    const fallback = workoutStats({duration_s: 0, distance_m: 5000}, {mean: 127});
    assert.match(fallback, /Sample avg.*127 bpm/);
    assert.doesNotMatch(fallback, /km\/h|\/km|NaN|Infinity/);
});

test('details keep sampled and reported peaks distinct and escape the workout source', () => {
    const points = [point(0, 0), point(200, 1000), point(300, 1500)];
    points[0].alt = 0;
    points[2].alt = 45;
    const track = {points, low: 0, high: 45};
    const workout = {started_at: iso(0), ended_at: iso(600), duration_s: 420,
        max_heart_rate: 185, source_name: '<device & name>', effort: 6, elevation_m: 58};
    const heart = {count: 9000, min: 86, mean: 120, max: 175, downsampled: true};
    const html = detailsMarkup(track, workout, heart, 18);
    for (const value of ['9,000 readings', '86 bpm', '120 bpm', '175 bpm', '185 bpm', 'subset',
        '7m', '10m', '5m', '58 m', '0 – 45 m', '18.0 km/h', '&lt;device &amp; name&gt;',
        'data-split="1"', 'data-split="2"', '500 m']) assert.ok(html.includes(value), value);
    assert.doesNotMatch(html, /<device|Infinity|NaN|undefined/);
    const empty = detailsMarkup({points: [point(0, 0)], low: Infinity, high: -Infinity}, {}, {count: 0}, null);
    assert.doesNotMatch(empty, /route-pulse|route-splits|Altitude range|NaN|Infinity|undefined/);
});
