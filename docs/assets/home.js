import {$, STATE_NAMES, TYPES, esc, jobLink, loadJobs, majorOptions, majorsOf, placeOptions, placeText, plural, postedText, stateOf, store, updatedText} from './core.js';

const mineMajor = store.get('sjf.major', '');

$('form').addEventListener('submit', e => {
  e.preventDefault();
  const p = new URLSearchParams([...new FormData(e.target)].map(([k, v]) => [k, v.trim()]).filter(([, v]) => v));
  if(p.get('major')) store.set('sjf.major', p.get('major'));
  location.href = 'jobs.html' + (p.size ? '?' + p : '');
});

loadJobs().then(d => {
  const chosen = d.byId.has(mineMajor) ? mineMajor : '';
  $('majorSel').innerHTML = majorOptions(d, chosen);
  $('places').innerHTML = placeOptions(d);
  const employers = new Set(d.jobs.map(j => j.c.toLowerCase())).size;
  $('tally').textContent = `${plural(d.jobs.length, 'job')} posted in the past week by ${plural(employers, 'employer')}. ${updatedText(d.updated)}.`;

  const n = d.majors.map(() => 0), states = new Map();
  for(const j of d.jobs){
    for(const i of majorsOf(j)) n[i]++;
    for(const s of new Set((j.l || []).map(stateOf).filter(Boolean))) states.set(s, (states.get(s) || 0) + 1);
  }
  const groups = new Map();
  d.majors.forEach((m, i) => groups.set(m.group, [...(groups.get(m.group) || []), `<li><a href="jobs.html?major=${m.id}">${esc(m.name)}</a><span>${n[i].toLocaleString()}</span></li>`]));
  $('majors').innerHTML = [...groups].map(([g, rows]) => `<section><h3>${esc(g)}</h3><ul>${rows.join('')}</ul></section>`).join('');

  // The newest jobs, one per employer; in the visitor's major when they have picked one before
  const at = d.byId.get(chosen), used = new Set(), newest = [];
  for(const j of d.jobs){
    if(at !== undefined ? !j.m.includes(at) : !j.m.length) continue;
    if(used.has(j.c)) continue;
    used.add(j.c); newest.push(j);
    if(newest.length === 8) break;
  }
  if(at !== undefined){
    $('newHead').textContent = `Newest in ${d.majors[at].name}`;
    $('newAll').href = `jobs.html?major=${chosen}&sort=new`;
    $('newAll').textContent = 'See all in this major, newest first';
  }
  $('newest').innerHTML = newest.map(j => `<li><a href="${esc(jobLink(j))}">${esc(j.t)}</a><br>${esc(j.c)}<br><span class="muted small">${esc(placeText(j, 1))} · ${TYPES[j.y]} · ${postedText(j)}</span></li>`).join('');
  $('states').innerHTML = [...states].sort((a, b) => STATE_NAMES[a[0]].localeCompare(STATE_NAMES[b[0]])).map(([s]) => `<a href="jobs.html?where=${encodeURIComponent(STATE_NAMES[s])}">${STATE_NAMES[s]}</a>`).join(' ');
}).catch(e => { $('tally').textContent = `${e.message}. Reload the page to try again.`; });
