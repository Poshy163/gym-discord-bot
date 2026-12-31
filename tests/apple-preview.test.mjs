import test from 'node:test';
import assert from 'node:assert/strict';
import {preview} from '../app/static/apple-import.js';

const morning = {activity:'Walk', started_at:'2026-02-02T08:00:00+10:30', ended_at:'2026-02-02T08:15:00+10:30'};
const saved = {activity:'Walking', started_at:'2026-02-01T21:30:00.123Z', ended_at:'2026-02-01T21:45:00.456Z'};
const afternoon = {...morning, started_at:'2026-02-02T16:30:00+10:30', ended_at:'2026-02-02T17:00:00+10:30'};

test('preview skips existing and repeated Apple workouts across timezone formats', () => {
    assert.deepEqual(preview([morning,afternoon,{...afternoon}], [saved]), [afternoon]);
    assert.deepEqual(preview([morning,afternoon], [saved,afternoon]), []);
});

test('preview shows newest first and treats different ends separately', () => {
    const longer = {...morning, ended_at:'2026-02-02T08:30:00+10:30'};
    assert.deepEqual(preview([morning, longer, afternoon], [saved]), [afternoon, longer]);
});
