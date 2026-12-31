import {dateTime, dialog, esc, reload, request, toast} from './ui.js';

const second = iso => Math.floor(Date.parse(iso) / 1000);
const key = row => second(row.started_at) + '/' + second(row.ended_at);
const countLabel = n => n.toLocaleString() + (n === 1 ? ' workout' : ' workouts');

// Match the server's second-resolution identity so repeats are excluded
// before selection, even when an older import used a different activity name.
export function preview(workouts, saved) {
    const seen = new Set(saved.map(key));
    const rows = [];
    for (const row of workouts) {
        const id = key(row);
        if (seen.has(id)) continue;
        rows.push(row);
        seen.add(id);
    }
    return rows.sort((a, b) => second(b.started_at) - second(a.started_at));
}

export function importApple(saved) {
    const form = dialog('Import Apple Health', `
        <p data-guide>On your iPhone, open Health, tap your profile picture and choose <b>Export All Health Data</b>. Save the ZIP to Files.</p>
        <label>Health export (.zip or .xml)
            <input type="file" accept=".zip,.xml,application/zip,application/xml,text/xml" required>
        </label>
        <small>Your browser reads the file locally. Only selected workout summaries go to this journal.</small>
        <p role="status" class="muted"></p>
        <div class="apple-preview" hidden>
            <div class="row"><label><input type="checkbox" data-all>Select all</label>
            <span class="tag" data-count></span></div>
            <div data-list></div>
            <div class="row" data-pages><button type="button" data-back>Newer</button>
                <small data-page></small><button type="button" data-next>Older</button></div>
        </div>`, save, 'Import selected');
    const find = selector => form.querySelector(selector);
    const file = find('input[type=file]'), submit = find('[type=submit]');
    const box = find('.apple-preview'), status = find('[role=status]'), error = find('[role=alert]');
    const list = find('[data-list]'), all = find('[data-all]'), modal = form.closest('dialog');
    let worker, rows = [], chosen = new Set(), page = 0;
    const size = 6;
    submit.disabled = true;
    function stop() {
        worker?.terminate();
        worker = null;
    }
    modal.addEventListener('close', stop, {once:true});

    function update() {
        all.checked = chosen.size === rows.length;
        all.indeterminate = chosen.size > 0 && !all.checked;
        find('[data-count]').textContent = chosen.size.toLocaleString() + ' selected';
        submit.disabled = !chosen.size;
    }
    function render() {
        list.scrollTop = 0;
        list.innerHTML = rows.slice(page*size, (page+1)*size).map(row => {
            const duration = Math.round(row.duration_s / 60) + ' min';
            const distance = row.distance_m ? ' · ' + (row.distance_m/1000).toFixed(2) + ' km' : '';
            return `<label class="list-item"><input type="checkbox" ${chosen.has(row) ? 'checked' : ''}>
                <span><b>${esc(row.activity)}</b> · ${duration}${distance}
                <small>${esc(dateTime(row.started_at))}${row.source_name ? ' · ' + esc(row.source_name) : ''}</small></span></label>`;
        }).join('');
        list.querySelectorAll('input').forEach((input, i) => {
            const row = rows[page*size + i];
            input.onchange = () => {
                if (input.checked) chosen.add(row);
                else chosen.delete(row);
                update();
            };
        });
        find('[data-pages]').hidden = rows.length <= size;
        find('[data-page]').textContent = `Page ${page+1} of ${Math.ceil(rows.length/size)}`;
        find('[data-back]').disabled = !page;
        find('[data-next]').disabled = (page+1)*size >= rows.length;
        update();
    }
    all.onchange = () => { chosen = new Set(all.checked ? rows : []); render(); };
    find('[data-back]').onclick = () => { page--; render(); };
    find('[data-next]').onclick = () => { page++; render(); };

    function fail(message) {
        stop();
        find('[data-guide]').hidden = false;
        status.textContent = '';
        error.hidden = false;
        error.textContent = message;
    }
    file.onchange = () => {
        stop();
        rows = [];
        chosen.clear();
        box.hidden = submit.disabled = error.hidden = true;
        find('[data-guide]').hidden = false;
        status.textContent = '';
        if (!file.files.length) return;
        status.textContent = 'Reading workouts on this device…';
        try {
            const reader = new Worker(new URL('./apple-worker.js', import.meta.url), {type:'module'});
            worker = reader;
            reader.onerror = () => {
                if (reader === worker) fail('Could not open the local reader. Refresh and try again.');
            };
            reader.onmessage = ({data}) => {
                if (reader !== worker) return;
                if (data.error) return fail(data.error);
                if (!data.result) {
                    status.textContent = `Read ${Math.round(data.bytes/1048576)} MB · ${countLabel(data.count)} found`;
                    return;
                }
                stop();
                const {workouts, skipped} = data.result;
                rows = preview(workouts, saved);
                const duplicates = workouts.length - rows.length;
                status.textContent = [
                    rows.length ? countLabel(rows.length) + ' ready to review' : 'No new workouts found',
                    duplicates ? duplicates + ' already saved or repeated' : '',
                    skipped ? skipped + ' unreadable' : '',
                ].filter(Boolean).join(' · ');
                if (!rows.length) return;
                chosen = new Set(rows);
                page = 0;
                find('[data-guide]').hidden = true;
                box.hidden = false;
                render();
            };
            reader.postMessage(file.files[0]);
        } catch {
            fail('Try a browser that supports local file processing.');
        }
    };

    async function save() {
        const selected = [...chosen];
        const controls = form.querySelectorAll('input, button:not([type=submit])');
        const enabled = [...controls].filter(c => !c.disabled);
        enabled.forEach(c => c.disabled = true);
        modal.oncancel = event => event.preventDefault();
        error.hidden = true;
        let accepted = 0, duplicates = 0, rejected = 0;
        try {
            for (let i = 0; i < selected.length; i += 100) {
                status.textContent = `Saving workouts · ${i} of ${selected.length}`;
                const result = await request('/api/apple/import', {workouts: selected.slice(i, i+100)});
                accepted += result.accepted;
                duplicates += result.duplicates;
                rejected += result.rejected;
            }
        } catch (err) {
            status.textContent = `${countLabel(accepted)} saved. You can retry safely.`;
            throw err;
        } finally {
            modal.oncancel = null;
            enabled.forEach(c => c.disabled = false);
        }
        await reload();
        document.getElementById('apple-workouts')?.scrollIntoView({block:'start'});
        toast([countLabel(accepted) + ' imported', duplicates ? duplicates + ' duplicates' : '',
               rejected ? rejected + ' invalid' : ''].filter(Boolean).join(' · '));
    }
}
