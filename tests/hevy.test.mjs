import assert from 'node:assert/strict';
import test from 'node:test';
import {renderHevy} from '../app/static/hevy.js';
import {configure, dateTime} from '../app/static/ui.js';

configure('Australia/Adelaide');
// These two Discord IDs would collide if converted to JS numbers.
const alice = '9007199254740992', bob = '9007199254740993';
const stamp = '2026-02-02T23:12:00Z';
const url = 'https://discord.com/channels/123/456/789';
const snapshot = {
  bridge:{state:'running', disabled:false, poll_minutes:15, feed_configured:true},
  accounts:[
    {user_id:alice, name:'Alice <img>', owner:true, hevy_username:'a&b', linked_at:stamp,
      key_saved:true, workouts:120, last_imported_at:stamp, last_synced_at:stamp, api_key:'SECRET'},
    {user_id:bob, name:'Bob', key_saved:true, workouts:2, sync_issue:'auth'}
  ],
  tracking:true,
  posts:[
    {user_id:bob, kind:'correction', title:'Legs', at:stamp, status:'failed', url},
    {user_id:alice, kind:'workout', title:'Upper <script>', at:stamp, status:'sent', url}
  ],
  imports:[
    {user_id:alice, title:'Monday', imported_at:stamp, lifts_linked:0},
    {user_id:bob, title:'Tuesday', imported_at:stamp, lifts_linked:null}
  ]
};

async function dashboard(t, ...snapshots) {
  const button = {}, status = {}, filter = {}, lists = {};
  const content = {innerHTML:'', querySelector: key => ({select:filter, '.hevy-activity':lists})[key]};
  const view = {querySelector: key => ({
    '[data-hevy-refresh]':button, '[data-hevy-status]':status, '[data-hevy-content]':content
  })[key]};
  t.mock.method(globalThis, 'fetch', async () => {
    const next = snapshots.shift();
    if (!next) throw new Error('SECRET');
    return Response.json(next);
  });
  await renderHevy(view);
  return {view, button, status, filter, content, lists};
}

test('owner metrics distinguish stored keys, all imports and recent Discord attempts', async t => {
  const {view, content, lists} = await dashboard(t, snapshot);
  assert.match(view.innerHTML, /href="\/settings#hevy"/);
  assert.match(content.innerHTML, />122</);
  assert.match(content.innerHTML, />1<\/div><small>1 failed · 2 recent attempts/);
  assert.match(content.innerHTML, /Key rejected/);
  assert.match(content.innerHTML, /Alice &lt;img&gt;/);
  assert.match(content.innerHTML, /@a&amp;b/);
  assert.match(lists.innerHTML, /Upper &lt;script&gt;/);
  assert.ok(lists.innerHTML.includes(dateTime(stamp)));
  assert.ok(lists.innerHTML.includes(url));
  assert.equal(lists.innerHTML.match(/Open post/g).length, 1);
  assert.doesNotMatch(content.innerHTML + lists.innerHTML, /SECRET|<img>|<script>/);
});

test('filter covers both lists, persists across read-only refresh and resets on unlink', async t => {
  const {button, filter, lists} = await dashboard(t, snapshot, snapshot, {
    ...snapshot, accounts:snapshot.accounts.slice(0, 1), posts:[], imports:[]
  });
  filter.value = bob;
  filter.onchange();
  assert.match(lists.innerHTML, /Correction/);
  assert.match(lists.innerHTML, /Tuesday/);
  assert.doesNotMatch(lists.innerHTML, /Monday|Upper|Open post|\d+ lifts/);
  await button.onclick();
  assert.equal(filter.value, bob);
  assert.doesNotMatch(lists.innerHTML, /Monday/);
  await button.onclick();
  assert.equal(filter.value, '');
  assert.match(lists.innerHTML, /No recent Discord posts recorded/);
  assert.deepEqual(fetch.mock.calls.map(call => call.arguments), Array.from({length:3}, () => ['/api/hevy/overview', {}]));
});

test('legacy imports imply no Discord delivery and disabled bridge overrides worker state', async t => {
  const {content, lists} = await dashboard(t, {
    ...snapshot, bridge:{...snapshot.bridge, disabled:true}, tracking:false, posts:[]
  });
  assert.match(content.innerHTML, /Disabled/);
  assert.match(content.innerHTML, /Tracking unavailable/);
  assert.match(lists.innerHTML, /0 lifts/);
  assert.doesNotMatch(lists.innerHTML, /Open post|Sent|Failed/);
});

test('optional workout stats preserve recorded zeros and omit unavailable fields', async t => {
  const stats = {exercise_count:4, set_count:16, warmup_set_count:2, total_reps:125,
    duration_seconds:3750, volume_kg:5421.26, best_rpe:8.5, distance_m:1250, notes:'SECRET'};
  const {lists} = await dashboard(t, {...snapshot, imports:[
    {...snapshot.imports[0], stats},
    {...snapshot.imports[1], stats:{set_count:1, total_reps:0, volume_kg:0, duration_seconds:null}},
    {user_id:bob, title:'Imported workout', stats:null}
  ]});
  for (const label of ['4 exercises', '16 sets (2 warm-ups)', '125 reps', '1h 2m 30s', '5,421.3 kg volume',
    'Peak RPE 8.5', '1.25 km', '1 set', '0 reps', '0 kg volume', 'Imported workout']) {
    assert.ok(lists.innerHTML.includes(label), label);
  }
  assert.doesNotMatch(lists.innerHTML, /SECRET|null|undefined|NaN|0 exercises/);
});

test('only known Discord destinations are linked, and errors preserve the latest snapshot', async t => {
  const {button, status, lists} = await dashboard(t, {
    ...snapshot, posts:['javascript:alert(1)', url + '?token=SECRET', 'https://discord.com.example/channels/1/2/3']
      .map(url => ({...snapshot.posts[1], url}))
  });
  const before = lists.innerHTML;
  assert.match(before, /Sent/);
  assert.doesNotMatch(before, /href=|SECRET|Open post/);
  await button.onclick();
  assert.equal(lists.innerHTML, before);
  assert.equal(button.disabled, false);
  assert.match(status.textContent, /previous snapshot/);
  assert.doesNotMatch(status.textContent, /SECRET/);
});

test('an incomplete total is labelled external load, even at zero', async t => {
  const {lists} = await dashboard(t, {...snapshot, imports:[
    {...snapshot.imports[0], stats:{volume_kg:0, volume_source:'partial'}},
    {...snapshot.imports[1], stats:{volume_kg:1234.5, volume_source:'manual'}},
  ]});
  assert.match(lists.innerHTML, /0 kg external load/);
  assert.match(lists.innerHTML, /1,234.5 kg volume/);
  assert.doesNotMatch(lists.innerHTML, /0 kg volume/);
});
