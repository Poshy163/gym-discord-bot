import test from 'node:test';
import assert from 'node:assert/strict';
import {createReader, results} from '../app/static/apple-import.js';

const schema = 'open-health-export/v1';
const file = value => new File([JSON.stringify(value)], 'export.json');
const workout = {
    id: '843B779C-25A4-44C9-897A-708337BF477F', type: 'Walking',
    start: '2026-05-02T12:30:00Z', end: '2026-05-02T12:35:00Z', durationMin: 5,
    activeKcal: 35.5, distanceKm: 0.45, avgHr: 115.1, maxHr: 127, source: 'Apple Watch',
    route: [
        {t: '2026-05-02T12:30:01Z', lat: -34.8, lon: 138.6, alt: 49.2},
        {t: '2026-05-02T12:33:30Z', lat: -34.9, lon: 138.61},
    ],
};
const sample = {id: '2C4ADE89-7063-41C8-A318-3E73070E8FA3', date: workout.start,
                end: workout.end, qty: 460, source: 'iPhone'};
const series = {name: 'step_count', units: 'count', data: [sample]};
const sleep = {id: 'DE4D41F3-DD73-4B47-A726-9A843C7BBEA3', start: '2026-05-02T01:30:00Z',
               end: '2026-05-02T02:18:00Z', stage: 'deep', source: 'Apple Watch'};

async function pages(value) {
    const read = createReader();
    const chunks = [];
    let {batch} = await read({import: file(value)});
    while (batch) {
        assert.ok(Buffer.byteLength(JSON.stringify(batch)) < 16 * 1024 * 1024);
        assert.equal(batch.schema, schema);
        assert.deepEqual(batch.deleted, []);
        assert.ok(batch.workouts.length <= 100);
        assert.ok(batch.metrics.length <= 100);
        const n = batch.metrics.reduce((n, series) => n + series.data.length, 0);
        assert.ok(n + batch.sleep.length + batch.workouts.length <= 5000);
        chunks.push(batch);
        ({batch} = await read({next: true}));
    }
    return chunks;
}

test('Actually Free Health Data keeps GPS, all measurements and sleep, omitting metadata and deletions', async () => {
    const data = {
        schema, exportedAt: '2026-05-10T12:30:00Z', app: {name: 'Actually Free Health Data'},
        batch: {index: 1, count: 1}, deleted: [{type: 'workouts', id: workout.id}],
        workouts: [{...workout, notes: 'private', route: workout.route.map(p => ({...p, private: true}))}],
        metrics: [{...series, data: [{...sample, metadata: 'private'}], extra: true}],
        sleep: [{...sleep, private: true}], unrelated: 'private',
    };
    const {summary} = await createReader()({preview: file(data)});
    assert.deepEqual(summary, {workouts: 1, routes: 1, skippedRoutes: 0, metrics: 1, sleep: 1});
    const expected = {schema, workouts: [workout], metrics: [series], sleep: [sleep], deleted: []};
    assert.deepEqual(await pages(data), [expected]);
    assert.deepEqual(await pages(data), [expected]); // Preserve stable IDs for replays.
});

test('one reader handles separate Files exports and ignores deletion-only files', async () => {
    const read = createReader();
    for (const [kind, record] of [['workouts',workout], ['metrics',series], ['sleep',sleep]]) {
        const data = file({schema, [kind]: [record]});
        assert.equal((await read({preview: data})).summary[kind], 1);
        const {batch} = await read({import: data});
        assert.deepEqual(batch, {schema, workouts: [], metrics: [], sleep: [], deleted: [], [kind]: [record]});
        assert.equal((await read({next: true})).batch, undefined);
    }
    assert.deepEqual(await pages({schema, deleted: [{id: workout.id, type: 'workouts'}]}), []);
});

test('metric series preserve units, IDs and order when split across 5,000 combined records', async () => {
    const data = Array.from({length: 9998}, (_, i) => ({...sample, id: String(i)}));
    const weight = {name: 'weight_body_mass', units: 'kg', data: [{...sample, qty: 73.1}]};
    const chunks = await pages({
        schema, workouts: [workout], metrics: [weight, {...series, data}], sleep: [sleep],
    });
    assert.equal(chunks.length, 3);
    assert.deepEqual(chunks[0].metrics, [weight, {...series, data: data.slice(0, 4998)}]);
    assert.deepEqual(chunks[1].metrics, [{...series, data: data.slice(4998)}]);
    assert.deepEqual(chunks[2].sleep, [sleep]);
});

test('workout count, metric group and UTF-8 byte budgets split without cutting GPS tracks', async () => {
    const many = Array(101).fill(workout);
    assert.deepEqual((await pages({schema, workouts: many})).map(b => b.workouts.length), [100, 1]);
    const grouped = Array(101).fill(series);
    assert.deepEqual((await pages({schema, metrics: grouped})).map(b => b.metrics.length), [100, 1]);
    // Multi-byte characters must be counted as bytes, not JS string lengths.
    const large = {source: '測'.repeat(3_000_000)};
    const chunks = await pages({schema, workouts: [{...workout, ...large}, {...workout, ...large}]});
    assert.equal(chunks.length, 2);
    for (const batch of chunks) assert.deepEqual(batch.workouts[0].route, workout.route);
});

test('oversized routes are counted and skipped without losing their workouts or other records', async () => {
    const {route, ...summary} = workout;
    const data = {schema, workouts: [
        {...workout, route: Array(100001).fill({})},
        {...workout, route: [{...route[0], t: 'a'.repeat(16 * 1024 * 1024)}]},
        workout,
    ], metrics: [series], sleep: [sleep]};
    assert.deepEqual((await createReader()({preview: file(data)})).summary,
        {workouts: 3, routes: 1, skippedRoutes: 2, metrics: 1, sleep: 1});
    assert.deepEqual(await pages(data), [{schema, workouts: [summary, summary, workout],
        metrics: [series], sleep: [sleep], deleted: []}]);
});

test('invalid files and malformed metric series fail locally', async () => {
    const read = createReader();
    for (const value of [null, {}, {schema:'wrong'}, {schema, test:true}, {schema, sleep:{}},
                         {schema, workouts:null}, {schema, metrics:[null]},
                         {schema, metrics:[{...series, data:{}}]}]) {
        await assert.rejects(read({preview: file(value)}));
    }
    await assert.rejects(read({preview: new File(['{bad private data'], 'broken.json')}),
        err => /JSON/.test(err.message) && !err.message.includes('private'));
    assert.equal((await read({preview: file({schema, workouts: [workout]})})).summary.workouts, 1);
});

test('results distinguish added routes from already saved workouts and report invalid records', () => {
    assert.equal(results({
        accepted: 1, routes: 2, samples: 3, duplicates: 4, repeated_samples: 5, rejected: 6, rejected_samples: 7,
    }), '1 new workout · 2 GPS routes added · 3 new samples · 4 existing workouts · 5 existing samples · 6 rejected workouts · 7 rejected samples');
});
