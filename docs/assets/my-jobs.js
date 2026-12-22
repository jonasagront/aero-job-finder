import {$, STAGES, ago, esc, loadJobs, mergeMine, myJobs, plural, safeUrl, setNote, setStage, toast} from './core.js';

let view = 'all', open = null;  // open: the keys still listed, once the job list has loaded

function draw(){
  const all = Object.entries(myJobs()).sort((a, b) => (b[1].at || '').localeCompare(a[1].at || ''));
  const n = s => all.filter(([, v]) => v.s === s).length;
  if(view !== 'all' && !n(view)) view = 'all';
  $('tabs').innerHTML = [['all', `All (${all.length})`], ...Object.entries(STAGES).filter(([s]) => n(s)).map(([s, t]) => [s, `${t} (${n(s)})`])]
    .map(([s, t]) => `<button type="button" data-v="${s}" aria-pressed="${s === view}">${t}</button>`).join('');
  const rows = all.filter(([, v]) => view === 'all' || v.s === view);
  $('rows').innerHTML = rows.length ? `<table class="track"><thead><tr><th>Job</th><th>Status</th><th>Updated</th><th>Notes</th><th></th></tr></thead><tbody>${rows.map(([k, v]) => {
    const closed = open && !open.has(k);
    const link = closed || !open ? safeUrl(v.u) : `jobs.html?job=${encodeURIComponent(k)}`;
    return `<tr data-k="${esc(k)}"><td><a href="${esc(link)}"><b>${esc(v.t)}</b></a><br>${esc(v.c)}${v.l ? `<br><span class="small muted">${esc(v.l)}</span>` : ''}${closed ? '<br><span class="small muted">No longer listed here</span>' : ''}</td>
      <td><select aria-label="Status of ${esc(v.t)}">${Object.entries(STAGES).map(([s, t]) => `<option value="${s}"${s === v.s ? ' selected' : ''}>${t}</option>`).join('')}</select></td>
      <td class="small muted">${v.at ? ago(v.at) : ''}</td><td><input value="${esc(v.n || '')}" placeholder="Add a note" aria-label="Note for ${esc(v.t)}" maxlength="1000"></td>
      <td><button class="link small" type="button">Remove</button></td></tr>`;
  }).join('')}</tbody></table>` : '<p>Nothing here yet. Use Save on any job in <a href="jobs.html">Find jobs</a> and it will show up here.</p>';
  for(const id of ['csv', 'backup']) $(id).hidden = !all.length;
}
const asJob = (k, v) => ({k, c: v.c, t: v.t, u: v.u});
$('tabs').addEventListener('click', e => { const b = e.target.closest('button'); if(b){ view = b.dataset.v; draw(); } });
$('rows').addEventListener('change', e => {
  const k = e.target.closest('tr').dataset.k;
  if(e.target.matches('select')){ setStage(asJob(k, myJobs()[k]), e.target.value); draw(); }
  else { setNote(k, e.target.value.trim()); toast('Note saved'); }
});
$('rows').addEventListener('click', e => {
  if(!e.target.matches('button')) return;
  const k = e.target.closest('tr').dataset.k, v = myJobs()[k];
  setStage(asJob(k, v), ''); draw(); toast(`Removed ${v.t}`);
});
function save(name, type, text){
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([text], {type})); a.download = name; a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}
// A leading = + - @ would run as a formula in a spreadsheet
const cell = s => `"${String(s ?? '').replace(/^[=+\-@]/, "'$&").replace(/"/g, '""')}"`;
$('csv').addEventListener('click', () => save('my-jobs.csv', 'text/csv', '\ufeff' + [['Status', 'Job', 'Company', 'Location', 'Updated', 'Notes', 'Link'],
  ...Object.values(myJobs()).map(v => [STAGES[v.s], v.t, v.c, v.l, v.at, v.n, v.u])].map(r => r.map(cell).join(',')).join('\r\n')));
$('backup').addEventListener('click', () => save('my-jobs-backup.json', 'application/json', JSON.stringify({studentJobFinder: 1, jobs: myJobs()}, null, 1)));
$('restore').addEventListener('click', () => $('file').click());
$('file').addEventListener('change', async e => {
  const f = e.target.files[0]; e.target.value = '';
  if(!f) return;
  try {
    const d = JSON.parse(await f.text());
    if(!d.studentJobFinder) throw 0;
    toast(`${plural(mergeMine(d.jobs), 'job')} restored`); draw();
  } catch { toast('That file isn’t a backup from this site.'); }
});
draw();
loadJobs().then(d => { open = d.byKey; draw(); }).catch(() => {});
