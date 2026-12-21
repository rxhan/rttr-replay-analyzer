'use strict';
const $ = (id) => document.getElementById(id);
const form = $('form'), input = $('file'), drop = $('drop'), list = $('list'), bar = $('bar'), send = $('send');
const maxBytes = form.dataset.maxMb * 1048576;
let files = [], busy = false;
const MODES = {
  replay: { max: +form.dataset.maxFiles, accept: '.rpl', pattern: /\.rpl$/i, pick: 'Replays auswählen',
            wrong: 'Keine Replay-Datei (.rpl)', send: 'Auswerten' },
  map: { max: 1, accept: '.swd,.wld,.rpl', pattern: /\.(swd|wld|rpl)$/i, pick: 'Karte oder Replay auswählen',
         wrong: 'Keine Karte (.swd, .wld) und kein Replay (.rpl)', send: 'Karte analysieren' },
};
const kind = () => form.elements.kind.value;
const mode = () => MODES[kind()];

function setMode() {
  const m = mode();
  input.accept = m.accept; input.multiple = m.max > 1;
  $('pick').textContent = m.pick;
  for (const p of form.querySelectorAll('[data-kind]')) p.hidden = p.dataset.kind !== kind();
  files = files.filter((f) => m.pattern.test(f.name)).slice(0, m.max);
  if (!busy) send.textContent = m.send;
  fail(); show();
}
for (const r of form.elements.kind) r.onchange = setMode;

const size = (n) => n < 1048576 ? `${Math.max(1, Math.round(n / 1024))} KB` : `${(n / 1048576).toFixed(1).replace('.', ',')} MB`;
function fail(msg) { $('error').textContent = msg || ''; $('error').hidden = !msg; }

function show() {
  list.replaceChildren(...files.map((f, i) => {
    const li = document.createElement('li'), name = document.createElement('span'), sz = document.createElement('span');
    name.className = 'name'; name.textContent = f.name;
    sz.className = 'size'; sz.textContent = size(f.size);
    const rm = document.createElement('button');
    rm.type = 'button'; rm.textContent = 'Entfernen'; rm.disabled = busy;
    rm.setAttribute('aria-label', `${f.name} entfernen`);
    rm.onclick = () => { files.splice(i, 1); fail(); show(); };
    li.append(name, sz, rm);
    return li;
  }));
  list.hidden = !files.length;
  send.disabled = busy || !files.length;
}

function addFiles(added) {
  fail();
  const wrong = [];
  const m = mode();
  for (const f of added) {
    if (!m.pattern.test(f.name)) wrong.push(f.name);
    else if (!files.some((o) => o.name === f.name && o.size === f.size && o.lastModified === f.lastModified)) files.push(f);
  }
  if (wrong.length) fail(`${m.wrong}: ${wrong.join(', ')}`);
  if (files.length > m.max) {
    files = m.max === 1 ? files.slice(-1) : files.slice(0, m.max);
    if (m.max > 1) fail(`Es sind höchstens ${m.max} Dateien auf einmal möglich.`);
  }
  files.sort((a, b) => a.name.localeCompare(b.name));
  show();
}

input.onchange = () => { addFiles(input.files); input.value = ''; };
for (const ev of ['dragenter', 'dragover']) drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add('over'); });
for (const ev of ['dragleave', 'drop']) drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.remove('over'); });
drop.addEventListener('drop', (e) => { if (!busy) addFiles(e.dataTransfer.files); });

function reset(msg) { busy = false; bar.hidden = true; send.textContent = mode().send; show(); fail(msg); }

form.onsubmit = (e) => {
  e.preventDefault();
  if (busy || !files.length) return;
  if (files.reduce((a, f) => a + f.size, 0) > maxBytes) return fail(`Die Dateien sind zusammen größer als ${form.dataset.maxMb} MB.`);
  fail(); busy = true; show();
  bar.hidden = false; bar.value = 0; send.textContent = 'Wird hochgeladen …';
  const data = new FormData();
  data.append('kind', kind());
  for (const f of files) data.append('replays', f, f.name);
  const xhr = new XMLHttpRequest();  // fetch has no upload progress
  xhr.open('POST', '/api/jobs');
  xhr.responseType = 'json';
  xhr.upload.onprogress = (ev) => { if (ev.lengthComputable) bar.value = 100 * ev.loaded / ev.total; };
  xhr.onerror = () => reset('Keine Verbindung zum Server. Bitte versuche es noch einmal.');
  xhr.onload = () => {
    const r = xhr.response || {};
    if (xhr.status !== 201) return reset(r.error || 'Der Upload ist fehlgeschlagen.');
    try { localStorage.setItem('delete:' + r.id, r.delete_token); } catch { /* private mode: no delete button */ }
    location.href = r.url;
  };
  xhr.send(data);
};
setMode();  // the browser may have kept the choice of an earlier visit
