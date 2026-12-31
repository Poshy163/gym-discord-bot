// Derived summaries are kept separate from the stored workout and GPS points.
import {dateTime, duration, esc} from './ui.js';

const valid = Number.isFinite;
const dash = '—';
const stamp = value => Date.parse(value) / 1000;
const seconds = s => valid(s) && s >= 0 ? duration(Math.round(s)) : dash;
const fmt = (v, unit, precision = 0) => valid(v) ? v.toFixed(precision) + ' ' + unit : dash;
export const speedLabel = v => fmt(v, 'km/h', 1);
export const pulseLabel = v => fmt(v, 'bpm');

export function pace(v) {
    if (!(v > 0) || !valid(v)) return dash;
    const sec = Math.round(3600 / v);
    return Math.floor(sec / 60) + ':' + String(sec % 60).padStart(2, '0') + ' /km';
}

// Rounded timestamps can repeat between nearby fixes. A relocation beyond
// the 100 m rounding allowance in track.js must not contribute to speed.
function brokenTiming(a, b, dt) {
    return b.gap || !valid(dt) || dt < 0 || (dt === 0 && b.d - a.d > 100);
}

// A short rolling window suppresses jitter and avoids speeds calculated from
// equal rounded timestamps. Do not carry speed across pauses or track breaks.
export function pointMetrics(points, samples = []) {
    const times = points.map(p => stamp(p.t));
    const pulse = samples.map(([iso, bpm]) => [stamp(iso), bpm]);
    let j = 0, first = 0, peak = null;
    for (const [i, p] of points.entries()) {
        const t = times[i];
        if (i) {
            const step = t - times[i - 1];
            if (step > 30 || brokenTiming(points[i - 1], p, step)) first = i;
        }
        while (first < i && (times[first + 1] <= t - 10 || t - times[first] > 20)) first++;
        const dt = t - times[first];
        p.speed = dt >= 5 && dt <= 20 ? (p.d - points[first].d) * 3.6 / dt : null;
        if (valid(p.speed)) peak = Math.max(peak ?? 0, p.speed);
        while (j + 1 < pulse.length && pulse[j + 1][0] <= t) j++;
        const near = pulse[j + 1] && Math.abs(pulse[j + 1][0] - t) < Math.abs(t - pulse[j][0])
            ? pulse[j + 1] : pulse[j];
        p.hr = near && Math.abs(near[0] - t) <= 15 ? near[1] : null;
    }
    return peak;
}

// Interpolate the time at each kilometre crossing. A split spanning a GPS
// break has no defensible duration. Retain its distance and leave time blank.
export function kilometreSplits(points) {
    const total = points.at(-1).d;
    if (total < 1000 || total > 1000000) return [];
    const splits = [];
    let start = 0, when = stamp(points[0].t), from = when, gap = false;
    for (let i = 1; i < points.length && start < total - 0.5; i++) {
        const a = points[i - 1], b = points[i];
        const to = stamp(b.t), dt = to - from, metres = b.d - a.d;
        const broken = brokenTiming(a, b, dt);
        gap ||= broken;
        while (start < total - 0.5) {
            const target = Math.min(start + 1000, total);
            if (b.d < target) break;
            // analyzeTrack keeps small drift during a long pause. We can
            // time a recorded endpoint, but cannot place a crossing inside
            // that interval. An unknown boundary affects both adjacent splits.
            const drift = dt >= 90 && metres <= 30;
            let at = null;
            if (target === b.d) at = to;
            else if (!broken && !drift && dt > 0) at = from + dt * (target - a.d) / metres;
            const time = !gap && valid(when) && valid(at) && at > when ? at - when : null;
            splits.push({index: i, distance: target - start, time,
                speed: time ? 3.6 * (target - start) / time : null});
            start = target;
            when = at;
            gap = false;
        }
        from = to;
    }
    return splits;
}

const stat = (title, value) => `<div><small>${esc(title)}</small><strong>${esc(value)}</strong></div>`;

export function workoutStats(workout, heart) {
    const v = workout.duration_s > 0 && workout.distance_m > 0 ?
        3.6 * workout.distance_m / workout.duration_s : null;
    const hasAvg = valid(workout.avg_heart_rate);
    return stat('Active energy', fmt(workout.active_kcal, 'kcal')) +
        stat(hasAvg ? 'Avg heart rate' : 'Sample avg', pulseLabel(hasAvg ? workout.avg_heart_rate : heart.mean)) +
        stat('Avg speed', speedLabel(v)) + stat('Avg pace', pace(v));
}

export function detailsMarkup(track, workout, heart, peak) {
    const points = track.points;
    const splits = kilometreSplits(points);
    const elapsed = workout.elapsed_s ?? stamp(workout.ended_at) - stamp(workout.started_at);
    const coverage = stamp(points.at(-1).t) - stamp(points[0].t);
    const timed = seconds(coverage);
    const rows = [
        ['Started', dateTime(workout.started_at)],
        ['Finished', dateTime(workout.ended_at)],
        ['Workout duration', seconds(workout.duration_s)],
        ['Elapsed time', seconds(elapsed)],
        ['GPS span', timed],
        ['Source', workout.source_name],
        ['Workout peak HR', pulseLabel(workout.max_heart_rate)],
        ['Recorded elevation', fmt(workout.elevation_m, 'm')],
        ['Reported effort', valid(workout.effort) ? String(workout.effort) : null],
        ['Est. peak GPS speed', speedLabel(peak)],
        ['Altitude range', valid(track.low) ? Math.round(track.low) + ' – ' + Math.round(track.high) + ' m' : null],
        ['Altitude readings', points.filter(p => valid(p.alt)).length.toLocaleString('en-AU')],
    ].filter(([, v]) => v && v !== dash);
    const heartStats = heart.count ? `<section class="route-pulse"><div class="row"><h3>Heart rate</h3>
        <small>${heart.count.toLocaleString('en-AU')} readings</small></div>
        <div class="pulse-values">${stat('Min', pulseLabel(heart.min))}${stat('Mean', pulseLabel(heart.mean))}${stat('Max', pulseLabel(heart.max))}</div>
        <small>Phone readings during the workout window. These can differ from the workout summary.${heart.downsampled ? ' The graph uses a subset of readings.' : ''}</small></section>` : '';
    const splitTable = splits.length ? `<details class="route-splits"><summary>Kilometre splits · GPS</summary>
        <small>Select a split to inspect its endpoint. Times include stops. A dash indicates missing timing or a GPS break.</small>
        <div class="scroll"><table aria-label="GPS splits"><thead><tr><th>Split</th><th>Time</th><th>Pace</th><th>km/h</th></tr></thead>
        <tbody>${splits.map((row, i) => `<tr><td><button class="link" data-split="${row.index}">${row.distance >= 999.5 ? (i + 1) + ' km' : Math.round(row.distance) + ' m'}</button></td>
            <td>${esc(seconds(row.time))}</td><td>${pace(row.speed).replace(' /km','')}</td><td>${valid(row.speed) ? row.speed.toFixed(1) : dash}</td></tr>`).join('')}</tbody></table></div></details>` : '';
    return heartStats + splitTable + `<details open class="route-record"><summary>Recording details</summary>
        <dl>${rows.map(([k,v]) => `<div class="row"><dt>${esc(k)}</dt><dd>${esc(v)}</dd></div>`).join('')}</dl></details>`;
}
