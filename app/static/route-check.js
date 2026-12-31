import {dateTime, duration, esc, fmt, request} from './ui.js';
import {distanceMetres} from './track.js';

const metres = m => m >= 1000 ? (m / 1000).toFixed(2) + ' km' : m.toFixed(m < 20 ? 1 : 0) + ' m';
const clock = t => fmt(t, {hour:'numeric', minute:'2-digit', second:'2-digit'});
const seconds = (a, b) => (Date.parse(b) - Date.parse(a)) / 1000;

// Keep the watch distance and the recorded path independent. Missing fixes
// cannot be reconstructed from a timer or the distance between two endpoints.
export function inspectRecording(track, workout) {
    const {points, total, gaps, omitted} = track;
    const reference = workout.distance_m;
    const delta = Number.isFinite(reference) && reference > 0 ? total - reference : null;
    const percent = delta == null ? null : 100 * delta / reference;
    const mismatch = Math.abs(percent) > 10;
    const delay = seconds(workout.started_at, points[0].t);
    const early = seconds(points.at(-1).t, workout.ended_at);
    const elapsed = workout.elapsed_s ?? seconds(workout.started_at, workout.ended_at);
    const paused = workout.duration_s > 0 ? elapsed - workout.duration_s : null;
    const walking = /walk/i.test(workout.activity);
    let idle = 0, slow = 0, shortBreak = false, left = 0;
    const breaks = [], fast = [];
    for (let i = 1; i < points.length; i++) {
        const p = points[i], a = points[i - 1];
        const dt = seconds(a.t, p.t);
        if (dt >= 90) idle += dt;
        if (p.gap) {
            if (!(dt >= 90)) shortBreak = true;
            if (breaks.length < 10) breaks.push({i, from:a.t, to:p.t, dt, apart:distanceMetres(a,p)});
        }
        if (p.gap || dt >= 90 || !(dt >= 0)) {
            left = i;
            continue;
        }
        if (!walking) continue;
        if (dt > 0 && p.d - a.d <= .7 * dt) slow += p.d - a.d;
        // Look for sustained movement above 14.4 km/h in walks. Use
        // displacement in a rolling time window to suppress jitter.
        while (left < i && seconds(points[left].t, p.t) > 10) left++;
        const window = seconds(points[left].t, p.t);
        if (window < 8 || distanceMetres(points[left], p) <= 4 * window) continue;
        const last = fast.at(-1);
        if (last && last.end >= left) last.end = i;
        else fast.push({start:left, end:i});
    }
    const stretches = fast.map(({start, end}) => ({
        start, end, from:points[start].t, to:points[end].t,
        dt:seconds(points[start].t,points[end].t), length:points[end].d - points[start].d
    })).filter(s => s.dt >= 20 && s.length >= 200);
    const likelyPause = !!(gaps && !shortBreak && paused > 0 && Math.abs(idle - paused) <= Math.max(10, paused * .05));
    const flagged = !!(mismatch || gaps || omitted);
    return {flagged, mismatch, total, reference, delta, percent, delay, early, paused, idle,
        likelyPause, gaps, omitted, breaks, slow, stretches, late:delay > 300};
}

function reasons(c) {
    const result = [];
    if (c.mismatch) result.push('GPS ' + (c.delta > 0 ? '+' : '−') + metres(Math.abs(c.delta)) +
        ' (' + Math.abs(c.percent).toFixed(1) + '% ' + (c.delta > 0 ? 'longer' : 'shorter') + ')');
    if (c.delay > 60) result.push('GPS started ' + duration(c.delay) + ' late');
    if (c.early > 60) result.push('GPS ended ' + duration(c.early) + ' early');
    if (c.gaps) result.push(c.gaps + (c.gaps === 1 ? ' break' : ' breaks') + (c.likelyPause ? ' · likely paused' : ''));
    if (c.omitted) result.push('Isolated spike excluded');
    if (c.stretches.length) result.push('Fast section in walk');
    return result;
}

export function checkMarkup(c) {
    const labels = reasons(c);
    if (!labels.length) return '';
    const notes = [];
    if (c.delay > 60 || c.early > 60) notes.push('The route covers only part of the workout. The watch distance may include movement outside the recorded path.');
    if (c.mismatch && Math.abs(c.delta) < 20) notes.push('On a short recording, a few metres can make a large percentage difference.');
    if (c.gaps) {
        if (c.likelyPause) notes.push('Long sample intervals total ' + duration(c.idle) + '. This closely matches the ' + duration(c.paused) + ' difference between elapsed time and workout duration. Pauses are possible, but unconfirmed.');
        else notes.push('The workout timer does not fully explain the breaks. No distance was added between these points.');
        for (const b of c.breaks) {
            const time = b.dt > 0 ? duration(b.dt) + ' · ' : '';
            notes.push(`<button class="link" data-split="${b.i - 1}">${clock(b.from)}</button> → <button class="link" data-split="${b.i}">${clock(b.to)}</button> · ${time}${metres(b.apart)} apart`);
        }
        if (c.gaps > c.breaks.length) notes.push('Showing the first ' + c.breaks.length + ' breaks.');
    }
    if (c.stretches.length) {
        for (const s of c.stretches.slice(0,5)) {
            notes.push(`<button class="link" data-fast data-split="${s.start}">${clock(s.from)} – ${clock(s.to)}</button> · ${metres(s.length)} at ${(s.length * 3.6 / s.dt).toFixed(1)} km/h`);
        }
        const rest = c.total - c.stretches.reduce((sum, s) => sum + s.length, 0);
        notes.push('Outside the fast sections the recorded path measures ' + metres(Math.max(0, rest)) + '. The GPS total includes these sections.');
    }
    if (c.mismatch && c.delta > 0 && c.slow > .25 * c.total) notes.push(metres(c.slow) + ' accumulated at 0.7 m/s or slower. This may include slow walking or GPS drift.');
    if (!notes.length && c.mismatch) notes.push('The distance difference alone does not establish which measurement is more accurate. Both distances are preserved.');
    if (!notes.length) return '';
    return `<details class="route-quality"><summary>${esc(labels.join(' · '))}</summary>${notes.map(s => '<p>' + s + '</p>').join('')}</details>`;
}

function resultsMarkup(rows) {
    const valid = rows.filter(r => r.check);
    const count = key => valid.filter(r => r.check[key]).length;
    const review = rows.filter(r => !r.check || r.check.flagged);
    return `<details open><summary>${valid.length} checked · ${count('flagged')} to review · ${rows.length - valid.length} failed</summary>
        <small>${count('mismatch')} with over 10% distance difference · ${count('gaps')} with breaks · ${count('likelyPause')} likely paused. A route can appear in multiple counts.</small>
        <ul>${review.map(({workout:w, check:c}) => `<li><div><strong>${esc(dateTime(w.start))} · ${esc(w.apple.activity || w.name)}</strong>
            <small>${c ? esc(reasons(c).join(' · ')) : 'Could not check this route. Try again.'}</small></div>
            <button data-do="route" data-index="${esc(w.ref.apple)}" aria-label="View route on ${esc(dateTime(w.start))}">View route</button></li>`).join('')}</ul></details>`;
}

// Scan on demand, without creating a map. Bound concurrent downloads and
// release each array of coordinates as soon as its summary is calculated.
export function setupChecks(panel, workouts, prepareTrack) {
    const button = panel.querySelector('[data-check-gps]');
    const output = panel.querySelector('[data-gps-results]');
    button.onclick = async () => {
        button.disabled = true;
        output.hidden = false;
        const rows = [];
        let next = 0, done = 0;
        const progress = () => { button.textContent = 'Checking ' + done + ' / ' + workouts.length; };
        async function worker() {
            while (next < workouts.length && button.isConnected) {
                const i = next++, w = workouts[i];
                try {
                    const url = '/api/apple/routes/' + encodeURIComponent(w.apple.route_id) + '?check=1';
                    const {route, workout} = await request(url);
                    const info = {...w.apple};
                    for (const [k,v] of Object.entries(workout || {})) if (v != null) info[k] = v;
                    rows[i] = {workout:w, check:inspectRecording(prepareTrack(route), info)};
                } catch {
                    rows[i] = {workout:w, check:null};
                }
                done++;
                progress();
            }
        }
        try {
            progress();
            output.textContent = 'Checking saved GPS recordings locally…';
            await Promise.all([worker(), worker(), worker()]);
            if (button.isConnected) output.innerHTML = resultsMarkup(rows);
        } finally {
            button.disabled = false;
            button.textContent = 'Check GPS';
        }
    };
}
