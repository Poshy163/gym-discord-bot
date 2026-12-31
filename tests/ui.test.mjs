import assert from 'node:assert/strict';
import test from 'node:test';
import {configure, date, dateTime, localInput} from '../app/static/ui.js';

test('journal dates and form inputs follow timezone changes and daylight saving', () => {
    const summer = '2026-01-10T13:30:00Z';
    const winter = '2026-06-10T14:30:00Z';
    configure('Australia/Adelaide');
    assert.equal(localInput(summer), '2026-01-11T00:00');
    assert.equal(localInput(winter), '2026-06-11T00:00');
    assert.equal(date(summer), '11 Jan 2026');
    configure('UTC');
    assert.equal(date(summer), '10 Jan 2026');
    assert.equal(localInput(summer), '2026-01-10T13:30');
    assert.equal(localInput(0), '1970-01-01T00:00');
    assert.equal(date(0), '1 Jan 1970');
    assert.equal(dateTime(null), '—');
    assert.equal(dateTime('invalid'), '—');
});

function mockPage(t, pathname) {
    const view = {setAttribute(name, value) { this[name] = value; }};
    const controls = {
        '#view':view, '#refresh':{}, '#theme':{}, '#next':{}, '#prev':{},
        '#status':{classList:{toggle(){}}}, '#chart':{clientWidth:520, clientHeight:240, querySelector(){}},
        [`nav a[href="${pathname}"]`]:{textContent:pathname, setAttribute(){}},
    };
    const document = {
        documentElement:{dataset:{}}, querySelector:key => controls[key] ??= {}, querySelectorAll:() => [],
    };
    const deny = () => { throw new Error('Storage disabled'); };
    for (const [key, value] of Object.entries({
        document, location:{pathname}, localStorage:{getItem:deny, setItem:deny},
        FormData:class { *[Symbol.iterator]() {} },
        matchMedia:() => ({matches:false}), ResizeObserver:class { observe(){} disconnect(){} },
    })) {
        const original = Object.getOwnPropertyDescriptor(globalThis, key);
        Object.defineProperty(globalThis, key, {configurable:true, value});
        t.after(() => original ? Object.defineProperty(globalThis, key, original) : delete globalThis[key]);
    }
    const requests = [];
    t.mock.method(globalThis, 'fetch', () => new Promise(resolve => requests.push(resolve)));
    return {document, controls, requests, view};
}

test('blocked storage allows startup and an older request cannot replace the latest weight history', async t => {
    const {document, controls, requests, view} = mockPage(t, '/weight');
    await import('../app/static/app.js?weight');
    controls['#theme'].onclick();
    assert.equal(document.documentElement.dataset.theme, 'light');
    const refresh = controls['#refresh'].onclick();
    const weights = Array.from({length:17}, (_, id) => ({
        id:id + 1, recorded_at:new Date(Date.UTC(2026, 1, id + 1)).toISOString(), weight_kg:80 + id,
    }));
    requests[1](Response.json({timezone:'UTC', name:'Tester', scale:{}, weights, metrics:[]}));
    await refresh;
    requests[0](Response.json({profiles:[]}));
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(view['aria-busy'], 'false');
    const visible = () => [...view.innerHTML.matchAll(/data-edit="(\d+)"/g)].map(m => Number(m[1]));
    assert.deepEqual(visible(), [17,16,15,14,13,12,11,10,9,8,7,6,5,4,3]);
    controls['#next'].onclick();
    assert.deepEqual(visible(), [2,1]);
    controls['#prev'].onclick();
    assert.equal(visible()[0], 17);
});

test('settings allow decimal weight limits and keep sensor choices scoped to the selected server', async t => {
    const {document, controls, requests} = mockPage(t, '/settings');
    const edit = {dataset:{setting:'MAX_WEIGHT_KG'}};
    document.querySelectorAll = key => key === '[data-setting]' ? [edit] : [];
    const form = {elements:{entity:{value:''}, url:{}, token:{}}, querySelector:document.querySelector,
        querySelectorAll:() => []};
    controls['#dialog'] = {showModal(){}, querySelector:() => form};
    controls['#iphone'] = form;
    controls['#sensors'] = {replaceChildren(){this.innerHTML = '';}};
    controls['#sensor-list'] = {querySelectorAll:() => [], replaceChildren(){this.innerHTML = '';}};
    await import('../app/static/app.js?settings');
    requests[0](Response.json({timezone:'UTC', name:'Tester', scale:{}, hevy:{}, phone:{url:'https://example.org'}}));
    await new Promise(resolve => setImmediate(resolve));
    requests[1](Response.json({worker:{state:'stopped'}, pending:[], groups:[{items:[
        {key:'MAX_WEIGHT_KG', group:'core', kind:'float', value:'85.5', editable:true},
    ]}]}));
    await new Promise(resolve => setImmediate(resolve));
    await edit.onclick();
    assert.match(controls['#dialog'].innerHTML, /value="85.5" type="number"[^>]+step="any"/);
    await controls['#connect'].onclick();
    const discover = controls['#discover'];
    const pending = discover.onclick({currentTarget:discover});
    const sensors = ['sensor.one', 'sensor.two'].map(entity => ({entity, name:'Scale <a>'}));
    requests[2](Response.json({sensors}));
    await pending;
    assert.match(controls['#sensor-list'].innerHTML, /Scale &lt;a&gt;.*sensor.one.*sensor.two/s);
    assert.match(controls['#sensors'].innerHTML, /value="sensor.two"/);
    const outdated = discover.onclick({currentTarget:discover});
    form.elements.url.oninput();
    requests[3](Response.json({sensors:sensors.slice(0, 1)}));
    await outdated;
    assert.equal(controls['#sensors'].innerHTML, '');
    assert.equal(form.elements.entity.value, '');
});
