import {date, dateTime, duration, esc, fmt, icon, request} from './ui.js';

const workerStates = new Map([
  ['running', 'Running'], ['starting', 'Starting'], ['restarting', 'Restarting'],
  ['stopped', 'Stopped'], ['quarantined', 'Quarantined'], ['not_configured', 'Not set up']
]);
const postKinds = new Map([
  ['workout', 'Workout'], ['backfill', 'Backfill'], ['history', 'History'], ['correction', 'Correction']
]);
const syncIssues = new Map([
  ['auth', 'Key rejected'], ['fetch', 'Fetch failed'], ['unreadable', 'Key unreadable']
]);
const count = (n, label) => `${n.toLocaleString('en-AU')} ${label}${n === 1 ? '' : 's'}`;
const handle = account => account.hevy_username ? '@' + account.hevy_username.replace(/^@/, '') : '';

function metrics({bridge, accounts, posts, tracking}) {
  const state = bridge.disabled ? 'Disabled' : workerStates.get(bridge.state) || 'Unknown';
  const feed = bridge.feed_configured ? 'Feed configured' : 'No feed configured';
  const interval = bridge.poll_minutes > 0 ? ` · ${Number(bridge.poll_minutes)} min poll` : '';
  const keys = accounts.filter(a => a.key_saved).length;
  const workouts = accounts.reduce((sum, a) => sum + Number(a.workouts), 0);
  const sent = posts.filter(p => p.status === 'sent').length;
  const failed = posts.filter(p => p.status === 'failed').length;
  const card = (symbol, label, value, caption, tone) => `<div class="panel hevy-${tone}">
    <div class="metric-title"><span class="mark">${icon(symbol)}</span>${label}</div>
    <div class="stat metric-stat">${value}</div><small>${caption}</small></div>`;
  return `<div class="metrics hevy-metrics">
    ${card('refresh', 'Discord bridge', state, feed + interval, state === 'Running' ? 'online' : 'warning')}
    ${card('lock', 'API keys saved', keys, count(accounts.length, 'linked account'), 'blue')}
    ${card('dumbbell', 'Workouts imported', workouts.toLocaleString('en-AU'), 'Across linked accounts', 'purple')}
    ${card('chart', 'Discord posts sent', tracking ? sent : '—', tracking
      ? `${failed} failed · ${count(posts.length, 'recent attempt')}` : 'Tracking unavailable', failed ? 'failed' : 'online')}
  </div>`;
}

function scaleSetting({scale_volume_available}) {
  if (scale_volume_available !== true) return '';
  return `<section class="panel hevy-scale">
    <label><input type="checkbox" data-hevy-scale aria-describedby="hevy-scale-help">
      <strong>Use my scale for Hevy volume</strong></label>
    <small id="hevy-scale-help">Use the latest Home Assistant weigh-in before each workout to estimate
      bodyweight exercise volume for your profile and future Discord posts.
      Only the volume total reflects your weigh-in on Discord. Someone could infer your weight from the sets.</small>
    <small role="status" data-scale-status></small>
  </section>`;
}

function accountsPanel(accounts) {
  return `<section class="panel hevy-accounts"><h2>Linked accounts</h2>
    ${accounts.length ? `<small>Refresh reads saved data without testing API keys or starting a sync.</small>
      ${accounts.map(a => `<article class="hevy-account">
        <div><div class="actions"><h3>${esc(a.name)}</h3>${a.owner ? '<span class="tag">You</span>' : ''}</div>
          <small>${esc(handle(a))}</small></div>
        <div>${a.key_saved ? '<span class="tag">Key saved</span>' : '<span class="tag hevy-warning">No key saved</span>'}
          <small>Linked ${date(a.linked_at)}</small></div>
        <div><small>Last sync</small>${a.last_synced_at ? dateTime(a.last_synced_at) : 'Never synced'}
          ${syncIssues.has(a.sync_issue) ? `<small class="danger">${syncIssues.get(a.sync_issue)}</small>` : ''}</div>
        <div><small>Last import</small>${a.last_imported_at ? dateTime(a.last_imported_at) : 'No imports'}</div>
        <div><small>Workouts</small><strong>${esc(a.workouts.toLocaleString('en-AU'))}</strong></div>
      </article>`).join('')}` :
      '<p class="empty">No linked accounts yet. Use /hevy link in a Discord DM with the bot to connect Hevy.</p>'}
  </section>`;
}

function postRow(post, name) {
  const sent = post.status === 'sent';
  const kind = postKinds.get(post.kind) || 'Post';
  const badge = sent ? '<span class="tag">Sent</span>' : '<span class="tag hevy-failed">Failed</span>';
  const link = sent && /^https:\/\/discord\.com\/channels\/\d+\/\d+\/\d+$/.test(post.url)
    ? `<a class="link" href="${esc(post.url)}" target="_blank" rel="noopener noreferrer">Open post ↗</a>` : '';
  return `<article class="hevy-event">
    <div><small>${esc(name)} · ${kind}</small><h3>${esc(post.title || 'Hevy ' + kind.toLowerCase())}</h3>
      <small>${dateTime(post.at)}</small></div>
    <div>${badge}${link}</div>
  </article>`;
}

function workoutStats(stats) {
  if (!stats) return '';
  const values = [];
  const {exercise_count, set_count, warmup_set_count, total_reps, volume_kg, distance_m, best_rpe} = stats;
  if (Number.isFinite(exercise_count)) values.push(count(exercise_count, 'exercise'));
  if (Number.isFinite(set_count)) values.push(count(set_count, 'set') +
    (Number.isFinite(warmup_set_count) ? ` (${count(warmup_set_count, 'warm-up')})` : ''));
  if (Number.isFinite(total_reps)) values.push(count(total_reps, 'rep'));
  if (Number.isFinite(volume_kg)) {
    const label = stats.volume_source === 'partial' ? 'external load' :
      stats.volume_source === 'scale' ? 'estimated volume (scale)' : 'volume';
    values.push(`${volume_kg.toLocaleString('en-AU', {maximumFractionDigits:1})} kg ${label}`);
  }
  if (Number.isFinite(distance_m)) values.push(distance_m >= 1000 ?
    `${(distance_m / 1000).toLocaleString('en-AU')} km` : `${distance_m} m`);
  if (Number.isFinite(best_rpe)) values.push(`Peak RPE ${best_rpe}`);
  return values.length ? `<div class="hevy-stats">${values.map(v => `<span>${esc(v)}</span>`).join('')}</div>` : '';
}

function importRow(item, name) {
  const elapsed = item.stats?.duration_seconds;
  return `<article class="hevy-event hevy-import">
    <div><small>${esc(name)}${item.started_at ? ' · ' + date(item.started_at) : ''}</small>
      <h3>${esc(item.title || 'Hevy workout')}</h3></div>
    ${Number.isFinite(elapsed) ? `<span class="tag hevy-blue">${duration(elapsed)}</span>` : ''}
    ${workoutStats(item.stats)}
    <small>Imported ${dateTime(item.imported_at)}${item.lifts_linked == null ? '' : ` · ${esc(count(item.lifts_linked, 'lift'))} linked`}</small>
  </article>`;
}

function activity({accounts, posts, imports, tracking}, selected) {
  const names = new Map(accounts.map(a => [a.user_id, a.name]));
  function panel(title, items, row, empty) {
    const rows = items.filter(item => !selected || item.user_id === selected)
      .map(item => row(item, names.get(item.user_id) || 'Discord user'));
    return `<section class="panel hevy-events"><div class="row"><h3>${title}</h3><small>${rows.length}</small></div>
      ${rows.length ? rows.slice(0, 5).join('') : `<p class="empty">${empty}</p>`}
      ${rows.length > 5 ? `<details><summary>Older ${title.toLowerCase()} (${rows.length - 5})</summary>${rows.slice(5).join('')}</details>` : ''}
    </section>`;
  }
  const suffix = selected ? ' for this account.' : '.';
  return panel('Discord posts', posts, postRow, tracking
    ? 'No recent Discord posts recorded' + suffix : 'Discord post tracking is unavailable.') +
    panel('Workout imports', imports, importRow, 'No recent workout imports' + suffix);
}

export async function renderHevy(view) {
  view.innerHTML = `<div class="row"><h1>Hevy</h1><div class="actions">
    <a class="button" href="/settings#hevy">${icon('settings')} Bridge settings</a>
    <button data-hevy-refresh>${icon('refresh')} Refresh</button></div></div>
    <p class="muted" role="status" data-hevy-status></p><div class="stack" data-hevy-content></div>`;
  const button = view.querySelector('[data-hevy-refresh]');
  const status = view.querySelector('[data-hevy-status]');
  const content = view.querySelector('[data-hevy-content]');
  let selected = '';
  let scale, enabled;
  async function saveScale() {
    if (button.disabled || scale.disabled) return;
    button.disabled = scale.disabled = true;
    const feedback = content.querySelector('[data-scale-status]');
    feedback.textContent = 'Saving…';
    try {
      const result = await request('/api/hevy/scale-volume', {enabled:scale.checked});
      if (typeof result?.enabled !== 'boolean') throw new Error();
      enabled = scale.checked = result.enabled;
    } catch {
      scale.checked = enabled;
      button.disabled = scale.disabled = false;
      feedback.textContent = 'Couldn’t confirm this change. Refresh to check the saved setting.';
      scale.focus({preventScroll:true});
      return;
    }
    const refreshed = await update();
    if (!scale) return; // The owner may have unlinked Hevy during the refresh.
    const message = enabled ? 'Scale estimates are on.' : 'Scale estimates are off.';
    content.querySelector('[data-scale-status]').textContent = refreshed ? message :
      message + ' Refresh to see updated totals.';
    scale.focus({preventScroll:true});
  }
  async function update() {
    button.disabled = true;
    if (scale) scale.disabled = true;
    status.textContent = 'Loading Hevy…';
    try {
      const data = await request('/api/hevy/overview');
      if (!data.accounts.some(a => a.user_id === selected)) selected = '';
      content.innerHTML = `${metrics(data)}${scaleSetting(data)}${accountsPanel(data.accounts)}
        <div class="row hevy-filter"><div><h2>Recent activity</h2>
          <small>Up to 50 recent records per list across all accounts. Older Discord posts may be missing.</small></div>
          <label>Filter by account<select><option value="">All accounts</option>
            ${data.accounts.map(a => `<option value="${esc(a.user_id)}">${esc(a.name)} ${esc(handle(a))}</option>`).join('')}
          </select></label></div>
        <div class="grid hevy-activity"></div>`;
      scale = content.querySelector('[data-hevy-scale]');
      if (scale) {
        enabled = scale.checked = data.scale_volume === true;
        scale.onchange = saveScale;
      }
      const filter = content.querySelector('select');
      const lists = content.querySelector('.hevy-activity');
      filter.value = selected;
      filter.onchange = () => {
        selected = filter.value;
        lists.innerHTML = activity(data, selected);
      };
      filter.onchange();
      status.textContent = 'Updated at ' + fmt(Date.now(), {hour:'numeric', minute:'2-digit', second:'2-digit'});
      return true;
    } catch {
      status.textContent = content.innerHTML ? 'Refresh failed. Showing the previous snapshot.' :
        'Couldn’t load Hevy. Use Refresh to try again.';
      return false;
    } finally {
      button.disabled = false;
      if (scale) scale.disabled = false;
    }
  }
  button.onclick = update;
  await update();
}
