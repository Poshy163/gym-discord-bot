import test from 'node:test';
import assert from 'node:assert/strict';
import {linkedWorkouts, workoutHistory} from '../app/static/fitness.js';
import {configure, duration} from '../app/static/ui.js';

test('workout search supports local ISO days, devices and source filters together', () => {
    configure('Australia/Adelaide');
    const controls = {};
    const panel = {querySelector:key => controls[key] ??= {value:'', setAttribute(){}}};
    linkedWorkouts(panel, {
        apple:[{started_at:'2026-02-11T14:00:00Z', activity:'Jog', source_name:'Watch'}],
        cardio:[{logged_at:'2026-02-11T03:00:00Z', activity:'Cycling', segments:[], minutes:10}],
        hevy:{workouts:[]}, strava:{workouts:[]}, workout_groups:[{apple:0}, {cardio:0}],
    });
    const search = query => {
        controls.input.value = query;
        controls.input.oninput();
        return controls['[data-results]'].innerHTML;
    };
    assert.match(search('2026-02-12'), /Jog/);
    assert.doesNotMatch(search('2026-02-11'), /Jog/);
    assert.match(search('12 Feb 2026'), /Jog/);
    assert.match(search(' WATCH '), /Jog/);
    controls['.workout-filter select'].value = 'cardio';
    assert.match(search('watch'), /No workouts match/);
    assert.match(search(''), /Cycling/);
});

test('show short workouts in seconds and do not round partial minutes away', () => {
    assert.equal(duration(null), '—');
    assert.equal(duration(0), '0s');
    assert.equal(duration(8), '8s');
    assert.equal(duration(60), '1m');
    assert.equal(duration(3600), '1h');
    assert.equal(duration(3623), '1h 23s');
    assert.equal(duration(3691), '1h 1m 31s');
});

test('open the correct Hevy row after filtering and show both sides of a possible overlap', () => {
    configure('Australia/Adelaide');
    const controls = {};
    const panel = {querySelector:key => controls[key] ??= {value:'', setAttribute(){}}};
    const stamp = '2026-02-11T05:00:00Z';
    const hevy = {title:'Push <A>', detail_key:'stable', started_at:stamp, set_count:4, lifts_linked:0};
    linkedWorkouts(panel, {
        apple:[{started_at:stamp, activity:'Strength'}, {started_at:stamp, activity:'Run'}],
        hevy:{workouts:[{...hevy, title:'Other day'}, hevy]}, strava:{workouts:[]}, cardio:[],
        workout_groups:[{hevy:0, apple:1}, {apple:0}, {hevy:1}],
        hevy_review:[{hevy:1, apple:0}],
    });
    const results = () => controls['[data-results]'].innerHTML;
    assert.match(results(), /data-do="hevy" data-index="0"\s+data-apple="1"/);
    assert.doesNotMatch(results(), /Push <A>|0 lifts/);
    controls.input.value = 'other';
    controls['[data-review]'].onclick();
    assert.equal(controls.input.value, '');
    assert.equal(controls['[data-total]'].textContent, '2 workouts');
    assert.doesNotMatch(results(), /Other day|data-apple=/);
    assert.equal(results().match(/Possible overlap/g)?.length, 2);
    assert.match(results(), /data-do="hevy" data-index="1"/);
    assert.match(results(), /Push &lt;A&gt; · View exercises and sets/);
    assert.match(results(), /4 sets/);
    controls['[data-review]'].onclick();
    assert.equal(controls['[data-total]'].textContent, '3 workouts');
});

test('a paired workout keeps phone metrics and the Hevy lift count under either filter', () => {
    configure('Australia/Adelaide');
    const controls = {};
    const panel = {querySelector:key => controls[key] ??= {value:'', setAttribute(){}}};
    linkedWorkouts(panel, {
        apple:[{activity:'Strength', source_name:'Hevy', started_at:'2026-02-11T05:00:04Z',
            duration_s:1800, active_kcal:180, avg_heart_rate:108, max_heart_rate:138}],
        hevy:{workouts:[{title:'Press', started_at:'2026-02-11T05:00:00Z', lifts_linked:8, duration_s:1769},
            {title:'Squat', started_at:'2026-02-09T05:00:00Z', lifts_linked:3, duration_s:1299}]},
        strava:{workouts:[]}, cardio:[], workout_groups:[{apple:0, hevy:0}, {hevy:1}],
    });
    const results = () => controls['[data-results]'].innerHTML;
    assert.match(results(), /21m 39s/);
    controls.input.value = 'Press';
    for (const filter of ['apple', 'hevy', 'matched']) {
        controls['.workout-filter select'].value = filter;
        controls.input.oninput();
        const html = results();
        assert.equal(html.match(/<li class="workout">/g)?.length, 1);
        for (const label of ['Press', '8 lifts', 'iPhone · Hevy', '30m', '180 kcal', '108 bpm', 'Max 138 bpm']) {
            assert.ok(html.includes(label), label);
        }
        assert.doesNotMatch(html, /29m 29s|Squat/);
    }
});

test('history retains original metrics, source labels and editable cardio indices', () => {
    const data = {
        apple: [
            {activity:'Running', source_name:'Watch', started_at:'2025-05-01T12:00:00Z', distance_m:5040},
            {activity:'Strength', source_name:'Hevy', started_at:'2025-05-02T12:00:00Z'},
        ],
        hevy:{workouts:[{title:'Upper body', lifts_linked:5}]},
        strava:{workouts:[{title:'Park run', activity:'Run', distance_m:0}]},
        cardio:[{activity:'Bike', logged_at:'2025-05-01T05:00:00Z'}, {activity:'Run'}],
        workout_groups:[{apple:0, strava:0, cardio:1}, {apple:1, hevy:0}, {cardio:0}],
    };
    const history = workoutHistory(data);
    assert.deepEqual(history.map(w => w.name), ['Upper body','Park run','Bike']);
    assert.deepEqual(history[0].details, ['Strength','5 lifts']);
    assert.equal(history[0].source, 'iPhone · Hevy');
    assert.equal(history[1].source, 'iPhone · Strava · Cardio log');
    assert.deepEqual(history[1].details, ['Running','Watch']);
    assert.equal(history[1].apple.distance_m, 5040);
    assert.equal(history[1].cardio, data.cardio[1]);
    assert.equal(history[1].ref.cardio, 1);
    assert.equal(history[2].ref.cardio, 0);
});

test('legacy same-time sets are distinguished from linked sets, zero and unknown counts', () => {
    const rows = [{lifts_linked:null, same_time_lifts:3}, {lifts_linked:null}, {lifts_linked:0}];
    const history = workoutHistory({
        hevy:{workouts:rows}, apple:[], strava:{workouts:[]}, cardio:[],
        workout_groups:rows.map((_, hevy) => ({hevy})),
    });
    assert.deepEqual(history.map(w => w.details[0]), ['3 lifts at this time', 'Lift count unavailable', '0 lifts']);
});
