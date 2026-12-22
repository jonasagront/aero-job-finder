// Shared by every page: loading the jobs, the visitor's own list (kept in this browser), and small helpers.

export const TYPES = {intern: 'Internship', coop: 'Co-op', entry: 'Entry level'};
export const STAGES = {saved: 'Saved', applied: 'Applied', interview: 'Interview', offer: 'Offer', rejected: 'Not selected'};
export const $ = id => document.getElementById(id);
export const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
export const plural = (n, one, many) => `${n.toLocaleString()} ${n === 1 ? one : many || one + 's'}`;
export const BOOKMARK = '<svg viewBox="0 0 20 20" aria-hidden="true"><path d="M5 3h10v14l-5-3.6L5 17z"/></svg>';

const read = (k, d) => { try { return JSON.parse(localStorage.getItem(k)) ?? d; } catch { return d; } };
const write = (k, v) => { try { localStorage.setItem(k, JSON.stringify(v)); return true; } catch { return false; } };
export const store = {get: read, set: write};

// ---------- the jobs
let loading;
export function loadJobs(){
  return loading ||= fetch('data/jobs.json').then(r => {
    if(!r.ok) throw new Error(`The job list answered ${r.status}`);
    return r.json();
  }).then(d => {
    // The scan already does this; repeated here so a late scan never leaves old jobs up
    d.jobs = d.jobs.filter(j => j.p && daysAgo(j.p) <= d.days);
    d.byId = new Map(d.majors.map((m, i) => [m.id, i]));
    d.byKey = new Map(d.jobs.map(j => [j.k, j]));
    return d;
  });
}
const parts = new Map();
function crc32(str){
  let c = -1;
  for(const b of new TextEncoder().encode(str)){
    c ^= b;
    for(let i = 0; i < 8; i++) c = (c >>> 1) ^ (c & 1 ? 0xEDB88320 : 0);
  }
  return (c ^ -1) >>> 0;
}
export async function loadDetails(data, key){
  const n = String(crc32(key) % data.files).padStart(2, '0');
  if(!parts.has(n)) parts.set(n, fetch(`data/details/${n}.json?v=${encodeURIComponent(data.updated)}`).then(r => r.ok ? r.json() : {}));
  try { return (await parts.get(n))[key] || {}; }
  catch { parts.delete(n); return {}; }
}
export const majorsOf = j => j.a ? j.m.concat(j.a) : j.m;

// ---------- dates and wording
export function daysAgo(iso){
  const [y, m, d] = iso.split('-').map(Number), now = new Date();
  return Math.max(0, Math.round((Date.UTC(now.getFullYear(), now.getMonth(), now.getDate()) - Date.UTC(y, m - 1, d)) / 864e5));
}
export function ago(iso){
  const n = daysAgo(iso);
  return n === 0 ? 'today' : n === 1 ? 'yesterday' : n < 14 ? `${n} days ago` : n < 60 ? `${Math.floor(n / 7)} weeks ago` : `${Math.floor(n / 30)} months ago`;
}
export const postedText = j => j.p ? `Posted ${ago(j.p)}` : `Found ${ago(j.f)}`;
export function updatedText(iso){
  const min = Math.round((Date.now() - Date.parse(iso)) / 6e4);
  if(min < 60) return 'Updated within the last hour';
  if(min < 48 * 60){ const h = Math.round(min / 60); return `Updated ${plural(h, 'hour')} ago`; }
  return `Updated ${new Date(iso).toLocaleDateString(undefined, {month: 'long', day: 'numeric'})}`;
}
export function payText(p){
  if(!p) return '';
  const cents = p.per === 'hour' && (p.lo % 1 || p.hi % 1);
  const f = v => '$' + v.toLocaleString('en-US', {minimumFractionDigits: cents ? 2 : 0, maximumFractionDigits: cents ? 2 : 0});
  return (p.lo === p.hi ? f(p.lo) : `${f(p.lo)} to ${f(p.hi)}`) + ` per ${p.per}`;
}
export function placeText(j, max = 2){
  const l = j.l || [];
  const shown = l.slice(0, max).join('; ') + (l.length > max ? ` and ${l.length - max} more` : '');
  if(j.w === 'remote') return shown ? `Remote or ${shown}` : 'Remote';
  return (shown || 'Location not listed') + (j.w === 'hybrid' ? ' (hybrid)' : '');
}
export const jobLink = j => `jobs.html?job=${encodeURIComponent(j.k)}`;
export const safeUrl = u => /^https?:\/\//i.test(u || '') ? u : '#';

// ---------- the visitor's own list: key -> {s: stage, at: date, c, t, u, l, n: note}
const LIST = 'sjf.jobs';
let mine = read(LIST, {}) || {};
if(!read('sjf.imported', false)){
  // Marks made on this site before the redesign carry over once
  const old = read('ajf-activity', {}) || {};
  for(const [k, a] of Object.entries(old))
    if(a && !mine[k] && (a.s === 'saved' || a.s === 'applied')) mine[k] = {s: a.s, at: a.at, c: a.c, t: a.t, u: a.u, l: '', n: a.n || ''};
  if(write(LIST, mine)) write('sjf.imported', true);
}
export const myJobs = () => mine;
export const stage = k => mine[k]?.s || '';
const today = () => { const d = new Date(); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`; };
function persist(){
  if(!write(LIST, mine)) toast('This browser is blocking storage, so your list won’t be kept.');
  countMine();
}
export function setStage(j, s){
  if(!s) delete mine[j.k];
  else mine[j.k] = {...mine[j.k], s, at: today(), c: j.c, t: j.t, u: j.u, l: j.l ? placeText(j) : mine[j.k]?.l || ''};
  persist();
}
export function setNote(k, n){ if(mine[k]){ mine[k].n = n.slice(0, 1000); persist(); } }
export function mergeMine(list){
  let n = 0;
  for(const [k, v] of Object.entries(list || {})){
    if(!v || typeof v !== 'object' || !STAGES[v.s] || typeof v.t !== 'string') continue;
    if(mine[k] && (mine[k].at || '') >= (v.at || '')) continue;
    mine[k] = {s: v.s, at: String(v.at || today()), c: String(v.c || ''), t: v.t, u: safeUrl(v.u), l: String(v.l || ''), n: String(v.n || '')};
    n++;
  }
  persist();
  return n;
}
export function countMine(){
  const el = $('mine'), n = Object.keys(mine).length;
  if(el) el.textContent = n ? n : '';
}
addEventListener('storage', e => { if(e.key === LIST){ mine = read(LIST, {}) || {}; countMine(); } });

let toastTimer;
export function toast(text){
  let t = $('toast');
  if(!t){ t = document.createElement('div'); t.id = 'toast'; t.className = 'toast'; t.setAttribute('role', 'status'); document.body.append(t); }
  t.textContent = text; t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.hidden = true, 3500);
}

// ---------- form helpers
export function majorOptions(data, chosen, first = 'All majors'){
  let out = `<option value="">${first}</option>`, group = '';
  for(const m of data.majors){
    if(m.group !== group){ out += `${group ? '</optgroup>' : ''}<optgroup label="${esc(m.group)}">`; group = m.group; }
    out += `<option value="${m.id}"${m.id === chosen ? ' selected' : ''}>${esc(m.name)}</option>`;
  }
  return out + '</optgroup>';
}
export const STATE_NAMES = {AL: 'Alabama', AK: 'Alaska', AZ: 'Arizona', AR: 'Arkansas', CA: 'California', CO: 'Colorado', CT: 'Connecticut', DE: 'Delaware', DC: 'District of Columbia', FL: 'Florida', GA: 'Georgia', HI: 'Hawaii', ID: 'Idaho', IL: 'Illinois', IN: 'Indiana', IA: 'Iowa', KS: 'Kansas', KY: 'Kentucky', LA: 'Louisiana', ME: 'Maine', MD: 'Maryland', MA: 'Massachusetts', MI: 'Michigan', MN: 'Minnesota', MS: 'Mississippi', MO: 'Missouri', MT: 'Montana', NE: 'Nebraska', NV: 'Nevada', NH: 'New Hampshire', NJ: 'New Jersey', NM: 'New Mexico', NY: 'New York', NC: 'North Carolina', ND: 'North Dakota', OH: 'Ohio', OK: 'Oklahoma', OR: 'Oregon', PA: 'Pennsylvania', PR: 'Puerto Rico', RI: 'Rhode Island', SC: 'South Carolina', SD: 'South Dakota', TN: 'Tennessee', TX: 'Texas', UT: 'Utah', VT: 'Vermont', VA: 'Virginia', WA: 'Washington', WV: 'West Virginia', WI: 'Wisconsin', WY: 'Wyoming'};
export const stateOf = place => /, [A-Z]{2}$/.test(place) ? place.slice(-2) : Object.keys(STATE_NAMES).find(a => STATE_NAMES[a] === place) || '';
export function placeOptions(data){
  const n = new Map();
  for(const j of data.jobs) for(const p of j.l || []) if(p.includes(', ')) n.set(p, (n.get(p) || 0) + 1);
  const cities = [...n].filter(([, c]) => c > 1).sort((a, b) => b[1] - a[1]).slice(0, 400).map(([p]) => p);
  return ['Remote', ...Object.values(STATE_NAMES), ...cities].map(p => `<option value="${esc(p)}">`).join('');
}
countMine();
