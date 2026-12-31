import {dateTime, dialog, esc, icon, request, toast} from './ui.js';

const api = '/api/apple/phone';
const count = (n, noun) => `${n.toLocaleString()} ${noun}${n === 1 ? '' : 's'}`;

function workoutStatus(state) {
    const {linked_workouts: linked = 0, saved_routes: saved = 0, last_workout_batch: batch} = state;
    if (!state.enabled && !linked && !saved) return '';
    const missing = batch && !batch.with_routes && !batch.skipped_routes;
    return `<div>
        <strong>${count(linked, 'workout')} linked · ${count(saved, 'GPS track')} saved</strong>
        ${batch ? `<small>Last workout batch · ${dateTime(batch.at)}</small>
            <small>GPS included in ${batch.with_routes} of ${count(batch.workouts, 'workout')} · ${count(batch.saved_routes, 'track')} added or updated</small>
            ${batch.skipped_routes ? `<small class="danger">${count(batch.skipped_routes, 'GPS track')} skipped in this batch.</small>` : ''}
            ${batch.skipped_workouts ? `<small class="danger">${count(batch.skipped_workouts, 'workout')} skipped in this batch.</small>` : ''}
            ${missing ? '<small>The phone sent no GPS tracks in this batch.</small>' : ''}` : ''}
        ${state.enabled && ((linked && !saved) || batch?.skipped_routes) ? `<small>For outdoor workouts with recorded GPS, enable <b>Include GPS routes</b>, allow <b>Workout Routes</b> in Health and resend workouts from the original dates. Existing workouts can gain a track without being added twice.</small>` : ''}
    </div>`;
}

function copyField(label, value, secret = false) {
    return `<div class="phone-field">
        <label>${label}<input autocomplete="off" autocapitalize="off" spellcheck="false"
            readonly type="${secret ? 'password' : 'text'}" value="${esc(value)}"></label>
        <button type="button" data-copy aria-label="Copy ${label}">Copy</button>
    </div>`;
}

function enableCopy(root) {
    for (const button of root.querySelectorAll('[data-copy]')) button.onclick = async () => {
        const input = button.parentElement.querySelector('input');
        try {
            await navigator.clipboard.writeText(input.value);
        } catch {
            // The Clipboard API is unavailable on plain HTTP LAN addresses.
            const masked = input.type === 'password';
            input.type = 'text';
            input.focus();
            input.select();
            input.setSelectionRange(0, input.value.length);
            try {
                if (!document.execCommand('copy')) throw new Error();
            } catch {
                toast(masked ? 'Choose Show key, then select and copy the value.' : 'Select and copy the URL.');
                return;
            } finally {
                if (masked) input.type = 'password';
            }
            input.blur();
        }
        button.textContent = 'Copied';
        setTimeout(() => { button.textContent = 'Copy'; }, 2000);
    };
}

export function phonePanel(panel, state) {
    const url = state.url || new URL(state.path, location.origin).href;
    const last = state.last_sync;
    const status = last ? 'Upload received' : state.tested_at ? 'Test received' :
        state.enabled ? 'Awaiting first sync' : 'Not connected';
    panel.innerHTML = `<div class="row">
        <div class="actions"><span class="mark" style="--color:var(--accent)">${icon('heart')}</span><h2>iPhone sync</h2></div>
        <span class="tag">${status}</span></div>
        <div><strong>Actually Free Health Data</strong>
        <small>Workouts, GPS routes, heart metrics, activity, sleep and weight stay in this journal.</small></div>
        ${workoutStatus(state)}
        ${state.enabled ? `<div>
            <small>Last test · ${state.tested_at ? dateTime(state.tested_at) : 'No test yet'}</small>
            <small>Last upload · ${last ? dateTime(last.at) : 'No data yet'}</small>
            ${last ? `<small>${count(last.accepted ?? 0, 'new workout')} · ${count(last.samples ?? 0, 'new sample')} · ${(last.duplicates ?? 0) + (last.repeated_samples ?? 0)} existing</small>` : ''}
            ${state.skipped ? `<p class="danger">${state.skipped} skipped since pairing${state.skipped_routes ? ', including ' + count(state.skipped_routes, 'GPS track') : ''}. Check the source data before resending.</p>` : ''}
            <button class="link" data-status>Check connection</button>
        </div>` : ''}
        ${copyField('Webhook URL', url)}
        ${url.startsWith('http:') ? '<small>This address uses unencrypted HTTP. Use a trusted HTTPS address for automatic uploads.</small>' : ''}
        <div class="actions">
        ${state.enabled ? '<button data-connect>Replace key</button><button class="danger" data-off>Disconnect</button>' :
            '<button class="primary" data-connect>Connect iPhone</button>'}
        <button type="button" data-address>${state.url ? 'Change address' : 'Set HTTPS address'}</button></div>
        <details class="phone-guide"><summary>Set up the iPhone app</summary>
        <ol>
        <li>Enable all nine types and <b>Include GPS routes</b> in Actually Free Health Data. Allow read access in Health, including <b>Workout Routes</b>.</li>
        <li>Choose <b>Destinations → Webhook</b>. Paste the URL above and set the <b>Authorization</b> header to the full value from Connect iPhone, including <b>Bearer</b>.</li>
        <li>Under <b>Send</b> select all types. Set <b>Send history from</b> to the start of your history. Use a batch size of 50 for routes.</li>
        <li>Tap <b>Send test</b>, then <b>Save</b> and <b>Sync now</b>. Allow local network access if asked.</li>
        </ol>
        <small>Keep the app open during the first sync. For a long history, use two webhook destinations with the same URL and key. Send workouts in batches of 50 and other data in batches of 1,000. Repeats can fill in missing routes.</small>
        </details>`;
    enableCopy(panel);
    const refresh = async () => phonePanel(panel, await request(api));
    const find = selector => panel.querySelector(selector);
    find('[data-address]').onclick = () => dialog('Webhook address',
        `<label>HTTPS hostname<input name="address" autocomplete="off" autocapitalize="off"
            placeholder="sync.example.com" value="${esc(state.url ? new URL(state.url).host : '')}"></label>
        <small>Point a dedicated hostname at the upload-only server. Gym Journal adds ${esc(state.path)}. Leave this blank to use the dashboard address.</small>
        <small>Saving this address changes what you copy. Configure your tunnel separately and check the destination before sending health data.</small>`,
        async ({address}) => phonePanel(panel, await request(api, {action:'address', address})));
    if (state.enabled) {
        find('[data-status]').onclick = () => refresh().catch(e => toast(e.message));
        find('[data-off]').onclick = () => dialog('Disconnect iPhone?',
            '<p>This stops uploads immediately. Your saved workouts, routes and samples stay in the journal.</p>',
            async () => { await request(api, {action:'disconnect'}); await refresh(); }, 'Disconnect');
    }
    find('[data-connect]').onclick = () => {
        const form = dialog(state.enabled ? 'Replace upload key?' : 'Connect iPhone',
            `<p>${state.enabled ? 'This disables the old key immediately. Replace the Authorization header on your phone.' :
                'Create a private upload key for Actually Free Health Data. It can add data but cannot read your journal.'}</p>
            <small>Keep the key on your phone. You’ll see it once.</small>`,
            async () => {
                const {authorization} = await request(api, {action:state.enabled ? 'rotate' : 'create'});
                // Replace only the form, keeping the active dialog open for copying.
                const modal = form.closest('dialog');
                if (modal?.open) {
                    modal.innerHTML = `<div class="stack phone-key">
                        <div class="row"><h2 id="dialog-title">Webhook details</h2></div>
                        <p>In Actually Free Health Data choose <b>Destinations → Webhook</b>.</p>
                        ${copyField('Webhook URL', url)}
                        ${copyField('Authorization', authorization, true)}
                        <small>Copy this whole value into the <b>Authorization</b> header, including <b>Bearer</b>. It is shown only once.</small>
                        <label><input type="checkbox" data-reveal> Show key</label>
                        <p>Choose all types and your history start date. Tap <b>Send test</b>, then <b>Save</b>.</p>
                        <button type="button" class="primary" data-done>Done</button>
                    </div>`;
                    enableCopy(modal);
                    const key = modal.querySelector('input[type=password]');
                    modal.querySelector('[data-reveal]').onchange = e => {
                        key.type = e.target.checked ? 'text' : 'password';
                    };
                    modal.querySelector('[data-done]').onclick = () => modal.close();
                    modal.querySelector('button').focus();
                }
                refresh().catch(e => toast(e.message));
            }, state.enabled ? 'Replace key' : 'Create upload key');
        form.closest('dialog').addEventListener('close', () => {
            refresh().catch(e => toast(e.message));
        }, {once:true});
    };
}
