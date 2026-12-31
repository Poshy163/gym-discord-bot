import {esc, request} from './ui.js';

const number = n => n.toLocaleString('en-AU');
const fmt = new Intl.DateTimeFormat('en-AU', {day:'numeric', month:'short', year:'numeric', timeZone:'UTC'});
const day = value => fmt.format(new Date(value));
const range = (a, b) => a === b ? day(a) : day(a) + ' – ' + day(b);

function items(label, entries) {
    return entries.length ? `<details><summary>${esc(label)}</summary>
        <ul tabindex="0">${entries.map(entry => `<li>${esc(entry)}</li>`).join('')}</ul></details>` : '';
}

function gaps(label, periods) {
    return items(label, periods.map(([a, b, n]) => range(a, b) + (n > 1 ? ` · ${number(n)} days` : '')));
}

export function auditMarkup(report) {
    const {series, logs, skipped, duplicate_ids: ids, asleep_gaps: nights} = report;
    const repeats = series.reduce((n, r) => n + r.same, 0);
    return `<div class="audit-result">
        <p role="status"><b>${number(report.samples)} samples checked</b> · ${number(ids)} repeated IDs · ${number(repeats)} exact matches from the same source</p>
        <small>Matches share the same time, measurement and value or sleep stage. Exact repeats from one source count once in daily summaries. Original readings stay available.</small>
        ${skipped ? `<p class="audit-warning">The webhook skipped ${number(skipped)} ${skipped === 1 ? 'record' : 'records'} since pairing. This check covers saved data only.</p>` : ''}
        <div class="scroll"><table aria-label="Health history checks">
            <thead><tr><th>Type</th><th>Days recorded</th><th>Days absent</th><th>Same source</th><th>Other sources</th></tr></thead>
            <tbody>${series.map(r => `<tr><td>${esc(r.label)}</td><td>${number(r.days)}</td>
                <td>${r.missing == null || !r.days ? '—' : number(r.missing)}</td><td>${number(r.same)}</td><td>${number(r.cross)}</td></tr>`).join('')}</tbody>
        </table></div>
        <small>Days absent are dates between the first and last readings for each type. Some metrics only appear when measured. Sleep includes time in bed and uses the journal’s morning date.</small>
        ${report.asleep_days ? `<p>Time asleep · ${number(report.asleep_days)} days recorded · ${number(nights.reduce((n, g) => n + g[2], 0))} absent between ${day(report.asleep_first)} and ${day(report.asleep_last)}</p>` : ''}
        <div class="audit-dates">${gaps('Time asleep · dates without sleep duration', nights)}
            ${series.map(r => gaps(r.label + ' · dates without readings', r.gaps) +
                items(r.label + ' · same-source matches', r.repeats.map(([d, n]) => day(d) + ' · ' + number(n)))).join('')}
        </div>
        <h3>Training and other logs</h3>
        <small>These entries have no daily schedule. Review possible overlaps before deciding whether they represent the same event.</small>
        ${logs.map(r => `<section class="audit-log"><strong>${esc(r.label)} · ${number(r.count)}</strong>
            <small>${esc(r.detail)}</small>${items(`Review ${number(r.review.length)} ${r.review.length === 1 ? 'item' : 'items'}`, r.review)}</section>`).join('')}
    </div>`;
}

export function setupAudit(panel) {
    const button = panel.querySelector('[data-run-audit]');
    const result = panel.querySelector('[data-audit-result]');
    button.onclick = async () => {
        button.disabled = true;
        result.innerHTML = '<small role="status">Checking all saved records…</small>';
        try {
            result.innerHTML = auditMarkup(await request('/api/health/audit'));
            button.textContent = 'Check again';
        } catch {
            result.innerHTML = '<small role="alert">Could not complete the check. Please try again.</small>';
        } finally {
            button.disabled = false;
        }
    };
}
