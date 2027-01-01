import {
    esc, date, dateTime, duration, fmt, localInput, dialog, mutate, confirmDelete, icon, request, reload, toast,
} from './ui.js';
import {importApple} from './apple-import.js';
import {showRoute, prepareTrack} from './routes.js';
import {setupChecks} from './route-check.js';
import {showHevyWorkout} from './hevy-workout.js';

const number = value => Number(value).toLocaleString(undefined, {maximumFractionDigits: 2});
const amount = (value, unit) => value == null ? '—' : `${number(value)} ${unit}`;
const weight = (value, bw) => bw && !value ? 'Bodyweight' :
    `${bw ? 'BW + ' : ''}${amount(value, 'kg')}`;
const title = text => esc(text.charAt(0).toUpperCase() + text.slice(1));
const difficulty = {easy: 'Easy', just_right: 'Just right', hard: 'Hard'};
const pace = {gentle: 'Gentle', standard: 'Standard', aggressive: 'Aggressive'};

function button(action, label, symbol, i = '', classes = '') {
    return `<button type="button" class="${classes}" data-do="${action}" data-index="${i}">
        ${symbol ? icon(symbol) : ''}${esc(label)}</button>`;
}

function controls(kind, i, name, edit = true) {
    const control = (op, symbol, cls) =>
        `<button type="button" class="icon ${cls}" aria-label="${op} ${esc(name)}"
            data-do="${kind}-${op.toLowerCase()}" data-index="${i}">${icon(symbol)}</button>`;
    return `<div class="actions">${edit ? control('Edit', 'edit', '') : ''}
        ${control('Delete', 'trash', 'danger')}</div>`;
}

function field(label, name, value, attrs = '') {
    return `<label>${label}<input name="${name}" value="${esc(value ?? '')}" ${attrs}></label>`;
}

function numeric(label, key, value, max, min = 0, attrs = '') {
    return field(label, key, value, `type="number" inputmode="decimal" step="any" min="${min}" max="${max}" ${attrs}`);
}

function select(label, name, choices, active) {
    return `<label>${label}<select name="${name}">${Object.entries(choices).map(([value, text]) =>
        `<option value="${value}" ${value === active ? 'selected' : ''}>${text}</option>`
    ).join('')}</select></label>`;
}

function timestamp(item) {
    return field('Date and time', 'logged_at', localInput(item?.logged_at ?? null),
                 'type="datetime-local" required');
}

function submit(action, item = null) {
    return async fields => {
        // Preserve the original offset and sub-minute precision on unrelated edits.
        if (item && fields.logged_at === localInput(item.logged_at)) delete fields.logged_at;
        await mutate({...fields, action, id: item?.id});
    };
}

function progress(label, value, max, unit) {
    return `<div class="meter"><div class="row"><span class="muted">${label}</span>
        <span>${amount(value, unit)}${max ? ` / ${amount(max, unit)}` : ''}</span></div>
        ${max ? `<progress aria-label="${label}" max="${Number(max)}" value="${Math.min(value, max)}"></progress>` : ''}
        </div>`;
}

function liftTrend(history) {
    if (history.length < 2) return '';
    const values = history.slice(0, 30).reverse().map(r => r.weight_kg);
    const lo = Math.min(...values);
    const hi = Math.max(...values);
    const points = values.map((v, i) => {
        const x = i * 300 / (values.length - 1);
        const y = hi === lo ? 22 : 41 - 38 * (v - lo) / (hi - lo);
        return `${x.toFixed(2)},${y.toFixed(2)}`;
    }).join(' ');
    return `<div class="accent">
        <svg class="spark" viewBox="0 0 300 44" preserveAspectRatio="none" role="img"
            aria-label="Last ${values.length} lifts, from ${values[0]} to ${values.at(-1)} kg">
            <polyline points="${points}" fill="none" stroke="currentColor" stroke-width="2.5"
                stroke-linejoin="round" vector-effect="non-scaling-stroke"/>
        </svg>
        <div class="row muted"><span>Last ${values.length} lifts</span>
            <span>${amount(lo, 'kg')} – ${amount(hi, 'kg')}</span></div>
        </div>`;
}

// Keep long histories available without creating thousands of DOM elements at login.
function table(container, labels, items, renderRow, empty) {
    if (!items.length) {
        container.innerHTML = `<p class="muted">${empty}</p>`;
        return;
    }
    container.innerHTML = `<div class="scroll"><table><thead><tr>
        ${labels.map(label => `<th scope="col">${label}</th>`).join('')}
        </tr></thead><tbody></tbody></table></div><button type="button">Show more</button>`;
    const tbody = container.querySelector('tbody');
    const more = container.querySelector('button');
    let shown = 0;
    const append = () => {
        const batch = items.slice(shown, shown + 10);
        tbody.insertAdjacentHTML('beforeend', batch.map((item, i) =>
            `<tr>${renderRow(item, shown + i).map(value => `<td>${value}</td>`).join('')}</tr>`
        ).join(''));
        shown += batch.length;
        if (shown === items.length) more.remove();
    };
    more.onclick = append;
    append();
}

function liftForm(data, item, isGoal = false) {
    const action = isGoal ? 'goal' : 'lift';
    const label = isGoal ? (item ? 'Edit goal' : 'Set lift goal') : (item ? 'Edit lift' : 'Log lift');
    const names = [...new Set(data.bests.map(b => b.equipment))];
    const load = isGoal ? numeric('Target (kg)', 'target_kg', item?.target_kg, 500, 0.01, 'required') :
        `<div class="grid">${numeric('Weight (kg)', 'weight_kg', item?.weight_kg, 500, 0, 'required')}
            ${field('Reps', 'reps', item?.reps, 'type="number" min="1" max="1000" inputmode="numeric"')}</div>`;
    dialog(label, `
        ${field('Exercise', 'equipment', item?.equipment,
            `list="exercise-list" maxlength="100" required ${isGoal && item ? 'readonly' : ''}`)}
        <datalist id="exercise-list">${names.map(n => `<option value="${esc(n)}"></option>`).join('')}</datalist>
        ${load}
        <label><input type="checkbox" name="bw" value="1" ${item?.bw ? 'checked' : ''}>
            Weight added to bodyweight</label>
        ${isGoal ? '' : timestamp(item)}`,
        fields => submit(action, item)({...fields, bw: Boolean(fields.bw)}));
}

function cardioForm(item = null, program = null) {
    const details = program ?
        `<p>${esc(program.name)} · ${esc(segments(program))}</p>` :
        field('Activity', 'activity', item?.activity, 'maxlength="80" required placeholder="Cycling"') +
        numeric('Minutes', 'minutes', item?.minutes, 600, 1, 'required');
    dialog(item ? 'Edit cardio' : 'Log cardio', details +
        select('How did it feel?', 'difficulty', difficulty, item?.difficulty ?? 'just_right') +
        timestamp(item),
        fields => submit('cardio', item)({...fields, program_id: program?.id}));
}

function segments(item) {
    return item.segments.map(s => [
        s.minutes + ' min', s.activity, s.level == null ? '' : 'level ' + s.level,
        s.incline_degrees == null ? '' : 'incline ' + s.incline_degrees,
        s.speed == null ? '' : 'speed ' + s.speed,
    ].filter(Boolean).join(' ')).join(', ');
}

function programForm(item) {
    dialog(item ? 'Edit cardio program' : 'New cardio program',
        field('Name', 'name', item?.name, `required maxlength="100" ${item ? 'readonly' : ''}`) +
        field('Activities', 'text', item ? segments(item) : '',
              'required maxlength="2000" placeholder="15m bike level 4, 10m rower"') +
        select('Progression pace', 'pace', pace, item?.pace ?? 'standard') +
        `<p class="muted">Log a session and rate the effort to adjust the next workout.</p>`,
        submit('program'));
}

async function syncStrava(btn) {
    btn.disabled = true;
    btn.textContent = 'Syncing…';
    try {
        await request('/api/strava/sync', {});
        await reload();
        toast('Strava workouts updated.');
    } catch (err) {
        toast(err.message);
    } finally {
        btn.disabled = false;
        btn.textContent = 'Sync Strava';
    }
}

const sourceLabels = {apple: 'iPhone', hevy: 'Hevy', strava: 'Strava', cardio: 'Cardio log'};

// Both views use the same groups. The original arrays remain available to
// the import preview, lift history and cardio editor.
export function workoutHistory(data) {
    return data.workout_groups.map(ref => {
        const apple = data.apple[ref.apple], hevy = data.hevy.workouts[ref.hevy];
        const strava = data.strava.workouts[ref.strava], cardio = data.cardio[ref.cardio];
        const start = apple?.started_at || hevy?.started_at || strava?.started_at || cardio?.logged_at;
        const source = Object.keys(ref).map(key => sourceLabels[key]).join(' · ');
        const name = hevy?.title || strava?.title || apple?.activity || cardio?.program_name ||
            cardio?.activity || 'Workout';
        const details = [...new Set([apple?.activity || strava?.activity, strava?.title, apple?.source_name]
            .filter(s => s && s !== name && s !== 'Workout' && !Object.keys(ref).some(k =>
                sourceLabels[k].toLowerCase() === s.toLowerCase())))];
        if (hevy) {
            const count = hevy.lifts_linked ?? hevy.same_time_lifts;
            const note = hevy.lifts_linked == null ? ' at this time' : '';
            if (hevy.set_count != null && hevy.set_count !== count) {
                details.push(hevy.set_count + (hevy.set_count === 1 ? ' set' : ' sets'));
            }
            if (count != null && (count || !hevy.set_count)) {
                details.push(count + (count === 1 ? ' lift' : ' lifts') + note);
            } else if (hevy.set_count == null) details.push('Lift count unavailable');
        }
        return {ref, start, source, name, details, apple, hevy, strava, cardio};
    }).sort((a, b) => (Date.parse(b.start) || 0) - (Date.parse(a.start) || 0));
}

function workoutRow({ref, start, name, source, details, apple, hevy, strava, cardio, review}) {
    const seconds = apple?.duration_s ?? (strava?.duration_s || hevy?.duration_s ||
        (cardio ? cardio.minutes * 60 : null));
    const distance = apple?.distance_m ?? strava?.distance_m;
    const metric = (label, value) => `<div><small>${label}</small>${value}</div>`;
    const time = fmt(start, {hour:'numeric', minute:'2-digit', second:'2-digit'});
    const heading = hevy?.detail_key ?
        `<button type="button" class="workout-title" data-do="hevy" data-index="${ref.hevy}"
            ${apple ? `data-apple="${ref.apple}"` : ''} aria-haspopup="dialog"
            aria-label="${esc(name)} · View exercises and sets for ${esc(date(start))} at ${esc(time)}">
            <strong>${esc(name)}</strong>${icon('chevron')}</button>` : `<strong>${esc(name)}</strong>`;
    const log = cardio ? `<div class="row workout-log">
        <small>${esc(segments(cardio))} · ${esc(difficulty[cardio.difficulty] ?? cardio.difficulty)}</small>
        ${controls('cardio', ref.cardio, cardio.activity, !cardio.multi)}</div>` : '';
    return `<li class="workout">
        <div class="workout-time">${esc(date(start))}<small>${esc(time)}</small></div>
        <div class="workout-name">${heading}
            ${details.length ? `<small>${esc(details.join(' · '))}</small>` : ''}
            <small class="accent">${esc(source)}</small>
            ${review ? '<small class="workout-overlap">Possible overlap</small>' : ''}
            ${apple?.has_route ? `<button type="button" class="workout-route" data-do="route" data-index="${ref.apple}"
                aria-label="View route for ${esc(name)} on ${esc(date(start))} at ${esc(time)}">${icon('route')} View route</button>` : ''}</div>
        <div class="workout-stats">
            ${metric('Duration', duration(seconds))}
            ${metric('Distance', distance == null ? '—' : distance < 1000 ? amount(distance, 'm') : amount(distance / 1000, 'km'))}
            ${metric('Active energy', amount(apple?.active_kcal, 'kcal'))}
            ${metric('Avg heart rate', amount(apple?.avg_heart_rate, 'bpm') +
                (apple?.max_heart_rate != null ? `<small>Max ${amount(apple.max_heart_rate, 'bpm')}</small>` : ''))}
        </div>${log}</li>`;
}

export function linkedWorkouts(panel, data) {
    const all = workoutHistory(data);
    const review = data.hevy_review || [];
    const appleReview = new Set(review.map(r => r.apple));
    const hevyReview = new Set(review.map(r => r.hevy));
    for (const w of all) w.review = appleReview.has(w.ref.apple) || hevyReview.has(w.ref.hevy);
    const sync = [['Hevy', data.hevy], ['Strava', data.strava]]
        .filter(([, account]) => account.last_synced_at)
        .map(([label, account]) => label + ' synced ' + dateTime(account.last_synced_at));
    const sources = Object.entries(sourceLabels).map(([key, label]) => {
        const count = all.filter(row => key in row.ref).length;
        return count ? `<option value="${key}">${label} (${count})</option>` : '';
    }).join('');
    const matched = all.filter(row => Object.keys(row.ref).length > 1).length;
    const routes = all.filter(row => row.apple?.has_route).length;
    panel.innerHTML = `<div class="row">
        <div class="actions"><h2>Workout history</h2><span class="tag" data-total aria-live="polite"></span></div>
        <a class="link" href="/settings#iphone">${icon('refresh')} iPhone sync</a>
        </div>
        ${review.length ? `<div class="row workout-warning">
            <span>${number(review.length)} possible iPhone and Hevy ${review.length === 1 ? 'overlap' : 'overlaps'}.
            These recordings are still counted separately.</span>
            <button type="button" class="link" data-review>Review workouts</button></div>` : ''}
        <div class="actions workout-filter">
            <input type="search" placeholder="Search workouts, dates or devices" aria-label="Search workouts">
            <select aria-label="Filter by source"><option value="">All sources</option>${sources}
            ${routes ? `<option value="routes">With GPS routes (${routes})</option>` : ''}
            ${matched ? `<option value="matched">Multiple sources (${matched})</option>` : ''}
            ${review.length ? '<option value="review">Possible overlaps</option>' : ''}</select>
            ${routes ? `<button data-routes aria-pressed="false">${icon('route')} GPS routes (${number(routes)})</button>` : ''}
            ${routes ? '<button data-check-gps>Check GPS</button>' : ''}
        </div>
        ${routes ? `<div class="route-privacy"><small>Opening a map shares the visible area and an IP address with the map provider. Check GPS runs locally.</small></div>
        <div data-gps-results hidden></div>` : ''}
        <div data-results></div>
        <div class="row" data-nav><button type="button" data-newer>Newer</button>
            <select aria-label="Workout page"></select>
            <button type="button" data-older>Older</button></div>
        <div class="row"><small>${esc(sync.join(' · '))}</small>
            ${data.strava.linked ? button('sync', 'Sync Strava', '', '', 'link') : ''}</div>`;
    const find = selector => panel.querySelector(selector);
    const source = find('.workout-filter select'), search = find('input');
    if (routes) setupChecks(panel, all.filter(w => w.apple?.has_route), prepareTrack);
    const newer = find('[data-newer]'), older = find('[data-older]'), pages = find('[data-nav] select');
    const size = 12;
    let results, page;
    function render(next) {
        page = next;
        pages.value = String(page);
        newer.disabled = page === 0;
        older.disabled = (page + 1) * size >= results.length;
        find('[data-results]').innerHTML = results.length ?
            `<ul class="workouts">${results.slice(page * size, (page + 1) * size).map(workoutRow).join('')}</ul>` :
            `<p class="muted">${all.length ? 'No workouts match these filters.' : 'Connect your iPhone or log a workout to get started.'}</p>`;
    }
    function filter() {
        find('[data-routes]')?.setAttribute('aria-pressed', String(source.value === 'routes'));
        if (review.length) find('[data-review]').textContent = source.value === 'review' ? 'Show all workouts' : 'Review workouts';
        const query = search.value.toLowerCase().trim();
        results = all.filter(w => {
            if (source.value === 'matched' && Object.keys(w.ref).length < 2) return false;
            if (source.value === 'review' && !w.review) return false;
            if (source.value === 'routes' && !w.apple?.has_route) return false;
            if (source.value in sourceLabels && !(source.value in w.ref)) return false;
            if (!query) return true;
            // Index on first search, for this view only. Use the journal's
            // calendar day for both the displayed date and ISO date searches.
            w.searchText ??= [w.name, ...w.details, w.source, w.cardio?.activity, date(w.start),
                Number.isFinite(Date.parse(w.start)) ? localInput(w.start).slice(0, 10) : '']
                .join(' ').toLowerCase();
            return w.searchText.includes(query);
        });
        const count = results.length;
        find('[data-total]').textContent = number(count) + (count === 1 ? ' workout' : ' workouts');
        const total = Math.ceil(count / size);
        find('[data-nav]').hidden = total <= 1;
        pages.innerHTML = Array.from({length: total}, (_, i) =>
            `<option value="${i}">${i + 1} of ${total}</option>`).join('');
        render(0);
    }
    search.oninput = source.onchange = filter;
    if (review.length) find('[data-review]').onclick = () => {
        source.value = source.value === 'review' ? '' : 'review';
        search.value = '';
        filter();
    };
    if (routes) find('[data-routes]').onclick = () => {
        source.value = source.value === 'routes' ? '' : 'routes';
        filter();
    };
    older.onclick = () => render(page + 1);
    newer.onclick = () => render(page - 1);
    pages.onchange = () => render(Number(pages.value));
    filter();
}

function training(view, data) {
    const {lifts, bests, goals, programs, stats} = data;
    view.innerHTML = `<div class="row"><h1>Training</h1>
        <div class="actions">${button('apple', 'Import JSON', 'upload')}
        ${button('cardio', 'Log cardio', 'heart')}
        ${button('lift', 'Log lift', 'plus', '', 'primary')}</div></div>
        <section class="panel stack" id="apple-workouts"></section>
        <div class="grid">
            <section class="panel stack">
                <div class="row"><h2>Personal bests</h2><span class="tag">${new Set(bests.map(b => b.equipment)).size} exercises</span></div>
                ${bests.length ? `<select aria-label="Exercise" data-best>
                    ${bests.map((b, i) => `<option value="${i}">${title(b.equipment)}${b.bw ? ' (BW +)' : ''}</option>`).join('')}
                    </select><div data-result class="stack" aria-live="polite"></div>` :
                    '<p class="muted">Log an unassisted lift to track weight records.</p>'}
            </section>
            <section class="panel stack">
                <div class="row"><h2>Lift goals</h2>${button('goal', 'Set goal', 'target')}</div>
                ${goals.map((g, i) => `<div>
                    <div class="row"><strong>${title(g.equipment)}</strong>${controls('goal', i, g.equipment + ' goal')}</div>
                    ${progress(g.bw ? 'Added load' : 'Best', g.current_best, g.target_kg, 'kg')}</div>`
                ).join('') || '<p class="muted">Choose an exercise and set a target weight.</p>'}
            </section>
        </div>
        <section class="panel stack">
            <div class="row"><h2>Lift history</h2>
                <select aria-label="Filter lift history" data-filter><option value="">All exercises</option>
                    ${[...new Set(lifts.map(r => r.equipment))].sort().map(name =>
                        `<option value="${esc(name)}">${title(name)}</option>`).join('')}
                </select>
            </div>
            <div data-lifts></div>
        </section>
        <section class="panel stack">
            <div class="row"><h2>Cardio programs</h2>${button('program', 'New program', 'plus')}</div>
            ${stats.cardio_sessions ? `<small>${amount(stats.cardio_minutes, 'min')} logged · Filter workout history by Cardio log to review sessions.</small>` : ''}
            ${programs.map((item, i) => `<div class="row"><div><strong>${esc(item.name)}</strong>
                <div class="muted">${esc(segments(item))} · ${esc(item.pace)} pace</div></div>
                <div class="actions">${button('program-log', 'Log session', 'heart', i)}
                    ${controls('program', i, item.name)}</div></div>`
            ).join('') || '<p class="muted">Save a routine that adapts to your effort after each session.</p>'}
        </section>`;

    const best = view.querySelector('[data-best]');
    if (best) {
        const latest = lifts.find(l => !l.assisted);
        best.value = String(Math.max(0, bests.findIndex(b => b.equipment === latest?.equipment && b.bw === latest?.bw)));
        best.onchange = () => {
            const record = bests[best.value];
            const history = lifts.filter(l => !l.assisted && l.equipment === record.equipment && l.bw === record.bw);
            view.querySelector('[data-result]').innerHTML = `
                <div><div class="stat">${weight(record.best, record.bw)}</div>
                <span class="muted">Set on ${esc(date(record.set_on))}</span></div>
                ${liftTrend(history)}
                <div class="row"><span class="muted">Latest lift</span>
                <strong>${weight(history[0].weight_kg, record.bw)}</strong></div>`;
        };
        best.onchange();
    }
    const filter = view.querySelector('[data-filter]');
    filter.onchange = () => {
        const entries = filter.value ? lifts.filter(l => l.equipment === filter.value) : lifts;
        table(view.querySelector('[data-lifts]'), ['Exercise', 'Weight', ''], entries,
            row => [`${title(row.equipment)}<small>${esc(dateTime(row.logged_at))}</small>`,
                    weight(row.weight_kg, row.bw) + (row.assisted ? ' assistance' : '') +
                        (row.reps ? `<small>${esc(row.reps)} reps</small>` : ''),
                    row.hevy ? '<span class="tag">Hevy</span>' :
                        controls('lift', row.id, row.equipment)], 'No lifts logged.');
    };
    filter.onchange();
    linkedWorkouts(view.querySelector('#apple-workouts'), data);
}

function mealForm(item) {
    dialog(item ? 'Edit meal' : 'Log meal',
        field('Food or note', 'note', item?.note, 'maxlength="250" placeholder="Lunch"') +
        `<div class="grid">${numeric('Calories (kcal)', 'kcal', item?.kcal, 6000)}
        ${numeric('Protein (g)', 'protein_g', item?.protein_g, 400)}</div>` + timestamp(item),
        submit('meal', item));
}

function foodForm(item) {
    dialog(item ? 'Edit saved food' : 'Save food',
        field('Food name', 'display', item?.display, `required maxlength="100" ${item ? 'readonly' : ''}`) +
        `<div class="grid">${numeric('Calories per serving (kcal)', 'kcal', item?.kcal, 6000, 0.01, 'required')}
        ${numeric('Protein per serving (g)', 'protein_g', item?.protein_g, 400)}</div>`,
        submit('food'));
}

function recipeForm(item) {
    dialog(item ? 'Edit saved meal' : 'Save a meal',
        field('Meal name', 'display', item?.display, `required maxlength="100" ${item ? 'readonly' : ''}`) +
        field('Saved foods', 'text', item?.text, 'required maxlength="1000" placeholder="2x eggs, toast"') +
        '<p class="muted">Enter up to 12 saved foods, separated by commas. Change a food to update the meal.</p>',
        submit('recipe'));
}

function savedItems(container, items, kind) {
    table(container, [kind === 'recipe' ? 'Meal per serving' : 'Food per serving', ''], items,
        (item, i) => {
            const missing = item.missing?.length;
            const macros = missing ? 'Missing ' + esc(item.missing.join(', ')) :
                amount(item.kcal, 'kcal') + (item.protein_g == null ? '' : ` · ${amount(item.protein_g, 'g')} protein`);
            return [
                `${esc(item.display)}<small>${macros}</small>`,
                `<div class="actions">${missing ? '' : button(kind + '-log', 'Log', 'plus', i)}
                    ${controls(kind, i, item.display)}</div>`,
            ];
        }, 'Save foods you eat often to log them by serving.');
}

function logFood(food) {
    dialog('Log ' + food.display,
        numeric('Servings', 'servings', 1, 100, 0.01, 'required') + timestamp(),
        fields => mutate({
            action: 'meal', note: `${number(fields.servings)} × ${food.display}`,
            kcal: food.kcal * Number(fields.servings),
            protein_g: food.protein_g == null ? null : food.protein_g * Number(fields.servings),
            logged_at: fields.logged_at,
        }), 'Log meal');
}

function targetForm(t, ratio) {
    const form = dialog('Nutrition targets', `<div class="grid">
        ${numeric('Daily calories (kcal)', 'kcal', t.kcal, 20000, 0.01)}
        ${numeric('Daily protein (g)', 'protein_g', ratio ? null : t.protein_g, 500, 0.01)}
        ${numeric('Weekend calories (kcal)', 'weekend_kcal', t.weekend_kcal, 20000, 0.01)}
        ${numeric('Weekend protein (g)', 'weekend_protein_g', t.weekend_protein_g, 500, 0.01)}
        </div><p class="muted">Leave weekend fields blank to use the daily targets all week.
        Clear a daily target to switch it off.</p>
        ${numeric('Protein per kg of bodyweight (g/kg)', 'grams_per_kg', ratio, 10, 0.01)}
        <p class="muted">A ratio replaces both fixed protein targets. It uses your latest manual or
        Home Assistant weigh-in. iPhone-only readings don’t update this target. Clear the ratio
        to use fixed targets.</p>`, submit('targets'));
    const perKg = form.elements.grams_per_kg;
    perKg.oninput = () => {
        form.elements.protein_g.disabled = form.elements.weekend_protein_g.disabled = !!perKg.value;
    };
    perKg.oninput();
}

function maintenance(m) {
    if (!m) return '';
    return `<section class="panel stack">
        <div class="row"><h2>Estimated maintenance</h2><span class="tag">Last 30 days</span></div>
        ${m.reason ? `<p class="muted">${title(m.reason)}.</p>` :
            `<div class="row"><div class="stat">≈ ${amount(Math.round(m.tdee_kcal), 'kcal/day')}</div>
            <span class="muted">Based on ${number(m.weighins)} weigh-ins and
            ${number(m.logged_days)} days of food logs.</span></div>`}
        </section>`;
}

function nutrition(view, data) {
    const {today, foods, meals, recipes = []} = data;
    view.innerHTML = `<div class="row"><h1>Nutrition</h1>
        <div class="actions">${button('targets', 'Targets', 'target')}
        ${button('meal', 'Log meal', 'plus', '', 'primary')}</div></div>
        <div class="grid">
            <section class="panel stack">
                <h2>Today’s calories</h2><div class="stat">${amount(today.kcal, 'kcal')}</div>
                ${today.target_kcal ? progress('Daily target', today.kcal, today.target_kcal, 'kcal') :
                    '<p class="muted">No calorie target set.</p>'}
            </section>
            <section class="panel stack">
                <h2>Today’s protein</h2><div class="stat">${amount(today.protein_g, 'g')}</div>
                ${today.target_protein_g ? progress('Daily target', today.protein_g, today.target_protein_g, 'g') :
                    '<p class="muted">No protein target set.</p>'}
                ${data.grams_per_kg ? `<span class="muted">Linked to weight at ${amount(data.grams_per_kg, 'g/kg')}</span>` : ''}
            </section>
        </div>
        ${maintenance(data.maintenance)}
        <section class="panel stack">
            <div class="row"><h2>Saved foods</h2><div class="actions">
                ${foods.length ? button('recipe', 'Save meal', 'plus') : ''}
                ${button('food', 'Add food', 'plus')}</div></div>
            ${recipes.length ? '<div data-recipes></div>' : ''}
            <div data-foods></div>
        </section>
        <section class="panel stack">
            <div class="row"><h2>Meal history</h2>
                <label>Filter by day<input type="date" data-day></label>
            </div>
            <div class="muted" data-totals aria-live="polite"></div>
            <div data-meals></div>
        </section>`;
    savedItems(view.querySelector('[data-foods]'), foods, 'food');
    if (recipes.length) savedItems(view.querySelector('[data-recipes]'), recipes, 'recipe');
    const day = view.querySelector('[data-day]');
    day.onchange = () => {
        const entries = day.value ? meals.filter(row => localInput(row.logged_at).slice(0, 10) === day.value) : meals;
        const total = key => entries.reduce((sum, row) => sum + (row[key] ?? 0), 0);
        view.querySelector('[data-totals]').textContent = day.value && entries.length ?
            `${amount(total('kcal'), 'kcal')} · ${amount(total('protein_g'), 'g')} protein` : '';
        table(view.querySelector('[data-meals]'), ['Food', 'Intake', ''], entries,
            row => [`${esc(row.note || 'Meal')}<small>${esc(dateTime(row.logged_at))}</small>`,
                    `${amount(row.kcal, 'kcal')}<small>${amount(row.protein_g, 'g')} protein</small>`,
                    controls('meal', row.id, row.note || 'meal')],
            'No meals logged.');
    };
    day.onchange();
}

export function renderFitness(view, tab, data) {
    const page = document.createElement('div');
    page.className = 'stack';
    if (tab === 'training') training(page, data);
    else nutrition(page, data);
    view.replaceChildren(page);
    page.addEventListener('click', event => {
        let btn = event.target.closest('[data-do]');
        if (!btn && !event.target.closest('button, a, input, select, label') && !window.getSelection()?.toString()) {
            btn = event.target.closest('.workout')?.querySelector('.workout-title');
        }
        if (!btn) return;
        const {do: action, index: i} = btn.dataset;
        if (action === 'hevy') return showHevyWorkout(data.hevy.workouts[i], data.apple[btn.dataset.apple], btn);
        if (action === 'sync') return syncStrava(btn);
        if (action === 'apple') return importApple();
        if (action === 'route') return showRoute(data.apple[i]);
        const [kind, op] = action.split('-');
        const list = {
            cardio: data.cardio, goal: data.goals, program: data.programs, food: data.foods, recipe: data.recipes,
        }[kind];
        const item = i === '' ? null : list ? list[i] :
            (kind === 'lift' ? data.lifts : data.meals).find(row => String(row.id) === i);
        if (op === 'delete') {
            const name = item.equipment || item.name || item.activity || item.note || 'this meal';
            return confirmDelete(`Delete ${kind} “${name}”?`,
                {action: kind + '_delete', id: item.id, equipment: item.equipment, name: item.name});
        }
        if (kind === 'lift' || kind === 'goal') liftForm(data, item, kind === 'goal');
        if (kind === 'cardio') cardioForm(item);
        if (kind === 'program') op === 'log' ? cardioForm(null, item) : programForm(item);
        if (kind === 'food') op === 'log' ? logFood(item) : foodForm(item);
        if (kind === 'recipe') op === 'log' ? logFood(item) : recipeForm(item);
        if (kind === 'meal') mealForm(item);
        if (kind === 'targets') targetForm(data.targets, data.grams_per_kg);
    });
}
