'use strict';
const $ = (id) => document.getElementById(id);
const root = $('job'), id = root.dataset.id, api = '/api/jobs/' + id;
let token = null;
try { token = localStorage.getItem('delete:' + id); } catch { /* private mode */ }
const date = (s) => new Date(s * 1000).toLocaleDateString('de-DE', { day: 'numeric', month: 'long', year: 'numeric' });
const node = (tag, text, cls) => { const n = document.createElement(tag); if (text) n.textContent = text; if (cls) n.className = cls; return n; };
function fail(msg) { $('error').textContent = msg || ''; $('error').hidden = !msg; }

function duration(min) { return min >= 60 ? `${Math.floor(min / 60)} h ${min % 60} min` : `${min} min`; }

function mapCard(r) {
  const c = node('section', '', 'panel report');
  c.append(node('h2', r.map || 'Karte'));
  const named = r.players.filter((p) => !/^Spieler \d+$/.test(p));
  c.append(node('p', `${r.size} Punkte · ${r.players.length} Startpositionen${named.length ? ' · ' + named.join(', ') : ''}`));
  const a = node('div', '', 'actions'), open = node('a', 'Kartenanalyse öffnen', 'button primary'), dl = node('a', 'Herunterladen', 'button');
  open.href = r.url; dl.href = r.url + '?download=1';
  a.append(open, dl); c.append(a);
  c.append(node('p', 'Datei: ' + r.parts.join(', '), 'note'));
  return c;
}

function reportCard(r) {
  if (r.kind === 'map' && !r.error) return mapCard(r);
  const c = node('section', '', 'panel report');
  c.append(node('h2', r.map || 'Partie'));
  if (r.error) { c.append(node('p', r.error, 'error')); }
  else {
    c.append(node('p', `${duration(r.duration_min)} Spielzeit · ${r.players.join(', ')}`));
    for (const w of r.warnings) c.append(node('p', w, 'note'));
    if (r.async_parts.length) c.append(node('p', `Die Nachsimulation weicht bei ${r.async_parts.join(', ')} vom Original ab. Die Werte danach sind unzuverlässig.`, 'error'));
    const a = node('div', '', 'actions'), open = node('a', 'Report öffnen', 'button primary'), dl = node('a', 'Herunterladen', 'button');
    open.href = r.url; dl.href = r.url + '?download=1';
    a.append(open, dl); c.append(a);
  }
  c.append(node('p', (r.parts.length > 1 ? `Aus ${r.parts.length} Teilen: ` : 'Datei: ') + r.parts.join(', '), 'note'));
  return c;
}

function render(j) {
  const bar = $('bar'), running = j.status === 'running';
  if (j.kind === 'map' && $('title').textContent !== 'Kartenanalyse') $('title').textContent = 'Kartenanalyse';
  let head = {
    queued: j.ahead ? `In der Warteschlange, ${j.ahead} ${j.ahead === 1 ? 'Auftrag' : 'Aufträge'} vor dir` : 'Du bist als Nächstes dran',
    waiting_engine: 'Deine RTTR-Version wird eingerichtet',
    running: 'Wird ausgewertet', done: 'Fertig', failed: 'Die Auswertung hat nicht geklappt',
  }[j.status];
  let detail = {
    queued: 'Du kannst die Seite offen lassen oder später über denselben Link wiederkommen.',
    waiting_engine: `Version ${j.revisions.join(', ')} kommt zum ersten Mal vor. Das Einrichten dauert meist 10 bis 20 Minuten, danach startet die Auswertung von selbst. Du kannst später über denselben Link wiederkommen.`,
    running: `${j.step || ''} (${j.pct} %)`,
    done: `Verfügbar bis ${date(j.expires)}.`, failed: j.error || '',
  }[j.status];
  if (!j.online && (j.status === 'queued' || j.status === 'waiting_engine')) {
    head = 'Die Auswertung pausiert, dein Auftrag wartet';
    detail = 'Es geht von selbst weiter. Du kannst später über denselben Link wiederkommen.';
  }
  if ($('status').textContent !== head) $('status').textContent = head;
  $('detail').textContent = detail;
  bar.hidden = !running; if (running) bar.value = j.pct;
  const finished = j.status === 'done' || j.status === 'failed';
  if (finished) {
    if (j.status === 'done') $('reports').replaceChildren(...j.reports.map(reportCard));
    document.title = `${j.status === 'done' ? 'Fertig' : 'Fehlgeschlagen'} – ${j.kind === 'map' ? 'Kartenanalyse' : 'RTTR Replay-Analyse'}`;
    $('files').textContent = '';
  } else $('files').textContent = 'Dateien: ' + j.files.join(', ');
  return finished;
}

async function poll() {
  let wait = 2000;
  try {
    const r = await fetch(api);
    if (r.status === 404) { $('status').textContent = 'Diese Auswertung gibt es nicht mehr.'; $('detail').textContent = ''; return; }
    if (!r.ok) throw new Error(r.status);
    const j = await r.json();
    fail();
    if (render(j)) return;
    if (j.status === 'waiting_engine' || (!j.online && j.status === 'queued')) wait = 30000;
    else if (j.status === 'queued' && j.ahead > 3) wait = 8000;
  } catch { fail('Keine Verbindung zum Server. Es wird weiter versucht.'); wait = 8000; }
  setTimeout(poll, wait);
}

$('copy').onclick = async () => {
  try { await navigator.clipboard.writeText(location.href); $('copy').textContent = 'Link kopiert'; }
  catch { fail('Kopieren ist hier nicht möglich. Nimm den Link aus der Adresszeile.'); }
};
if (token) {
  $('delete').hidden = false;
  $('delete').onclick = async () => {
    if (!confirm('Auswertung endgültig löschen? Der Link funktioniert danach nicht mehr.')) return;
    const r = await fetch(api, { method: 'DELETE', headers: { 'X-Delete-Token': token } }).catch(() => null);
    if (!r || !r.ok) return fail('Das Löschen hat nicht geklappt.');
    localStorage.removeItem('delete:' + id);
    location.href = '/';
  };
}
poll();
