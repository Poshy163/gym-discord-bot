import assert from 'node:assert/strict';
import test from 'node:test';
import {analyzeTrack, distanceMetres} from '../app/static/track.js';

const start = Date.UTC(2024, 5, 1);
const point = (x, seconds, alt) => ({
    lat: 0, lon: x / 111195.08, t: new Date(start + seconds * 1000).toISOString(), alt,
});
const levels = heights => heights.map((a, i) => point(10 * i, i, a));
const result = (up, down, gaps = [], spikes = []) => ({
    ascent: up, descent: down, breaks: new Set(gaps), outliers: new Set(spikes),
});

test('requires adjacent real elevations and keeps zero and below-sea-level samples', () => {
    for (const route of [[], levels([3]), levels([undefined, undefined]), levels([0, null, 15])]) {
        assert.deepEqual(analyzeTrack(route), result(null, null));
    }
    assert.deepEqual(analyzeTrack(levels([-5, 0, null, 35, 27])), result(5, 8));
    assert.deepEqual(analyzeTrack(levels([10, 30, null])), result(20, 0));
    assert.deepEqual(analyzeTrack(levels([5, 5])), result(0, 0));
});

test('ignores stationary drift and small reversals without losing gradual climbs', () => {
    const stationary = [10, 21, 40, 9, 20].map((alt, i) => point(i % 2, i, alt));
    assert.deepEqual(analyzeTrack(stationary), result(0, 0));
    assert.deepEqual(analyzeTrack(levels([5, 6, 4, 7, 4, 6, 5])), result(0, 0));
    const hill = [0, 1, 2, 3, 4, 5, 4.5, 5, 6, 5, 4, 3, 2, 1, 0, -1];
    assert.deepEqual(analyzeTrack(levels(hill)), result(6, 7));
});

test('rejects a one-sample vertical glitch without breaking valid GPS geometry', () => {
    assert.deepEqual(analyzeTrack(levels([4, 5, 400, 5, 8])), result(4, 0));
    assert.deepEqual(analyzeTrack(levels([4, 5, -100, 5, 8])), result(4, 0));
});

test('preserves rapid descents, turns, equal rounded timestamps and sparse samples', () => {
    const route = [point(0, 0), point(45, 1), point(65, 1), point(0, 2), point(1500, 32)];
    assert.deepEqual(analyzeTrack(route), result(null, null));
});

test('takes the short path across the antimeridian in both directions', () => {
    const a = {...point(0, 0), lon: 179.999};
    const b = {...point(0, 8), lon: -179.999};
    assert.ok(Math.abs(distanceMetres(a, b) - 222.39) < 0.01);
    assert.deepEqual(analyzeTrack([a, b, {...a, t: point(0, 16).t}]), result(null, null));
});

test('a pause resets elevation and only breaks the map with significant displacement', () => {
    const route = [point(0, 0, 10), point(5, 1, 15), point(11, 400, 55),
        point(30, 404, 50), point(230, 600, 10), point(240, 601, 14)];
    assert.deepEqual(analyzeTrack(route), result(9, 5, [4]));
    assert.deepEqual(analyzeTrack([point(0, 0, 10), point(1000, 600, 50)]), result(null, null, [1]));
});

test('severs only the incoming edge on a one-way jump or a backwards clock', () => {
    const route = [point(0, 0, 10), point(5, 1, 15), point(5000, 2, 55), point(5010, 3, 50)];
    assert.deepEqual(analyzeTrack(route), result(5, 5, [2]));
    assert.deepEqual(analyzeTrack([point(0, 2, 10), point(5, 1, 15)]), result(null, null, [1]));
});

test('marks both edges of an isolated spike without changing the input or inventing a shortcut', () => {
    const route = Object.freeze([point(0, 0, 10), point(5, 1, 14), point(800, 2, 200),
        point(12, 3, 50), point(20, 4, 45)].map(Object.freeze));
    assert.deepEqual(analyzeTrack(route), result(4, 5, [2, 3], [2]));
    const sameTime = [point(0, 0), point(3000, 0), point(1, 0)];
    assert.deepEqual(analyzeTrack(sameTime), result(null, null, [1, 2], [1]));
});

test('missing locations interrupt both legs and a cluster of jumps is ambiguous', () => {
    for (const bad of [null, undefined, {lat: 91, lon: 1}, {lat: 0, lon: NaN}]) {
        const route = [point(0, 0, 7), bad, point(20, 2, 20)];
        assert.deepEqual(analyzeTrack(route), result(null, null, [1, 2]));
    }
    const cluster = [point(0, 0), point(900, 1), point(5, 2), point(950, 3)];
    assert.deepEqual(analyzeTrack(cluster), result(null, null, [1, 2, 3]));
});

test('analyzes the full 100,000-point server limit', () => {
    const route = Array.from({length: 100000}, (_, i) => point(i * 3, i, Math.floor(i / 100)));
    assert.deepEqual(analyzeTrack(route), result(999, 0));
});
