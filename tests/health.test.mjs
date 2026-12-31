import assert from 'node:assert/strict';
import test from 'node:test';
import {
    coverageGaps, coverageTable, reading, renderHealth, sampleLoader, sampleTable, sleepPanel, trend,
} from '../app/static/health.js';

const history = [
    {date: '2024-03-31', steps: 10000, weight_kg: 73},
    {date: '2024-04-01', steps: 0, weight_kg: null},
    {date: '2024-04-03', steps: null, exercise_minutes: 35},
    {date: '2024-04-07', steps: 6400, heart_rate: 79.2, min_hr: 54, max_hr: 132},
    {date: '2024-04-08', steps: 25, weight_kg: 75.25},
];

test('coverage includes zero counts, stored date ranges and separate workout IDs', () => {
    const markup = coverageTable({series: [
        {label: 'Steps', count: 0, first: null, last: null},
        {label: 'Heart <rate>', count: 1234, first: '2024-01-15', last: '2026-09-30'},
    ], samples: 1234, routes: 3, workout_ids: 5});
    assert.match(markup, /Steps<\/td><td>0/);
    assert.match(markup, /Heart &lt;rate&gt;/);
    assert.match(markup, /1,234 health samples · 5 workout IDs · 3 GPS tracks/);
    assert.match(markup, /15 Jan 2024/);
    assert.match(markup, /30 Sept? 2026/);
    assert.doesNotMatch(markup, /1970|undefined|Invalid Date/);
});

const dailyStream = n => Array.from({length: n}, (_, i) => ({
    date: new Date(Date.UTC(2020, 1, 25 + i)).toISOString().slice(0, 10),
    steps: 0, heart_rate: 70, active_kcal: i === 0 ? 200 : null,
}));

test('gap checks catch internal holes across leap day even when both endpoints are current', () => {
    const days = dailyStream(32);
    days[10].active_kcal = 0;
    days[31].active_kcal = 30;
    assert.deepEqual(coverageGaps(days), [
        {key: 'active_kcal', first: days[11].date, last: days[30].date, length: 20},
        {key: 'active_kcal', first: '2020-02-26', last: '2020-03-05', length: 9},
    ]);
    for (const day of days) day.active_kcal ??= 10;
    assert.deepEqual(coverageGaps(days), []);
});

test('a missing week needs both comparison readings on seven consecutive calendar days', () => {
    assert.deepEqual(coverageGaps(dailyStream(7)), []);
    assert.equal(coverageGaps(dailyStream(8))[0].length, 7);
    const days = dailyStream(14);
    days[7].steps = null;
    assert.deepEqual(coverageGaps(days), []);
    days.splice(7, 1);
    assert.deepEqual(coverageGaps(days), []);
    assert.deepEqual(coverageGaps(dailyStream(28).slice(1)), []);
    for (const key of ['steps', 'heart_rate']) {
        const sample = dailyStream(9).map((d, i) => ({...d, active_kcal: 50, [key]: i ? null : 80}));
        assert.equal(coverageGaps(sample)[0].key, key);
    }
});

test('seven calendar days end at the selected day across the DST boundary', () => {
    const data = trend(history, 'steps', '2024-04-07', 7);
    assert.equal(data.start, Date.parse('2024-04-01'));
    assert.equal(data.size, 7);
    assert.deepEqual(data.points, [{index: 0, v: 0}, {index: 6, v: 6400}]);
    assert.equal(data.average, 3200);
    assert.equal(data.min, 0);
    assert.equal(data.max, 6400);
});

test('all-time trends respect missing measures and the end date, including leap day', () => {
    const weight = trend(history, 'weight_kg', '2024-04-07', 0);
    assert.deepEqual(weight.points, [{index: 0, v: 73}]);
    assert.equal(weight.size, 8);
    assert.equal(weight.average, 73);
    assert.equal(trend(history, 'hrv_ms', '2024-04-08', 90).average, null);
    assert.deepEqual(trend([], 'active_kcal', '2024-04-08', 0).points, []);
    assert.equal(trend([{date: '2024-02-28', steps: 1}], 'steps', '2024-03-01', 0).size, 3);
});

test('distinguishes an absent measurement from zero and formats units and rounded durations', () => {
    assert.equal(reading('steps', undefined), '—');
    assert.equal(reading('active_kcal', null), '—');
    assert.equal(reading('active_kcal', 0), '0 kcal');
    assert.equal(reading('steps', 10575), '10,575 steps');
    assert.equal(reading('weight_kg', 75.25), '75.25 kg');
    assert.equal(reading('heart_rate', 90.1), '90 bpm');
    assert.equal(reading('hrv_ms', 53.71), '53.7 ms');
    assert.equal(reading('exercise_minutes', 12), '12 min');
    assert.equal(reading('sleep_minutes', 479.8), '8h 0m');
    assert.equal(reading('deep', 0.2), '<1 min');
});

test('sleep proportions include only time asleep and use the supplied wake date', () => {
    const html = sleepPanel({date: '2024-02-29', sleep_minutes: 400, core: 200, deep: 60,
        rem: 100, asleep: 40, awake: 25, in_bed: 500});
    assert.match(html, /29 Feb 2024/);
    assert.match(html, /6h 40m/);
    assert.match(html, /25 min/);
    assert.match(html, /8h 20m/);
    assert.deepEqual([...html.matchAll(/;width:([\d.]+)%/g)].map(match => Number(match[1])), [50, 15, 25, 10]);
    const partial = sleepPanel({date: '2024-02-29', in_bed: 360});
    assert.match(partial, /No sleep stages/);
    assert.doesNotMatch(partial, /NaN|Infinity|health-bar/);
});

const page = (source, page = 1) => ({
    total: 56, page, pages: 2, items: [{type: 'Steps', source, start: '2024-04-03T10:34:59Z',
        end: null, value: 120, unit: 'count'}],
});

test('the sample table escapes untrusted strings and includes time, units and page controls', () => {
    const data = page('A & B <b>Watch</b>');
    data.items.push({...data.items[0], type: '<img>', unit: '<script>'});
    const html = sampleTable(data);
    assert.match(html, /A &amp; B &lt;b&gt;Watch/);
    assert.doesNotMatch(html, /<b>|<img>|<script>/);
    assert.match(html, /10:34:59/);
    assert.match(html, /120 steps/);
    assert.match(html, /Newer samples" disabled/);
    assert.match(html, /data-page="2"/);
    assert.match(sampleTable(page('Phone', 2)), /Older samples" disabled/);
});

test('a late previous-day response cannot replace the selected raw samples', async t => {
    const pending = new Map();
    t.mock.method(globalThis, 'fetch', url => new Promise(resolve => pending.set(url, resolve)));
    const panel = {querySelectorAll: () => []};
    const load = sampleLoader(panel);
    const early = load('2024-04-01', 2);
    const late = load('2024-04-03');
    pending.get('/api/health/day?date=2024-04-03&page=1')(Response.json(page('New source')));
    await late;
    pending.get('/api/health/day?date=2024-04-01&page=2')(Response.json(page('Old source', 2)));
    await early;
    assert.match(panel.innerHTML, /New source/);
    assert.doesNotMatch(panel.innerHTML, /Old source/);
});

test('an empty Health tab offers local import and requests only the summary', async t => {
    const calls = [];
    t.mock.method(globalThis, 'fetch', async url => {
        calls.push(url);
        return Response.json({days: [], samples: 0});
    });
    const content = {};
    const view = {contains: () => true, querySelector: () => content};
    await renderHealth(view, {timezone: 'UTC'});
    assert.deepEqual(calls, ['/api/health']);
    assert.match(view.innerHTML, /Import JSON/);
    assert.match(view.innerHTML, /\/settings#iphone/);
    assert.match(content.innerHTML, /No health readings/);
    assert.match(content.innerHTML, /\/training/);
});
