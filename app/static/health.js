import {importApple} from './apple-import.js';
import {setupAudit} from './audit.js';
import {esc, fmt, icon, request} from './ui.js';

// The server has already grouped samples into journal-local calendar days.
// Do calendar arithmetic in UTC to preserve those labels across DST changes.
const DAY = 86400000;
const keyAt = time => new Date(time).toISOString().slice(0, 10);
const dayLabel = (day, options = {day: 'numeric', month: 'short', year: 'numeric'}) =>
    new Date(day).toLocaleDateString('en-AU', {...options, timeZone: 'UTC'});
const sampleTime = iso => fmt(iso, {day: 'numeric', month: 'short', hour: 'numeric', minute: '2-digit', second: '2-digit'});
const number = (n, digits = 0) => n.toLocaleString('en-AU', {maximumFractionDigits: digits});
const present = Number.isFinite;
const stages = ['core', 'deep', 'rem', 'asleep'];
const metrics = {
    steps: ['Steps', 'steps', 'accent', 'steps'],
    active_kcal: ['Active energy', 'kcal', 'amber', 'flame'],
    exercise_minutes: ['Exercise', 'min', 'blue', 'dumbbell'],
    sleep_minutes: ['Time asleep', 'min', 'purple', 'moon'],
    heart_rate: ['Average heart rate', 'bpm', 'danger', 'heart'],
    resting_hr: ['Resting heart rate', 'bpm', 'danger', 'heart'],
    hrv_ms: ['Heart rate variability', 'ms', 'blue', 'chart'],
    weight_kg: ['Body weight', 'kg', 'accent', 'scale'],
    min_hr: ['Lowest heart rate', 'bpm', 'danger'],
    max_hr: ['Highest heart rate', 'bpm', 'danger'],
    core: ['Core', 'min', 'blue'],
    deep: ['Deep', 'min', 'purple'],
    rem: ['REM', 'min', 'accent'],
    asleep: ['Unspecified sleep', 'min', 'muted'],
    awake: ['Awake', 'min', 'amber'],
    in_bed: ['In bed', 'min', 'purple'],
    recorded_in_bed: ['In bed · recorded only', 'min', 'purple'],
};
const estimateNote = 'Estimates include time asleep and recorded awake time between sleep periods. They exclude gaps and time before falling asleep or after waking.';
const bedValue = day => present(day.in_bed) ? day.in_bed : day.estimated_in_bed;
const keys = Object.keys(metrics);
const lines = new Set(['heart_rate', 'resting_hr', 'hrv_ms', 'weight_kg', 'min_hr', 'max_hr']);
const numeral = (key, n) => number(n, key === 'weight_kg' ? 2 : key === 'hrv_ms' ? 1 : 0);
const color = key => 'var(--' + metrics[key][2] + ')';
const mark = key => `<span class="mark" style="--color:${color(key)}">${key === 'steps' ?
    '<svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M6 2c-3 0-4 6-2 10l5-1C10 8 10 2 6 2Zm-1 12c0 5 6 4 5-1Zm13-7c-4 0-4 6-3 9l5 1c2-4 1-10-2-10Zm-4 11c-1 5 5 6 5 1Z"/></svg>' :
    icon(metrics[key][3])}</span>`;

export function reading(key, value) {
    if (!present(value)) return '—';
    const unit = metrics[key][1];
    if (unit === 'min') {
        const minutes = Math.round(value);
        if (minutes >= 60) return Math.floor(minutes / 60) + 'h ' + minutes % 60 + 'm';
        if (value > 0 && !minutes) return '<1 min';
    }
    return numeral(key, value) + ' ' + unit;
}

export function trend(days, key, end, period) {
    const last = Date.parse(end);
    const start = period ? last - (period - 1) * DAY : Math.min(last, Date.parse(days[0]?.date ?? end));
    const points = [];
    let sum = 0, min = Infinity, max = -Infinity;
    for (const day of days) {
        const v = key === 'in_bed' ? bedValue(day) : key === 'recorded_in_bed' ? day.in_bed : day[key];
        if (!present(v)) continue;
        const time = Date.parse(day.date);
        if (time < start || time > last) continue;
        const point = {index: (time - start) / DAY, v};
        if (key === 'in_bed' && !present(day.in_bed)) point.estimated = true;
        points.push(point);
        sum += v;
        min = Math.min(v, min);
        max = Math.max(v, max);
    }
    return {points, start, size: (last - start) / DAY + 1, min, max,
        average: points.length ? sum / points.length : null};
}

export function chart(root, days, key, day, period) {
    const {points, start, size, min, max, average} = trend(days, key, day, period);
    const bed = key === 'in_bed' || key === 'recorded_in_bed';
    const last = bed && days.findLast(d => d.date <= day && present(d.in_bed));
    const latest = last ? 'Last recorded · ' + dayLabel(last.date) : 'No in-bed recordings through ' + dayLabel(day);
    if (!points.length) {
        root.innerHTML = bed ? `<p class="empty">No readings in this period.<small>${latest}</small>
            ${key === 'recorded_in_bed' ? '<small>Choose In bed (min) to include estimates.</small>' : ''}</p>` :
            '<p class="empty">No readings in this period. Try another date or metric.</p>';
        return;
    }
    const isLine = lines.has(key);
    const pad = Math.max(1, (max - min) * 0.15);
    const lo = isLine ? Math.max(min - pad, 0) : 0;
    const hi = isLine ? max + pad : Math.max(max * 1.08, 1);
    const y = v => (200 - 200 * (v - lo) / (hi - lo)).toFixed(2);
    const x = i => (1000 * (i + 0.5) / size).toFixed(2);
    const values = new Map(points.map(p => [p.index, p]));
    const barWidth = Math.min(66, 700 / size);
    let marks = '', dots = '', previous = -2, estimatedMarks = '', estimates = 0;
    for (const {index, v, estimated} of points) {
        const coord = x(index) + ' ' + y(v);
        if (isLine) {
            // Preserve missing days instead of drawing through them.
            marks += (index === previous + 1 ? 'L' : 'M') + coord;
            if (size < 100 || index !== previous + 1) dots += 'M' + coord + 'h.01';
        } else if (estimated) {
            estimatedMarks += 'M' + coord + 'V200';
            estimates++;
        } else {
            marks += 'M' + coord + 'V200';
            if (!v) dots += 'M' + coord + 'h.01';
        }
        previous = index;
    }
    const ticks = Math.min(size, 5);
    const dates = Array.from({length: ticks}, (_, i) => {
        const step = ticks === 1 ? 0 : Math.round((size - 1) * i / (ticks - 1));
        return dayLabel(start + step * DAY, size > 365 ? {month: 'short', year: '2-digit'} : {day: 'numeric', month: 'short'});
    });
    const {length} = points;
    root.style.setProperty('--series', color(key));
    root.innerHTML = `<div class="row health-summary">
        <div><strong data-value></strong><small data-stamp></small></div>
        <div><b>${esc(reading(key, average))}</b><small>Average · ${number(length)} ${length === 1 ? 'day' : 'days'}</small>
            ${bed ? `<div class="health-bed-key"><small>${number(length - estimates)} recorded</small>
                ${key === 'in_bed' ? `<small class="is-estimate">${number(estimates)} estimated</small>` : ''}</div>` : ''}</div>
    </div>
    <div class="health-plot">
        ${[0, 1, 2, 3, 4].map(i => `<div class="health-tick" style="top:${25 * i}%"><span>${number(hi - (hi - lo) * i / 4, hi - lo < 4 ? 2 : hi - lo < 12 ? 1 : 0)}</span></div>`).join('')}
        <svg viewBox="0 0 1000 200" preserveAspectRatio="none" aria-hidden="true" stroke="currentColor" fill="none">
            <path d="${marks}" stroke-linejoin="round" ${isLine ? 'stroke-width="2.4" vector-effect="non-scaling-stroke"' :
                `stroke-width="${barWidth}" opacity=".83"`}/>
            ${estimates ? `<path class="health-bed-estimate" d="${estimatedMarks}" stroke-width="${barWidth}"/>` : ''}
            <path d="${dots}" stroke-width="5" vector-effect="non-scaling-stroke" stroke-linecap="round"/>
        </svg>
        <span class="health-guide"></span>
        <input type="range" aria-label="Inspect ${metrics[key][0]}" min="0" max="${size - 1}" step="1" value="${size - 1}">
        <div class="health-axis">${dates.map(d => `<span>${d}</span>`).join('')}</div>
    </div>
    ${bed ? `<small class="health-bed-note">${latest}${estimates ? '. ' + estimateNote : ''}</small>` : ''}`;
    const slider = root.querySelector('input');
    const guide = root.querySelector('.health-guide');
    function show(index) {
        const point = values.get(index), v = point?.v;
        const source = bed && point ? (point.estimated ? ' · Estimated' : ' · Recorded') : '';
        const stamp = dayLabel(start + index * DAY) + source;
        const label = present(v) ? reading(key, v) : 'No reading';
        slider.value = index;
        slider.setAttribute('aria-valuetext', stamp + ', ' + label);
        const value = root.querySelector('[data-value]');
        value.textContent = label;
        value.classList.toggle('is-estimate', !!point?.estimated);
        root.querySelector('[data-stamp]').textContent = stamp;
        guide.style.left = x(index) / 10 + '%';
        guide.classList.toggle('has-reading', present(v));
        guide.classList.toggle('is-estimate', !!point?.estimated);
        if (present(v)) guide.style.setProperty('--pos', y(v) / 2 + '%');
    }
    slider.oninput = () => show(slider.valueAsNumber);
    slider.onpointermove = e => {
        if (e.pointerType !== 'mouse' || e.buttons) return;
        const box = slider.getBoundingClientRect();
        show(Math.max(0, Math.min(size - 1, Math.floor(size * (e.clientX - box.left) / box.width))));
    };
    slider.onpointerleave = () => { if (!slider.matches(':focus-visible')) show(size - 1); };
    show(size - 1);
}

function metricCard(day, key, recent) {
    const raw = day[key];
    const high = Math.max(1, ...recent.filter(present));
    const value = key === 'sleep_minutes' ? esc(reading(key, raw)) :
        (present(raw) ? numeral(key, raw) + ` <span class="unit">${key === 'steps' ? '' : metrics[key][1]}</span>` : '—');
    return `<button class="panel health-card" style="--series:${color(key)}" data-metric="${key}">
        <span class="metric-title">${mark(key)}${metrics[key][0]}</span>
        <span class="stat">${value}</span>
        <span class="health-spark" aria-hidden="true" title="Last 7 days">${recent.map(v =>
            `<i style="height:${present(v) ? Math.max(5, v / high * 100) : 0}%"></i>`).join('')}</span>
    </button>`;
}

function heartAndBody(day) {
    const [low, high] = [day.min_hr, day.max_hr];
    const range = present(low) && present(high) ? `${number(low)}–${number(high)} bpm` :
        present(low) ? 'Low ' + reading('min_hr', low) : present(high) ? 'High ' + reading('max_hr', high) : '';
    return `<div class="row"><h2>Heart &amp; body</h2><a href="/weight" class="link">Weight ${icon('chevron')}</a></div>
        ${keys.slice(4, 8).map(key => `<button class="list-item" data-metric="${key}">
            ${mark(key)}<span>${metrics[key][0]}${key === 'heart_rate' && range ? `<small>Range · ${range}</small>` : ''}</span>
            <b>${esc(reading(key, day[key]))}</b></button>`).join('')}`;
}

// Use hundredths of a minute (the precision of the daily summary) so that
// an exact 30-minute difference is never rounded outside the threshold.
export function bedAgreement(days, reference = 'journal') {
    const errors = [];
    let shorter = 0, total = 0, baseline = 0;
    for (const day of days) {
        const pair = day.bed_comparison;
        const recorded = reference === 'journal' ? day.in_bed : pair?.[reference];
        if (!present(recorded) || !present(day.sleep_minutes) || !present(pair?.estimate)) continue;
        const diff = Math.round(100 * (pair.estimate - recorded));
        errors.push(Math.abs(diff));
        total += diff;
        shorter += recorded < day.sleep_minutes;
        baseline += Math.abs(Math.round(100 * (day.sleep_minutes - recorded)));
    }
    const n = errors.length;
    if (!n) return null;
    errors.sort((a, b) => a - b);
    const within = minutes => errors.filter(v => v <= 100 * minutes).length;
    return {n, shorter, bias: total / n / 100, asleepOnly: baseline / 100 / n,
        mean: errors.reduce((sum, v) => sum + v, 0) / n / 100,
        median: (errors[Math.floor((n - 1) / 2)] + errors[Math.floor(n / 2)]) / 200,
        p90: errors[Math.ceil(n * .9) - 1] / 100, within15: within(15),
        within30: within(30), within60: within(60)};
}

export function comparisonMarkup(days, through) {
    const pairs = days.filter(d => d.date <= through && present(d.in_bed) &&
        present(d.bed_comparison?.estimate) && present(d.sleep_minutes));
    const all = bedAgreement(pairs);
    if (!all) return '<p class="muted">No dates have both sleep and an In bed recording in this period.</p>';
    const mins = v => number(v, 1) + ' min';
    const bias = v => Math.abs(v) < .05 ? 'Even' : mins(Math.abs(v)) + (v > 0 ? ' longer' : ' shorter');
    const pct = (n, d) => number(n / d * 100, 1) + '%';
    const years = new Map();
    const both = [];
    let watchCount = 0, sameAsSleep = 0;
    for (const d of pairs) {
        const year = d.date.slice(0, 4);
        if (!years.has(year)) years.set(year, []);
        years.get(year).push(d);
        if (present(d.bed_comparison.watch)) {
            watchCount++;
            if (d.bed_comparison.watch === d.sleep_minutes) sameAsSleep++;
            if (present(d.bed_comparison.phone)) both.push(d);
        }
    }
    function row(name, s) {
        return `<tr><th scope="row">${esc(name)}</th><td>${number(s.n)}</td><td>${mins(s.median)}</td>
            <td>${mins(s.mean)}</td><td>${bias(s.bias)}</td><td>${pct(s.within30, s.n)}</td></tr>`;
    }
    const table = (title, rows) => `<div class="scroll"><table aria-label="${title}">
        <thead><tr><th>${title}</th><th>Nights</th><th>Median gap</th><th>Mean gap</th>
        <th>Average estimate</th><th>Within 30 min</th></tr></thead><tbody>${rows}</tbody></table></div>`;
    const metric = (label, value) => `<div><small>${label}</small><strong>${value}</strong></div>`;
    return `<small>${number(all.n)} matched ${all.n === 1 ? 'night' : 'nights'} · ${dayLabel(pairs[0].date)} – ${dayLabel(pairs.at(-1).date)}</small>
        <div class="bed-metrics">
            ${metric('Median gap', mins(all.median))}
            ${metric('Mean gap', mins(all.mean))}
            ${metric('90% within', mins(all.p90))}
            ${metric('Average estimate', bias(all.bias))}
        </div>
        <div class="bed-rates">${[15, 30, 60].map(m => {
            const n = all['within' + m];
            return `<div><span>Within ${m} min</span><progress aria-label="Within ${m} minutes" max="${all.n}" value="${n}"></progress>
                <b>${pct(n, all.n)}</b><small>${number(n)} of ${number(all.n)}</small></div>`;
        }).join('')}</div>
        <small>Each estimate uses sleep and recorded awake intervals with the original In bed value held out.
        Gaps measure the difference in either direction. Using time asleep alone gives a mean gap of ${mins(all.asleepOnly)}.</small>
        ${all.shorter ? `<small>On ${number(all.shorter)} ${all.shorter === 1 ? 'night' : 'nights'}, recorded time in bed was shorter than time asleep. The recording itself can be incomplete.</small>` : ''}
        ${table('Year', Array.from(years, ([year, group]) => row(year, bedAgreement(group))).reverse().join(''))}
        ${both.length ? `<h3>Same nights, different devices</h3>
            <small>The journal counts overlapping recordings once. This comparison uses only nights with both devices, checking the same estimate against each one.</small>
            ${table('Recording', row('Apple Watch', bedAgreement(both, 'watch')) + row('iPhone', bedAgreement(both, 'phone')))}` : ''}
        ${sameAsSleep ? `<small>On ${number(sameAsSleep)} of ${number(watchCount)} matched Watch ${watchCount === 1 ? 'night' : 'nights'}, recorded time in bed exactly equalled time asleep. A close match can reflect the same underlying sleep data.</small>` : ''}`;
}

function setupComparison(panel, days) {
    const paired = days.filter(d => d.bed_comparison);
    if (!paired.length) return;
    panel.hidden = false;
    const end = panel.querySelector('input');
    const report = panel.querySelector('[data-bed-report]');
    end.min = paired[0].date;
    end.max = end.value = paired.at(-1).date;
    const draw = () => {
        if (!panel.open) return;
        if (!end.value) end.value = end.max;
        if (!end.validity.valid) {
            report.textContent = 'Choose a date between ' + dayLabel(end.min) + ' and ' + dayLabel(end.max) + '.';
            return;
        }
        report.innerHTML = comparisonMarkup(paired, end.value);
    };
    end.onchange = panel.ontoggle = draw;
    panel.querySelector('button').onclick = () => { end.value = end.max; draw(); };
}

export function sleepPanel(day) {
    const total = stages.reduce((sum, key) => sum + (day[key] ?? 0), 0);
    const ranges = [...stages, 'awake'];
    const bed = bedValue(day);
    const estimated = present(bed) && !present(day.in_bed);
    return `<div class="row"><div class="actions">${mark('sleep_minutes')}<h2>Sleep</h2></div>
        <small>Wake date · ${dayLabel(day.date)}</small></div>
        <div class="health-sleep-body"><div><small>Time asleep</small><div class="stat">${esc(reading('sleep_minutes', day.sleep_minutes))}</div></div>
        <div>${total ? `<div class="health-bar" aria-hidden="true">${stages.filter(key => day[key] > 0).map(key =>
            `<span style="background:${color(key)};width:${100 * day[key] / total}%"></span>`).join('')}</div>` :
            '<small>No sleep stages recorded for this date.</small>'}
        <div class="health-stages">${ranges.map(key => `<div><small>${stages.includes(key) ? `<i style="background:${color(key)}"></i>` : ''}${key === 'asleep' ? 'Unspecified' : metrics[key][0]}</small>
        <b>${esc(reading(key, day[key]))}</b></div>`).join('')}
        <div><small>In bed</small><b>${esc(reading('in_bed', bed))}</b>
            ${estimated ? '<small class="is-estimate">Estimated</small>' : present(bed) ? '<small>Recorded</small>' : ''}
        </div></div>
        </div></div>
        ${estimated ? `<small class="health-bed-note">${estimateNote}</small>` : ''}`;
}

function pager(page, pages, label) {
    if (pages <= 1) return '';
    return `<div class="actions">
        <button data-page="${page - 1}" aria-label="Newer ${label}" ${page <= 1 ? 'disabled' : ''}>Newer</button>
        <small>${page} / ${pages}</small>
        <button data-page="${page + 1}" aria-label="Older ${label}" ${page >= pages ? 'disabled' : ''}>Older</button>
    </div>`;
}

export function sampleTable({items, page, pages, total}) {
    return `<div class="row"><small>${number(total)} ${total === 1 ? 'sample' : 'samples'} from all sources</small>
        ${pager(page, pages, 'samples')}</div>
        <div class="scroll health-sample-table"><table aria-label="Recorded health samples">
            <thead><tr><th>Start</th><th>Measurement</th><th>Value</th><th>Source</th><th>End</th></tr></thead>
            <tbody>${items.map(row => `<tr><td>${esc(sampleTime(row.start))}</td><td>${esc(row.type)}</td>
                <td>${number(row.value, 3)} ${esc(row.unit === 'count' ? 'steps' : row.unit)}</td>
                <td>${esc(row.source || '—')}</td><td>${esc(sampleTime(row.end))}</td></tr>`).join('')}</tbody>
        </table></div>`;
}

// Keep raw samples out of the ordinary dashboard response. A pending request
// for a previous day or page must never replace the current selection.
export function sampleLoader(panel) {
    let latest = 0;
    return async function load(date, page = 1) {
        const id = ++latest;
        panel.innerHTML = '<small role="status">Loading samples…</small>';
        try {
            const result = await request(`/api/health/day?date=${encodeURIComponent(date)}&page=${page}`);
            if (id !== latest) return;
            panel.innerHTML = sampleTable(result);
            for (const btn of panel.querySelectorAll('[data-page]')) {
                btn.onclick = () => load(date, Number(btn.dataset.page));
            }
        } catch {
            if (id !== latest) return;
            panel.innerHTML = '<div class="row"><p role="alert">Couldn’t load samples.</p><button>Retry</button></div>';
            panel.querySelector('button').onclick = () => load(date, page);
        }
    };
}

// Compare the three regularly sampled streams. A calendar break or a day
// without both comparison signals can indicate time away from the Watch.
// Never assume a missing reading was zero, or that a break proves data loss.
const regular = ['active_kcal', 'heart_rate', 'steps'];
export function coverageGaps(days) {
    const gaps = [];
    for (const key of regular) {
        if (!days.some(day => present(day[key]))) continue;
        const other = regular.filter(k => k !== key);
        let run;
        for (const day of days) {
            if (present(day[key]) || !other.every(k => present(day[k]))) {
                run = null;
                continue;
            }
            if (!run || Date.parse(day.date) - Date.parse(run.last) !== DAY) {
                run = {key, first: day.date, length: 0};
            }
            run.last = day.date;
            if (++run.length === 7) gaps.push(run);
        }
    }
    return gaps.sort((a, b) => b.length - a.length);
}

function showGaps(inventory, days, inspect) {
    const gaps = coverageGaps(days);
    if (!gaps.length) return;
    const name = key => key === 'heart_rate' ? 'Heart rate' : metrics[key][0];
    inventory.querySelector('[data-gap-count]').textContent =
        ` · ${gaps.length} ${gaps.length === 1 ? 'gap' : 'gaps'} to check`;
    const panel = inventory.querySelector('[data-gaps]');
    panel.innerHTML = gaps.map(({key, first, last, length}, i) => `
        <div class="row health-gap">
            <div><strong>${name(key)} · ${number(length)} days without readings</strong>
                <small>${dayLabel(first)} – ${dayLabel(last)} · ${regular.filter(k => k !== key).map(name).join(' and ').toLowerCase()} recorded every day</small>
            </div>
            <button data-gap="${i}">View first day</button>
        </div>`).join('') + '<small>Check these dates in Apple Health. If readings are there, use Sync now in Actually Free Health Data and reload this page.</small>';
    for (const btn of panel.querySelectorAll('button')) btn.onclick = () => inspect(gaps[btn.dataset.gap]);
}

export function coverageTable(report) {
    const date = value => value ? dayLabel(value) : '—';
    return `<div class="scroll"><table aria-label="Stored iPhone data">
        <thead><tr><th>Type</th><th>Records</th><th>First</th><th>Latest</th></tr></thead>
        <tbody>${report.series.map(row => `<tr><td>${esc(row.label)}</td><td>${number(row.count)}</td>
            <td>${date(row.first)}</td><td>${date(row.last)}</td></tr>`).join('')}</tbody>
    </table></div>
    <p>${number(report.samples)} health samples · ${number(report.workout_ids)} workout IDs · ${number(report.routes)} GPS tracks</p>
    <small>Dates use each record’s start time. Counts cover saved records across all imports. Steps and sleep count samples. One workout can have multiple IDs. Your phone’s log counts individual sends, including retries.</small>`;
}

export async function renderHealth(view, data) {
    view.innerHTML = `<div class="row"><div><h1>Health</h1><small data-count></small></div>
        <div class="actions"><a class="button primary" href="/settings#iphone">${icon('settings')} iPhone sync</a>
            <button data-import>${icon('upload')} Import JSON</button></div></div>
        <details class="panel health-coverage">
            <summary><span>Import coverage</span><span data-gap-count aria-live="polite"></span></summary>
            <div data-gaps></div><div data-coverage></div>
            <div class="health-audit">
                <div class="row"><div><h3>Journal check</h3><small>Find gaps and possible duplicates across your history.</small></div>
                    <button data-run-audit>Check history</button></div>
                <div data-audit-result></div>
            </div>
        </details>
        <div class="stack health-page"><div class="panel empty" role="status">Opening daily readings…
            <small>The first calculation after a restart can take a minute or two for large histories.</small></div></div>`;
    view.querySelector('[data-import]').onclick = () => importApple();
    const inventory = view.querySelector('.health-coverage');
    setupAudit(view);
    inventory.ontoggle = async () => {
        if (!inventory.open) return;
        const box = inventory.querySelector('[data-coverage]');
        box.innerHTML = '<small role="status">Counting stored records…</small>';
        try {
            box.innerHTML = coverageTable(await request('/api/health/coverage'));
        } catch {
            box.innerHTML = '<small role="alert">Could not count records. Reopen this panel to retry.</small>';
        }
    };
    const root = view.querySelector('.health-page');
    const {days, samples} = await request('/api/health');
    if (!view.contains(root)) return;
    if (!days.length) {
        root.innerHTML = `<section class="panel empty health-empty">
            ${mark('heart_rate')}<h2>No health readings yet</h2>
            <p>Connect Actually Free Health Data to send activity, heart rate, weight and sleep to this journal automatically.</p>
            <a class="button primary" href="/settings#iphone">${data.phone?.enabled ? 'Check connection' : 'Set up iPhone sync'}</a>
            <a class="link" href="/training">View workouts ${icon('chevron')}</a></section>`;
        return;
    }
    view.querySelector('[data-count]').textContent =
        `${number(samples)} ${samples === 1 ? 'sample' : 'samples'} · ${number(days.length)} ${days.length === 1 ? 'day' : 'days'}`;
    const first = days[0].date, last = days.at(-1).date;
    const byDate = new Map(days.map(row => [row.date, row]));
    let selected = last, period = 30;
    let metric = keys.find(key => present(days.at(-1)[key])) || 'steps';
    root.innerHTML = `<div class="row health-nav">
            <div><h2 data-day aria-live="polite"></h2><small data-note></small></div>
            <div class="actions"><button data-prev aria-label="Previous recorded day">${icon('chevron')}</button>
                <input type="date" aria-label="Journal date" min="${first}" max="${last}">
                <button data-next aria-label="Next recorded day">${icon('chevron')}</button>
                <button data-latest>Latest</button></div></div>
        <div class="health-cards"></div>
        <div class="health-grid">
            <section class="panel health-trend">
                <div class="row"><select aria-label="Trend metric">${keys.map(key =>
                    `<option value="${key}">${metrics[key][0]}${stages.includes(key) && key !== 'asleep' ? ' sleep' : ''} (${metrics[key][1]})</option>`).join('')}</select>
                <div class="period" role="group" aria-label="Trend period ending on selected date">
                    ${[7, 30, 90, 0].map(n => `<button data-period="${n}">${n ? n + 'D' : 'All'}</button>`).join('')}
                </div></div>
                <div data-chart></div>
            </section>
            <section class="panel health-vitals"></section>
        </div>
        <section class="panel health-sleep"></section>
        <details class="panel health-bed-review" hidden>
            <summary>Compare In bed estimates with recordings</summary>
            <div class="actions"><label>Through <input type="date" aria-label="Compare through"></label>
                <button type="button">All matched dates</button></div>
            <div data-bed-report aria-live="polite"></div>
        </details>
        <details class="panel health-samples"><summary></summary>
            <p class="muted">All original readings are shown here. Daily summaries count exact repeats from one source once. For overlapping steps, exercise and active energy, the daily total favours Apple Watch, then iPhone, then other sources. Heart rate uses the sample average. Weight uses the last reading.</p>
            <div data-rows></div></details>
        <section class="panel health-history"></section>`;
    const find = selector => root.querySelector(selector);
    const date = find('.health-nav input'), select = find('select'), details = find('.health-samples');
    setupComparison(find('.health-bed-review'), days);
    const load = sampleLoader(find('[data-rows]'));
    const pageSize = 10;
    const history = days.slice().reverse();

    function drawHistory(page) {
        const start = (page - 1) * pageSize;
        const rows = history.slice(start, start + pageSize);
        const panel = find('.health-history');
        panel.innerHTML = `<div class="row"><h2>Daily history</h2>${pager(page, Math.ceil(days.length / pageSize), 'days')}</div>
            <div class="scroll"><table aria-label="Daily health history">
                <thead><tr><th>Date</th><th>Steps</th><th>Active energy</th><th>Exercise</th>
                <th>Time asleep</th><th>Avg HR</th><th>Resting HR</th><th>HRV</th><th>Weight</th></tr></thead>
                <tbody>${rows.map(day => `<tr><td><button class="link" data-date="${day.date}" aria-current="${selected === day.date ? 'date' : 'false'}">${dayLabel(day.date)}</button></td>
                    <td>${present(day.steps) ? number(day.steps) : '—'}</td>
                    ${keys.slice(1, 8).map(key => `<td>${esc(reading(key, day[key]))}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
        for (const button of panel.querySelectorAll('[data-page]')) button.onclick = () => drawHistory(Number(button.dataset.page));
        for (const button of panel.querySelectorAll('[data-date]')) button.onclick = () => {
            display(button.dataset.date);
            date.focus({preventScroll: true});
            find('.health-nav').scrollIntoView({block: 'start'});
        };
    }

    function drawTrend() {
        select.value = metric;
        for (const btn of root.querySelectorAll('[data-metric]')) btn.setAttribute('aria-pressed', String(btn.dataset.metric === metric));
        for (const btn of root.querySelectorAll('[data-period]')) btn.setAttribute('aria-pressed', String(Number(btn.dataset.period) === period));
        chart(find('[data-chart]'), days, metric, selected, period);
    }

    function display(key) {
        selected = date.value = key;
        const day = byDate.get(key) || {date: key};
        const previous = days.findLast(d => d.date < key), next = days.find(d => d.date > key);
        find('[data-day]').textContent = dayLabel(key, {weekday: 'long', day: 'numeric', month: 'long', year: 'numeric'});
        find('[data-note]').textContent = byDate.has(key) ? 'iPhone · ' + data.timezone : 'No readings on this date';
        find('[data-prev]').disabled = !previous;
        find('[data-prev]').onclick = () => display(previous.date);
        find('[data-next]').disabled = !next;
        find('[data-next]').onclick = () => display(next.date);
        find('[data-latest]').disabled = key === last;
        find('.health-cards').innerHTML = keys.slice(0, 4).map(k => metricCard(day, k,
            Array.from({length: 7}, (_, i) => byDate.get(keyAt(Date.parse(key) - (6 - i) * DAY))?.[k]))).join('');
        find('.health-vitals').innerHTML = heartAndBody(day);
        find('.health-sleep').innerHTML = sleepPanel(day);
        details.hidden = !byDate.has(key);
        details.querySelector('summary').textContent = 'View original samples · ' + dayLabel(key);
        if (details.open && !details.hidden) load(key);
        for (const btn of root.querySelectorAll('[data-metric]')) btn.onclick = () => {
            metric = btn.dataset.metric;
            drawTrend();
            const chart = find('.health-trend');
            if (chart.getBoundingClientRect().bottom < 0) chart.scrollIntoView({block: 'nearest'});
        };
        drawTrend();
        drawHistory(1 + Math.floor(Math.max(0, history.findIndex(d => d.date <= key)) / pageSize));
    }

    details.ontoggle = () => { if (details.open && !details.hidden) load(selected); };
    date.onchange = () => {
        if (date.value && date.validity.valid) display(date.value);
        else date.value = selected;
    };
    find('[data-latest]').onclick = () => display(last);
    select.onchange = () => { metric = select.value; drawTrend(); };
    for (const btn of root.querySelectorAll('[data-period]')) btn.onclick = () => {
        period = Number(btn.dataset.period);
        drawTrend();
    };
    display(last);
    showGaps(inventory, days, ({key, first}) => {
        metric = key;
        display(first);
        date.focus({preventScroll: true});
        find('.health-nav').scrollIntoView({block: 'start'});
    });
}
