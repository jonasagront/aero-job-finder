// The job search page. Every filter lives in the address, so a search can be bookmarked or sent to someone.
import {$, BOOKMARK, STAGES, STATE_NAMES, TYPES, ago, daysAgo, esc, jobLink, loadDetails, loadJobs, majorOptions, majorsOf,
  payText, placeOptions, placeText, plural, postedText, safeUrl, setStage, stage, stateOf, store, toast} from './core.js';

const PER_PAGE = 25;
const wide = matchMedia('(min-width: 961px)');
const LISTS = ['major', 'type', 'term', 'work', 'level'];
const LEVELS = {under: 'Undergraduate', grad: 'Master’s', phd: 'PhD'};
let data, shown = [], state, current = '', applyAsk = '';
const seen = new Set(store.get('sjf.seen', []));
const lastVisit = store.get('sjf.visit', '');

// ---------- address <-> state
function readState(){
  const p = new URLSearchParams(location.search), s = {};
  for(const k of LISTS) s[k] = (p.get(k) || '').split(',').filter(Boolean);
  for(const k of ['q', 'where', 'co', 'sort', 'job']) s[k] = (p.get(k) || '').trim();
  s.mi = p.has('mi') ? +p.get('mi') || 0 : 25;
  s.days = +p.get('days') || 0;
  s.page = Math.max(1, +p.get('page') || 1);
  for(const k of ['pay', 'nocit', 'spon']) s[k] = p.get(k) === '1';
  return s;
}
function toUrl(s){
  const p = new URLSearchParams();
  for(const k of ['q', 'where', 'co']) if(s[k]) p.set(k, s[k]);
  for(const k of LISTS) if(s[k].length) p.set(k, s[k].join(','));
  if(s.where && s.mi !== 25) p.set('mi', s.mi);
  if(s.days) p.set('days', s.days);
  for(const k of ['pay', 'nocit', 'spon']) if(s[k]) p.set(k, '1');
  if(s.sort) p.set('sort', s.sort);
  if(s.page > 1) p.set('page', s.page);
  if(s.job) p.set('job', s.job);
  const q = p.toString().replace(/%2C/g, ',');
  return 'jobs.html' + (q ? '?' + q : '');
}
function go(change, {push = true} = {}){
  state = {...state, page: 1, job: '', ...change};
  history[push ? 'pushState' : 'replaceState'](null, '', toUrl(state));
  render();
}

// ---------- matching
const fold = s => (s || '').toLowerCase().normalize('NFKD').replace(/[\u0300-\u036f]/g, '').replace(/co-op/g, 'coop');
const SAME = {swe: 'software engineer', sde: 'software engineer', ml: 'machine learning', ai: 'artificial intelligence', hr: 'human resources',
  ee: 'electrical', me: 'mechanical', aero: 'aerospace', pr: 'public relations', cs: 'computer science', ux: 'user experience', it: 'information technology'};
function index(j){
  if(j.x) return j.x;
  const majors = majorsOf(j).map(i => data.majors[i].name).join(' ');
  return j.x = {t: ' ' + fold(j.t), c: ' ' + fold(j.c), o: ' ' + fold(`${majors} ${(j.l || []).join(' ')} ${(j.tm || []).join(' ')} ${TYPES[j.y]} ${j.w || ''}`)};
}
const wordAt = (text, w) => { let i = -1; while((i = text.indexOf(w, i + 1)) >= 0) if(!/[a-z0-9]/.test(text[i - 1] || ' ')) return true; return false; };
function score(j, words){
  const x = index(j);
  let sum = 0;
  for(const w of words){
    const alt = SAME[w];
    const short = w.length < 3;
    const has = t => short ? new RegExp(`(?<![a-z0-9])${w.replace(/[^a-z0-9]/g, '\\$&')}(?![a-z0-9])`).test(t) : wordAt(t, w);
    const s = has(x.t) || (alt && x.t.includes(alt)) ? 5 : has(x.c) ? 4 : has(x.o) || (alt && x.o.includes(alt)) ? 1 : 0;
    if(!s) return 0;
    sum += s;
  }
  return sum;
}
const rad = Math.PI / 180;
function miles([a, b], [c, d]){
  const h = Math.sin((c - a) * rad / 2) ** 2 + Math.cos(a * rad) * Math.cos(c * rad) * Math.sin((d - b) * rad / 2) ** 2;
  return 7918 * Math.asin(Math.sqrt(h));
}
// What the "Where" box means: a state, a known city (with a distance), "remote", or plain text
function placeTest(text, mi){
  const w = text.trim().toLowerCase();
  if(!w || /^(united states|usa?|anywhere|u\.s\.?)$/.test(w)) return null;
  if(/^remote$/.test(w)) return {kind: 'remote', ok: j => j.w === 'remote'};
  const st = Object.keys(STATE_NAMES).find(a => a.toLowerCase() === w || STATE_NAMES[a].toLowerCase() === w);
  if(st) return {kind: 'state', ok: j => (j.l || []).some(p => stateOf(p) === st)};
  const all = Object.keys(data.places);
  const city = all.find(p => p.toLowerCase() === w) || all.filter(p => p.toLowerCase().startsWith(w.replace(/,\s*$/, '') + ',')).sort((a, b) => count(b) - count(a))[0];
  if(city){
    const at = data.places[city];
    return {kind: 'city', name: city, ok: j => (j.l || []).some(p => p === city || (mi > 0 && data.places[p] && miles(at, data.places[p]) <= mi))};
  }
  return {kind: 'text', ok: j => (j.l || []).some(p => p.toLowerCase().includes(w))};
}
let perPlace;
function count(p){
  if(!perPlace){ perPlace = new Map(); for(const j of data.jobs) for(const l of j.l || []) perPlace.set(l, (perPlace.get(l) || 0) + 1); }
  return perPlace.get(p) || 0;
}

const TESTS = {
  major: s => { const ids = s.major.map(m => data.byId.get(m)).filter(i => i !== undefined); return ids.length ? j => majorsOf(j).some(i => ids.includes(i)) : null; },
  type: s => s.type.length ? j => s.type.includes(j.y) : null,
  term: s => s.term.length ? j => (j.tm || ['none']).some(t => s.term.includes(t.replace(' ', '-').toLowerCase())) : null,
  work: s => s.work.length ? j => s.work.includes(j.w || 'site') : null,
  level: s => s.level.length ? j => s.level.includes(j.lv || 'under') : null,
  days: s => s.days ? j => daysAgo(j.p || j.f) < s.days : null,
  where: s => placeTest(s.where, s.mi)?.ok || null,
  co: s => s.co ? j => j.c.toLowerCase() === s.co.toLowerCase() : null,
  more: s => s.pay || s.nocit || s.spon ? j => (!s.pay || j.pay) && (!s.nocit || !(j.cz || j.cl)) && (!s.spon || !j.ns) : null,
};
function search(s, skip){
  const tests = Object.entries(TESTS).filter(([k]) => k !== skip).map(([, f]) => f(s)).filter(Boolean);
  return data.jobs.filter(j => tests.every(t => t(j)));
}
function run(){
  let list = search(state);
  const words = fold(state.q).split(/[^a-z0-9+#.&]+/).filter(w => w && !['in', 'the', 'and', 'for', 'at', 'of', 'job', 'jobs'].includes(w)).map(w => w.replace(/^interns(hips?)?$|^internship$/, 'intern'));
  const best = new Map();
  if(words.length) list = list.filter(j => { const n = score(j, words); if(n) best.set(j, n); return n; });
  const main = state.major.map(m => data.byId.get(m));
  const by = state.sort || (words.length || main.length ? 'relevance' : 'new');
  if(by === 'pay'){
    const hourly = j => j.pay ? j.pay.hi / {hour: 1, week: 40, month: 173, year: 2080}[j.pay.per] : -1;
    list = list.slice().sort((a, b) => hourly(b) - hourly(a));
  } else if(by === 'relevance'){
    // Title matches first, then jobs in the chosen major over ones that merely accept it; the freshest first within each
    const fit = j => (best.get(j) || 0) * 2 + (main.length && j.m.some(i => main.includes(i)) ? 3 : 0) - Math.min(8, daysAgo(j.p || j.f) / 7);
    const f = new Map(list.map(j => [j, fit(j)]));
    list = list.slice().sort((a, b) => f.get(b) - f.get(a));
  }
  return list;
}

// ---------- filters
const label = (k, s) => {
  const one = {major: m => data.majors[data.byId.get(m)]?.name || m, type: t => TYPES[t], term: t => t === 'none' ? 'Term not stated' : t.replace(/^(.)(.*)-(\d+)$/, (_, a, b, y) => a.toUpperCase() + b + ' ' + y),
    work: w => ({remote: 'Remote', hybrid: 'Hybrid', site: 'On site'})[w], level: l => LEVELS[l]}[k];
  return s[k].length === 1 ? one(s[k][0]) : `${{major: 'Majors', type: 'Job type', term: 'Term', work: 'Work setting', level: 'Degree level'}[k]} (${s[k].length})`;
};
function tally(k, of){
  const n = new Map();
  for(const j of search(state, k)) for(const v of new Set(of(j))) n.set(v, (n.get(v) || 0) + 1);
  return n;
}
const box = (k, v, text, n) => `<label><input type="checkbox" name="${k}" value="${esc(v)}"${state[k].includes(v) ? ' checked' : ''}>${esc(text)}<i>${n ? n.toLocaleString() : 0}</i></label>`;
const pick = (k, v, text) => `<label><input type="radio" name="${k}" value="${v}"${state[k] === v ? ' checked' : ''}>${esc(text)}</label>`;
const flag = (k, text) => `<label><input type="checkbox" name="${k}" data-flag${state[k] ? ' checked' : ''}>${esc(text)}</label>`;
const MENUS = {
  major(){
    const n = tally('major', majorsOf); let out = '', group = '';
    data.majors.forEach((m, i) => { if(m.group !== group) out += `<h3>${esc(group = m.group)}</h3>`; out += box('major', m.id, m.name, n.get(i)); });
    return out;
  },
  type(){ const n = tally('type', j => [j.y]); return Object.entries(TYPES).map(([v, t]) => box('type', v, t, n.get(v))).join(''); },
  term(){
    const n = tally('term', j => j.tm || ['none']), rank = t => +t.slice(-4) * 10 + ['Spring', 'Summer', 'Fall', 'Winter'].indexOf(t.split(' ')[0]);
    return [...n.keys()].filter(t => t !== 'none').sort((a, b) => rank(a) - rank(b)).map(t => box('term', t.replace(' ', '-').toLowerCase(), t, n.get(t))).join('') + box('term', 'none', 'Term not stated', n.get('none'));
  },
  days: () => [[0, 'Any time'], [1, 'Today'], [3, 'Past 3 days'], [7, 'Past week'], [30, 'Past month']].map(([v, t]) => pick('days', v, t)).join(''),
  mi(){
    const t = placeTest(state.where, state.mi);
    if(t?.kind !== 'city') return '<p>Enter a city in “Where” to search by distance.</p>';
    return [[0, 'This city only'], [10, '10 miles'], [25, '25 miles'], [50, '50 miles'], [100, '100 miles']].map(([v, l]) => pick('mi', v, l)).join('');
  },
  work(){ const n = tally('work', j => [j.w || 'site']); return [['site', 'On site or not stated'], ['hybrid', 'Hybrid'], ['remote', 'Remote']].map(([v, t]) => box('work', v, t, n.get(v))).join(''); },
  more(){
    const n = tally('level', j => [j.lv || 'under']);
    return `<h3>Degree level</h3>${[['under', 'Undergraduate or any'], ['grad', 'Master’s students'], ['phd', 'PhD students']].map(([v, t]) => box('level', v, t, n.get(v))).join('')}
      <h3>Pay</h3>${flag('pay', 'Pay is listed')}
      <h3>Work authorization</h3>${flag('nocit', 'Hide jobs that mention U.S. citizenship, ITAR or a clearance')}${flag('spon', 'Hide jobs that say they don’t sponsor visas')}
      <p>Based on the wording of each posting. Check with the employer.</p>`;
  },
};
function drawFilters(){
  const t = placeTest(state.where, state.mi);
  const more = state.level.length + state.pay + state.nocit + state.spon;
  const F = [['major', state.major.length ? 'Add a major' : 'Majors', state.major.length > 1 && label('major', state), 1], ['type', 'Job type', state.type.length && label('type', state)],
    ['term', 'Term', state.term.length && label('term', state)], ['days', 'Date posted', state.days && {1: 'Today', 3: 'Past 3 days', 7: 'Past week', 30: 'Past month'}[state.days]],
    ['mi', 'Distance', t?.kind === 'city' && (state.mi ? `Within ${state.mi} miles` : 'This city only')], ['work', 'Work setting', state.work.length && label('work', state)],
    ['more', 'More filters', more && `More filters (${more})`, 1]];
  const open = document.querySelector('.drop[open]')?.dataset.k, top = document.querySelector('.drop[open] .menu')?.scrollTop;
  const any = LISTS.some(k => state[k].length) || state.days || state.pay || state.nocit || state.spon || state.co || state.where || state.q;
  $('filters').innerHTML = F.map(([k, name, set, big]) => `<details class="drop${set ? ' set' : ''}" data-k="${k}"${open === k ? ' open' : ''}><summary>${esc(set || name)}</summary><div class="menu${big ? ' wide' : ''}">${open === k ? MENUS[k]() : ''}</div></details>`).join('')
    + (any ? '<button class="link small" id="clear" type="button">Clear all</button>' : '');
  if(open && top) document.querySelector('.drop[open] .menu').scrollTop = top;
  $('filters').classList.toggle('menu-open', !!open);
}

// ---------- results
function row(j){
  const st = stage(j.k);
  const fresh = lastVisit && j.f > lastVisit && !seen.has(j.k);
  const bits = [TYPES[j.y], (j.tm || []).slice(0, 2).join(', '), payText(j.pay)].filter(Boolean).map(esc).join(' · ');
  return `<li class="job${j.k === current ? ' sel' : ''}${seen.has(j.k) ? ' seen' : ''}" data-k="${esc(j.k)}">
    <h2><a href="${esc(toUrl({...state, job: j.k}))}">${esc(j.t)}</a></h2>
    <p class="co">${esc(j.c)}</p><p class="small muted">${esc(placeText(j))}</p>
    <p class="meta">${bits}</p>
    <p class="meta when">${fresh ? '<b>New</b> · ' : ''}${postedText(j)}${st && st !== 'saved' ? ` · <span class="done">${STAGES[st]}</span>` : ''}</p>
    <button class="keep" type="button" aria-pressed="${!!st}" aria-label="${st ? 'Remove from' : 'Add to'} my jobs: ${esc(j.t)} at ${esc(j.c)}" title="${st ? 'Saved' : 'Save'}">${BOOKMARK}</button></li>`;
}
function heading(n){
  const major = state.major.length === 1 ? data.majors[data.byId.get(state.major[0])]?.name : '';
  const what = state.type.length === 1 ? {intern: ['internship', 'internships'], coop: ['co-op', 'co-ops'], entry: ['entry-level job', 'entry-level jobs']}[state.type[0]] : ['job', 'jobs'];
  const t = placeTest(state.where, state.mi);
  const where = !t ? '' : t.kind === 'remote' ? ', remote' : t.kind === 'city' && state.mi ? ` within ${state.mi} miles of ${t.name}` : ` in ${t.name || state.where}`;
  return `${n.toLocaleString()} ${major ? major + ' ' : ''}${n === 1 ? what[0] : what[1]}${state.q ? ` for “${state.q}”` : ''}${state.co ? ` at ${state.co}` : ''}${where}`;
}
function pager(n){
  const last = Math.ceil(n / PER_PAGE), p = state.page;
  if(last < 2) return '';
  const link = (i, t = i, name = '') => `<a href="${esc(toUrl({...state, page: i, job: ''}))}" data-p="${i}"${name ? ` aria-label="${name}"` : ''}${i === p ? ' aria-current="page"' : ''}>${t}</a>`;
  const nums = [...new Set([1, p - 1, p, p + 1, last])].filter(i => i >= 1 && i <= last).sort((a, b) => a - b);
  let out = p > 1 ? link(p - 1, 'Previous') : '', prev = 0;
  for(const i of nums){ if(i - prev > 1) out += '<span>…</span>'; out += link(i); prev = i; }
  return out + (p < last ? link(p + 1, 'Next') : '');
}
function render(){
  for(const k of ['q', 'where']) $(k).value = state[k];
  $('majorSel').innerHTML = majorOptions(data, state.major.length === 1 ? state.major[0] : '', state.major.length > 1 ? `${state.major.length} majors` : 'All majors');
  $('summary').textContent = [state.q, state.major.length === 1 ? data.majors[data.byId.get(state.major[0])]?.name : state.major.length ? `${state.major.length} majors` : 'All majors', state.where || 'Anywhere'].filter(Boolean).join(', ');
  $('bar').classList.toggle('folded', !!(state.q || state.major.length || state.where || state.co));
  drawFilters();
  shown = run();
  const last = Math.max(1, Math.ceil(shown.length / PER_PAGE));
  if(state.page > last) state.page = last;
  const page = shown.slice((state.page - 1) * PER_PAGE, state.page * PER_PAGE);
  // On a wide screen the first result is open already, the way a job board normally works
  current = state.job || (wide.matches && page[0] ? page[0].k : '');
  const text = heading(shown.length);
  $('count').textContent = text;
  document.title = `${text} | Student Job Finder`;
  $('sort').value = state.sort || (state.q || state.major.length ? 'relevance' : 'new');
  $('list').innerHTML = page.length ? page.map(row).join('') : `<li class="empty"><b>No jobs match this search.</b><ul>
    <li>Remove a filter or widen the distance.</li><li>Try a shorter search, like “design” instead of “mechanical design engineer”.</li>
    <li>Many summer jobs are posted from August to February, and fall co-ops from January to April.</li></ul></li>`;
  $('list').hidden = false;
  $('pages').innerHTML = pager(shown.length);
  document.body.classList.toggle('open', !!state.job && !wide.matches);
  drawDetail(!!state.job);
}

// ---------- one job
async function drawDetail(chosen){
  const j = data.byKey.get(current), box = $('detail');
  if(!j){
    box.innerHTML = current ? `<button class="back" type="button">Back to results</button><div class="in"><h1>This job is no longer listed</h1><p class="muted">The employer has probably closed it.</p></div>` : '<div class="in muted">Select a job to see its details.</div>';
    box.hidden = !current && !shown.length;
    return;
  }
  box.hidden = false;
  if(chosen && !seen.has(j.k)){ seen.add(j.k); store.set('sjf.seen', [...seen].slice(-1500)); }
  const st = stage(j.k), names = i => `<a href="jobs.html?major=${data.majors[i].id}">${esc(data.majors[i].name)}</a>`;
  const auth = [j.cz && 'Mentions U.S. citizenship, U.S. person status or ITAR rules', j.cl && 'Mentions a security clearance', j.ns && 'Says it does not sponsor visas', j.sp && 'Offers visa sponsorship'].filter(Boolean);
  const facts = [['Job type', TYPES[j.y] + ({phd: ', PhD students', grad: ', graduate students'}[j.lv] || '')], ['Term', (j.tm || []).join(', ') || (j.y === 'entry' ? '' : 'Not stated')], ['Pay', payText(j.pay) || 'Not listed'],
    ['Location', placeText(j, 12)], ['Posted', j.p ? `${new Date(j.p + 'T12:00').toLocaleDateString(undefined, {month: 'long', day: 'numeric', year: 'numeric'})} (${ago(j.p)})` : `Date not given. First found ${ago(j.f)}`]]
    .filter(f => f[1]).map(([k, v]) => `<dt>${k}</dt><dd>${esc(v)}</dd>`).join('')
    + (j.m.length || j.a ? `<dt>Majors</dt><dd>${majorsOf(j).slice(0, 8).map(names).join(', ')}</dd>` : '')
    + (auth.length ? `<dt>Work status</dt><dd>${auth.map(esc).join('<br>')}</dd>` : '');
  const share = new URL(jobLink(j), location.href).href;
  box.innerHTML = `<button class="back" type="button">Back to results</button><div class="in">
    <h1 tabindex="-1">${esc(j.t)}</h1><p class="who"><a href="jobs.html?co=${encodeURIComponent(j.c)}">${esc(j.c)}</a> · ${esc(placeText(j))}</p>
    <div class="acts"><a class="btn primary" id="apply" href="${esc(safeUrl(j.u))}" target="_blank" rel="noopener">Apply on employer site<span class="sr"> (opens in a new tab)</span></a>
      <button class="btn${st ? ' on' : ''}" type="button" id="save" aria-pressed="${!!st}">${st ? STAGES[st] : 'Save'}</button>
      <button class="btn" type="button" id="share" data-u="${esc(share)}">Copy link</button></div>
    ${applyAsk === j.k && (!st || st === 'saved') ? '<div class="ask" role="status">Did you apply? <button class="btn slim" type="button" id="yes">Yes, mark as applied</button><button class="link" type="button" id="no">Not yet</button></div>' : ''}
    <dl class="facts">${facts}</dl><div id="more"></div></div>`;
  box.scrollTop = 0;
  if(chosen && !wide.matches) box.querySelector('h1').focus({preventScroll: true});
  const d = await loadDetails(data, j.k);
  if(current !== j.k || !$('more')) return;
  const list = (t, a) => a?.length ? `<h2>${t}</h2><ul class="dots">${a.map(x => `<li>${esc(x)}</li>`).join('')}</ul>` : '';
  const text = (d.d ? `<h2>About the job</h2><p>${esc(d.d)}</p>` : '') + list('Requirements', d.r) + list('Preferred', d.f);
  const near = data.jobs.filter(o => o !== j && o.c !== j.c && o.y === j.y && j.m.length && o.m.some(i => j.m.includes(i)))
    .map(o => [o, o.m.filter(i => j.m.includes(i)).length * 2 + ((o.l || []).some(p => (j.l || []).some(q => stateOf(p) && stateOf(p) === stateOf(q))) ? 3 : 0)]).sort((a, b) => b[1] - a[1]).slice(0, 5);
  $('more').innerHTML = (text ? text + `<p class="small muted" style="margin-top:14px">This is an extract. <a href="${esc(safeUrl(j.u))}" target="_blank" rel="noopener">Read the full posting on the employer’s site</a>.</p>`
    : `<p>The full description is on the <a href="${esc(safeUrl(j.u))}" target="_blank" rel="noopener">employer’s site</a>.</p>`)
    + (near.length ? `<h2>Similar jobs</h2><ul class="sim">${near.map(([o]) => `<li><a href="${esc(jobLink(o))}">${esc(o.t)}</a><br><span class="muted">${esc(o.c)} · ${esc(placeText(o))}</span></li>`).join('')}</ul>` : '');
}
function toggleSave(j){
  const st = stage(j.k);
  if(st && st !== 'saved'){ toast(`Marked as ${STAGES[st].toLowerCase()}. Change it in My jobs.`); return; }
  setStage(j, st ? '' : 'saved');
  toast(st ? 'Removed from My jobs' : 'Saved to My jobs');
  repaint(j);
}
function repaint(j){
  const el = [...document.querySelectorAll('.job')].find(e => e.dataset.k === j.k);
  if(el) el.outerHTML = row(j);
  if(current === j.k) drawDetail(false);
}

// ---------- events
function wire(){
  $('edit').addEventListener('click', () => { $('bar').classList.remove('folded'); $('q').focus(); });
  $('form').addEventListener('submit', e => {
    e.preventDefault();
    const m = $('majorSel').value;
    go({q: $('q').value.trim(), where: $('where').value.trim(), major: m ? [m] : state.major.length > 1 ? state.major : []});
    if(m) store.set('sjf.major', m);
    document.activeElement?.blur();
  });
  $('majorSel').addEventListener('change', e => { go({major: e.target.value ? [e.target.value] : []}); if(e.target.value) store.set('sjf.major', e.target.value); });
  $('sort').addEventListener('change', e => go({sort: e.target.value}));
  // A menu's counts are worked out only when it opens
  $('filters').addEventListener('click', e => {
    if(e.target.id === 'clear') return go({q: '', where: '', co: '', major: [], type: [], term: [], work: [], level: [], days: 0, mi: 25, pay: false, nocit: false, spon: false, sort: ''});
    const s = e.target.closest('summary');
    if(!s) return;
    const d = s.parentElement;
    document.querySelectorAll('.drop[open]').forEach(o => { if(o !== d) o.open = false; });
    if(!d.open) d.querySelector('.menu').innerHTML = MENUS[d.dataset.k]();
    $('filters').classList.toggle('menu-open', !d.open);
  });
  $('filters').addEventListener('change', e => {
    const {name, value, checked} = e.target;
    if('flag' in e.target.dataset) go({[name]: checked}, {push: false});
    else if(e.target.type === 'radio') go({[name]: +value}, {push: false});
    else go({[name]: checked ? [...state[name], value] : state[name].filter(v => v !== value)}, {push: false});
    [...document.querySelectorAll('.drop[open] input')].find(i => i.name === name && (i.value === value || 'flag' in i.dataset))?.focus();
  });
  const closeMenus = () => { document.querySelectorAll('.drop[open]').forEach(d => d.open = false); $('filters').classList.remove('menu-open'); };
  document.addEventListener('click', e => { if(e.target.isConnected && !e.target.closest('.drop')) closeMenus(); });
  document.addEventListener('keydown', e => {
    if(e.key !== 'Escape') return;
    const d = document.querySelector('.drop[open]');
    if(d){ closeMenus(); d.querySelector('summary').focus(); }
    else if(document.body.classList.contains('open')) history.back();
  });
  const plain = e => !(e.metaKey || e.ctrlKey || e.shiftKey || e.button);
  $('list').addEventListener('click', e => {
    const li = e.target.closest('.job'); if(!li) return;
    const j = data.byKey.get(li.dataset.k);
    if(e.target.closest('.keep')) return toggleSave(j);
    if(!e.target.closest('a') || !plain(e)) return;
    e.preventDefault();
    // Moving between jobs on a wide screen replaces the address, so Back leaves the search in one step
    const push = !wide.matches;
    state.job = j.k; applyAsk = '';
    history[push ? 'pushState' : 'replaceState']({opened: push}, '', toUrl(state));
    document.querySelectorAll('.job.sel').forEach(x => x.classList.remove('sel'));
    current = j.k; li.classList.add('sel', 'seen');
    document.body.classList.toggle('open', !wide.matches);
    drawDetail(true);
  });
  $('pages').addEventListener('click', e => {
    const a = e.target.closest('a'); if(!a || !plain(e)) return;
    e.preventDefault(); go({page: +a.dataset.p}); scrollTo(0, 0);
  });
  $('detail').addEventListener('click', e => {
    const j = data.byKey.get(current), id = e.target.closest('[id]')?.id;
    if(e.target.closest('.back')){
      if(history.state?.opened) history.back(); else go({job: '', page: state.page}, {push: false});
      return;
    }
    if(!j) return;
    if(id === 'save') toggleSave(j);
    if(id === 'apply'){ applyAsk = j.k; setTimeout(() => drawDetail(false), 400); }
    if(id === 'yes'){ applyAsk = ''; setStage(j, 'applied'); repaint(j); toast('Marked as applied. Track it in My jobs.'); }
    if(id === 'no'){ applyAsk = ''; drawDetail(false); }
    if(id === 'share') navigator.clipboard?.writeText(e.target.dataset.u).then(() => toast('Link copied'), () => toast('Your browser blocked copying')) ?? toast('Copying isn’t available here');
  });
  addEventListener('popstate', () => { state = readState(); render(); });
  wide.addEventListener('change', render);
}

loadJobs().then(d => {
  data = d; state = readState();
  $('places').innerHTML = placeOptions(d);
  wire(); render();
  store.set('sjf.visit', new Date(Date.parse(d.updated)).toISOString().slice(0, 10));
}).catch(e => { $('count').textContent = 'The jobs could not be loaded'; $('list').hidden = false; $('list').innerHTML = `<li class="empty">${esc(e.message)}. Check your connection and reload the page.</li>`; });
