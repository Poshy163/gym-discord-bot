import {esc, icon, date, dateTime, fmt, localInput, request, configure, toast, dialog, confirmDelete, mutate} from './ui.js';
import {renderFitness, workoutHistory} from './fitness.js';
import {renderHevy} from './hevy.js';
import {renderHealth} from './health.js';
import {mapboxCredit} from './street-map.js';
import {phonePanel} from './phone.js';

const $ = s => document.querySelector(s);
const view = $('#view');
const tab = location.pathname.slice(1) || 'overview';
const active = document.querySelector('nav a[href="/' + tab + '"]');
active?.setAttribute('aria-current','page');
document.title = active.textContent + ' · Gym Journal';
if (location.search) history.replaceState({}, '', location.pathname + location.hash);
for (const el of document.querySelectorAll('[data-icon]')) {
  el.insertAdjacentHTML('afterbegin',icon(el.dataset.icon));
}
function setTheme(name) {
  document.documentElement.dataset.theme = name;
  $('#theme').innerHTML = icon(name === 'light' ? 'moon' : 'sun');
}
// Browsers may deny access to site storage or only allow reads.
let theme;
try { theme = localStorage.getItem('journal-theme'); } catch { /* Use the default. */ }
setTheme(theme === 'light' ? 'light' : 'dark');
$('#theme').onclick = () => {
  const next = document.documentElement.dataset.theme === 'light' ? 'dark' : 'light';
  setTheme(next);
  try { localStorage.setItem('journal-theme', next); } catch { /* Keep the in-page choice. */ }
};
$('#refresh').onclick = () => load();
let data, plotObserver, period = 0, selected = 'weight', page = 0;
const DAY = 86400000;
const colors = ['var(--amber)','var(--purple)','var(--blue)','var(--accent)'];
const mark = (name,color='var(--accent)') => `<span class="mark" style="--color:${color}">${icon(name)}</span>`;
const heading = (name,symbol,color) => `<div class="actions">${mark(symbol,color)}<h2>${esc(name)}</h2></div>`;
const delta = (value, precision=2) => (value > 0 ? '+' : '') + value.toFixed(precision);
const stamp = (d) => fmt(d, {day:'numeric',month:'short'});
const metricList = () => data.metrics.filter(m=>m.points.length).sort((a,b)=>{
  const order = ['body_fat_pct','muscle_mass_kg','body_water_pct','bmi'];
  const rank = m => order.includes(m.key) ? order.indexOf(m.key) : 99;
  return rank(a) - rank(b);
});
function drawChart(series, metric) {
  const chart = $('#chart');
  if (!series.length) {
    chart.innerHTML = '<div class="empty">No readings in this period. Choose a longer range or log a weigh-in.</div>';
    return;
  }
  const weights = metric.key === 'weight';
  const goal = weights && data.goal;
  const average = weights && series.length > 1;
  const points = series.map(([time,value])=>[+new Date(time),value]);
  const rolling = [];
  if (average) {
    const all = metric.points === series ? points : metric.points.map(([time,value])=>[+new Date(time),value]);
    let left = 0, sum = 0;
    all.forEach(([time, value],i)=>{
      sum += value;
      while (all[left][0] <= time - 7*DAY) sum -= all[left++][1];
      if (time >= points[0][0]) rolling.push([time, sum/(i-left+1)]);
    });
  }
  // Large histories can exceed the engine's argument limit for Math.min(...values).
  let low = Infinity, high = -Infinity;
  for (const list of [points, rolling]) for (const [, value] of list) {
    low = Math.min(low, value);
    high = Math.max(high, value);
  }
  const padding = Math.max(0.2,(high-low)*.18);
  // A distant goal should not compress a subtle change in weight into a flat line.
  const showGoal = goal && goal >= low-padding*2 && goal <= high+padding*2;
  if (showGoal) { low = Math.min(goal,low); high = Math.max(goal,high); }
  low -= padding;
  high += padding;
  const [start,end] = [points[0][0],points.at(-1)[0]];
  $('#legend').innerHTML = `<span>${esc(metric.name)}</span>${average ? '<span class="avg">7-day average</span>' : ''}${showGoal ? '<span class="goal">Goal</span>' : ''}`;
  function draw() {
    const W = chart.clientWidth, H = chart.clientHeight;
    const pad = high >= 1000 ? 52 : 42, base = H-30, right = W-9;
    const x = t=> end===start ? (pad+right)/2 : pad+(t-start)/(end-start)*(right-pad);
    const y = v=> base-(v-low)/(high-low)*(base-12);
    const line = list => list.map(([t,v],i)=>`${i?'L':'M'}${x(t).toFixed(1)},${y(v).toFixed(1)}`).join(' ');
    let svg = `<defs><linearGradient id="shade" x1="0" x2="0" y1="0" y2="1">
      <stop stop-color="var(--accent)" stop-opacity=".25"/><stop offset="100%" stop-color="var(--accent)" stop-opacity=".008"/></linearGradient></defs>`;
    for(let i=0;i<5;i++) {
      const val = low + i/4*(high-low);
      svg += `<path d="M${pad} ${y(val)}H${right}" stroke="var(--grid)" stroke-dasharray="3 4"/>
        <text x="0" y="${y(val)+4}">${val.toFixed(high-low < 12 ? 1 : 0)}</text>`;
    }
    const ticks = Math.max(1,Math.min(Math.floor(W/78),Math.floor((end-start)/DAY)+1,6));
    for(let i=0;i<ticks;i++) {
      const t = ticks===1 ? start : start+(end-start)*i/(ticks-1);
      svg += `<text x="${x(t)}" y="${H-6}" text-anchor="${i===ticks-1 && i ? 'end' : i || ticks===1 ? 'middle':'start'}">${esc(end-start > 360*DAY ? fmt(t,{month:'short',year:'2-digit'}) : stamp(t))}</text>`;
    }
    if(showGoal) svg += `<path d="M${pad} ${y(goal)}H${right}" stroke="var(--muted)" stroke-dasharray="4 5"/>`;
    svg += `<path d="${line(points)} L${x(end)} ${base} H${x(start)} Z" fill="url(#shade)"/>
      <path d="${line(points)}" stroke="var(--accent)" fill="none" stroke-width="2.5" stroke-linejoin="round"/>`;
    if(average) svg += `<path d="${line(rolling)}" stroke="var(--purple)" fill="none" stroke-width="1.8" stroke-linejoin="round" stroke-dasharray="5 5"/>`;
    if(points.length < 50) svg += points.map(([t,v])=>`<circle cx="${x(t)}" cy="${y(v)}" r="2.8" fill="var(--accent)"/>`).join('');
    chart.innerHTML = `<svg width="100%" height="100%" aria-hidden="true">${svg}
      <circle id="dot" cx="${x(end)}" cy="${y(points.at(-1)[1])}" r="5" fill="var(--accent)" stroke="var(--card)" stroke-width="2"/></svg><div class="chart-tip" hidden></div>`;
    const tip = chart.querySelector('.chart-tip'), dot = $('#dot');
    const show = (i,hover) => {
      const [t,v] = points[i];
      dot.setAttribute('cx',x(t)); dot.setAttribute('cy',y(v));
      tip.hidden = !hover;
      if(!hover) return;
      tip.innerHTML = `${esc(dateTime(t))}<b>${v.toFixed(metric.precision)} ${esc(metric.unit)}</b>${average?`Avg ${rolling[i][1].toFixed(2)} kg`:''}`;
      tip.style.left = Math.max(0,Math.min(W-tip.offsetWidth,x(t)-tip.offsetWidth/2))+'px';
      tip.style.top = Math.max(0,y(v)-tip.offsetHeight-10)+'px';
    };
    chart.onpointermove = e=>{
      const pos = e.clientX-chart.getBoundingClientRect().left;
      const idx = points.reduce((best,p,i)=>Math.abs(x(p[0])-pos)<Math.abs(x(points[best][0])-pos)?i:best,0);
      show(idx,true);
    };
    chart.onpointerleave = ()=> show(points.length-1,false);
  }
  plotObserver = new ResizeObserver(draw);
  plotObserver.observe(chart);
  draw();
}

function renderChart() {
  plotObserver?.disconnect();
  const metric = selected==='weight' ? {
    key:'weight',name:'Weight',unit:'kg',precision:2,points:data.weights.map(r=>[r.recorded_at,r.weight_kg])
  } : data.metrics.find(m=>m.key===selected);
  const points = metric.points;
  const last = points.at(-1);
  const series = period ? points.filter(([t])=> +new Date(t)>=Date.now()-period*DAY) : points;
  const change = series.length>1 ? series.at(-1)[1]-series[0][1] : null;
  $('#plot-panel').innerHTML = `<div class="row"><h2>${selected==='weight' ? 'Bodyweight' : esc(metric.name)}</h2>
      <div class="period" role="group" aria-label="Chart range">${[[30,'30D'],[90,'90D'],[365,'1Y'],[0,'All']].map(([n,label])=>`<button aria-pressed="${n===period}" data-period="${n}">${label}</button>`).join('')}</div></div>
    <div class="chart-head"><div class="stat">${last ? last[1].toFixed(metric.precision) : '—'} <span class="unit">${esc(metric.unit)}</span></div>
    ${change===null ? '' : `<span class="tag">${delta(change,metric.precision)} ${esc(metric.unit)}</span>
    <span class="muted">since ${stamp(series[0][0])}</span>`}</div>
    <small>${last ? 'Last reading · '+dateTime(last[0]) : 'No readings yet'}</small>
    <div class="chart" id="chart" role="img" aria-label="${esc(metric.name)} trend over ${series.length} measurements"></div>
    <div class="legend" id="legend"></div>`;
  document.querySelectorAll('[data-period]').forEach(el=>el.onclick=()=>{period=Number(el.dataset.period);renderChart();});
  drawChart(series,metric);
}
function spark(points) {
  const recent = points.slice(-30), vals=recent.map(p=>p[1]);
  const min=Math.min(...vals),max=Math.max(...vals);
  const path=vals.map((v,i)=>`${i?'L':'M'}${200*i/Math.max(1,vals.length-1)} ${max===min ? 20:38-34*(v-min)/(max-min)}`).join(' ');
  return `<svg class="spark" viewBox="0 0 200 42" preserveAspectRatio="none" aria-hidden="true">
    <path d="${path}" stroke="currentColor" fill="none" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" vector-effect="non-scaling-stroke"/></svg>`;
}
function composition(full) {
  const list = full ? metricList() : metricList().slice(0,4);
  return `<div class="row section"><h2>Body composition</h2>${full ? '<small>Scale estimates</small>' : '<a class="link" href="/weight">View all '+icon('chevron')+'</a>'}</div>
    ${!list.length ? '<div class="panel muted">Connect a scale in Settings or add composition values with a weigh-in.</div>' :
      `<div class="metrics">${list.map((m,i)=>{
        const [t,v]=m.points.at(-1), prev=m.points.at(-2)?.[1], color=colors[i%4];
        return `<article class="panel tap" role="button" tabindex="0" data-metric="${m.key}" style="--color:${color}">
          <div class="metric-title">${mark(['flame','dumbbell','drop','chart'][i%4],color)}${esc(m.name)}</div>
          <div class="stat metric-stat">${v.toFixed(m.precision)} <span class="unit">${esc(m.unit)}</span></div>
          ${spark(m.points)}<div class="row"><small>${stamp(t)}</small><small>${prev===undefined ? 'First reading' : delta(v-prev,m.precision)+' '+esc(m.unit)}</small></div></article>`;
      }).join('')}</div>`}`;
}
function goalPanel() {
  const {goal,weights}=data, current=weights.at(-1)?.weight_kg, start=weights[0]?.weight_kg;
  let content = '<p class="muted">Set a weight goal to see your progress here.</p>';
  if(goal && current) {
    const pct = start===goal ? (current===goal?100:0) : Math.max(0,Math.min(100,Math.round(100*(current-start)/(goal-start))));
    const remaining = Math.abs(goal-current);
    content = `<div class="row"><div><div class="stat">${goal} <span class="unit">kg</span></div>
        <small>${!remaining ? 'At your goal' : remaining.toFixed(2)+' kg '+(current > goal ? 'above' : 'below')+' goal'}</small></div>
        <div class="ring"><svg viewBox="0 0 90 90"><circle cx="45" cy="45" r="39" fill="none" stroke="var(--grid)" stroke-width="7"/>
          <circle cx="45" cy="45" r="39" fill="none" stroke="var(--accent)" stroke-width="7" pathLength="100" stroke-dasharray="${pct} 100" stroke-linecap="round" transform="rotate(-90 45 45)"/></svg><strong>${pct}%</strong></div></div>
        <small>Starting weight · ${start} kg</small>`;
  } else if(goal) content = `<div class="stat">${goal} <span class="unit">kg</span></div><small>Log your first reading to start tracking.</small>`;
  return `<section class="panel"><div class="row">${heading('Weight goal','target')}<button class="link" id="goal">${goal?'Edit':'Set goal'}</button></div>${content}</section>`;
}
function nutrients() {
  const {kcal,protein_g,target_kcal,target_protein_g}=data.today;
  const meter=(label,n,target,unit,color)=>`<div class="meter" style="--color:${color}">
    <div class="row"><span>${label}</span><span>${Number(n.toFixed(1))} <span class="muted">${target?'/ '+target+' ':''}${unit}</span></span></div>
    <progress value="${target?n:0}" max="${target||1}" aria-label="${label}"></progress></div>`;
  return `<section class="panel"><div class="row">${heading('Nutrition today','apple','var(--amber)')}<a href="/nutrition" class="link">Log food</a></div>
    ${meter('Calories',kcal,target_kcal,'kcal','var(--amber)')}${meter('Protein',protein_g,target_protein_g,'g','var(--purple)')}</section>`;
}
function activity() {
  const list = [
    ...workoutHistory(data).map(w=>[w.start,w.name,w.source,w.hevy?'dumbbell':'heart']),
    ...data.lifts.filter(w=>!w.hevy).map(w=>[w.logged_at,w.equipment,w.weight_kg+' kg','dumbbell']),
  ].sort((a,b)=>new Date(b[0])-new Date(a[0])).slice(0,4);
  return `<section class="panel"><div class="row"><h2>Recent training</h2><a href="/training" class="link">Training ${icon('chevron')}</a></div>
    ${list.map(([t,title,source,symbol])=>`<div class="row list-item"><div class="actions">${mark(symbol,'var(--blue)')}<div><b>${esc(title)}</b><small>${date(t)}</small></div></div><span class="muted">${esc(source)}</span></div>`).join('') || '<div class="empty">Your latest workouts will appear here.</div>'}</section>`;
}
function weighInTime(row, index) {
  const minute = r => Math.floor(Date.parse(r.recorded_at) / 60000);
  const close = [data.weights[index-1],data.weights[index+1]].some(r=>r && minute(r)===minute(row));
  return close ? fmt(row.recorded_at,{day:'numeric',month:'short',year:'numeric',hour:'numeric',minute:'2-digit',second:'2-digit'}) : dateTime(row.recorded_at);
}
function historyPanel(full) {
  const total=data.weights.length, size=full ? 15 : 4;
  page = Math.min(page, Math.max(0,Math.ceil(total/size)-1));
  const end = total - page * size;
  const rows = data.weights.slice(Math.max(0,end-size),end).reverse();
  return `<section class="panel"><div class="row"><h2>${full?'Weight history':'Recent weigh-ins'}</h2>
    ${full ? `<button id="export" class="link">${icon('download')} Export CSV</button>` : '<a href="/weight" class="link">History '+icon('chevron')+'</a>'}</div>
    ${full && rows.length ? `<div class="scroll"><table><thead><tr><th>Recorded</th><th>Weight</th><th>Change</th><th>Composition</th><th>Actions</th></tr></thead>
    <tbody>${rows.map((r,i)=>{
      const prev=data.weights[total-2-page*size-i], count=data.metrics.filter(m=>m.points.some(p=>p[0]===r.recorded_at)).length;
      return `<tr><td>${weighInTime(r,total-1-page*size-i)}</td><td>${r.weight_kg.toFixed(2)} kg</td>
        <td>${prev ? delta(r.weight_kg-prev.weight_kg)+' kg':'—'}</td>
        <td>${count ? `<button class="link" data-details="${r.id}">${count} ${count===1?'metric':'metrics'}</button>`:'—'}</td>
        <td>${r.phone ? '<a href="/health" class="link">iPhone</a>' :
          `<button class="icon" data-edit="${r.id}" aria-label="Edit weight">${icon('edit')}</button>
          <button class="icon" data-remove="${r.id}" aria-label="Delete weight">${icon('trash')}</button>`}</td></tr>`;
    }).join('')}</tbody></table></div>
    <div class="row"><small>${total} weigh-ins</small><div class="actions">
    <button id="prev" ${page===0?'disabled':''}>Newer</button><button id="next" ${(page+1)*size>=total?'disabled':''}>Older</button></div></div>` :
    rows.map((r,i)=>`<div class="row list-item"><div><b>${r.weight_kg.toFixed(2)} kg</b><small>${weighInTime(r,total-1-page*size-i)}</small></div>
      <span class="muted">${data.weights[total-i-2] ? delta(r.weight_kg-data.weights[total-i-2].weight_kg)+' kg' : '—'}</span></div>`).join('') || '<div class="empty">Your first weigh-in will appear here.</div>'}</section>`;
}
function exportWeights() {
  const columns = metricList();
  const lookup = columns.map(m=>new Map(m.points));
  const rows = [['recorded_at','weight_kg',...columns.map(m=>m.key)],
    ...data.weights.map(r=>[r.recorded_at,r.weight_kg,...lookup.map(m=>m.get(r.recorded_at))])];
  const url=URL.createObjectURL(new Blob([rows.map(r=>r.join(',')).join('\r\n')],{type:'text/csv'}));
  const link=document.createElement('a');
  link.href=url; link.download='weigh-ins.csv'; link.click();
  setTimeout(()=>URL.revokeObjectURL(url),1000);
}
function weightForm(row) {
  const details = row ? `<small>${dateTime(row.recorded_at)} · This preserves the timestamp and composition.</small>` :
    `<label>Recorded at (${esc(data.timezone)})<input type="datetime-local" name="recorded_at" value="${localInput()}" max="${localInput()}" required></label>
    <details><summary>Add body composition</summary><div class="grid">${data.metrics.map(m=>
    `<label>${esc(m.name)} ${esc(m.unit)}<input type="number" inputmode="decimal" min="0" step="any" name="${m.key}"></label>`).join('')}</div></details>`;
  dialog(row?'Edit weigh-in':'Log weight',`<label>Weight (kg)<input type="number" name="weight_kg" value="${row?.weight_kg??''}" step="any" min="0.01" inputmode="decimal" required autofocus></label>${details}`,
    ({weight_kg,recorded_at,...metrics})=>mutate({action:'weight',id:row?.id,weight_kg,recorded_at,metrics}),row?'Save':'Save weigh-in');
}
function renderWeight(full) {
  view.innerHTML = `<div class="row"><h1>${full?'Weight':'Overview'}</h1>
    <button class="primary" id="add">${icon('plus')} Log weight</button></div>
    ${full ? `<div class="row"><select style="width:auto;max-width:100%" id="metric" aria-label="Chart measurement">
      <option value="weight">Bodyweight</option>${metricList().map(m=>`<option value="${m.key}">${esc(m.name)}</option>`).join('')}</select>
      ${data.scale.linked&&!data.scale.disabled?`<button id="sync">${icon('refresh')} Sync scale</button>`:'<a class="link" href="/settings">Scale settings</a>'}</div>`:''}
    <div class="hero"><section class="panel chart-panel" id="plot-panel"></section>
      <div class="stack">${goalPanel()}${full ? weightStats() : nutrients()}</div></div>
    ${composition(full)}
    ${full ? '<p class="muted">Changes compare the last two readings. Hydration and measurement conditions can affect scale estimates.</p>'+historyPanel(true)
           : `<div class="grid">${historyPanel(false)}${activity()}</div>`}`;
  if (!metricList().some(m=>m.key===selected)) selected='weight';
  renderChart();
  $('#goal').onclick=()=>dialog('Weight goal',`<label>Target (kg)<input type="number" name="target_kg" min=".01" step="any" inputmode="decimal" value="${data.goal??''}"></label>
    <small>Leave blank to clear your goal.</small>`,fields=>mutate({action:'weight_goal',...fields}));
  $('#add').onclick=()=>weightForm();
  if ($('#metric')) {
    $('#metric').value=selected;
    $('#metric').onchange=e=>{selected=e.target.value;renderChart();};
  }
  if ($('#sync')) $('#sync').onclick=e=>syncScale(e.currentTarget);
  document.querySelectorAll('[data-metric]').forEach(el=>{
    el.onclick=()=>{
      if($('#metric')) {selected=el.dataset.metric; $('#metric').value=selected;}
      if (!$('#metric')) {
        const m=data.metrics.find(m=>m.key===el.dataset.metric);
        const before=m.points.slice().reverse().map(([t,v])=>`<div class="row list-item"><small>${dateTime(t)}</small><strong>${v.toFixed(m.precision)} ${esc(m.unit)}</strong></div>`).join('');
        dialog(m.name, `<a class="link" href="/weight#${m.key}">Open trend ${icon('chevron')}</a><div>${before}</div>`,()=>{},'Done');
        return;
      }
      renderChart();
      $('#plot-panel').scrollIntoView({block:'center'});
    };
    el.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();el.click();}};
  });
  if(full) {
    $('#export').onclick=exportWeights;
    if($('#prev')) {
      $('#prev').onclick=()=>{page--;renderWeight(true);};
      $('#next').onclick=()=>{page++;renderWeight(true);};
    }
    for(const el of document.querySelectorAll('[data-edit],[data-remove],[data-details]')) {
      const row=data.weights.find(r=>r.id===Number(el.dataset.edit||el.dataset.remove||el.dataset.details));
      el.onclick=()=>{
        if(el.dataset.edit) return weightForm(row);
        if(el.dataset.remove) return confirmDelete(`Remove ${row.weight_kg} kg from ${dateTime(row.recorded_at)} and its composition measurements?`, {action:'weight_delete',id:row.id});
        dialog(dateTime(row.recorded_at), `<h2>${row.weight_kg} kg</h2><div>${metricList().map(m=>{
          const point = m.points.find(([t])=>t===row.recorded_at);
          return point?`<div class="row list-item"><span>${esc(m.name)}</span><b>${point[1].toFixed(m.precision)} ${esc(m.unit)}</b></div>`:'';
        }).join('')}</div>`,()=>{},'Done');
      };
    }
  }
}
function weightStats() {
  const inWeek=data.weights.filter(r=>+new Date(r.recorded_at)>=Date.now()-7*DAY);
  const avg=inWeek.length ? (inWeek.reduce((s,r)=>s+r.weight_kg,0)/inWeek.length).toFixed(2)+' kg' : '—';
  return `<section class="panel">${heading('Weight summary','chart','var(--purple)')}
    <div class="row"><span class="muted">7-day average</span><b>${avg}</b></div>
    <div class="row"><span class="muted">All weigh-ins</span><b>${data.weights.length}</b></div>
    <div class="row"><span class="muted">Scale last synced</span><small>${dateTime(data.scale.last_synced_at)}</small></div></section>`;
}
async function syncScale(button) {
  button.disabled=true;
  button.textContent='Syncing…';
  try {
    const r=await request('/api/scale',{action:'sync'});
    await load();
    toast(r.error || `Scale synced · ${r.new} new readings, ${r.metrics} new metrics`);
  } catch(err) { toast(err.message);button.disabled=false;button.textContent='Retry sync'; }
}
function connectScale() {
  const s=data.scale;
  const form=dialog('Home Assistant scale',`<label>Server address<input name="url" value="${esc(s.url)}" placeholder="http://homeassistant.local:8123" required></label>
    <label>Long-lived access token<input type="password" name="token" autocomplete="off" ${s.url?'placeholder="Leave blank to keep saved token"':'required'}></label>
    <button type="button" id="discover">Find weight sensors</button>
    <label>Weight sensor<input list="sensors" name="entity" placeholder="sensor.my_weight" value="${esc(s.entity)}"></label>
    <datalist id="sensors"></datalist><div id="sensor-list" class="stack"></div>`,
    async fields=>{await request('/api/scale',{action:'link',...fields});await load();toast('Scale connected');},'Connect');
  const list=form.querySelector('#sensor-list'), options=form.querySelector('#sensors');
  let discovery = 0;
  form.elements.url.oninput = form.elements.token.oninput = () => {
    discovery++;
    options.replaceChildren();
    list.replaceChildren();
  };
  form.querySelector('#discover').onclick=async e=>{
    const btn=e.currentTarget;
    btn.disabled=true;
    const version=++discovery;
    const previous=form.elements.entity.value;
    options.replaceChildren();
    list.textContent='Finding weight sensors…';
    try {
      const {sensors}=await request('/api/scale',{action:'discover',...Object.fromEntries(new FormData(form))});
      if (version !== discovery) return;
      options.innerHTML=sensors.map(s=>`<option value="${esc(s.entity)}">${esc(s.name)}</option>`).join('');
      list.innerHTML=sensors.map(s=>`<button type="button" style="white-space:normal;overflow-wrap:anywhere">
        <span>${esc(s.name)}${s.entity===s.name?'':`<small>${esc(s.entity)}</small>`}</span></button>`).join('') || '<small>No weight sensors found.</small>';
      list.querySelectorAll('button').forEach((el,i)=>el.onclick=()=>{form.elements.entity.value=sensors[i].entity;});
      if(sensors.length===1 && form.elements.entity.value===previous) form.elements.entity.value=sensors[0].entity;
    } catch(err) { if (version === discovery) list.textContent=err.message; }
    finally {btn.disabled=false;}
  };
}

async function editSetting(item) {
  const {key,kind,value,secret,min,max,choices}=item;
  const label=esc(item.label), initial=esc(value);
  let control = `<input name="value" value="${initial}" type="${secret?'password':kind==='int'||kind==='float'?'number':'text'}" autocomplete="off" ${kind==='float'?'step="any"':''} ${min==null?'':'min="'+min+'"'} ${max==null?'':'max="'+max+'"'}>`;
  if(kind==='bool') {
    const on=['1','true','on','yes','y'].includes(value.toLowerCase());
    control=`<select name="value"><option value="1" ${on?'selected':''}>Yes</option><option value="0" ${on?'':'selected'}>No</option></select>`;
  } else if (kind==='enum' || kind==='tz') {
    const opts=kind==='tz'?(await request('/api/settings/timezones')).timezones:choices;
    control=`<select name="value">${opts.map(v=>`<option ${value===v?'selected':''}>${esc(v)}</option>`).join('')}</select>`;
  }
  dialog(item.label,`<label>${label}${control}</label>
    ${secret?'<p class="muted">Enter a replacement or leave blank to remove this saved credential.</p>':''}
    <small>${esc(key)} ${item.apply==='worker'?'· Apply changes to restart the Hevy bridge.':''}</small>`,
    async fields=>{await request('/api/settings',{key,value:fields.value});await load();toast('Setting saved');});
}
async function equipment() {
  const {rows}=await request('/api/hevy/equipment');
  const form=dialog('Hevy exercises',`<input id="filter" aria-label="Find exercise" placeholder="Search exercises"><div id="mapping"></div>`,()=>{},'Done');
  const draw=()=>{
    const text=form.querySelector('#filter').value.toLowerCase();
    const list=rows.filter(r=>r.hevy_title.toLowerCase().includes(text)).slice(0,40);
    $('#mapping').innerHTML=list.map((r,i)=>`<div class="list-item row"><div>${esc(r.hevy_title)}<small>${esc(r.equipment)}</small></div><button type="button" data-map="${i}">Edit</button></div>`).join('')||'<p>No matching exercises.</p>';
    form.querySelectorAll('[data-map]').forEach(btn=>btn.onclick=()=>{
      const item=list[Number(btn.dataset.map)];
      dialog(item.hevy_title,`<label>Exercise name<input name="equipment" value="${esc(item.equipment)}"></label>
        <small>Applies to future imports for all Hevy accounts. Leave blank to restore the default.</small>`,
        async fields=>{await request('/api/hevy/equipment/set',{template_id:item.template_id,...fields}); toast('Exercise updated');});
    });
  };
  form.querySelector('#filter').oninput=draw;
  draw();
}
function settingsPage(config) {
  const s=data.scale;
  const items=config.groups.flatMap(g=>g.items);
  const satellite = items.find(it=>it.key==='STRAVA_MAPBOX_TOKEN')?.is_set ?
    `<div class="stack"><small>Strava map setting · ${esc(config.legacy_map_style)}<br>
      Journal · Mapbox Satellite Streets. Preview loads one tile of Sydney Harbour using your account.</small>
      <button id="test-mapbox">Preview Mapbox</button>
      <div class="mapbox-preview" hidden>${mapboxCredit()}</div><small role="status" id="map-result"></small></div>` :
    '<small>Satellite uses EOX imagery. Add a Mapbox token for more detail and road labels.</small>';
  const section = (title,groups)=>`<details class="panel"><summary>${esc(title)}</summary>${items.filter(it=>groups.includes(it.group)).map(it=>{
    let value = it.secret ? (it.is_set?'Configured':'Not set') : it.value || '—';
    if(it.kind==='bool') value=['1','true','on','yes','y'].includes(it.value.toLowerCase())?'Yes':'No';
    return `<div class="row list-item"><div><b>${esc(it.label)}</b><small>${esc(value)}${it.pinned?' · Environment':''}${it.pending?' · Pending':''}</small></div>
      ${it.editable&&!it.pinned?`<button class="link" data-setting="${it.key}">Edit</button>`:''}</div>`;
  }).join('')}${groups.includes('strava') ? satellite : ''}</details>`;
  view.innerHTML=`<h1>Settings</h1><div class="grid"><div class="stack"><section class="panel stack">
    ${heading('Home Assistant','scale')}
    <div><strong>${s.disabled?'Paused':s.linked?'Scale connected':'Connect a scale'}</strong>
      <small>${esc(s.entity || 'Import weigh-ins and body composition from your own server.')}</small></div>
    ${s.linked ? `<p class="muted">Every ${s.poll_minutes} min · Last sync ${dateTime(s.last_synced_at)}</p>`:''}
    ${s.error?`<p class="danger">${esc(s.error)}</p>`:''}
    <div class="actions">
      ${s.linked&&!s.disabled?'<button class="primary" id="sync">Sync now</button><button id="history">Import history</button>':''}
      <button id="connect" ${s.disabled?'disabled':''}>${s.linked?'Edit link':'Connect'}</button>
      ${s.url?'<button class="danger" id="unlink">Disconnect</button>':''}
    </div></section>
    ${section('Scale import settings',['homeassistant'])}
    <section class="panel stack">${heading('My profile','lock','var(--blue)')}
      <div class="row"><strong>${esc(data.name)}</strong><button class="link" id="rename">Rename</button></div>
      <p class="muted">Your weigh-ins and body composition stay on this server. Anyone with your dashboard password can view them.</p>
      <div class="actions"><button id="password">Change password</button><form method="post" action="/logout"><button>Sign out</button></form></div>
    </section>
    ${section('Journal settings',['core','webui'])}${section('Local backups',['backup'])}</div>
    <div class="stack"><section class="panel stack" id="iphone"></section>
    <section class="panel stack" id="hevy"><div class="row">${heading('Hevy workouts','dumbbell','var(--purple)')}<a class="link" href="/hevy">View feed</a></div>
      <div><strong>${data.hevy.linked?'Hevy linked':'No Hevy account linked'}</strong>
        <small>Last workout sync · ${dateTime(data.hevy.last_synced_at)}</small></div>
      <p class="muted">Only Hevy workouts go to Discord. Use /hevy link in Discord to connect an account.</p>
      <div class="row"><span>Discord bridge</span><span class="tag">${esc(config.worker.state.replaceAll('_',' '))}</span></div>
      ${config.worker.state==='quarantined'?`<p class="danger">${esc(config.worker.headline)}</p>`:''}
      <div class="actions"><button id="restart" class="${config.pending.length?'primary':''}">${config.pending.length?'Apply & restart bridge':'Restart bridge'}</button>
      ${config.worker.state==='running'?'<button id="stop">Stop bridge</button>':''}<button id="mapping-btn">Exercise names</button></div>
    </section>${section('Hevy feed & polling',['hevy'])}${section('Discord connection',['discord','admin'])}
    ${section('Strava & Mapbox',['strava'])}</div></div>`;
  phonePanel($('#iphone'), data.phone);
  if(['#iphone','#hevy'].includes(location.hash)) $(location.hash).scrollIntoView({block:'start'});
  const on=(id,cb)=>{const el=$('#'+id);if(el) el.onclick=async()=>{try{await cb(el);}catch(err){toast(err.message);}}};
  on('sync',btn=>syncScale(btn));
  on('history',()=>dialog('Import scale history',`<label>Days to look back<input name="days" type="number" min="1" max="90" value="${s.backfill_days||14}" required></label><small>Previously imported readings are skipped.</small>`,
    async fields=>{const r=await request('/api/scale',{action:'sync',...fields});await load();toast(r.error||`Imported ${r.new} readings and ${r.metrics} composition values`);},'Import'));
  on('connect',connectScale);
  on('unlink',()=>dialog('Disconnect scale?','<p>Remove the saved connection and stop imports. All your measurements will stay in the journal.</p>',
    async()=>{await request('/api/scale',{action:'unlink'});await load();},'Disconnect'));
  on('rename',()=>dialog('Your name',`<label>Display name<input name="name" maxlength="50" required value="${esc(data.name)}"></label>`,fields=>mutate({action:'rename',...fields})));
  on('password',()=>dialog('Change password',`<label>Current password<input type="password" name="old" autocomplete="current-password" required></label>
    <label>New password<input type="password" name="new" autocomplete="new-password" minlength="12" required></label>
    <small>Use at least 12 characters. Changing this signs out all devices. An environment password stays valid until removed.</small>`,
    async fields=>{await request('/api/password',fields);location.assign('/login');}));
  on('mapping-btn',equipment);
  on('test-mapbox',async btn=>{
    const output=$('#map-result'), preview=$('.mapbox-preview'), tile=new Image();
    btn.disabled=true;
    output.textContent='Loading a sample tile…';
    tile.alt='Satellite Streets at Sydney Harbour';
    tile.src='/api/maps/satellite/15/30147/19662';
    try {
      await tile.decode();
      if(tile.naturalWidth!==512 || tile.naturalHeight!==512) throw new Error();
      preview.prepend(tile);
      preview.hidden=false;
      btn.hidden=true;
      output.textContent='Mapbox Satellite Streets is working.';
    } catch {
      output.textContent='Mapbox unavailable. Check your token, account and network. You can still select EOX on a route.';
    } finally {btn.disabled=false;}
  });
  for (const action of ['stop','restart']) on(action,async btn=>{
    btn.disabled=true;
    try {await request('/api/worker',{action});await load();toast('Hevy bridge '+(action==='stop'?'stopped':'restarting'));}
    finally {btn.disabled=false;}
  });
  document.querySelectorAll('[data-setting]').forEach(btn=>btn.onclick=()=>editSetting(items.find(it=>it.key===btn.dataset.setting)).catch(e=>toast(e.message)));
}
function chooseProfile() {
  view.innerHTML=`<h1>Choose your journal</h1><section class="panel stack">
    <p>Choose the profile that owns your saved history and scale. This is a one-time choice for this installation.</p>
    <label>Profile<select id="profile">${data.profiles.map(p=>`<option value="${esc(p.key)}">${esc(p.name)} · …${esc(p.key.slice(-4))}${p.scale?' · Home Assistant':''}</option>`).join('')}
    <option value="-1">Start a new local journal</option></select></label><div><button id="bind" class="primary">Continue</button></div></section>`;
  $('#bind').onclick=()=>dialog('Use this profile?',`<p>${esc($('#profile').selectedOptions[0].textContent)}</p><small>Other profiles remain stored separately.</small>`,
    async()=>{await request('/api/profile',{key:$('#profile').value});await load();},'Use profile');
}
let loadVersion = 0;
async function load() {
  const version = ++loadVersion;
  view.setAttribute('aria-busy','true');
  try {
    const snapshot=await request('/api/me');
    if (version !== loadVersion) return;
    data=snapshot;
    if(data.profiles) return chooseProfile();
    configure(data.timezone,load);
    $('#day').textContent=fmt(Date.now(),{weekday:matchMedia('(max-width:760px)').matches?'short':'long',day:'numeric',month:'long',year:'numeric'});
    $('#owner').textContent=data.name;
    $('#avatar').textContent=Array.from(data.name)[0].toUpperCase();
    const s=data.scale;
    $('#status').textContent=s.disabled?'Scale paused':s.error?'Sync issue':s.linked?'Scale linked':'Local journal';
    $('#status').classList.toggle('warning',!!s.error || s.disabled);
    $('#status').title=s.error || (s.linked?'Last scale sync · '+dateTime(s.last_synced_at):'Manual entries');
    if(tab==='settings') {
      const config=await request('/api/settings');
      if (version === loadVersion) settingsPage(config);
    }
    else if(tab==='training'||tab==='nutrition') renderFitness(view,tab,data);
    else if(tab==='hevy') await renderHevy(view);
    else if(tab==='health') await renderHealth(view,data);
    else renderWeight(tab==='weight');
  } catch(err) {
    if (version !== loadVersion) return;
    view.innerHTML=`<div class="panel stack" role="alert"><h2>Couldn’t load your journal</h2><p>${esc(err.message)}</p><button id="retry">Try again</button></div>`;
    $('#retry').onclick=load;
  } finally {
    if (version === loadVersion) view.setAttribute('aria-busy','false');
  }
}
if(tab==='weight' && location.hash) selected=location.hash.slice(1);
load();
