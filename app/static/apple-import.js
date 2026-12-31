import {dialog, reload, request, toast} from './ui.js';

const SCHEMA = 'open-health-export/v1';
const MAX_BYTES = 14 * 1024 * 1024; // Leave headroom below the journal's 16 MiB limit.
const REQUEST_LIMIT = 16 * 1024 * 1024;
const encoder = new TextEncoder();
const bytes = value => encoder.encode(JSON.stringify(value)).length;
const envelope = () => ({schema: SCHEMA, workouts: [], metrics: [], sleep: [], deleted: []});
const envelopeBytes = bytes(envelope());
const count = (n, what) => n.toLocaleString() + ' ' + what + (n === 1 ? '' : 's');

// The export may contain one data type or all of them. File metadata and
// deletion notices have no part in a journal import.
async function readFile(file) {
    let data;
    try {
        data = JSON.parse(await file.text());
    } catch {
        throw new Error('Could not read JSON. Choose a file saved by Actually Free Health Data.');
    }
    if (data?.schema !== SCHEMA || 'test' in data) {
        throw new Error('Choose a JSON export from Actually Free Health Data.');
    }
    const {workouts = [], metrics = [], sleep = []} = data;
    if (![workouts, metrics, sleep].every(Array.isArray) || metrics.some(series =>
        typeof series?.name !== 'string' || typeof series.units !== 'string' || !Array.isArray(series.data))) {
        throw new Error('Check the workouts, metrics and sleep arrays in this export.');
    }
    return {workouts, metrics, sleep};
}

function preview({workouts, metrics, sleep}) {
    let routes = 0, skippedRoutes = 0;
    for (const row of workouts) {
        if (!Array.isArray(row?.route) || !row.route.length) continue;
        if (workoutRecord(row).item.route) routes++;
        else skippedRoutes++;
    }
    return {
        workouts: workouts.length,
        routes, skippedRoutes,
        metrics: metrics.reduce((n, series) => n + series.data.length, 0),
        sleep: sleep.length,
    };
}

// Pass only documented scalar fields through to the server for validation.
function fields(record, names) {
    const out = {};
    for (const name of names) {
        const value = record?.[name];
        if (value !== undefined && (value === null || typeof value !== 'object')) out[name] = value;
    }
    return out;
}

// A route is indivisible. Keep its workout and report the omission before
// upload if the route cannot fit on its own in a single request.
function workoutRecord(row) {
    const item = fields(row, ['id', 'type', 'start', 'end', 'durationMin', 'activeKcal',
                              'distanceKm', 'avgHr', 'maxHr', 'source']);
    if (Array.isArray(row?.route) && row.route.length && row.route.length <= 100_000) {
        item.route = row.route.map(point => fields(point, ['t', 'lat', 'lon', 'alt']));
        const cost = bytes(item) + 1;
        if (cost + envelopeBytes < REQUEST_LIMIT) return {kind: 'workouts', item, cost};
        delete item.route;
    }
    return {kind: 'workouts', item};
}

function* records({workouts, metrics, sleep}) {
    for (const row of workouts) yield workoutRecord(row);
    for (const series of metrics) {
        for (const row of series.data) {
            yield {kind: 'metrics', series, item: fields(row, ['id', 'date', 'end', 'qty', 'source'])};
        }
    }
    for (const row of sleep) {
        yield {kind: 'sleep', item: fields(row, ['id', 'start', 'end', 'stage', 'source'])};
    }
}

// Keep workouts intact and split metric series at sample boundaries. Budget
// a comma per item and per series, including the first in each array.
function* batches(data) {
    let batch = envelope(), size = envelopeBytes, total = 0, points = 0, previous;
    for (const {kind, item, series, cost = bytes(item) + 1} of records(data)) {
        const n = item.route?.length || 0;
        const header = series && series !== previous && {name: series.name, units: series.units, data: []};
        const extra = header ? bytes(header) + 1 : 0;
        if (total && (total >= 5000 || batch.workouts.length >= 100 || points + n > 500_000 ||
                      (header && batch.metrics.length >= 100) || size + cost + extra > MAX_BYTES)) {
            yield batch;
            batch = envelope();
            size = envelopeBytes;
            total = points = 0;
            previous = null;
        }
        if (series) {
            if (series !== previous) {
                const group = header || {name: series.name, units: series.units, data: []};
                batch.metrics.push(group);
                size += bytes(group) + 1;
                previous = series;
            }
            batch.metrics.at(-1).data.push(item);
        } else {
            batch[kind].push(item);
        }
        size += cost;
        if (size >= REQUEST_LIMIT) throw new Error('A single record exceeds the 16 MiB upload limit.');
        total++;
        points += n;
    }
    if (total) yield batch;
}

// A preview retains counts only. Reopen each selected File for import and
// wait for the previous batch to be saved before preparing another.
export function createReader() {
    let pending;
    return async message => {
        if (message.preview) return {summary: preview(await readFile(message.preview))};
        if (message.import) pending = batches(await readFile(message.import));
        const {value, done} = pending.next();
        if (done) pending = null;
        return {batch: value};
    };
}

// Reuse this module as a worker to keep large exports off the UI thread.
if (typeof WorkerGlobalScope !== 'undefined' && self instanceof WorkerGlobalScope) {
    const read = createReader();
    self.onmessage = async ({data}) => {
        try {
            self.postMessage(await read(data));
        } catch (err) {
            self.postMessage({error: err.message});
        }
    };
}

function localReader() {
    const worker = new Worker(import.meta.url, {type: 'module'});
    let rejectPending, failed;
    worker.onmessageerror = worker.onerror = () => {
        failed = new Error('Could not read the export on this device. Reopen the importer to retry.');
        rejectPending?.(failed);
    };
    function read(message) {
        return new Promise((resolve, reject) => {
            if (failed) return reject(failed);
            rejectPending = reject;
            worker.onmessage = ({data}) => data.error ? reject(new Error(data.error)) : resolve(data);
            worker.postMessage(message);
        });
    }
    return {read, stop() {
        worker.terminate();
        rejectPending?.(new Error('Import cancelled.'));
    }};
}

function add(totals, result) {
    for (const key in totals) totals[key] += result[key] || 0;
}

export function results(totals) {
    return [
        count(totals.accepted, 'new workout'),
        count(totals.routes, 'GPS route') + ' added',
        totals.skippedRoutes && count(totals.skippedRoutes, 'oversized route') + ' skipped',
        count(totals.samples, 'new sample'),
        totals.duplicates && count(totals.duplicates, 'existing workout'),
        totals.repeated_samples && count(totals.repeated_samples, 'existing sample'),
        totals.rejected && count(totals.rejected, 'rejected workout'),
        totals.rejected_routes && count(totals.rejected_routes, 'rejected route'),
        totals.rejected_samples && count(totals.rejected_samples, 'rejected sample'),
    ].filter(Boolean).join(' · ');
}

export function importApple() {
    const form = dialog('Import health data', `
        <p>In <b>Actually Free Health Data</b>, choose <b>Export now</b> and save as JSON.
        You can also select several JSON files from the app’s Files folder.</p>
        <label>Health data files (.json)
            <input type="file" accept=".json,application/json" multiple required>
        </label>
        <div class="apple-preview" hidden></div>
        <small>Files open on this device. Importing saves workouts, GPS routes, measurements and sleep to this journal.
        Repeats can add missing routes. Deletions are ignored.</small>
        <a class="link" href="/settings#iphone">Sync from iPhone</a>
        <p role="status" class="muted"></p>`, save, 'Import JSON');
    const find = selector => form.querySelector(selector);
    const input = find('input[type=file]'), submit = find('[type=submit]');
    const box = find('.apple-preview'), status = find('[role=status]'), error = find('[role=alert]');
    const modal = form.closest('dialog');
    let reader, files = [], skippedRoutes = 0;
    submit.disabled = true;
    modal.addEventListener('close', () => {
        reader?.stop();
        reader = null;
    }, {once: true});

    input.onchange = async () => {
        reader?.stop();
        reader = null;
        files = [];
        submit.disabled = error.hidden = box.hidden = true;
        status.textContent = '';
        const selected = [...input.files];
        if (!selected.length) return;
        const totals = {workouts: 0, routes: 0, skippedRoutes: 0, metrics: 0, sleep: 0};
        const failures = [];
        try {
            reader = localReader();
        } catch {
            error.hidden = false;
            error.textContent = 'Try a browser that supports local file processing.';
            return;
        }
        const current = reader;
        for (const [i, file] of selected.entries()) {
            status.textContent = `Reading file ${i + 1} of ${selected.length} on this device…`;
            try {
                const {summary} = await current.read({preview: file});
                if (current !== reader) return;
                if (summary.workouts || summary.metrics || summary.sleep) files.push(file);
                add(totals, summary);
            } catch (err) {
                if (current !== reader) return;
                failures.push(file.name + ' — ' + err.message);
            }
        }
        skippedRoutes = totals.skippedRoutes;
        if (failures.length || skippedRoutes) {
            error.hidden = false;
            error.textContent = [
                skippedRoutes && 'Skipping ' + count(skippedRoutes, 'GPS route') +
                    ' over the 100,000-point or 16 MiB limit. The workouts will still import.',
                failures.length && 'Skipped ' + count(failures.length, 'file') + '. ' + failures.slice(0, 3).join(' '),
            ].filter(Boolean).join(' ');
        }
        status.textContent = files.length ? count(files.length, 'file') + ' ready to import' : 'No records to import.';
        if (!files.length) return;
        box.hidden = submit.disabled = false;
        box.textContent = [count(totals.workouts, 'workout'), count(totals.routes, 'GPS route'),
            count(totals.metrics, 'measurement'), count(totals.sleep, 'sleep record')].join(' · ');
    };

    async function save() {
        const totals = {accepted: 0, duplicates: 0, rejected: 0, routes: 0, rejected_routes: 0,
                        samples: 0, repeated_samples: 0, rejected_samples: 0};
        const controls = form.querySelectorAll('input, [data-close]');
        controls.forEach(control => control.disabled = true);
        find('a').hidden = true;
        modal.oncancel = event => event.preventDefault();
        let index = 0;
        try {
            for (; index < files.length; index++) {
                let part = 1;
                const file = files[index];
                let {batch} = await reader.read({import: file});
                while (batch) {
                    status.textContent = `Saving file ${index + 1} of ${files.length} · Batch ${part++}`;
                    add(totals, await request('/api/apple/import', batch));
                    ({batch} = await reader.read({next: true}));
                }
            }
        } catch (err) {
            status.textContent = results(totals) + '. You can retry safely.';
            throw new Error(files[index].name + ' — ' + err.message);
        } finally {
            modal.oncancel = null;
            controls.forEach(control => control.disabled = false);
            find('a').hidden = false;
        }
        await reload();
        toast(results({...totals, skippedRoutes}));
    }
}
