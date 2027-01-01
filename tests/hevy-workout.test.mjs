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
    const markup = hevyWorkoutMarkup({...workout, volume_kg:1852.5}, {started_at:'2026-03-20T13:55:19Z', duration_s:1800,
        active_kcal:184.3, avg_heart_rate:102, max_heart_rate:152});
    assert.match(markup, /Hevy.*21 Mar 2026.*:25:15.*29m 50s/);
    assert.match(markup, /iPhone.*:25:19.*30m.*184.3 kcal.*102 bpm average.*152 bpm max/);
    assert.match(markup, /Sets<\/dt><dd>6/);
    assert.match(markup, /Reps<\/dt><dd>56/);
    assert.match(markup, /Volume<\/dt><dd>1,852.5 kg/);
    assert.doesNotMatch(markup, /Volume excludes assistance/);
    assert.match(markup, /Warm-up.*22.5 kg.*50 kg.*8.5.*Failure.*50 kg.*Drop set.*35 kg/s);
    assert.match(markup, /Dips.*Added weight.*5 kg.*Chins.*Assistance.*15 kg/s);
    assert.equal(markup.match(/Superset 1/g).length, 2);
    assert.doesNotMatch(markup, /Superset 2|<img|<press>|<day>/);
    assert.match(markup, /&lt;day&gt; &amp; more.*Bench &lt;press&gt;.*Rest 1m 5s.*&lt;img src=x&gt;\n&quot;slow&quot;/s);
});

test('shows server volume including zero, never reconstructs it from incomplete or assisted sets', () => {
    for (const [volume_kg, expected] of [[0, '0 kg'], [1360, '1,360 kg'], [1360.26, '1,360.3 kg'],
        [null, '—'], [undefined, '—'], [NaN, '—'], ['<b>5</b>', '—']]) {
        const markup = hevyWorkoutMarkup({...workout, volume_kg});
        assert.ok(markup.includes(`Volume</dt><dd>${expected}</dd>`));
        assert.doesNotMatch(markup, /1,425 kg|1,575 kg|<b>5<\/b>/);
    }
    for (const source of ['linked', 'legacy']) {
        const markup = hevyWorkoutMarkup({...workout, source, volume_kg:null});
        assert.match(markup, /Volume<\/dt><dd>—<\/dd>/);
    }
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

test('only complete versioned sessions offer local corrections and identify the volume source', () => {
    const editable = {...workout, volume_kg:825.3, volume_version:'PRIVATE_VERSION'};
    const partial = hevyWorkoutMarkup({...editable, volume_source:'partial'});
    assert.match(partial, /External load<\/dt><dd>825.3 kg/);
    assert.match(partial, /omits the bodyweight/);
    assert.match(partial, /<details.*Correct volume in this dashboard.*Discord posts stay unchanged/s);
    assert.match(partial, /Total volume \(kg\).*min="0" max="999999999.9" step="0.1".*required.*value=""/s);
    assert.doesNotMatch(partial, /PRIVATE_VERSION|data-reset/);
    const manual = hevyWorkoutMarkup({...editable, volume_source:'manual'});
    assert.match(manual, /Volume corrected in this dashboard.*value="825.3".*data-reset>Reset/s);
    assert.match(hevyWorkoutMarkup({...editable, volume_source:'note'}), /Hevy workout note/);
    const estimate = hevyWorkoutMarkup({...editable, volume_source:'scale', weight_kg:'PRIVATE'});
    assert.match(estimate, /Estimated volume<\/dt><dd>825.3 kg/);
    assert.match(estimate, /latest Home Assistant weigh-in before this workout/);
    assert.doesNotMatch(estimate, /PRIVATE|External load|Hevy workout note|corrected in/);
    assert.doesNotMatch(manual, /Estimated volume|Home Assistant/);
    const comparison = hevyWorkoutMarkup({...editable, volume_source:'manual', scale_estimate_kg:1048.7});
    assert.match(comparison, /Volume<\/dt><dd>825.3 kg.*scale estimate is 1,048.7 kg.*value="825.3"/s);
    assert.doesNotMatch(hevyWorkoutMarkup({...editable, volume_source:'note', scale_estimate_kg:1048.7}),
        /scale estimate|1,048.7/);
    for (const candidate of [workout, {...editable, volume_version:''}, {...editable, source:'linked'},
        {...editable, source:'legacy'}, {...editable, source:'missing'}]) {
        assert.doesNotMatch(hevyWorkoutMarkup(candidate), /<form|<input/);
    }
});

test('saves zero, guards repeat submissions, resets with the latest version and handles stale data', async t => {
    const pending = [];
    t.mock.method(globalThis, 'fetch', () => new Promise(resolve => pending.push(resolve)));
    const original = globalThis.document;
    t.after(() => { if (original) globalThis.document = original; else delete globalThis.document; });
    const input = {valueAsNumber:0, focus:t.mock.fn()}, error = {}, reset = {}, status = {}, panel = {};
    const form = {
        elements:[input, reset], valid:true, reportValidity(){ return this.valid; },
        querySelector:key => ({input, '[data-reset]':reset, '[role=alert]':error})[key],
    };
    const modal = {
        setAttribute(){}, showModal(){ this.open = true; },
        querySelector:key => ({button:{}, h2:{}, '.hw-body':panel, '.hw-message':status,
            '.hw-volume form':form, '.hw-volume summary':{focus(){}}})[key],
    };
    globalThis.document = {body:{append(){}}, createElement:() => modal};
    const open = showHevyWorkout(workout);
    const partial = {...workout, volume_source:'partial', volume_kg:10, volume_version:'abc'};
    pending.shift()(Response.json(partial));
    await open;
    const submit = () => form.onsubmit({preventDefault(){}});
    form.valid = false;
    submit();
    assert.equal(pending.length, 0);
    form.valid = true;
    const saving = submit();
    submit();
    assert.equal(pending.length, 1);
    const [url, options] = fetch.mock.calls[1].arguments;
    assert.equal(url, '/api/hevy/workouts/opaque%2Fkey/volume');
    assert.equal(options.method, 'POST');
    assert.deepEqual(JSON.parse(options.body), {volume_kg:0, volume_version:'abc'});
    // A successful save replaces the form and all of its controls.
    input.disabled = reset.disabled = false;
    pending.shift()(Response.json({...workout, volume_source:'manual', volume_kg:0, volume_version:'def'}));
    await saving;
    assert.match(status.textContent, /saved in this dashboard/);
    assert.match(panel.innerHTML, /Volume<\/dt><dd>0 kg/);
    const resetting = reset.onclick();
    assert.deepEqual(JSON.parse(fetch.mock.calls[2].arguments[1].body), {volume_kg:null, volume_version:'def'});
    input.disabled = reset.disabled = false;
    pending.shift()(Response.json(partial));
    await resetting;
    assert.match(status.textContent, /reset in this dashboard/);
    assert.match(panel.innerHTML, /External load/);
    const stale = submit();
    pending.shift()(Response.json({error:'PRIVATE'}, {status:409}));
    await stale;
    assert.match(error.textContent, /Reopen this workout/);
    assert.doesNotMatch(error.textContent, /PRIVATE/);
    assert.equal(input.disabled, false);
    const closing = submit();
    modal.open = false;
    pending.shift()(Response.json({...workout, volume_kg:8}));
    await closing;
    assert.match(panel.innerHTML, /External load/);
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
