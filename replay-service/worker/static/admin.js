'use strict';
const $ = (id) => document.getElementById(id);
const site = document.body.dataset.site;
const node = (tag, text, cls) => { const n = document.createElement(tag); if (text !== undefined) n.textContent = text; if (cls) n.className = cls; return n; };
const GB = (b) => (b / 2 ** 30).toLocaleString('de-DE', { maximumFractionDigits: 1 }) + ' GB';
const when = (s) => s ? new Date(s * 1000).toLocaleString('de-DE', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' }) : 'nie';
let now = 0, timer = 0, loading = false;

function since(s) {
  const m = Math.max(0, Math.round((now - s) / 60));
  return m < 1 ? 'gerade eben' : m < 60 ? `${m} min` : m < 2880 ? `${Math.floor(m / 60)} h ${m % 60} min` : `${Math.floor(m / 1440)} Tage`;
}

function fail(msg) { $('error').textContent = msg || ''; $('error').hidden = !msg; }

async function api(path, data) {
  const r = await fetch('/api/' + path, data && { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data) });
  if (r.status === 401) { location.href = '/login'; throw new Error('Bitte neu anmelden.'); }
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || `Fehler ${r.status}`);
  return j;
}

async function act(data, question) {
  if (question && !confirm(question)) return null;
  try { const r = await api('do', data); fail(); await load(); return r; }
  catch (e) { fail(e.message); return null; }
}

function button(text, run, label) {
  const b = node('button', text);
  b.type = 'button';
  if (label) b.setAttribute('aria-label', label);
  b.onclick = async () => { b.disabled = true; try { await run(); } finally { b.disabled = false; } };
  return b;
}

// Rows are replaced only if something has changed, so a click or the keyboard focus does not get lost
function fill(id, rows, empty) {
  const body = $(id), key = JSON.stringify(rows.map((r) => r.key));
  if (body.dataset.key === key) return;
  const focus = body.contains(document.activeElement) ? document.activeElement.getAttribute('aria-label') : null;
  body.dataset.key = key;
  body.replaceChildren(...rows.map((r) => {
    const tr = node('tr');
    for (const c of r.cells) { const td = node('td'); td.append(...[].concat(c)); tr.append(td); }
    return tr;
  }));
  if (!rows.length) { const tr = node('tr'), td = node('td', empty, 'dim'); td.colSpan = 9; tr.append(td); body.append(tr); }
  if (focus) [...body.querySelectorAll('button')].find((b) => b.getAttribute('aria-label') === focus)?.focus();
}

function files(j) {
  const a = node('a', j.files.join(', '));
  a.href = `${site}/j/${j.id}`; a.target = '_blank'; a.rel = 'noreferrer';
  return [a, node('div', `${j.id.slice(0, 6)} · ${j.kind === 'map' ? 'Kartenanalyse' : 'RTTR ' + j.revisions.join(', ')}`, 'dim')];
}

function jobRow(j, pos) {
  const name = j.files[0], short = { queued: `Platz ${pos}`, waiting_engine: 'Wartet auf RTTR-Version', running: `Läuft, ${j.pct} %` }[j.status];
  const status = [node('div', short)];
  if (j.status === 'running') status.push(node('div', [j.worker, j.step].filter(Boolean).join(' · '), 'dim'));
  if (j.attempts > 1) status.push(node('div', `${j.attempts}. Versuch`, 'dim'));
  const acts = [];
  if (j.status === 'queued' && pos > 1) acts.push(button('Vorziehen', () => act({ action: 'front', target: j.id }), `${name} vorziehen`));
  acts.push(button('Abbrechen', () => act({ action: 'cancel', target: j.id }, `Auftrag „${name}“ abbrechen?`), `${name} abbrechen`));
  const wait = since(j.status === 'running' ? j.started : j.created);
  return { key: [j.id, short, j.step, wait, acts.length, j.attempts], cells: [files(j), status, wait, [actions(acts)]] };
}

function doneRow(j) {
  const name = j.files[0], ok = j.status === 'done', acts = [];
  if (j.retry) acts.push(button('Neu starten', () => act({ action: 'retry', target: j.id }), `${name} neu starten`));
  acts.push(button('Löschen', () => act({ action: 'delete', target: j.id }, `Auftrag „${name}“ mit allen Reports endgültig löschen? Der Link funktioniert danach nicht mehr.`), `${name} löschen`));
  const result = node('div', ok ? `Fertig, ${j.reports} ${j.reports === 1 ? 'Report' : 'Reports'}` : j.error || 'Fehlgeschlagen', ok ? '' : 'error');
  return { key: [j.id, j.status, j.error, j.retry, j.finished], cells: [files(j), result, when(j.finished), [actions(acts)]] };
}

function actions(list) { const d = node('div', '', 'acts'); d.append(...list); return d; }

function workerRow(w) {
  const n = Object.keys(w.engines).length, seen = w.online ? 'online' : w.last_seen ? `offline, zuletzt ${when(w.last_seen)}` : 'noch nie verbunden';
  return { key: [w.name, seen, n], cells: [w.name, node('span', seen, w.online ? 'good' : 'error'), String(n),
    [actions([button('Token sperren', () => act({ action: 'remove_worker', target: w.name }, `Token von „${w.name}“ sperren? Der Worker kann sich danach nicht mehr verbinden, seine laufenden Aufträge kommen zurück in die Warteschlange.`), `Token von ${w.name} sperren`)])]] };
}

function buildRow(b) {
  const state = { ready: node('span', 'vorhanden', 'good'), building: node('span', 'wird gebaut oder wartet auf den Bau'), failed: node('span', b.error, 'error') }[b.state];
  const acts = [];
  if (b.state === 'failed') acts.push(button('Erneut bauen', () => act({ action: 'build', target: b.revision }), `${b.revision} erneut bauen`));
  if (b.log) acts.push(button('Protokoll', () => showLog(b.revision), `Protokoll von ${b.revision}`));
  return { key: [b.revision, b.state, b.error, b.log], cells: [node('code', b.revision), b.date || '–', state, [actions(acts)]] };
}

async function showLog(rev) {
  try {
    const r = await api('log/' + rev);
    $('log-title').textContent = `Letztes Build-Protokoll von ${rev}`;
    $('log-text').textContent = r.text;
    $('log').showModal();
    $('log-text').scrollTop = $('log-text').scrollHeight;
  } catch (e) { fail(e.message); }
}

function render(s) {
  fill('builds', s.builds.map(buildRow), 'Noch keine Version vorhanden.');
  $('local-disk').textContent = `Auf diesem Rechner sind ${GB(s.local_disk.free)} von ${GB(s.local_disk.total)} frei.`;
  $('offline').hidden = !s.error; $('offline').textContent = s.error || '';
  $('remote').classList.toggle('stale', !s.server);
  for (const b of $('remote').querySelectorAll('[data-setting]')) b.disabled = !s.server;
  if (!s.server) return;
  const v = s.server;
  now = v.now;
  let pos = 0;
  fill('jobs', v.jobs.map((j) => jobRow(j, j.status === 'queued' ? ++pos : 0)), 'Keine offenen Aufträge.');
  fill('finished', v.finished.map(doneRow), 'Noch keine abgeschlossenen Aufträge.');
  fill('workers', v.workers.map(workerRow), 'Noch kein Worker angelegt.');
  const run = v.jobs.filter((j) => j.status === 'running').length, on = v.workers.filter((w) => w.online).length;
  $('summary').textContent = `${run} in Arbeit, ${v.jobs.length - run} ${v.jobs.length - run === 1 ? 'wartet' : 'warten'} · ${on} von ${v.workers.length} Workern online · ${GB(v.disk.free)} von ${GB(v.disk.total)} frei auf dem öffentlichen Server`;
  $('keep').textContent = `Replays fehlgeschlagener Aufträge bleiben höchstens ${v.keep_failed_days} Tage erhalten, so lange ist ein Neustart möglich.`;
  for (const [k, on, off] of [['paused', 'Auswertung fortsetzen', 'Auswertung pausieren'], ['uploads_closed', 'Uploads wieder erlauben', 'Uploads sperren']]) {
    const b = $(k); b.textContent = v.settings[k] ? on : off; b.dataset.on = v.settings[k] ? '1' : '';
  }
  const notes = [v.settings.paused && 'Die Auswertung ist pausiert. Laufende Aufträge werden noch fertig.', v.settings.uploads_closed && 'Uploads sind gesperrt.'].filter(Boolean);
  $('notice').textContent = notes.join(' '); $('notice').hidden = !notes.length;
}

async function load() {
  if (loading) return;
  loading = true; clearTimeout(timer);
  try { render(await api('state')); $('lost').hidden = true; }
  catch (e) { $('lost').hidden = false; $('lost').textContent = 'Die Admin-Seite antwortet nicht. Die Anzeige ist veraltet, es wird weiter versucht.'; }
  finally { loading = false; timer = setTimeout(load, document.hidden ? 30000 : 4000); }
}

for (const k of ['paused', 'uploads_closed']) $(k).onclick = () => act({ action: k, value: !$(k).dataset.on });
$('add-worker').onsubmit = async (e) => {
  e.preventDefault();
  const name = $('worker-name').value.trim(), r = await act({ action: 'add_worker', target: name });
  if (!r) return;
  $('worker-name').value = '';
  $('token-name').textContent = name;
  $('token-value').textContent = 'WORKER_TOKEN=' + r.token;
  $('token').hidden = false;
};
$('token-done').onclick = () => { $('token-value').textContent = ''; $('token').hidden = true; };
$('add-build').onsubmit = async (e) => {
  e.preventDefault();
  if (await act({ action: 'build', target: $('revision').value })) $('revision').value = '';
};
$('log-close').onclick = () => $('log').close();
document.addEventListener('visibilitychange', () => { if (!document.hidden) load(); });
load();
