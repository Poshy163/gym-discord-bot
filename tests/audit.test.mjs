import assert from 'node:assert/strict';
import test from 'node:test';
import {auditMarkup, setupAudit} from '../app/static/audit.js';

test('the journal check separates matching content, missing days and intermittent logs', () => {
    const html = auditMarkup({
        samples: 1325, duplicate_ids: 0, skipped: 1, asleep_days: 0, asleep_gaps: [],
        series: [{label: 'Steps', days: 5, missing: 2, same: 1, cross: 3,
            gaps: [['2024-01-14','2024-01-15',2]], repeats: [['2024-01-19', 1]]},
        {label: 'Weight', days: 2, missing: null, same: 0, cross: 0, gaps: [], repeats: []}],
        logs: [{label: 'Workouts', count: 45, detail: 'Grouped & linked', review: ['<img>']}],
    });
    assert.match(html, /1,325 samples checked/);
    assert.match(html, /14 Jan 2024 – 15 Jan 2024 · 2 days/);
    assert.match(html, /<td>Weight<\/td><td>2<\/td>\s*<td>—<\/td>/);
    assert.match(html, /&lt;img&gt;/);
    assert.doesNotMatch(html, /<img>|undefined|NaN/);
});

test('the expensive check runs on demand and a failed check is retryable', async t => {
    let calls = 0;
    t.mock.method(globalThis, 'fetch', async url => {
        assert.equal(url, '/api/health/audit');
        calls++;
        return new Response('', {status: 500});
    });
    const button = {}, result = {};
    setupAudit({querySelector: s => s === '[data-run-audit]' ? button : result});
    assert.equal(calls, 0);
    await button.onclick();
    assert.equal(calls, 1);
    assert.equal(button.disabled, false);
    assert.match(result.innerHTML, /role="alert"/);
});
