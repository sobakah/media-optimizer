// media-optimizer's page. Everything comes from the server (media_optimizer/web.py):
// /api/setup for the form, /api/state for the run. The run itself is the real
// program (run -y); the page only starts it, shows it and can stop it.
import { html, render, useState, useEffect, useRef } from '/static/vendor/preact-htm.js';
import { Icon } from '/static/icons.js';
import { tr, trn, language } from '/static/i18n.js';

async function api(path, body) {
  const options = {};
  if (body !== undefined) {
    options.method = 'POST';
    options.headers = { 'Content-Type': 'application/json' };
    options.body = JSON.stringify(body);
  }
  let response;
  try {
    response = await fetch('/api' + path, options);
  } catch (err) {
    throw new Error(tr('media-optimizer is not responding. Is it still running?'));
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(data.error || `${response.status} ${response.statusText}`);
    error.fields = data.fields || null;
    throw error;
  }
  return data;
}

// A notification when a run ends while nobody looks at the page, as keepbest's. Chosen in this
// browser, where the permission is too: both belong to the page's address (web.PORT).
const NOTIFY = 'media-optimizer-notify';
const notifies = () => {
  try { return 'Notification' in window && Notification.permission === 'granted' && localStorage.getItem(NOTIFY) === '1'; }
  catch (err) { return false; }
};
let notification = null;
function notify(text) {
  notification = new Notification('media-optimizer', { body: text, icon: '/static/icon.svg', tag: 'media-optimizer' });
  notification.onclick = () => { window.focus(); notification.close(); };
}
const looking = () => document.visibilityState === 'visible' && document.hasFocus();
addEventListener('focus', () => { if (notification) notification.close(); });

function NotifySwitch() {
  const [on, setOn] = useState(notifies);
  const [problem, setProblem] = useState(window.isSecureContext ? '' : tr('Your browser allows this only over HTTPS.'));
  const choose = async (wanted) => {
    setProblem('');
    setOn(wanted);
    try {
      if (wanted && await Notification.requestPermission() !== 'granted') {
        setOn(false);
        setProblem(tr('Your browser blocks notifications from this page. Its settings for this address can allow them.'));
        return;
      }
      localStorage.setItem(NOTIFY, wanted ? '1' : '0');
      if (wanted) notify(tr('This is how media-optimizer tells you that it is done.'));
    } catch (err) {   // phones: no Notification, or one that a page can't make
      try { localStorage.removeItem(NOTIFY); } catch (e) { /* nothing was kept */ }
      setOn(false);
      setProblem(tr("This browser can't show notifications from media-optimizer."));
    }
  };
  return html`<div class="field check notify">
    <label><span>${tr('Notification')}</span>
      <input class="switch" type="checkbox" checked=${on} disabled=${!window.isSecureContext} onChange=${(e) => choose(e.target.checked)} /></label>
    <p class="doc">${tr('When a run or a preview has finished while you do something else. This browser remembers it.')}</p>
    ${problem && html`<p class="error">${problem}</p>`}
  </div>`;
}

// An icon of the shared set, or the film strip, which only the two media programs need.
function StepIcon({ name, size = 14 }) {
  if (name !== 'film') return html`<${Icon} name=${name} size=${size} />`;
  return html`<svg width=${size} height=${size} viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"
    stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="2"></rect>
    <path d="M7 3v18"></path><path d="M17 3v18"></path><path d="M3 12h18"></path><path d="M3 7.5h4"></path>
    <path d="M3 16.5h4"></path><path d="M17 7.5h4"></path><path d="M17 16.5h4"></path></svg>`;
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const baseName = (path) => String(path || '').split('/').pop();

function formatBytes(n) {
  if (!n) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
  return `${numbers[i ? 1 : 0].format(n)} ${units[i]}`;
}
// With the language's decimal sign, and no grouping: 1023.5 KB.
const numbers = [0, 1].map((digits) => new Intl.NumberFormat(language === 'en' ? 'en-GB' : language,
  { minimumFractionDigits: digits, maximumFractionDigits: digits, useGrouping: false }));

function saving(before, after) {
  if (!before || !after) return '';
  const pct = Math.round((after - before) * 100 / before);
  return `${formatBytes(before)} → ${formatBytes(after)} (${pct > 0 ? '+' : ''}${pct}%)`;
}

function duration(seconds) {
  if (seconds === null || seconds === undefined) return '';
  const m = Math.floor(seconds / 60), s = seconds % 60;
  return m ? `${m}m ${String(s).padStart(2, '0')}s` : `${s}s`;
}

// The terminal's colour codes (ui._ANSI) as spans; text stays text, other
// control sequences are dropped.
const SGR = { 1: 'b', 2: 'dim', 31: 'red', 32: 'green', 33: 'yellow', 34: 'blue', 35: 'magenta', 36: 'cyan', 42: 'bg-green' };
const ESC = /\x1b\[([0-9;?]*)([A-Za-z])/g;

function AnsiLine({ text }) {
  const parts = [];
  let classes = [];
  let last = 0;
  const push = (chunk) => {
    if (!chunk) return;
    parts.push(classes.length ? html`<span class=${classes.map((c) => 'ansi-' + c).join(' ')}>${chunk}</span>` : chunk);
  };
  for (const match of text.matchAll(ESC)) {
    push(text.slice(last, match.index));
    last = match.index + match[0].length;
    if (match[2] !== 'm') continue;
    for (const code of (match[1] || '0').split(';')) {
      if (code === '0' || code === '') classes = [];
      else if (SGR[code]) classes = [...classes.filter((c) => c !== SGR[code]), SGR[code]];
    }
  }
  push(text.slice(last));
  return parts;
}

// --- the form ------------------------------------------------------------------------
const ORIGINS = { config: tr('from the config file'), env: tr('from the environment'), cli: tr('from the command line') };
const FOLDER_FIELDS = ['subfolders', 'exclude_folders'];     // the Folders section's, for one folder

function shown(when, values, hasTarget) {
  if (!when || !when.length) return true;
  const [name, ...allowed] = when;
  const value = name === 'target' ? hasTarget : values[name];
  return allowed.includes(value);
}

function Field({ field, value, onChange, label, error, prefix = 'f-', reset }) {
  const id = prefix + field.name;
  const title = label || field.name;
  const origin = field.origin !== 'default' ? html`<span class="origin">${ORIGINS[field.origin] || field.origin}</span>` : '';
  let input;
  if (field.kind === 'bool') {
    return html`<div class=${'field check' + (error ? ' invalid' : '')}>
      <label><span>${title}</span>
        <input class="switch" type="checkbox" id=${id} checked=${!!value} onChange=${(e) => onChange(e.target.checked)} /></label>${origin}
      ${!label && html`<p class="doc">${field.doc}</p>`}${error && html`<p class="error">${error}</p>`}${reset}
    </div>`;
  }
  if (field.kind === 'choice') {
    input = html`<select id=${id} value=${value} onChange=${(e) => onChange(e.target.value)}>
      ${field.choices.map((c) => html`<option value=${c}>${field.labels ? field.labels[c] : c}</option>`)}</select>`;
  } else if (field.kind === 'int' || field.kind === 'num') {
    input = html`<input type="number" id=${id} min=${field.min} max=${field.max} step=${field.kind === 'int' ? 1 : 'any'}
      placeholder=${field.nullable ? tr('automatic') : ''} value=${value === null ? '' : value}
      onChange=${(e) => {
        const text = e.target.value.trim();
        if (text === '') onChange(field.nullable ? null : text);
        else onChange(field.kind === 'int' ? (/^-?\d+$/.test(text) ? parseInt(text, 10) : text) : Number(text));
      }} />`;
  } else if (field.kind === 'words') {
    input = html`<input type="text" id=${id} value=${(value || []).join(' ')}
      onChange=${(e) => onChange(e.target.value.split(/\s+/).filter(Boolean))} />`;
  } else if (field.kind === 'paths') {
    input = html`<textarea id=${id} rows="3" value=${(value || []).join('\n')}
      onChange=${(e) => onChange(e.target.value.split('\n').map((s) => s.trim()).filter(Boolean))}></textarea>`;
  } else if (field.kind === 'file_or_off') {
    input = html`<span class="row">
      <label class="inline"><input type="checkbox" checked=${value === false}
        onChange=${(e) => onChange(e.target.checked ? false : null)} /> ${tr('off')}</label>
      <input type="text" id=${id} disabled=${value === false} placeholder=${tr('default file')}
        value=${typeof value === 'string' ? value : ''} onInput=${(e) => onChange(e.target.value.trim() || null)} /></span>`;
  } else {
    input = html`<input type="text" id=${id} value=${value === null ? '' : value}
      onInput=${(e) => onChange(field.nullable && !e.target.value ? null : e.target.value)} />`;
  }
  return html`<div class=${'field' + (error ? ' invalid' : '')}>
    <label for=${id}>${title}</label>${origin}
    ${input}
    ${!label && html`<p class="doc">${field.doc}</p>`}${error && html`<p class="error">${error}</p>`}${reset}
  </div>`;
}

function Question({ q, field, values, setValue, hasTarget, error, prefix, reset }) {
  if (q.special === 'delete') {
    // The default follows the mode, the answer counts as chosen.
    const value = values.delete_original === null ? !hasTarget : values.delete_original;
    return html`<${Field} field=${{ ...field, kind: 'bool' }} label=${q.text} value=${value} prefix=${prefix} reset=${reset}
      onChange=${(v) => setValue('delete_original', v)} error=${error} />`;
  }
  if (q.special === 'rescan') {
    return html`<${Field} field=${{ ...field, kind: 'bool' }} label=${q.text} value=${!values.use_cache} prefix=${prefix} reset=${reset}
      onChange=${(v) => setValue('use_cache', !v)} error=${error} />`;
  }
  return html`<${Field} field=${field} label=${q.text} value=${values[field.name]} prefix=${prefix} reset=${reset}
    onChange=${(v) => setValue(field.name, v)} error=${error} />`;
}

// The files directly in a folder, listed when it is opened, each with its own
// checkbox. picked: {only: names} or {without: names}, or nothing for a folder
// that counts as a whole. A file the run would leave alone says why.
const SKIPPED_FILE = { cached: tr('done before: skipped'), small: tr('smaller than the minimum size: skipped') };

function FolderFiles({ rel, values, isOn, toggle }) {
  const [files, setFiles] = useState(null);
  const [limit, setLimit] = useState(GROUP_STEP);
  const [failed, setFailed] = useState('');
  useEffect(() => {
    let alive = true;
    const timer = setTimeout(() => api('/folder/files', { rel, settings: values })
      .then((data) => { if (alive) { setFiles(data.files); setFailed(''); } })
      .catch((err) => { if (alive) setFailed(err.message); }), files ? 300 : 0);
    return () => { alive = false; clearTimeout(timer); };
  }, [rel, values]);
  if (failed) return html`<p class="error">${failed}</p>`;
  if (!files) return html`<p class="small muted">${tr('Loading the list…')}</p>`;
  return html`<ul class="tree-files">${files.slice(0, limit).map((f) => html`<li key=${f.name}>
      <label><input type="checkbox" checked=${isOn(f.name)} onChange=${() => toggle(f.name)} />
        <span class="mono">${f.name}</span></label>
      <span class="muted small">${formatBytes(f.size)}</span>
      ${f.why && html`<span class="cached">${SKIPPED_FILE[f.why]}</span>`}</li>`)}</ul>
    ${files.length > limit && html`<button class="btn-link small" onClick=${() => setLimit(limit + GROUP_STEP)}>${showMore(files.length - limit)}</button>`}`;
}

// The folders and files a run covers: a folder's checkbox covers
// its own files; switching one switches the folders below along, unless
// "only this folder" is used. While the caches are used, the files an earlier
// run handled (cached: per folder, for the form's settings) are marked as
// skipped, and a folder with nothing else says so.
function FolderTree({ folder, excluded, setExcluded, picked, setPicked, values, cached, useCache }) {
  const entries = folder.tree;
  const [opened, setOpened] = useState(() => new Set());
  const [ri, rv] = folder.rootCounts;
  if (!entries.length && !(ri + rv)) return null;
  const below = (rel) => entries.filter((e) => e.rel.startsWith(rel + '/')).map((e) => e.rel);
  const toggle = (rel, along) => {
    const next = new Set(excluded);
    const left = { ...picked };
    const on = next.has(rel) || !!left[rel];
    for (const r of [rel, ...(along ? below(rel) : [])]) { on ? next.delete(r) : next.add(r); delete left[r]; }
    setExcluded(next);
    setPicked(left);
  };
  const isOn = (rel) => (name) => {
    const part = picked[rel];
    if (!part) return !excluded.has(rel);
    return part.only ? part.only.includes(name) : !part.without.includes(name);
  };
  // All of a folder's files again, or none, is the folder's own checkbox again.
  const toggleFile = (rel, total) => (name) => {
    const part = picked[rel] || (excluded.has(rel) ? { only: [] } : { without: [] });
    const kind = part.only ? 'only' : 'without';
    const names = part[kind].includes(name) ? part[kind].filter((n) => n !== name) : [...part[kind], name];
    const next = new Set(excluded);
    const left = { ...picked };
    delete left[rel];
    next.delete(rel);
    if (names.length === (kind === 'only' ? 0 : total)) next.add(rel);
    else if (names.length !== (kind === 'only' ? total : 0)) left[rel] = { [kind]: names };
    setExcluded(next);
    setPicked(left);
  };
  const box = (rel, along) => html`<input type="checkbox" checked=${!excluded.has(rel)} indeterminate=${!!picked[rel]}
    onChange=${() => toggle(rel, along)} />`;
  const filesButton = (rel, total) => total > 0 && html`<button class="btn-link" aria-expanded=${opened.has(rel)}
    onClick=${() => setOpened((o) => { const n = new Set(o); n.has(rel) ? n.delete(rel) : n.add(rel); return n; })}>${
    opened.has(rel) ? tr('hide files') : tr('choose files')}</button>`;
  const some = (rel, total) => picked[rel] && html`<span class="chosen">${tr('{n} of {total} chosen', {
    n: picked[rel].only ? picked[rel].only.length : total - picked[rel].without.length, total })}</span>`;
  const list = (rel, total) => opened.has(rel) && total > 0 && html`<${FolderFiles} key=${`files:${rel}`} rel=${rel} values=${values}
    isOn=${isOn(rel)} toggle=${toggleFile(rel, total)} />`;
  const counts = (i, v) => [i && trn('{n} image', '{n} images', i), v && trn('{n} video', '{n} videos', v)]
    .filter(Boolean).join(' · ');
  const skippedOf = (rel) => (useCache ? (rel === '.' ? cached.root : cached.tree[rel]) || [0, 0] : [0, 0]);
  // "2 images · 1 video, 1 done before: skipped" / "(nothing new: done before)"
  const amount = (rel, i, v) => {
    const [si, sv] = skippedOf(rel);
    const skipped = si + sv;
    if (!skipped) return html`<span class="muted">${counts(i, v)}</span>`;
    if (skipped === i + v) return html`<span class="muted">${counts(i, v)}</span> <span class="cached">${tr('all done before: skipped')}</span>`;
    return html`<span class="muted">${counts(i, v)}</span> <span class="cached">${tr('{n} done before: skipped', { n: skipped })}</span>`;
  };
  const allDone = (rel, i, v) => { const [si, sv] = skippedOf(rel); return i + v > 0 && si + sv === i + v; };
  const total = [cached.root, ...Object.values(cached.tree)].reduce((n, [i, v]) => n + i + v, 0);
  return html`<section class="section">
    <h2>${tr('Folders and files')}</h2>
    <p class="muted small">${tr("A folder's checkbox covers its own files. Switching a folder switches the folders below it too. {choose} lists a folder's files, to convert only some of them.",
      { choose: html`<i>${tr('Choose files')}</i>` })}</p>
    ${total > 0 && (useCache
      ? html`<p class="note note-info">${trn('{n} file was handled by earlier runs and is skipped (marked below): the caches keep its result while it and the settings that decided it stay the same. To check it again, choose {rescan} below.',
          '{n} files were handled by earlier runs and are skipped (marked below): the caches keep their result while a file and the settings that decided it stay the same. To check them again, choose {rescan} below.',
          total, { rescan: html`<i>${tr('Scan all files again')}</i>` })}</p>`
      : html`<p class="note note-info">${trn('The caches are ignored for this run: the {n} file earlier runs handled is checked again.',
          'The caches are ignored for this run: the {n} files earlier runs handled are checked again.', total)}</p>`)}
    <ul class="tree">
      <li class=${allDone('.', ri, rv) ? 'done-before' : ''}><label>${box('.', false)}
        <span class="mono">${baseName(folder.source)}</span> <span class="muted">(${tr('directly in it')}${ri || rv ? ': ' : ''}</span>${ri || rv ? amount('.', ri, rv) : ''}<span class="muted">)</span></label>
        ${some('.', ri + rv)} ${filesButton('.', ri + rv)}${list('.', ri + rv)}</li>
      ${entries.map((e) => {
        const depth = e.rel.split('/').length;
        const kids = below(e.rel).length;
        return html`<li class=${allDone(e.rel, e.images, e.videos) ? 'done-before' : ''} style=${`padding-left:${depth * 20}px`}>
          <label>${box(e.rel, true)}
            <span class="mono">${e.rel.split('/').pop()}</span> ${amount(e.rel, e.images, e.videos)}</label>
          ${kids > 0 && html` <button class="btn-link" onClick=${() => toggle(e.rel, false)}>${tr('only this folder')}</button>`}
          ${some(e.rel, e.images + e.videos)} ${filesButton(e.rel, e.images + e.videos)}${list(e.rel, e.images + e.videos)}
        </li>`;
      })}
    </ul>
  </section>`;
}

// Closed until the reader opens it, or a setting in it is refused: an error
// is never left folded away.
function FoldedSection({ sec, failed, children }) {
  const [open, setOpen] = useState(false);
  useEffect(() => { if (failed) setOpen(true); }, [failed]);
  return html`<details class="section folded" open=${open} onToggle=${(e) => setOpen(e.target.open)}>
    <summary data-show=${tr('Show')} data-hide=${tr('Hide')}><h2>${sec.title}</h2><span class="muted small">${sec.hint}</span></summary>
    ${children}
  </details>`;
}

// The questionnaire and All settings: one form for a run and for the defaults,
// so the two show the same. The defaults belong to no folder: a question that
// needs a target folder is shown, and each setting can go back to the built-in value.
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

// A preset only fills in the form: which one is shown follows from the values,
// so a field changed afterwards makes them "your own". Parameters about the
// computer (config.MACHINE_PARAMS) stay and don't count.
const machineParam = (p) => /^(no-)?(asm|pools)\s*(=|$)/.test(p.trim());
const params = (text, machine) => String(text || '').split(':').filter((p) => p && machineParam(p) === machine);

function PresetPicker({ kind, label, items, values, setValue, prefix }) {
  const fits = (item) => Object.entries(item.values).every(([name, value]) => (name === 'cpu_x265_params'
    ? same(params(values[name], false), params(value, false)) : same(values[name], value)));
  const names = [...new Set(items.flatMap((item) => Object.keys(item.values)))];
  const current = items.find(fits);
  const own = useRef(null);            // the last values no preset has, to go back to
  if (!current) own.current = Object.fromEntries(names.map((name) => [name, values[name]]));
  const choose = (name) => {
    const item = items.find((i) => i.name === name);
    for (const [key, value] of Object.entries(item ? item.values : own.current)) {
      setValue(key, item && key === 'cpu_x265_params' ? [...params(values[key], true), ...params(value, false)].join(':') : value);
    }
  };
  const id = `${prefix}preset-${kind}`;
  return html`<div class="field"><label for=${id}>${label}</label>
    <select id=${id} value=${current ? current.name : ''} onChange=${(e) => choose(e.target.value)}>
      ${own.current && html`<option value="">${tr('Your own settings')}</option>`}
      ${items.map((item) => html`<option value=${item.name}>${item.label}</option>`)}</select>
    <p class="doc">${current ? current.hint : tr('None of the presets: the settings below differ from them.')}</p></div>`;
}
const PRESET_LABELS = { image: tr('Pictures'), video: tr('Videos') };

function SettingsForm({ schema, fields, values, setValue, hasTarget, errors, prefix = 'f-', defaults = false }) {
  // A switch not chosen yet follows the mode, as the question about it shows.
  const byMode = (f) => (f.kind === 'bool' && values[f.name] === null ? !hasTarget : values[f.name]);
  const reset = (f) => defaults && !same(values[f.name], f.default)
    && html`<button class="btn-link small" onClick=${() => setValue(f.name, f.default)}>${tr('Back to the built-in default')}</button>`;
  return html`<section class="section"><h2>${tr('Presets')}</h2>
      <p class="muted small">${tr('A preset fills in the settings below. You can change each of them afterwards.')}</p>
      ${schema.presets.map((p) => html`<${PresetPicker} key=${p.kind} kind=${p.kind} label=${PRESET_LABELS[p.kind]} items=${p.items}
        values=${values} setValue=${setValue} prefix=${prefix} />`)}</section>
    ${schema.questionnaire.map((sec) => {
      const questions = sec.questions.filter((q) => shown(q.when, values, defaults || hasTarget)).map((q) => html`<${Question} key=${q.setting}
        q=${q} field=${fields[q.setting]} values=${values} setValue=${setValue} hasTarget=${hasTarget}
        error=${errors[q.setting]} prefix=${prefix} reset=${reset(fields[q.setting])} />`);
      if (sec.hint) return html`<${FoldedSection} sec=${sec} failed=${sec.questions.some((q) => errors[q.setting])}>${questions}<//>`;
      return html`<section class="section"><h2>${sec.title}</h2>${questions}</section>`;
    })}
    <details class="section all">
      <summary><h2>${tr('All settings')}</h2></summary>
      ${schema.groups.map((g) => html`<div class="group">
        <h3>${g.title}</h3>
        ${g.fields.filter((f) => !FOLDER_FIELDS.includes(f.name) && (defaults || f.name !== 'language')).map((f) => html`<${Field} key=${f.name} prefix=${prefix}
          field=${f} value=${byMode(f)} onChange=${(v) => setValue(f.name, v)} error=${errors[f.name]} reset=${reset(f)} />`)}
      </div>`)}
    </details>`;
}

// The browser can't hand out folder paths, so the server lists folders to choose from.
function FolderPicker({ start, source, onChoose, onInPlace, onCancel, busy }) {
  const [listing, setListing] = useState(null);
  const [typed, setTyped] = useState(start);
  const [error, setError] = useState('');
  const open = async (path) => {
    try {
      const data = await api(`/folders?path=${encodeURIComponent(path)}`);
      setListing(data);
      setTyped(data.path);
      setError('');
    } catch (err) {
      setError(err.message);
    }
  };
  useEffect(() => { open(start); }, []);
  const refused = source && listing && listing.protected;
  return html`<div class="picker">
    <form onSubmit=${(e) => { e.preventDefault(); open(typed); }}>
      <input type="text" class="mono" aria-label=${tr('Folder')} value=${typed} spellcheck="false" onInput=${(e) => setTyped(e.target.value)} />
      <button class="btn" type="submit"><${Icon} name="right" /> ${tr('Go')}</button>
    </form>
    ${error && html`<p class="error">${error}</p>`}
    ${listing && html`
      <div class="row">
        <button class="btn btn-small" disabled=${!listing.parent} onClick=${() => open(listing.parent)}><${Icon} name="up" size=${14} /> ${tr('Up')}</button>
        <button class="btn btn-small" onClick=${() => open(listing.home)}><${Icon} name="home" size=${14} /> ${tr('Home')}</button>
        <span class="small muted">${trn('{n} picture or video directly in this folder', '{n} pictures and videos directly in this folder', listing.mediaFiles)}</span>
      </div>
      <ul class="dirs">${listing.dirs.map((d) => html`<li key=${d.path}><button onClick=${() => open(d.path)}>
        <${Icon} name="folder" /> ${d.name}</button></li>`)}
        ${!listing.dirs.length && html`<li class="muted small">${tr('No subfolders.')}</li>`}</ul>
      ${listing.truncated && html`<p class="small muted">${tr('Only the first folders are listed; type a path to go further.')}</p>`}`}
    <div class="row">
      ${listing && html`<button class="btn btn-primary" disabled=${busy || refused} onClick=${() => onChoose(listing.path)}>
        <${Icon} name="check" /> ${tr('Use this folder')}</button>`}
      ${onInPlace && html`<button class="btn" disabled=${busy} onClick=${onInPlace}>${tr('Same folder (in place)')}</button>`}
      ${onCancel && html`<button class="btn" onClick=${onCancel}>${tr('Cancel')}</button>`}
    </div>
    ${refused && html`<p class="small muted">${tr("The home folder, the folders above it and system folders can't be chosen here.")}</p>`}
  </div>`;
}

// What the form was told to leave out of a folder, over a reload in another language.
const CHOICE = 'media-optimizer-choice';
const keptChoice = JSON.parse(sessionStorage.getItem(CHOICE) || 'null');
sessionStorage.removeItem(CHOICE);

// *choice*: the folders and files chosen, kept outside the form. Another target
// or new defaults make a new form, and with everything chosen again a run
// converted files nobody had picked.
function SetupView({ setup, choice, onSetup, onError }) {
  const folder = setup.folder;
  const [kept] = useState(() => (choice.current && choice.current.source === folder.source ? choice.current : null));
  const fields = {};
  for (const g of setup.schema.groups) for (const f of g.fields) fields[f.name] = f;
  const [values, setValues] = useState(() => ({
    ...Object.fromEntries(Object.values(fields).map((f) => [f.name, f.value])), ...setup.edits }));
  const [source, setSource] = useState(folder.source);
  const [target, setTarget] = useState(folder.target);
  const [picking, setPicking] = useState(folder.source ? '' : 'source');
  const [excluded, setExcluded] = useState(() => {
    if (kept) return new Set(kept.excluded);
    if (values.subfolders === 'exclude') return new Set(folder.tree.map((e) => e.rel).concat(values.exclude_folders));
    return new Set(values.exclude_folders);
  });
  const [picked, setPicked] = useState(kept ? kept.picked : folder.picked || {});      // folders with only some of their files
  useEffect(() => { choice.current = { source: folder.source, excluded: [...excluded], picked }; }, [folder.source, excluded, picked]);
  const [mode, setMode] = useState(folder.resume ? (folder.reset ? 'reset' : '') : 'new');
  const [dryRun, setDryRun] = useState(folder.dryRun);
  const [errors, setErrors] = useState({});
  const [busy, setBusy] = useState(false);
  // What the caches would skip, for the settings as they are in the form now
  // (the target format, qualities, ... decide whether a cached result still holds).
  const [cached, setCached] = useState(folder.cached || { root: [0, 0], tree: {} });
  useEffect(() => { setCached(folder.cached || { root: [0, 0], tree: {} }); }, [folder]);
  const firstValues = useRef(!setup.edits);
  useEffect(() => {
    if (firstValues.current) { firstValues.current = false; return undefined; }
    if (!values.use_cache || folder.error) return undefined;
    let alive = true;
    const timer = setTimeout(async () => {
      try { const data = await api('/cached', { settings: values }); if (alive) setCached(data); } catch (err) { /* keep the last counts */ }
    }, 300);
    return () => { alive = false; clearTimeout(timer); };
  }, [values]);

  const setValue = (name, value) => setValues((v) => ({ ...v, [name]: value }));
  const hasTarget = !!folder.target;
  // Another folder is a new form; what was changed on this one comes along,
  // except the choice of subfolders and files (*choice* has it for the same folder).
  const useFolder = async (newSource = source, newTarget = target) => {
    setBusy(true);
    const edits = Object.fromEntries(Object.entries(values).filter(([name, value]) =>
      !['subfolders', 'exclude_folders'].includes(name) && JSON.stringify(value) !== JSON.stringify(fields[name].value)));
    try {
      const data = await api('/folder', { source: newSource, target: newTarget });
      onSetup({ ...data, edits });
      // As the server took them: the same folders again don't make a new form.
      setSource(data.folder.source);
      setTarget(data.folder.target);
      onError('');
    } catch (err) { onError(err.message); }
    setBusy(false);
    setPicking('');
  };
  const start = async () => {
    setBusy(true);
    setErrors({});
    const settings = { ...values, subfolders: 'include', exclude_folders: [...excluded].sort() };
    try {
      await api('/start', { settings, files: picked, mode, dry_run: dryRun });
      onError('');
    } catch (err) {
      if (err.fields) setErrors(err.fields);
      onError(err.message);
    }
    setBusy(false);
  };
  const resumeLocked = mode === 'resume';
  // The server knows the folders applied last: a start uses those, not what is typed.
  const typed = source !== folder.source || target !== folder.target;
  const ready = !folder.error && !folder.busy && mode !== '' && !typed;
  // A resumed run keeps its own target and settings, whatever the form says.
  const runTarget = resumeLocked ? folder.resume.output || '' : folder.target;
  const deleteSetting = resumeLocked ? folder.resume.changed.delete_original ?? null : values.delete_original;
  const deleting = deleteSetting === null ? !runTarget : deleteSetting;
  return html`
    <section class="section">
      <h2>${tr('Folder')}</h2>
      <div class="field"><label for="source">${tr('Convert the files in')}</label>
        <div class="pathfield"><input type="text" id="source" class="mono" value=${source} onInput=${(e) => setSource(e.target.value)} />
          <button class="btn" disabled=${busy} aria-expanded=${picking === 'source'} onClick=${() => setPicking(picking === 'source' ? '' : 'source')}><${Icon} name="folder" /> ${tr('Browse')}</button></div>
        ${picking === 'source' && html`<${FolderPicker} key="source" start=${source} source=${true} busy=${busy}
          onChoose=${(path) => useFolder(path, target)} onCancel=${folder.source ? () => setPicking('') : null} />`}</div>
      <div class="field"><label for="target">${tr('Write the results to')}</label>
        <div class="pathfield"><input type="text" id="target" class="mono" placeholder=${tr('the same folder (in place)')} value=${target}
          onInput=${(e) => setTarget(e.target.value)} />
          <button class="btn" disabled=${busy} aria-expanded=${picking === 'target'} onClick=${() => setPicking(picking === 'target' ? '' : 'target')}><${Icon} name="folder" /> ${tr('Browse')}</button></div>
        ${picking === 'target' && html`<${FolderPicker} key="target" start=${target || source} busy=${busy}
          onChoose=${(path) => useFolder(source, path)} onInPlace=${() => useFolder(source, '')} onCancel=${() => setPicking('')} />`}</div>
      <div class="row">
        <button class="btn" disabled=${busy || !typed} onClick=${() => useFolder()}><${Icon} name="check" /> ${tr('Use these folders')}</button>
      </div>
      ${folder.error && html`<p class="error">${folder.error}</p>`}
      ${folder.busy && html`<p class="error">${folder.busy}</p>`}
      ${!folder.error && html`<p class="muted">${!resumeLocked ? '' : runTarget
        ? tr('The interrupted run continues into {folder}.', { folder: runTarget }) : tr('The interrupted run continues in place.')}${resumeLocked ? ' ' : ''}${runTarget
        ? tr('With a target folder the source is never changed.')
        : deleting ? tr('In place: originals go to the trash once their result is verified.')
                   : tr('In place: results are written next to the originals, which are kept.')}</p>`}
      ${folder.notes.map((n) => html`<p class="note note-warn">${n}</p>`)}
    </section>
    ${folder.resume && html`<section class="section resume">
      <h2>${tr('An interrupted run of this folder')}</h2>
      <p class="muted">${tr('Finished stages: {stages}.', { stages: Object.entries(folder.resume.done).filter(([, d]) => d)
          .map(([s]) => STAGE_NAMES[s] || s).join(', ') || tr('none yet') })}${' '}
        ${Object.keys(folder.resume.changed).length
          ? tr('Its settings differ from the defaults in: {settings}.', { settings: Object.entries(folder.resume.changed).map(([k, v]) => `${k} = ${JSON.stringify(v)}`).join(', ') })
          : tr('It used the default settings.')}${' '}
        ${folder.resume.files !== null && trn('It covers only the {n} file chosen for it.', 'It covers only the {n} files chosen for it.', folder.resume.files)}</p>
      <div class="row">
        <label class="choice"><input type="radio" name="mode" checked=${mode === 'resume'} onChange=${() => setMode('resume')} /> ${tr('Resume with its saved settings')}</label>
        <label class="choice"><input type="radio" name="mode" checked=${mode === 'reset'} onChange=${() => setMode('reset')} /> ${tr('Start over with the settings below')}</label>
      </div>
    </section>`}
    ${!folder.error && !resumeLocked && html`<${FolderTree} folder=${folder} excluded=${excluded} setExcluded=${setExcluded}
      picked=${picked} setPicked=${setPicked} values=${values} cached=${cached} useCache=${values.use_cache} />`}
    <fieldset class="plain" disabled=${resumeLocked}>
      <${SettingsForm} schema=${setup.schema} fields=${fields} values=${values} setValue=${setValue} hasTarget=${hasTarget} errors=${errors} />
    </fieldset>
    <section class="section start">
      <label class="check"><span>${tr('Preview only (dry run): show what would happen, change nothing')}</span>
        <input class="switch" type="checkbox" checked=${dryRun} onChange=${(e) => setDryRun(e.target.checked)} /></label>
      <${NotifySwitch} />
      ${folder.resume && mode === '' && html`<p class="note note-warn">${tr('Choose above whether to resume or start over.')}</p>`}
      ${typed && html`<p class="note note-warn">${tr('The folders above were changed: choose “Use these folders” first.')}</p>`}
      <div class="row"><button class="btn btn-primary" disabled=${busy || !ready} onClick=${start}>
        <${Icon} name=${dryRun ? 'search' : 'check'} /> ${dryRun ? tr('Start the preview') : mode === 'resume' ? tr('Resume the run') : tr('Start')}</button></div>
    </section>`;
}

// What every run starts from: the config file, not this start's options, as
// the form shows them. Saved values reach the form; a run's own changes never
// reach the file.
function DefaultsView({ onSaved, onLanguage, onClose, onError }) {
  const [data, setData] = useState(null);
  const [values, setValues] = useState({});
  const [errors, setErrors] = useState({});
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState('');
  const load = (fresh) => {
    setData(fresh);
    setValues(Object.fromEntries(fresh.schema.groups.flatMap((g) => g.fields).map((f) => [f.name, f.value])));
  };
  useEffect(() => { api('/defaults').then(load).catch((err) => onError(err.message)); }, []);
  if (!data) return html`<p class="muted">${tr('Reading the config file…')}</p>`;
  const list = data.schema.groups.flatMap((g) => g.fields);
  const fields = Object.fromEntries(list.map((f) => [f.name, f]));
  const dirty = list.some((f) => !same(values[f.name], f.value));
  const setValue = (name, value) => { setValues((v) => ({ ...v, [name]: value })); setSaved(''); };
  const save = async () => {
    setBusy(true);
    setErrors({});
    try {
      const done = await api('/defaults', { settings: Object.fromEntries(list.filter((f) => !FOLDER_FIELDS.includes(f.name)).map((f) => [f.name, values[f.name]])) });
      // The page's own texts come with it: loaded again in the new language.
      if (done.changed.includes('language')) { onLanguage(); return; }
      load(await api('/defaults'));
      setSaved(trn('Saved {n} setting.', 'Saved {n} settings.', done.changed.length));
      onSaved();
      onError('');
    } catch (err) {
      if (err.fields) setErrors(err.fields);
      onError(err.message);
    }
    setBusy(false);
  };
  return html`<section class="section">
      <h2>${tr('Default settings')}</h2>
      <p class="muted">${tr("Every run starts from these, on this page and with -y. What you change on a run's form lasts for that run and doesn't show here. Saved in {file}; only what differs from the built-in defaults is written there.",
        { file: html`<span class="mono">${data.path}</span>` })}</p>
      ${data.overridden.length > 0 && html`<p class="note note-info">${tr('This start overrides {settings} from the command line or the environment, so those stay as they are until it ends.', { settings: data.overridden.join(', ') })}</p>`}
    </section>
    <${SettingsForm} schema=${data.schema} fields=${fields} values=${values} setValue=${setValue} hasTarget=${false}
      errors=${errors} prefix="d-" defaults=${true} />
    <section class="section start">
      <div class="row">
        <button class="btn btn-primary" disabled=${busy || !dirty} onClick=${save}><${Icon} name="check" /> ${tr('Save as defaults')}</button>
        <button class="btn" onClick=${onClose}><${Icon} name="left" /> ${tr('Back')}</button>
        ${saved && !dirty && html`<span class="muted small" role="status">${saved}</span>`}
      </div>
    </section>`;
}

// --- the run ----------------------------------------------------------------------
// As keepbest's page: the run reads from top to bottom like the terminal, one
// section per stage, then the summary and what to do next. A finished stage
// folds its files away and keeps only what needs a look in view, so the end
// of a long run is near its summary.
const STAGE_ICONS = { images: 'image', gifs: 'layers', clips: 'film', video: 'film', verify: 'check' };
const OUTCOME_LABELS = { converted: tr('converted'), skipped: tr('skipped'), cached: tr('known from earlier runs'), failed: tr('failed'),
                         discarded: tr('discarded (larger)'), conflict: tr('name conflict'), dry: tr('would be converted'),
                         finished: tr('finished') };
const SHOWN_MESSAGES = 5;
const RUNNING_FILES = 6;
const fileCount = (n) => trn('{n} file', '{n} files', n);
const plannedCount = (n) => trn('{n} file that would be converted', '{n} files that would be converted', n);

function FileList({ files }) {
  return html`<ul class="files">${files.map((f, i) => html`<li key=${i}
    class=${f.status === 'OK' || f.status === 'SALVAGED' ? '' : 'other'}>
    <span class="tag">${f.status}</span>
    <span class="path">${baseName(f.src)}${f.dest ? html` → ${f.dest}` : ''}</span>
    <span class="muted small">${saving(f.before, f.after)}</span></li>`)}</ul>`;
}

// The first few in view, the rest one click away.
function Folded({ items, shown, more, render: draw }) {
  if (items.length <= shown) return draw(items);
  return html`${draw(items.slice(0, shown))}
    <details><summary class="small muted">${more(items.length - shown)}</summary>${draw(items.slice(shown))}</details>`;
}

// A group of files, every one of them, fetched when the list is opened, a part
// at a time on the page: what a preview would convert, what a run left alone
// and why. A stage still running is fetched again at its end.
const GROUP_STEP = 500;
const showMore = (left) => tr('Show {n} more of the {left} left', { n: Math.min(GROUP_STEP, left), left });
const WHY = { existing: tr('a file with the same picture is already there'), small: tr('smaller than the minimum size (min_size_mb)'),
              codec: tr('already in an efficient format (source_codecs)'), probe: tr('a test encode predicted too little saving'),
              discarded: tr('the result would be larger than the original'), 'not-a-gif': tr('not really a GIF'),
              unsupported: tr("a variant the encoder can't read"), 'taken-over': tr('already in the right format'),
              'jxl-failed': tr('JXL failed, and the WebP fallback already exists'),
              salvaged: tr('salvaged from a damaged video'), done: tr('converted before'), output: tr('a converted video'),
              'not-selected': tr('not a short clip: too long, with sound, or another codec'),
              'clip-long': tr('too long for a short clip (clip_max_seconds)'), 'clip-sound': tr("has sound, which AVIF and WebP can't store"),
              'clip-long+sound': tr('too long, and has sound'), 'clip-codec': tr("a codec the clip stage doesn't take"),
              'clip-codec+long': tr("too long, and a codec it doesn't take"), 'clip-codec+sound': tr("has sound, and a codec it doesn't take"),
              still: tr('nothing moves in it, so the WebP would be a still'),
              tracks: tr('more than one video track, of which only one would be kept'), 'clip-tracks': tr('more than one video track'),
              'clip-codec+long+sound': tr("too long, has sound, and a codec it doesn't take") };

function whyText(which) {
  const [outcome, reason] = which.split(/:(.*)/s);
  const text = WHY[reason || outcome] || reason || tr('no reason given');
  return outcome === 'cached' ? tr('{reason} (known from an earlier run)', { reason: text }) : text;
}

function FileGroup({ stage, which, label }) {
  const [open, setOpen] = useState(false);
  const [files, setFiles] = useState(null);
  const [limit, setLimit] = useState(GROUP_STEP);
  const [failed, setFailed] = useState('');
  useEffect(() => {
    if (!open) return undefined;
    let alive = true;
    api(`/files?stage=${encodeURIComponent(stage.stage)}&which=${encodeURIComponent(which)}`)
      .then((data) => { if (alive) { setFiles(data.files); setFailed(''); } })
      .catch((err) => { if (alive) setFailed(err.message); });
    return () => { alive = false; };
  }, [open, stage.state]);
  return html`<details class="planned" onToggle=${(e) => setOpen(e.target.open)}>
    <summary class="small">${label}</summary>
    ${failed && html`<p class="error">${failed}</p>`}
    ${!failed && !files && html`<p class="small muted">${tr('Loading the list…')}</p>`}
    ${files && html`<ul class="files">${files.slice(0, limit).map((f) => html`<li key=${f}><span class="path" title=${f}>${f}</span></li>`)}</ul>
      ${files.length > limit && html`<button class="btn-link small" onClick=${() => setLimit(limit + GROUP_STEP)}>${showMore(files.length - limit)}</button>`}`}
  </details>`;
}

function Messages({ messages }) {
  return html`<${Folded} items=${messages} shown=${SHOWN_MESSAGES} more=${(n) => trn('{n} more message', '{n} more messages', n)}
    render=${(list) => list.map((m) => html`<p class=${'msg ' + m.level}><span class="tag">${m.tag}</span> ${m.text}</p>`)} />`;
}

function StageCard({ stage, encodes, messages, current }) {
  const running = stage.state === 'running';
  const pct = stage.total ? Math.min(100, Math.round(stage.done * 100 / stage.total)) : null;
  const state = { waiting: tr('waiting'), running: tr('running'),
                  done: stage.code === 0 ? tr('done') : tr('ended with code {code}', { code: stage.code }),
                  earlier: tr('done in the interrupted run') }[stage.state];
  const old = stage.state === 'done' && !current;
  const files = stage.files || [];
  return html`<section class=${'section stage ' + stage.state + (stage.code ? ' bad' : '') + (old ? ' old' : '')}>
    <div class="spread"><h2><span class="dot"><${StepIcon} name=${STAGE_ICONS[stage.stage] || 'right'} /></span>${stage.title}</h2>
      <span class="muted small row">${running
      ? html`<span class="spinner" aria-hidden="true"></span> ` : ''}${state}</span></div>
    ${running && stage.total !== null && html`<div class="bar" role="progressbar" aria-valuenow=${pct || 0}
      aria-valuemin="0" aria-valuemax="100"><div style=${`width:${pct || 0}%`}></div></div>
      <p class="small muted">${trn('{done} of {n} file', '{done} of {n} files', stage.total, { done: stage.done })}</p>`}
    ${stage.state === 'done' && stage.done > 0 && html`<p class="small muted">${stage.elapsed >= 1
      ? trn('{n} file in {time}', '{n} files in {time}', stage.done, { time: duration(Math.round(stage.elapsed)) }) : fileCount(stage.done)}</p>`}
    ${Object.keys(stage.outcomes).length > 0 && html`<p class="small">${Object.entries(stage.outcomes)
      .map(([k, n]) => `${n} ${OUTCOME_LABELS[k] || k}`).join(' · ')}</p>`}
    ${stage.before > 0 && html`<p class="small">${saving(stage.before, stage.after)}</p>`}
    ${encodes.map((e) => html`<div class="encode">
      <span class="mono small">#${e.idx}${e.total ? '/' + e.total : ''} ${e.encoder.toUpperCase()}</span>
      <span class="path small">${baseName(e.src)}</span>
      <div class="bar thin"><div style=${`width:${e.percent || 0}%`}></div></div>
      <span class="small muted">${e.percent !== null ? Math.round(e.percent) + '%' : ''} ${e.speed || ''} ${e.eta !== null ? tr('{time} left', { time: duration(e.eta) }) : ''}</span>
    </div>`)}
    ${messages.length > 0 && html`<${Messages} messages=${messages} />`}
    ${Object.keys(stage.reasons || {}).length > 0 && html`<div class="reasons">
      <p class="small muted">${tr('Why these files were left as they are:')}</p>
      ${Object.entries(stage.reasons).sort((a, b) => b[1] - a[1]).map(([which, n]) => html`<${FileGroup} key=${which} stage=${stage}
        which=${which} label=${`${n} – ${whyText(which)}`} />`)}</div>`}
    ${stage.outcomes.dry > 0 && html`<${FileGroup} stage=${stage} which="dry" label=${trn('Show {n} file that would be converted', 'Show {n} files that would be converted', stage.outcomes.dry)} />`}
    ${running && files.length > 0 && html`<${FileList} files=${files.slice(-RUNNING_FILES)} />`}
    ${!running && files.length > 0 && html`<details><summary class="small muted">${stage.listed > files.length
      ? tr('Files: the last {n} of {total} (all are in the log)', { n: files.length, total: stage.listed }) : tr('Files ({n})', { n: files.length })}</summary>
      <${FileList} files=${files} /></details>`}
  </section>`;
}

// Whether any stage got going: a run that could not start has no numbers.
const ran = (progress) => !!progress && progress.stages.some((s) => s.state === 'running' || s.state === 'done');

// The run's numbers in tiles, as keepbest's summary.
function Summary({ progress, code }) {
  const t = progress.totals;
  const sum = (key) => progress.stages.reduce((n, s) => n + (s.outcomes[key] || 0), 0);
  const elapsed = progress.stages.reduce((n, s) => n + (s.elapsed || 0), 0);
  const dry = progress.dryRun;
  const tiles = [[dry ? tr('Would be converted') : tr('Converted'), dry ? sum('dry') : t.converted]];
  if (t.before > 0) {
    tiles.push([t.after <= t.before ? tr('Space saved') : tr('Space added'), formatBytes(Math.abs(t.before - t.after)),
                saving(t.before, t.after)]);
  }
  const skipped = sum('skipped') + sum('cached');
  tiles.push([tr('Skipped'), skipped]);
  if (sum('discarded')) tiles.push([tr('Kept: result larger'), sum('discarded')]);
  if (sum('conflict')) tiles.push([tr('Name conflicts'), sum('conflict')]);
  tiles.push([tr('Failed'), t.failed]);
  if (elapsed >= 1) tiles.push([tr('Time'), duration(Math.round(elapsed))]);
  return html`<section class="section">
    <h2><span class="dot"><${Icon} name="flag" size=${14} /></span>${dry ? tr('Summary – preview') : code === 130 ? tr('Summary – until it was stopped') : tr('Summary')}</h2>
    <dl class="tiles">${tiles.map(([label, value, sub]) => html`<div class="tile" key=${label}><dt>${label}</dt><dd>${value}</dd>
      ${sub && html`<dd class="sub">${sub}</dd>`}</div>`)}</dl>
    ${sum('cached') > 0 && html`<p class="small muted">${trn('{n} file of the skipped was handled by earlier runs.',
      '{n} files of the skipped were handled by earlier runs.', sum('cached'))}</p>`}
    ${skipped + sum('discarded') > 0 && html`<p class="small muted">${tr('Each stage above says why files were left as they are.')}</p>`}
    ${t.failed > 0 && html`<p class="small muted">${tr('The originals of the failed files are kept; the log tab says why.')}</p>`}
    ${dry && html`<p class="small muted">${tr('Nothing was written or deleted.')}</p>`}
    ${dry && progress.stages.filter((s) => s.outcomes.dry > 0).map((s) => html`<${FileGroup} key=${s.stage} stage=${s} which="dry" label=${`${s.title}: ${plannedCount(s.outcomes.dry)}`} />`)}
  </section>`;
}

function LogView({ lines, partial }) {
  const box = useRef(null);
  const stick = useRef(true);
  const own = useRef(false);
  useEffect(() => {
    const el = box.current;
    if (el && stick.current) { own.current = true; el.scrollTop = el.scrollHeight; }
  });
  const onScroll = () => {
    const el = box.current;
    if (own.current) { own.current = false; return; }
    stick.current = el.scrollTop + el.clientHeight >= el.scrollHeight - 40;
  };
  return html`<div class="log mono" ref=${box} onScroll=${onScroll}>
    ${lines.map((l, i) => html`<div key=${i}><${AnsiLine} text=${l} /></div>`)}
    ${partial && html`<div class="partial"><${AnsiLine} text=${partial} /></div>`}
  </div>`;
}

function RunView({ state, log, tab }) {
  const p = state.progress;
  const running = state.phase === 'running';
  const early = p.messages.filter((m) => !m.stage);
  return html`
    ${p.dryRun && html`<p class="note note-info">${tr('Preview only: nothing is written or deleted.')}</p>`}
    ${running && state.background && html`<p class="note note-info">${tr('Keeps running when you close this tab. A desktop notification says when it is done; its “Open” button brings this page back.')}</p>`}
    ${tab === 'log' ? html`<${LogView} lines=${log.lines} partial=${log.partial} />` : html`
      ${early.length > 0 && html`<section class="section"><h2>${tr('Before the stages')}</h2><${Messages} messages=${early} /></section>`}
      ${p.stages.map((s) => html`<${StageCard} key=${s.stage} stage=${s} current=${s.stage === p.current && running}
        encodes=${s.stage === 'video' ? p.encodes : []} messages=${p.messages.filter((m) => m.stage === s.stage)} />`)}
      ${state.phase === 'finished' && ran(p) && html`<${Summary} progress=${p} code=${state.code} />`}`}`;
}

// The workflow in the top bar: the settings, the stages, the summary, as
// keepbest's. The form doesn't know the run's stages yet: all of them.
const STAGES = [['images', tr('Images')], ['gifs', tr('GIFs')], ['clips', tr('Short clips')], ['video', tr('Videos')]];
const STAGE_NAMES = Object.fromEntries(STAGES);

function Steps({ state }) {
  const p = state.progress;
  const finished = state.phase === 'finished';
  const setup = state.phase === 'setup' || !p;
  const stages = setup ? STAGES.map(([id, title]) => [id, title, ''])
    : p.stages.map((s) => [s.stage, s.title, s.state === 'running' && !finished ? 'now' : s.state === 'done' || s.state === 'earlier' ? 'done' : '']);
  const steps = [['settings', tr('Settings'), setup ? 'now' : 'done'], ...stages, ['summary', tr('Summary'), finished ? 'now' : '']];
  return html`<ol class="steps" aria-label=${tr('Workflow')}>${steps.map(([id, name, cls]) => html`<li key=${id}
    class=${'step ' + cls} aria-current=${cls === 'now' ? 'step' : undefined}><span class="step-go">
    <span class="dot"><${StepIcon} name=${cls === 'done' ? 'check' : id === 'settings' ? 'settings' : id === 'summary' ? 'flag' : STAGE_ICONS[id] || 'right'} /></span>
    <span class="step-name">${name}</span></span></li>`)}</ol>`;
}

const ENDINGS = { 0: tr('The run has finished.'), 1: tr('The run could not start.'), 2: tr('A setting was not valid.'),
                  3: tr('The run has finished, but some files failed; their originals are kept.'),
                  130: tr('The run was stopped. Its progress is saved: the next start offers to resume it.'),
                  255: tr('The run stopped: an encoder vanished.') };

const endingText = ({ realRun, code }) => (realRun ? tr('The preview has finished.')
  : ENDINGS[code] || tr('The run ended with code {code}.', { code }));
// The notification: a preview waits for a decision, which its heading needn't say beside the buttons.
const waitingText = (state) => (state.realRun ? tr('The preview has finished. You can run it for real now.') : endingText(state));

// After a preview the next step is usually the same run for real, with what
// the preview ran with; the form holds those values too, to change them first.
function Finished({ state, onAgain, onClose, onReal, onBack }) {
  const real = state.realRun;
  const leave = state.returnUrl ? tr('Back to {name}', { name: state.returnName }) : tr('Close');
  return html`<section class="section finished status">
    <img class="status-icon" src="/static/icon.svg" alt="" />
    <h1>${endingText(state)}</h1>
    ${real && html`<p class="muted">${real.target
      ? tr('Nothing was changed. A real run uses the same settings and folders: the results go to {folder}.', { folder: real.target })
      : tr('Nothing was changed. A real run uses the same settings and folders.')} ${real.deletes
      ? tr('Originals go to the trash once their result is verified.') : tr('The originals are kept.')}</p>`}
    ${!real && state.returnUrl && ran(state.progress) && html`<p class="muted">${tr('{name} shows these results next to its own.', { name: state.returnName })}</p>`}
    <div class="row">
      ${real && html`<button class="btn btn-primary" onClick=${onReal}><${Icon} name="check" /> ${tr('Run it for real')}</button>
        <button class="btn" onClick=${onBack}><${Icon} name="settings" /> ${tr('Change settings or folder')}</button>`}
      ${!real && !state.returnUrl && html`<button class="btn" onClick=${onAgain}><${Icon} name="folder" /> ${tr('Process another folder')}</button>`}
      ${onClose && html`<button class=${'btn' + (real ? '' : ' btn-primary')} onClick=${onClose}><${Icon} name=${state.returnUrl ? 'left' : 'check'} /> ${leave}</button>`}
    </div>
  </section>`;
}

// --- the trash (server mode) -------------------------------------------------------
// On a NAS the trashed originals lie in a trash folder its recycle bin doesn't
// know, and there is no desktop to open it: this is the way back.
function TrashView({ onClose, onError, busyRun }) {
  const [data, setData] = useState(null);
  const [chosen, setChosen] = useState(() => new Set());
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState('');
  useEffect(() => { api('/trash').then(setData).catch((err) => onError(err.message)); }, []);
  const toggle = (id) => setChosen((old) => {
    const next = new Set(old);
    if (next.has(id)) next.delete(id); else next.add(id);
    return next;
  });
  const act = async (what) => {
    const ids = [...chosen];
    if (what === 'delete' && !confirm(trn("Delete {n} file for good? It can't be brought back.", "Delete {n} files for good? They can't be brought back.", ids.length))) return;
    setBusy(true);
    try {
      const r = await api(`/trash/${what}`, { ids });
      setData(r);
      setChosen(new Set());
      setNote([what === 'restore' ? trn('{n} file restored.', '{n} files restored.', r.count)
               : trn('{n} file deleted for good.', '{n} files deleted for good.', r.count),
               ...r.problems].join(' '));
    } catch (err) { onError(err.message); }
    setBusy(false);
  };
  const entries = data ? data.entries : [];
  const all = entries.length > 0 && chosen.size === entries.length;
  return html`<section class="stack">
    <div class="row"><button class="btn" onClick=${onClose}><${Icon} name="left" /> ${tr('Back')}</button></div>
    <h1>${tr('Trash')}</h1>
    <p class="muted">${data ? tr('Files media-optimizer and keepbest moved to the trash from {folder}.', { folder: data.root })
      : tr('Files media-optimizer and keepbest moved to the trash from this folder.')}${' '}
      ${data && data.recycleBin ? tr("Those in the NAS's recycle bin are listed too.")
        : tr("The NAS's own recycle bin doesn't hold them: restore them here, or delete them for good.")}</p>
    ${data && (data.days
      ? html`<p class="note note-info"><strong>${tr('Automatic clean-up is on:')}</strong> ${trn('media-optimizer deletes files for good after a day in the trash.', 'media-optimizer deletes files for good after {n} days in the trash.', data.days)}</p>`
      : html`<p class="note note-gray"><strong>${tr('Automatic clean-up is off:')}</strong> ${tr('media-optimizer deletes nothing here by itself. The option {option} switches it on.', { option: html`<code>--trash-days</code>` })}</p>`)}
    ${data && data.recycleBin && html`<p class="note note-gray">${tr('The NAS empties its recycle bin itself, as set there.')}</p>`}
    ${busyRun && html`<p class="note note-warn">${tr('A run is going on: change the trash when it has finished.')}</p>`}
    ${note && html`<p class="note note-info">${note}</p>`}
    ${!data ? html`<p class="muted">${tr('Looking in the trash…')}</p>` : entries.length === 0 ? html`<p class="muted">${tr('The trash is empty.')}</p>` : html`
      <div class="row">
        <label><input type="checkbox" checked=${all} onChange=${() => setChosen(all ? new Set() : new Set(entries.map((e) => e.id)))} /> ${tr('All ({n})', { n: entries.length })}</label>
        <button class="btn btn-primary" disabled=${busy || busyRun || !chosen.size} onClick=${() => act('restore')}><${Icon} name="undo" /> ${tr('Restore')}</button>
        <button class="btn btn-danger" disabled=${busy || busyRun || !chosen.size} onClick=${() => act('delete')}><${Icon} name="trash" /> ${tr('Delete for good')}</button>
      </div>
      <div class="card">${entries.map((e) => html`<label class="list-row" key=${e.id}>
        <input type="checkbox" checked=${chosen.has(e.id)} onChange=${() => toggle(e.id)} />
        <span class="grow"><span class="mono">${e.path}</span><br />
          <span class="small muted">${e.deleted.replace('T', ' ')}${e.folder ? ` · ${tr('a folder')}` : ` · ${formatBytes(e.size)}`}</span></span>
      </label>`)}</div>`}
  </section>`;
}

// --- the page ---------------------------------------------------------------------
// A newer media-optimizer, in one line under the top bar: the command, and with
// pipx a button that installs it; then the program starts again on the same
// address and this page loads itself again.
function UpdateNotice({ update, onError }) {
  const [hidden, setHidden] = useState(false);
  const [sending, setSending] = useState(false);
  if (!update || (hidden && update.state === 'available')) return null;
  const { version, state } = update;
  const install = async () => {
    setSending(true);
    try { await api('/update', {}); } catch (err) { onError(err.message); }
    setSending(false);
  };
  if (state === 'installing' || state === 'restarting') {
    return html`<div class="update" role="status">${state === 'installing'
      ? tr('Installing media-optimizer {version}; this takes a minute or two, then it starts again.', { version })
      : tr('media-optimizer {version} is installed and starts again…', { version })}</div>`;
  }
  const failed = state === 'failed';
  const where = tr('Possible when no run is going on');
  return html`<div class="update" role="status">
    <div class="row">
      ${failed
        ? html`<span class="update-bad">${tr("The update to media-optimizer {version} didn't work (exit code {code}).", { version, code: update.code })}</span>`
        : html`<span><b>${tr('media-optimizer {version} is available', { version })}</b> <span class="muted">${tr('(this is {version})', { version: update.current })}</span></span>`}
      ${update.installable && html`<button class="btn btn-small" disabled=${!update.ready || sending}
        title=${update.ready ? tr('Install it with pipx, then media-optimizer starts again here') : where}
        onClick=${install}><${Icon} name="down" size=${14} /> ${failed ? tr('Try again') : tr('Update')}</button>`}
      <a class="small" href=${update.notes} target="_blank" rel="noopener noreferrer">${tr("What's new")} <${Icon} name="link" size=${13} /></a>
      ${!failed && html`<button class="btn btn-small" onClick=${() => setHidden(true)}>${tr('Not now')}</button>`}
      ${update.installable && !update.ready && html`<span class="small muted">${tr('Update: when the run has finished')}</span>`}
    </div>
    ${failed && html`<pre class="update-command mono">${update.output}</pre>
      <p class="small muted">${tr("All of pipx's output is in update.log in the state folder.")}</p>`}
    <details class="small" open=${failed}>
      <summary>${update.installable ? tr('The command, to run it in a terminal') : tr('How to update')}</summary>
      <pre class="update-command mono">${update.command}</pre>
    </details>
  </div>`;
}

function App() {
  const [state, setState] = useState(null);
  const [setup, setSetup] = useState(null);
  const [log, setLog] = useState({ lines: [], partial: '', next: 0, run: 0 });
  const [error, setError] = useState('');
  const [closed, setClosed] = useState(false);
  const [tab, setTab] = useState('progress');
  const [editing, setEditing] = useState(false);     // the defaults, over the form
  const [trashing, setTrashing] = useState(false);   // the trash (server mode), over the form or the end
  const [formRun, setFormRun] = useState(0);
  const choice = useRef(keptChoice);                 // the form's folders and files (SetupView)
  const logRef = useRef(log);
  const stick = useRef(true);
  const lastHeight = useRef(0);
  const ownScroll = useRef(false);
  const phaseRef = useRef(null);

  useEffect(() => {
    let alive = !closed;   // a closed page stays closed when the next media-optimizer answers on its address
    if (!alive) return undefined;
    (async () => {
      let rev = 0;
      let going = false;              // a run was going on when the page last asked
      let boot = null;
      let restarting = false;
      let lost = false;               // the message shown is this loop's own
      while (alive) {
        try {
          const known = logRef.current;
          // Updated: the old program goes away, the new one answers on the same address.
          const next = await api(`/state?since=${restarting ? 0 : rev}&log=${known.next}&run=${known.run}`);
          if (boot && next.boot !== boot) { location.reload(); return; }
          boot = next.boot;
          rev = next.rev;
          restarting = !!next.update && next.update.state === 'restarting';
          if (next.log) {
            // The server sends the lines from where this page stopped, or a
            // new run's from its start.
            const base = next.run === known.run ? known.lines : [];
            const fresh = { lines: base.concat(next.log.lines).slice(-4000), partial: next.log.partial,
                            next: next.log.from + next.log.lines.length, run: next.run };
            logRef.current = fresh;
            setLog(fresh);
          }
          setState(next);
          // Not for a run the reader stopped, nor in the background, where the program tells it (web.Watch).
          const ended = going && next.phase === 'finished' && next.code !== 130 && !next.background;
          going = next.phase === 'running';
          if (ended && !looking() && notifies()) notify(waitingText(next));
          if (lost) { lost = false; setError(''); }
          if (restarting) await sleep(300);
          else if (next.phase === 'finished') await sleep(2000);
        } catch (err) {
          if (restarting) { await sleep(300); continue; }
          lost = true;
          setError(err.message);
          await sleep(2000);
        }
      }
    })();
    const ping = setInterval(() => api('/ping', {}).catch(() => {}), 15000);
    const closing = () => navigator.sendBeacon('/api/closing', '');
    addEventListener('pagehide', closing);
    return () => { alive = false; clearInterval(ping); removeEventListener('pagehide', closing); };
  }, [closed]);

  // The form, fresh whenever the page is back at the start.
  const phase = state && state.phase;
  // The next action that works takes a message away, or time does.
  useEffect(() => {
    if (!error) return undefined;
    const timer = setTimeout(() => setError(''), 20000);
    return () => clearTimeout(timer);
  }, [error]);
  const loadSetup = () => api('/setup').then(setSetup).catch((err) => setError(err.message));
  useEffect(() => {
    if (phase === 'setup') loadSetup();
    else { setSetup(null); setEditing(false); }   // or the old form comes back: it reads its values once
    if (phase && phase !== 'setup') choice.current = null;     // after a run the server says what was chosen
  }, [phase]);

  // While a run goes on, the browser asks before the tab closes (closing it
  // stops the run), unless it was asked to keep running in the background.
  // As a server the run goes on without the page anyway.
  const background = !!(state && (state.background || state.server));
  useEffect(() => {
    if (phase !== 'running' || background) return undefined;
    const guard = (event) => event.preventDefault();
    addEventListener('beforeunload', guard);
    return () => removeEventListener('beforeunload', guard);
  }, [phase, background]);

  // As keepbest's page: new content scrolls the page only for a reader who
  // was at its end; one who scrolled up to read stays where they are.
  const follow = () => {
    if (phaseRef.current === 'setup') return;
    const height = document.documentElement.scrollHeight;
    if (height !== lastHeight.current && stick.current) {
      ownScroll.current = true;
      scrollTo(0, height);
    }
    lastHeight.current = height;
  };
  useEffect(() => {
    const onScroll = () => {
      if (ownScroll.current) { ownScroll.current = false; return; }
      stick.current = scrollY + innerHeight >= document.documentElement.scrollHeight - 40;
    };
    addEventListener('scroll', onScroll, { passive: true });
    const grows = new ResizeObserver(follow);
    grows.observe(document.body);
    return () => { removeEventListener('scroll', onScroll); grows.disconnect(); };
  }, []);
  // The form starts at its top; a run is followed from its start.
  phaseRef.current = phase;
  useEffect(() => { stick.current = phase !== 'setup'; if (phase === 'setup') setTab('progress'); }, [phase]);
  useEffect(follow);

  const stop = async () => {
    if (!confirm(tr('Stop the run? Its progress is saved; the next start offers to resume it.'))) return;
    try { await api('/stop', {}); } catch (err) { setError(err.message); }
  };
  const keepRunning = async () => {
    try { await api('/background', {}); } catch (err) { setError(err.message); }
  };
  const post = (path) => async () => { try { await api(path, {}); setError(''); } catch (err) { setError(err.message); } };
  const again = post('/again');
  const real = async () => { setTab('progress'); await post('/real')(); };
  const back = post('/back');
  const close = async () => {
    try { await api('/quit', {}); } catch (err) { setError(err.message); return; }
    if (state.returnUrl) location.href = state.returnUrl;
    else setClosed(true);
  };
  // Server mode with media-optimizer's own password: the login ends, the program goes on.
  const logout = async () => {
    await fetch('/api/logout', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' }).catch(() => {});
    location.replace('/');
  };

  if (!state) return html`<main><p class="muted">${tr('Connecting…')}</p></main>`;
  const running = phase === 'running';
  const server = state.server;
  // A server ends only when another program's page (keepbest) opened it: its "Back to".
  const canClose = !server || !!state.returnUrl;
  return html`
    <div class="top"><header class="topbar">
      <div><span class="brand"><img src="/static/logo.svg" alt="" width="28" height="28" />
        <span class="brand-text"><span><span class="brand-name">media-optimizer</span> <span class="version">${state.version}</span></span>
          ${state.source && html`<span class="brand-sub" title=${state.source}>${state.source}</span>`}</span></span></div>
      <${Steps} state=${state} />
      <div class="topbar-end">
        ${phase !== 'setup' && state.progress && html`<div class="segmented" role="tablist">
          <button role="tab" aria-selected=${tab === 'progress'} class=${tab === 'progress' ? 'on' : ''} title=${tr('Progress')} aria-label=${tr('Progress')}
            onClick=${() => setTab('progress')}><${Icon} name="layers" /></button>
          <button role="tab" aria-selected=${tab === 'log'} class=${tab === 'log' ? 'on' : ''} title=${tr('Log')} aria-label=${tr('Log')}
            onClick=${() => setTab('log')}><${Icon} name="list" /></button>
        </div>`}
        ${server && !running && html`<button class=${'btn' + (trashing ? ' btn-on' : '')} title=${tr('What went to the trash')}
          onClick=${() => setTrashing(!trashing)}><${Icon} name="trash" /><span class="btn-text">${tr('Trash')}</span></button>`}
        ${running && !background && html`<button class="btn" disabled=${state.stopping} title=${tr('Keep running in the background')}
          onClick=${keepRunning}><${Icon} name="down" /><span class="btn-text">${tr('In the background')}</span></button>`}
        ${running && html`<button class="btn btn-danger" disabled=${state.stopping} title=${tr('Stop the run')} onClick=${stop}>
          <${Icon} name="stop" /><span class="btn-text">${state.stopping ? tr('Stopping…') : tr('Stop')}</span></button>`}
        ${phase === 'setup' && !editing && html`<button class="btn" title=${tr('Change what every run starts from')} onClick=${() => setEditing(true)}>
          <${Icon} name="settings" /><span class="btn-text">${tr('Defaults')}</span></button>`}
        ${phase === 'setup' && canClose && html`<button class="btn" title=${state.returnUrl ? tr('Back to {name}', { name: state.returnName }) : tr('Close media-optimizer')} onClick=${close}>
          <${Icon} name=${state.returnUrl ? 'left' : 'power'} /><span class="btn-text">${state.returnUrl ? tr('Back to {name}', { name: state.returnName }) : tr('Close')}</span></button>`}
        ${server && server.logout && html`<button class="btn" title=${tr('Log out of media-optimizer')} onClick=${logout}>
          <${Icon} name="power" /><span class="btn-text">${tr('Log Out')}</span></button>`}
      </div>
    </header>
    <${UpdateNotice} update=${state.update} onError=${setError} /></div>
    <main class=${phase === 'setup' ? 'narrow' : ''}>
      ${trashing && !running && html`<${TrashView} onClose=${() => setTrashing(false)} onError=${setError} busyRun=${running} />`}
      <div hidden=${trashing && !running}>
      ${phase === 'setup' && editing && html`<${DefaultsView} onClose=${() => setEditing(false)} onError=${setError}
        onSaved=${() => loadSetup().then(() => setFormRun((n) => n + 1))}
        onLanguage=${() => { sessionStorage.setItem(CHOICE, JSON.stringify(choice.current)); location.reload(); }} />`}
      ${phase === 'setup' && (setup ? html`<div class="form" hidden=${editing}><${SetupView} key=${setup.folder.source + '|' + setup.folder.target + '|' + formRun}
        setup=${setup} choice=${choice} onSetup=${setSetup} onError=${setError} /></div>` : html`<p class="muted" hidden=${editing}>${tr('Looking at the folder…')}</p>`)}
      ${phase !== 'setup' && state.progress && html`<${RunView} state=${state} log=${log} tab=${tab} />`}
      ${phase === 'finished' && html`<${Finished} state=${state} onAgain=${again} onClose=${canClose ? close : null} onReal=${real} onBack=${back} />`}
      </div>
    </main>
    ${error && !closed && html`<div class="toasts"><div class="toast toast-error" role="alert"><span>${error}</span></div></div>`}
    <div class="overlay" hidden=${!closed}><div class="card status">
      <img class="status-icon" src="/static/icon.svg" alt="" />
      <h1>${tr('media-optimizer has ended')}</h1>
      <p class="muted">${tr('You can close this tab.')}</p>
    </div></div>
  `;
}

render(html`<${App} />`, document.getElementById('app'));
