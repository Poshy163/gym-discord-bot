// Shared controls and local time formatting for the personal journal.
const paths = {
  route:'M7 6a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0ZM7 6h10a3 3 0 0 1 0 6H7a3 3 0 0 0 0 6h10m5 0a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0Z',
  upload:'M12 16V3m-5 5 5-5 5 5M4 15v5h16v-5',
  hevy:'M3 12h3l3-7 5 14 3-7h4M3 5v14M21 5v14',
  home: 'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
  scale: 'M7 3h10q4 0 4 4v10q0 4-4 4H7q-4 0-4-4V7q0-4 4-4ZM7 9q5-4 10 0l-2 3q-3-2-6 0zM12 11l1-3',
  dumbbell: 'M6 6v12H3V6zM18 6h3v12h-3zM9 4v16H6V4zM15 4h3v16h-3zM9 12h6M1 12h2M21 12h2',
  apple: 'M12 8C2 2-1 14 7 21c2 2 3-1 5 0 3 0 4 2 6-1 6-9 2-16-6-12ZM12 7q0-5 5-5-1 5-5 5ZM12 8 9 4',
  settings: 'M9 3l1-2h4l1 3 2 1 3-.5 2 4-2 2v3l2 2-2 4-3-.5-2 1-1 3h-4l-1-3-2-1-3 .5-2-4 2-2v-3l-2-2 2-4L7 5zM16 12a4 4 0 1 1-8 0 4 4 0 0 1 8 0',
  plus: 'M5 12h14M12 5v14', close:'M6 6l12 12M18 6 6 18',
  chevron:'M9 5l7 7-7 7', exit:'M10 4H4v16h6M10 12h11M16 7l5 5-5 5',
  edit:'M4 16 16 4l4 4L8 20l-5 1zM13 7l4 4',
  trash:'M3 6h18M9 6V3h6v3M6 6l1 15h10l1-15M10 10v7m4 0v-7',
  refresh:'M20 10a8 8 0 0 0-14-4L3 9m0-6v6h6M4 14a8 8 0 0 0 14 4l3-3m0 6v-6h-6',
  sun:'M17 12a5 5 0 1 1-10 0 5 5 0 0 1 10 0M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1 1m12 12 1 1M5 19l1-1M18 6l1-1',
  moon:'M21 14A9 9 0 0 1 10 3a9.2 9.2 0 1 0 11 11Z',
  heart:'M12 21 4 13C-3 5 6 0 12 7c6-7 15-2 8 6z',
  target:'M21 12a9 9 0 1 1-9-9M17 12a5 5 0 1 1-5-5M12 12 21 3m-5 1v4h4',
  flame:'M13 2c2 8 8 8 6 15a8 8 0 0 1-15-3c0-3 2-5 4-7v5c5-3 5-7 5-10z',
  drop:'M12 2c-3 5-7 9-7 13a7 7 0 0 0 14 0c0-4-4-8-7-13z',
  chart:'M4 4v16h16M7 15l4-5 3 2 6-7',
  download:'M12 3v12M7 10l5 5 5-5M4 16v5h16v-5',
  lock:'M5 10h14v11H5zM8 10V7a4 4 0 0 1 8 0v3M12 14v3',
};
export const icon = name => `<svg width="18" height="18" viewBox="0 0 24 24" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" fill="none" aria-hidden="true"><path d="${paths[name] || paths.chart}"/></svg>`;
export const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({
  '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'
})[c]);

let zone = 'UTC';
let refresh;
const formatters = new Map();
export function configure(timezone, load) {
  if (timezone !== zone) formatters.clear();
  zone = timezone;
  refresh = load;
}
export function reload() { return refresh(); }
// Only cache the handful of display formats, never the underlying readings.
function formatter(locale, options) {
  const key = locale + JSON.stringify(options);
  if (!formatters.has(key)) {
    formatters.set(key, new Intl.DateTimeFormat(locale, {...options, timeZone:zone}));
  }
  return formatters.get(key);
}
export function fmt(value, options) {
  const d = new Date(value);
  if (value == null || isNaN(d)) return '—';
  return formatter('en-AU', options).format(d);
}
export const date = iso => fmt(iso, {day:'numeric',month:'short',year:'numeric'});
export const dateTime = iso => fmt(iso, {day:'numeric',month:'short',year:'numeric',hour:'numeric',minute:'2-digit'});
export function duration(seconds) {
  if (seconds == null) return '—';
  const s = Math.round(seconds);
  const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60;
  return [h && h + 'h', m && m + 'm', (s % 60 || !s) && s % 60 + 's'].filter(Boolean).join(' ');
}
export function localInput(iso) {
  const parts = formatter('sv-SE',{year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'});
  return parts.format(new Date(iso ?? Date.now())).replace(' ','T');
}
export async function request(path, payload) {
  const response = await fetch(path, payload === undefined ? {} : {
    method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)
  });
  if (response.status === 401) {
    location.assign('/login?next=' + encodeURIComponent(location.pathname));
    throw new Error('Sign in again to continue.');
  }
  const isJson = response.headers.get('Content-Type')?.includes('application/json');
  const result = isJson ? await response.json() : await response.text();
  if (!response.ok) throw new Error(result.error || (response.status < 500 && result) || 'Could not complete the request. Try again.');
  return result;
}
let timer;
export function toast(text) {
  const el = document.getElementById('toast');
  el.textContent = text;
  clearTimeout(timer);
  timer = setTimeout(()=>el.textContent = '', 4200);
}
export async function mutate(payload) {
  await request('/api/log', payload);
  await reload();
  toast('Journal updated');
}
export function dialog(title, fields, save, submitLabel = 'Save') {
  const el = document.querySelector('#dialog');
  el.innerHTML = `<form><div class="row"><h2 id="dialog-title">${esc(title)}</h2>
    <button class="icon" type="button" data-close aria-label="Close">${icon('close')}</button></div>
    ${fields}<p class="danger" role="alert" hidden></p>
    <div class="actions"><button type="button" data-close>Cancel</button>
    <button class="${submitLabel === 'Delete' ? 'danger' : 'primary'}" type="submit">${esc(submitLabel)}</button></div></form>`;
  const form = el.querySelector('form');
  const error = el.querySelector('[role=alert]');
  for (const button of form.querySelectorAll('[data-close]')) button.onclick = () => el.close();
  el.onclose = () => { if (!el.open) el.replaceChildren(); };
  el.showModal();
  form.onsubmit = async event => {
    event.preventDefault();
    const submit = form.querySelector('[type=submit]');
    if (submit.disabled) return;
    submit.disabled = true;
    try {
      await save(Object.fromEntries(new FormData(form)), form);
      if (el.contains(form)) el.close();
    } catch (err) {
      error.textContent = err.message;
      error.hidden = false;
    } finally { submit.disabled = false; }
  };
  return form;
}
export function confirmDelete(message, payload) {
  return dialog('Delete entry?', `<p>${esc(message)}</p>`, () => mutate(payload), 'Delete');
}
