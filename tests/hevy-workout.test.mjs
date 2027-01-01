import assert from 'node:assert/strict';
import test from 'node:test';
import {configure} from '../app/static/ui.js';
import {hevyWorkoutMarkup, showHevyWorkout} from '../app/static/hevy-workout.js';

const workout = {
    detail_key:'opaque/key', title:'Press day', started_at:'2026-03-20T13:55:15Z',
    source:'hevy', duration_s:1790, description:'First <day> & more',
    exercises:[
        {title:'Bench <press>', superset_id:0, notes:'<img src=x>\n"slow"', rest_seconds:65,
            sets:[{type:'warmup', weight_kg:22.5, reps:10}, {type:'normal', weight_kg:50, reps:8, rpe:8.5},
                {type:'failure', weight_kg:50, reps:8}, {type:'dropset', weight_kg:35, reps:10}]},
        {title:'Dips', superset_id:0, kind:'bodyweight_weighted', sets:[{weight_kg:5, reps:10}]},
        {title:'Chins', superset_id:1, kind:'bodyweight_assisted', sets:[{weight_kg:15, reps:10}]},
    ],
};

test('shows every set in order, notes, supersets and separate iPhone measurements', () => {
    configure('Australia/Adelaide');
    const markup = hevyWorkoutMarkup(workout, {started_at:'2026-03-20T13:55:19Z', duration_s:1800,
        active_kcal:184.3, avg_heart_rate:102, max_heart_rate:152});
    assert.match(markup, /Hevy.*21 Mar 2026.*:25:15.*29m 50s/);
    assert.match(markup, /iPhone.*:25:19.*30m.*184.3 kcal.*102 bpm average.*152 bpm max/);
    assert.match(markup, /Sets<\/dt><dd>6/);
    assert.match(markup, /Reps<\/dt><dd>56/);
    assert.match(markup, /Volume<\/dt><dd>1,425 kg/);
    assert.match(markup, /Volume excludes assistance/);
    assert.match(markup, /Warm-up.*22.5 kg.*50 kg.*8.5.*Failure.*50 kg.*Drop set.*35 kg/s);
    assert.match(markup, /Dips.*Added weight.*5 kg.*Chins.*Assistance.*15 kg/s);
    assert.equal(markup.match(/Superset 1/g).length, 2);
    assert.doesNotMatch(markup, /Superset 2|<img|<press>|<day>/);
    assert.match(markup, /&lt;day&gt; &amp; more.*Bench &lt;press&gt;.*Rest 1m 5s.*&lt;img src=x&gt;\n&quot;slow&quot;/s);
});

test('preserves recorded zeroes and displays timed, distance and custom sets without inferring weights', () => {
    const markup = hevyWorkoutMarkup({...workout, exercises:[
        {title:'Run', kind:'steps_duration', sets:[{duration_seconds:0, custom_metric:0, distance_meters:0},
            {duration_seconds:90, custom_metric:143, distance_meters:212.5}]},
        {title:'Stairs', kind:'floors_duration', sets:[{custom_metric:5}]},
        {title:'Unknown', sets:[{type:'<script>'}]},
        {title:'Stretch', sets:[]},
    ]});
    assert.match(markup, /Time.*Distance.*Steps.*0s.*0 m.*1m 30s.*212.5 m.*143.*Floors.*5/s);
    assert.match(markup, /&lt;script&gt;.*No measurements.*No sets recorded/s);
    assert.doesNotMatch(markup, / kg|<script>|Weight|Bodyweight|undefined|NaN|null|iPhone/);
    const partial = hevyWorkoutMarkup({...workout, exercises:[
        {title:'DB row', sets:[{weight_kg:12, reps:0, rpe:0}, {weight_kg:0, reps:null}]},
    ]});
    assert.match(partial, /12 kg<\/td><td>0<\/td><td>0<\/td>.*0 kg<\/td><td>—<\/td><td>—/s);
});

test('limited history names the source and explains missing details', () => {
    assert.match(hevyWorkoutMarkup({...workout, source:'linked'}), /saved lifts only/);
    assert.match(hevyWorkoutMarkup({...workout, source:'legacy'}), /match the start time only/);
    for (const source of ['hevy', 'missing']) {
        const markup = hevyWorkoutMarkup({...workout, source, exercises:[]});
        assert.match(markup, source === 'hevy' ? /No exercises/ : /No set details/);
        assert.doesNotMatch(markup, /hw-stats|<table/);
    }
});

test('requests one workout at a time and ignores results after close, including a later error', async t => {
    const dialogs = [], queue = [];
    const trigger = {isConnected:true, focus:t.mock.fn()};
    const original = globalThis.document;
    t.after(() => { if (original) globalThis.document = original; else delete globalThis.document; });
    globalThis.document = {
        body:{append(modal) { dialogs.push(modal); }},
        querySelector:() => dialogs.find(d => d.open),
        createElement:() => ({
            setAttribute(){}, showModal(){this.open = true;}, remove(){},
            close(){ this.open = false; this.onclose(); },
            elements:{button:{}, h2:{}, '.hw-body':{}},
            querySelector(key){ return this.elements[key]; },
        }),
    };
    t.mock.method(globalThis, 'fetch', () => new Promise(resolve => queue.push(resolve)));
    const first = showHevyWorkout(workout, null, trigger);
    assert.deepEqual(fetch.mock.calls[0].arguments, ['/api/hevy/workouts/opaque%2Fkey', {}]);
    dialogs[0].elements.button.onclick();
    assert.equal(trigger.focus.mock.callCount(), 1);
    const second = showHevyWorkout(workout, null, trigger);
    queue[1](Response.json(workout));
    await second;
    assert.match(dialogs[1].elements['.hw-body'].innerHTML, /Bench &lt;press&gt;/);
    dialogs[1].close();
    queue[0](Response.json(workout));
    await first;
    assert.equal(dialogs[0].elements['.hw-body'].innerHTML, undefined);
    const third = showHevyWorkout(workout, null, trigger);
    queue[2](Response.json({error:'private failure'}, {status:404}));
    await third;
    assert.match(dialogs[2].elements['.hw-body'].innerHTML, /role="alert"/);
    assert.doesNotMatch(dialogs[2].elements['.hw-body'].innerHTML, /private failure/);
    dialogs[2].close();
});
