import test from 'node:test';
import assert from 'node:assert/strict';
import {prepareTrack} from '../app/static/routes.js';
import {inspectRecording, checkMarkup, setupChecks} from '../app/static/route-check.js';

const iso = s => new Date(s * 1000).toISOString();
const point = (s, m) => ({t:iso(s), lat:0, lon:m / 111195.08});
const walk = {activity:'Walking', started_at:iso(0), distance_m:100};

test('distance and missing start stay independent and do not repair the stored track', () => {
    const track = prepareTrack([point(605,0), point(615,12)]);
    const c = inspectRecording(track, walk);
    assert.ok(c.flagged && c.late && c.mismatch);
    assert.equal(c.gaps,0);
    assert.match(checkMarkup(c), /10m 5s late/);
    assert.match(checkMarkup(c), /−88 m/);
    assert.equal(track.total, c.total);
    assert.equal(walk.distance_m, 100);
    assert.equal(inspectRecording(track, {}).flagged, false);
    assert.match(checkMarkup(inspectRecording(track,{distance_m:6})),/few metres/);
});

test('possible pauses compare all long sample intervals with inactive time and exclude breaks', () => {
    const track = prepareTrack([point(0,0),point(10,30),point(110,32),point(240,600),point(260,668)]);
    const check = duration_s => inspectRecording(track,{...walk, ended_at:iso(260), duration_s});
    const c = check(30);
    assert.ok(c.flagged && !c.mismatch && c.likelyPause);
    assert.equal(c.gaps,1);
    assert.equal(c.idle,230);
    assert.match(checkMarkup(c),/data-split="2"/);
    assert.match(checkMarkup(c),/data-split="3"/);
    assert.match(checkMarkup(c),/568 m apart/);
    assert.ok(!check(60).likelyPause);
    assert.ok(!check(null).likelyPause);
});

test('a jump at one timestamp cannot add distance or be called a pause', () => {
    const track = prepareTrack([point(0,0),point(0,250),point(10,260)]);
    assert.equal(track.gaps,1);
    assert.ok(Math.abs(track.total - 10) < .001);
    assert.equal(inspectRecording(track,{...walk,elapsed_s:120,duration_s:10}).likelyPause,false);
});

test('sustained fast walking sections are inspectable without removing plausible distances', () => {
    const points = Array.from({length:51},(_,i) => point(i, i * 7));
    const track = prepareTrack(points);
    const c = inspectRecording(track,walk);
    assert.equal(c.stretches.length,1);
    assert.match(checkMarkup(c),/25.2 km\/h/);
    assert.match(checkMarkup(c),/data-fast/);
    assert.ok(c.total > 349);
    assert.equal(inspectRecording(track,{activity:'Cycling'}).stretches.length,0);
    assert.equal(inspectRecording(prepareTrack(points.slice(0,15)),walk).stretches.length,0);
});

test('local scan fetches only the owner route endpoint, escapes labels and reports failures', async t => {
    const button = {isConnected:true}, output = {hidden:true};
    const panel = {querySelector:s => s === '[data-check-gps]' ? button : output};
    const calls = [];
    t.mock.method(globalThis,'fetch', async url => {
        calls.push(url);
        if (url.includes('fail')) throw Error('no response');
        return Response.json({route:[point(0,0), point(10,10)], workout:{started_at:iso(0)}});
    });
    const rows = ['test/?','fail','ok'].map((route_id,i) => ({start:iso(0),ref:{apple:i},
        apple:{...walk, route_id, activity:'<test>', distance_m:i===2 ? 10 : 100}}));
    setupChecks(panel,rows,prepareTrack);
    assert.deepEqual(calls,[]);
    await button.onclick();
    assert.deepEqual(calls, ['test%2F%3F','fail','ok'].map(s => '/api/apple/routes/' + s + '?check=1'));
    assert.match(output.innerHTML,/2 checked · 1 to review · 1 failed/);
    assert.match(output.innerHTML,/&lt;test&gt;/);
    assert.doesNotMatch(output.innerHTML,/lon|<test>|data-index="2"/);
    assert.equal(output.hidden,false);
    assert.equal(button.disabled,false);
});
