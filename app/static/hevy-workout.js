import {date, duration, esc, fmt, icon, request} from './ui.js';

const present = Number.isFinite;
const number = value => value.toLocaleString('en-AU', {maximumFractionDigits:3});
const time = stamp => fmt(stamp, {hour:'numeric', minute:'2-digit', second:'2-digit'});
const note = text => text ? `<p class="hw-note">${esc(text)}</p>` : '';
const types = new Map([['warmup', 'Warm-up'], ['dropset', 'Drop set'], ['failure', 'Failure']]);

function sessionTotals(exercises) {
    let sets = 0, reps = null, volume = null, assisted = false;
    for (const exercise of exercises) {
        for (const set of exercise.sets) {
            sets++;
            if (!present(set.reps)) continue;
            reps = (reps ?? 0) + set.reps;
            // Assistance reduces the load. It isn't additional weight lifted.
            if (!present(set.weight_kg)) continue;
            if (exercise.kind === 'bodyweight_assisted') assisted = true;
            else volume = (volume ?? 0) + set.weight_kg * set.reps;
        }
    }
    const stat = (name, value) => `<div><dt>${name}</dt><dd>${value}</dd></div>`;
    return `<dl class="hw-stats">
        ${stat('Exercises', number(exercises.length))}${stat('Sets', number(sets))}
        ${stat('Reps', reps == null ? '—' : number(reps))}
        ${stat('Volume', volume == null ? '—' : number(volume) + ' kg')}
    </dl>${assisted ? '<small>Volume excludes assistance weights.</small>' : ''}`;
}

function phoneSummary(apple, start) {
    if (!apple) return '';
    const values = [];
    if (apple.started_at) {
        const day = date(apple.started_at);
        values.push((day === date(start) ? '' : day + ' · ') + time(apple.started_at));
    }
    if (present(apple.duration_s)) values.push(duration(apple.duration_s));
    if (present(apple.active_kcal)) values.push(number(apple.active_kcal) + ' kcal');
    if (present(apple.avg_heart_rate)) values.push(number(apple.avg_heart_rate) + ' bpm average');
    if (present(apple.max_heart_rate)) values.push(number(apple.max_heart_rate) + ' bpm max');
    if (present(apple.distance_m)) values.push(number(apple.distance_m) + ' m');
    return values.length ? `<div class="hw-phone"><b>iPhone</b>${values.map(v => `<span>${esc(v)}</span>`).join('')}</div>` : '';
}

function exerciseTable({title, kind, sets}) {
    if (!sets.length) return '<small>No sets recorded.</small>';
    const weight = kind === 'bodyweight_assisted' ? 'Assistance' :
        kind === 'bodyweight_weighted' ? 'Added weight' : 'Weight';
    const custom = kind === 'floors_duration' ? 'Floors' : kind === 'steps_duration' ? 'Steps' : 'Custom';
    const columns = [
        ['weight_kg', weight, kg => number(kg) + ' kg'],
        ['reps', 'Reps', number],
        ['rpe', 'RPE', number],
        ['duration_seconds', 'Time', duration],
        ['distance_meters', 'Distance', m => number(m) + ' m'],
        ['custom_metric', custom, number],
    ].filter(([key]) => sets.some(s => present(s[key])));
    const rows = sets.map((set, index) => {
        const label = set.type && set.type !== 'normal' ? types.get(set.type) || set.type : '';
        const cells = columns.map(([key, , format]) =>
            `<td>${present(set[key]) ? format(set[key]) : '—'}</td>`).join('');
        return `<tr><th scope="row">${index + 1}${label ? ` <span>${esc(label)}</span>` : ''}</th>
            ${cells || '<td>No measurements</td>'}</tr>`;
    }).join('');
    return `<div class="scroll"><table aria-label="${esc(title || 'Exercise')} sets">
        <thead><tr><th scope="col">Set</th>
        ${columns.map(([, label]) => `<th scope="col">${label}</th>`).join('') || '<th scope="col">Details</th>'}
        </tr></thead><tbody>${rows}</tbody></table></div>`;
}

function exerciseCards(exercises) {
    // Superset identifiers start at zero. Only label groups with multiple exercises.
    const counts = new Map(), groups = new Map();
    for (const {superset_id:id} of exercises) {
        if (id != null) counts.set(id, (counts.get(id) || 0) + 1);
    }
    for (const [id, count] of counts) if (count > 1) groups.set(id, groups.size + 1);
    return exercises.map((ex, index) => {
        const group = groups.get(ex.superset_id);
        return `<section class="hw-exercise">
            <div class="hw-name">
                <span aria-hidden="true">${index + 1}</span>
                <h3>${esc(ex.title || 'Exercise')}</h3>
                ${group ? `<small class="tag">Superset ${group}</small>` : ''}
                ${present(ex.rest_seconds) ? `<small>Rest ${duration(ex.rest_seconds)}</small>` : ''}
            </div>
            ${exerciseTable(ex)}${note(ex.notes)}
        </section>`;
    }).join('');
}

export function hevyWorkoutMarkup(workout, apple) {
    const exercises = workout.exercises;
    const metric = present(workout.duration_s) ? ' · ' + duration(workout.duration_s) : '';
    let context = '';
    if (workout.source === 'linked') {
        context = 'Showing saved lifts only. Other exercises, set types and notes may be missing.';
    } else if (workout.source === 'legacy') {
        context = 'These older lifts match the start time only. Their link to this workout is unconfirmed.';
    }
    const empty = workout.source === 'hevy' ? 'No exercises recorded in Hevy.' :
        'No set details are saved for this workout. Check again after the next Hevy sync.';
    return `<div class="hw-session">
        <small><b>Hevy</b> · ${esc(date(workout.started_at))} · ${esc(time(workout.started_at))}${metric}</small>
        ${context ? `<p class="hw-context">${context}</p>` : ''}
        ${exercises.length ? sessionTotals(exercises) : `<p>${empty}</p>`}
        ${phoneSummary(apple, workout.started_at)}${note(workout.description)}
    </div>${exerciseCards(exercises)}`;
}

export async function showHevyWorkout(hevy, apple, trigger = document.activeElement) {
    const modal = document.createElement('dialog');
    modal.className = 'hevy-workout';
    modal.setAttribute('aria-labelledby', 'hw-title');
    modal.innerHTML = `<div class="hw-head">
        <span class="mark">${icon('dumbbell')}</span>
        <h2 id="hw-title">${esc(hevy.title || 'Hevy workout')}</h2>
        <button type="button" class="icon" aria-label="Close workout" autofocus>${icon('close')}</button>
    </div><div class="hw-body"><p role="status">Loading workout…</p></div>`;
    const panel = modal.querySelector('.hw-body');
    modal.querySelector('button').onclick = () => modal.close();
    modal.onclose = () => {
        modal.remove();
        if (trigger?.isConnected && !document.querySelector('dialog[open]')) trigger.focus({preventScroll:true});
    };
    document.body.append(modal);
    modal.showModal();
    try {
        const workout = await request('/api/hevy/workouts/' + encodeURIComponent(hevy.detail_key));
        if (!modal.open) return;
        modal.querySelector('h2').textContent = workout.title || 'Hevy workout';
        panel.innerHTML = hevyWorkoutMarkup(workout, apple);
    } catch {
        if (modal.open) panel.innerHTML = '<p role="alert">Could not open this workout. Refresh the journal and try again.</p>';
    }
}
