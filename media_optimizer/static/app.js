// media-optimizer's page. Everything comes from the server (media_optimizer/web.py):
// /api/setup for the form, /api/state for the run. The run itself is the real
// program (run -y); the page only starts it, shows it and can stop it.
import { html, render, useState, useEffect, useRef } from '/static/vendor/preact-htm.js';
import { Icon } from '/static/icons.js';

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
    throw new Error('media-optimizer is not responding. Is it still running?');
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(data.error || `${response.status} ${response.statusText}`);
    error.fields = data.fields || null;
    throw error;
  }
  return data;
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
  return `${n.toFixed(i ? 1 : 0)} ${units[i]}`;
}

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
const ORIGINS = { config: 'from the config file', env: 'from the environment', cli: 'from the command line' };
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
      ${field.choices.map((c) => html`<option value=${c}>${c}</option>`)}</select>`;
  } else if (field.kind === 'int' || field.kind === 'num') {
    input = html`<input type="number" id=${id} min=${field.min} max=${field.max} step=${field.kind === 'int' ? 1 : 'any'}
      placeholder=${field.nullable ? 'automatic' : ''} value=${value === null ? '' : value}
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
        onChange=${(e) => onChange(e.target.checked ? false : null)} /> off</label>
      <input type="text" id=${id} disabled=${value === false} placeholder="default file"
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
const SKIPPED_FILE = { cached: 'done before: skipped', small: 'smaller than the minimum size: skipped' };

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
  if (!files) return html`<p class="small muted">Loading the list…</p>`;
  return html`<ul class="tree-files">${files.slice(0, limit).map((f) => html`<li key=${f.name}>
      <label><input type="checkbox" checked=${isOn(f.name)} onChange=${() => toggle(f.name)} />
        <span class="mono">${f.name}</span></label>
      <span class="muted small">${formatBytes(f.size)}</span>
      ${f.why && html`<span class="cached">${SKIPPED_FILE[f.why]}</span>`}</li>`)}</ul>
    ${files.length > limit && html`<button class="btn-link small" onClick=${() => setLimit(limit + GROUP_STEP)}>Show ${Math.min(GROUP_STEP, files.length - limit)} more of the ${files.length - limit} left</button>`}`;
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
    opened.has(rel) ? 'hide files' : 'choose files'}</button>`;
  const some = (rel, total) => picked[rel] && html`<span class="chosen">${
    picked[rel].only ? picked[rel].only.length : total - picked[rel].without.length} of ${total} chosen</span>`;
  const list = (rel, total) => opened.has(rel) && total > 0 && html`<${FolderFiles} key=${`files:${rel}`} rel=${rel} values=${values}
    isOn=${isOn(rel)} toggle=${toggleFile(rel, total)} />`;
  const counts = (i, v) => [i && `${i} image${i === 1 ? '' : 's'}`, v && `${v} video${v === 1 ? '' : 's'}`]
    .filter(Boolean).join(' · ');
  const skippedOf = (rel) => (useCache ? (rel === '.' ? cached.root : cached.tree[rel]) || [0, 0] : [0, 0]);
  // "2 images · 1 video, 1 done before: skipped" / "(nothing new: done before)"
  const amount = (rel, i, v) => {
    const [si, sv] = skippedOf(rel);
    const skipped = si + sv;
    if (!skipped) return html`<span class="muted">${counts(i, v)}</span>`;
    if (skipped === i + v) return html`<span class="muted">${counts(i, v)}</span> <span class="cached">all done before: skipped</span>`;
    return html`<span class="muted">${counts(i, v)}</span> <span class="cached">${skipped} done before: skipped</span>`;
  };
  const allDone = (rel, i, v) => { const [si, sv] = skippedOf(rel); return i + v > 0 && si + sv === i + v; };
  const total = [cached.root, ...Object.values(cached.tree)].reduce((n, [i, v]) => n + i + v, 0);
  return html`<section class="section">
    <h2>Folders and files</h2>
    <p class="muted small">A folder's checkbox covers its own files. Switching a folder switches the folders below it too.${' '}
      <i>Choose files</i> lists a folder's files, to convert only some of them.</p>
    ${total > 0 && (useCache
      ? html`<p class="note note-info">${total} file${total === 1 ? ' was' : 's were'} handled by earlier runs and ${total === 1 ? 'is' : 'are'} skipped
          (marked below): the caches keep their result while a file and the settings that decided it stay the same.
          To check them again, choose <i>Scan all files again</i> below.</p>`
      : html`<p class="note note-info">The caches are ignored for this run: the ${total} file${total === 1 ? '' : 's'} earlier runs handled ${total === 1 ? 'is' : 'are'} checked again.</p>`)}
    <ul class="tree">
      <li class=${allDone('.', ri, rv) ? 'done-before' : ''}><label>${box('.', false)}
        <span class="mono">${baseName(folder.source)}</span> <span class="muted">(directly in it${ri || rv ? ': ' : ''}</span>${ri || rv ? amount('.', ri, rv) : ''}<span class="muted">)</span></label>
        ${some('.', ri + rv)} ${filesButton('.', ri + rv)}${list('.', ri + rv)}</li>
      ${entries.map((e) => {
        const depth = e.rel.split('/').length;
        const kids = below(e.rel).length;
        return html`<li class=${allDone(e.rel, e.images, e.videos) ? 'done-before' : ''} style=${`padding-left:${depth * 20}px`}>
          <label>${box(e.rel, true)}
            <span class="mono">${e.rel.split('/').pop()}</span> ${amount(e.rel, e.images, e.videos)}</label>
          ${kids > 0 && html` <button class="btn-link" onClick=${() => toggle(e.rel, false)}>only this folder</button>`}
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
    <summary><h2>${sec.title}</h2><span class="muted small">${sec.hint}</span></summary>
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
      ${own.current && html`<option value="">Your own settings</option>`}
      ${items.map((item) => html`<option value=${item.name}>${item.label}</option>`)}</select>
    <p class="doc">${current ? current.hint : 'None of the presets: the settings below differ from them.'}</p></div>`;
}
const PRESET_LABELS = { image: 'Pictures', video: 'Videos' };

function SettingsForm({ schema, fields, values, setValue, hasTarget, errors, prefix = 'f-', defaults = false }) {
  // A switch not chosen yet follows the mode, as the question about it shows.
  const byMode = (f) => (f.kind === 'bool' && values[f.name] === null ? !hasTarget : values[f.name]);
  const reset = (f) => defaults && !same(values[f.name], f.default)
    && html`<button class="btn-link small" onClick=${() => setValue(f.name, f.default)}>Back to the built-in default</button>`;
  return html`<section class="section"><h2>Presets</h2>
      <p class="muted small">A preset fills in the settings below. You can change each of them afterwards.</p>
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
      <summary><h2>All settings</h2></summary>
      ${schema.groups.map((g) => html`<div class="group">
        <h3>${g.title}</h3>
        ${g.fields.filter((f) => !FOLDER_FIELDS.includes(f.name)).map((f) => html`<${Field} key=${f.name} prefix=${prefix}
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
      <input type="text" class="mono" aria-label="Folder" value=${typed} spellcheck="false" onInput=${(e) => setTyped(e.target.value)} />
      <button class="btn" type="submit"><${Icon} name="right" /> Go</button>
    </form>
    ${error && html`<p class="error">${error}</p>`}
    ${listing && html`
      <div class="row">
        <button class="btn btn-small" disabled=${!listing.parent} onClick=${() => open(listing.parent)}><${Icon} name="up" size=${14} /> Up</button>
        <button class="btn btn-small" onClick=${() => open(listing.home)}><${Icon} name="home" size=${14} /> Home</button>
        <span class="small muted">${listing.mediaFiles} picture/video file(s) directly in this folder</span>
      </div>
      <ul class="dirs">${listing.dirs.map((d) => html`<li key=${d.path}><button onClick=${() => open(d.path)}>
        <${Icon} name="folder" /> ${d.name}</button></li>`)}
        ${!listing.dirs.length && html`<li class="muted small">No subfolders.</li>`}</ul>
      ${listing.truncated && html`<p class="small muted">Only the first folders are listed; type a path to go further.</p>`}`}
    <div class="row">
      ${listing && html`<button class="btn btn-primary" disabled=${busy || refused} onClick=${() => onChoose(listing.path)}>
        <${Icon} name="check" /> Use this folder</button>`}
      ${onInPlace && html`<button class="btn" disabled=${busy} onClick=${onInPlace}>Same folder (in place)</button>`}
      ${onCancel && html`<button class="btn" onClick=${onCancel}>Cancel</button>`}
    </div>
    ${refused && html`<p class="small muted">The home folder, the folders above it and system folders can't be chosen here.</p>`}
  </div>`;
}

function SetupView({ setup, onSetup, onError }) {
  const folder = setup.folder;
  const fields = {};
  for (const g of setup.schema.groups) for (const f of g.fields) fields[f.name] = f;
  const [values, setValues] = useState(() => ({
    ...Object.fromEntries(Object.values(fields).map((f) => [f.name, f.value])), ...setup.edits }));
  const [source, setSource] = useState(folder.source);
  const [target, setTarget] = useState(folder.target);
  const [picking, setPicking] = useState(folder.source ? '' : 'source');
  const [excluded, setExcluded] = useState(() => {
    if (values.subfolders === 'exclude') return new Set(folder.tree.map((e) => e.rel).concat(values.exclude_folders));
    return new Set(values.exclude_folders);
  });
  const [picked, setPicked] = useState(folder.picked || {});      // folders with only some of their files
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
  // except the choice of subfolders, which belonged to the old folder.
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
      <h2>Folder</h2>
      <div class="field"><label for="source">Convert the files in</label>
        <div class="pathfield"><input type="text" id="source" class="mono" value=${source} onInput=${(e) => setSource(e.target.value)} />
          <button class="btn" disabled=${busy} aria-expanded=${picking === 'source'} onClick=${() => setPicking(picking === 'source' ? '' : 'source')}><${Icon} name="folder" /> Browse</button></div>
        ${picking === 'source' && html`<${FolderPicker} key="source" start=${source} source=${true} busy=${busy}
          onChoose=${(path) => useFolder(path, target)} onCancel=${folder.source ? () => setPicking('') : null} />`}</div>
      <div class="field"><label for="target">Write the results to</label>
        <div class="pathfield"><input type="text" id="target" class="mono" placeholder="the same folder (in place)" value=${target}
          onInput=${(e) => setTarget(e.target.value)} />
          <button class="btn" disabled=${busy} aria-expanded=${picking === 'target'} onClick=${() => setPicking(picking === 'target' ? '' : 'target')}><${Icon} name="folder" /> Browse</button></div>
        ${picking === 'target' && html`<${FolderPicker} key="target" start=${target || source} busy=${busy}
          onChoose=${(path) => useFolder(source, path)} onInPlace=${() => useFolder(source, '')} onCancel=${() => setPicking('')} />`}</div>
      <div class="row">
        <button class="btn" disabled=${busy || !typed} onClick=${() => useFolder()}><${Icon} name="check" /> Use these folders</button>
      </div>
      ${folder.error && html`<p class="error">${folder.error}</p>`}
      ${folder.busy && html`<p class="error">${folder.busy}</p>`}
      ${!folder.error && html`<p class="muted">${resumeLocked ? `The interrupted run continues ${runTarget ? `into ${runTarget}` : 'in place'}. ` : ''}${runTarget
        ? 'With a target folder the source is never changed.'
        : deleting ? 'In place: originals go to the trash once their result is verified.'
                   : 'In place: results are written next to the originals, which are kept.'}</p>`}
      ${folder.notes.map((n) => html`<p class="note note-warn">${n}</p>`)}
    </section>
    ${folder.resume && html`<section class="section resume">
      <h2>An interrupted run of this folder</h2>
      <p class="muted">Finished stages: ${Object.entries(folder.resume.done).filter(([, d]) => d).map(([s]) => s).join(', ') || 'none yet'}.
        ${Object.keys(folder.resume.changed).length
          ? ` Its settings differ from the defaults in: ${Object.entries(folder.resume.changed).map(([k, v]) => `${k} = ${JSON.stringify(v)}`).join(', ')}.`
          : ' It used the default settings.'}
        ${folder.resume.files !== null && ` It covers only the ${plural(folder.resume.files, 'file')} chosen for it.`}</p>
      <div class="row">
        <label class="choice"><input type="radio" name="mode" checked=${mode === 'resume'} onChange=${() => setMode('resume')} /> Resume with its saved settings</label>
        <label class="choice"><input type="radio" name="mode" checked=${mode === 'reset'} onChange=${() => setMode('reset')} /> Start over with the settings below</label>
      </div>
    </section>`}
    ${!folder.error && !resumeLocked && html`<${FolderTree} folder=${folder} excluded=${excluded} setExcluded=${setExcluded}
      picked=${picked} setPicked=${setPicked} values=${values} cached=${cached} useCache=${values.use_cache} />`}
    <fieldset class="plain" disabled=${resumeLocked}>
      <${SettingsForm} schema=${setup.schema} fields=${fields} values=${values} setValue=${setValue} hasTarget=${hasTarget} errors=${errors} />
    </fieldset>
    <section class="section start">
      <label class="check"><span>Preview only (dry run): show what would happen, change nothing</span>
        <input class="switch" type="checkbox" checked=${dryRun} onChange=${(e) => setDryRun(e.target.checked)} /></label>
      ${folder.resume && mode === '' && html`<p class="note note-warn">Choose above whether to resume or start over.</p>`}
      ${typed && html`<p class="note note-warn">The folders above were changed: choose “Use these folders” first.</p>`}
      <div class="row"><button class="btn btn-primary" disabled=${busy || !ready} onClick=${start}>
        <${Icon} name=${dryRun ? 'search' : 'check'} /> ${dryRun ? 'Start the preview' : mode === 'resume' ? 'Resume the run' : 'Start'}</button></div>
    </section>`;
}

// What every run starts from: the config file, not this start's options, as
// the form shows them. Saved values reach the form; a run's own changes never
// reach the file.
function DefaultsView({ onSaved, onClose, onError }) {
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
  if (!data) return html`<p class="muted">Reading the config file…</p>`;
  const list = data.schema.groups.flatMap((g) => g.fields);
  const fields = Object.fromEntries(list.map((f) => [f.name, f]));
  const dirty = list.some((f) => !same(values[f.name], f.value));
  const setValue = (name, value) => { setValues((v) => ({ ...v, [name]: value })); setSaved(''); };
  const save = async () => {
    setBusy(true);
    setErrors({});
    try {
      const done = await api('/defaults', { settings: Object.fromEntries(list.filter((f) => !FOLDER_FIELDS.includes(f.name)).map((f) => [f.name, values[f.name]])) });
      load(await api('/defaults'));
      setSaved(`Saved ${plural(done.changed.length, 'setting')}.`);
      onSaved();
      onError('');
    } catch (err) {
      if (err.fields) setErrors(err.fields);
      onError(err.message);
    }
    setBusy(false);
  };
  return html`<section class="section">
      <h2>Default settings</h2>
      <p class="muted">Every run starts from these, on this page and with -y. What you change on a run's form lasts for that run and doesn't show here. Saved in <span class="mono">${data.path}</span>; only what differs from the built-in defaults is written there.</p>
      ${data.overridden.length > 0 && html`<p class="note note-info">This start overrides ${data.overridden.join(', ')} from the command line or the environment, so those stay as they are until it ends.</p>`}
    </section>
    <${SettingsForm} schema=${data.schema} fields=${fields} values=${values} setValue=${setValue} hasTarget=${false}
      errors=${errors} prefix="d-" defaults=${true} />
    <section class="section start">
      <div class="row">
        <button class="btn btn-primary" disabled=${busy || !dirty} onClick=${save}><${Icon} name="check" /> Save as defaults</button>
        <button class="btn" onClick=${onClose}><${Icon} name="left" /> Back</button>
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
const OUTCOME_LABELS = { converted: 'converted', skipped: 'skipped', cached: 'known from earlier runs', failed: 'failed',
                         discarded: 'discarded (larger)', conflict: 'name conflict', dry: 'would be converted',
                         finished: 'finished' };
const SHOWN_MESSAGES = 5;
const RUNNING_FILES = 6;
const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;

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
const WHY = { existing: 'a file with the same picture is already there', small: 'smaller than the minimum size (min_size_mb)',
              codec: 'already in an efficient format (source_codecs)', probe: 'a test encode predicted too little saving',
              discarded: 'the result would be larger than the original', 'not-a-gif': 'not really a GIF',
              unsupported: 'a variant the encoder can\'t read', 'taken-over': 'already in the right format',
              'jxl-failed': 'JXL failed, and the WebP fallback already exists',
              salvaged: 'salvaged from a damaged video', done: 'converted before', output: 'a converted video',
              'not-selected': 'not a short clip: too long, with sound, or another codec',
              'clip-long': 'too long for a short clip (clip_max_seconds)', 'clip-sound': 'has sound, which AVIF and WebP can\'t store',
              'clip-long+sound': 'too long, and has sound', 'clip-codec': 'a codec the clip stage doesn\'t take',
              'clip-codec+long': 'too long, and a codec it doesn\'t take', 'clip-codec+sound': 'has sound, and a codec it doesn\'t take',
              still: 'nothing moves in it, so the WebP would be a still',
              tracks: 'more than one video track, of which only one would be kept', 'clip-tracks': 'more than one video track',
              'clip-codec+long+sound': 'too long, has sound, and a codec it doesn\'t take' };

function whyText(which) {
  const [outcome, reason] = which.split(/:(.*)/s);
  const text = WHY[reason || outcome] || reason || 'no reason given';
  return outcome === 'cached' ? `${text} (known from an earlier run)` : text;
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
    ${!failed && !files && html`<p class="small muted">Loading the list…</p>`}
    ${files && html`<ul class="files">${files.slice(0, limit).map((f) => html`<li key=${f}><span class="path" title=${f}>${f}</span></li>`)}</ul>
      ${files.length > limit && html`<button class="btn-link small" onClick=${() => setLimit(limit + GROUP_STEP)}>Show ${Math.min(GROUP_STEP, files.length - limit)} more of the ${files.length - limit} left</button>`}`}
  </details>`;
}

function Messages({ messages }) {
  return html`<${Folded} items=${messages} shown=${SHOWN_MESSAGES} more=${(n) => `${plural(n, 'more message')}`}
    render=${(list) => list.map((m) => html`<p class=${'msg ' + m.level}><span class="tag">${m.tag}</span> ${m.text}</p>`)} />`;
}

function StageCard({ stage, encodes, messages, current }) {
  const running = stage.state === 'running';
  const pct = stage.total ? Math.min(100, Math.round(stage.done * 100 / stage.total)) : null;
  const state = { waiting: 'waiting', running: 'running', done: stage.code === 0 ? 'done' : `ended with code ${stage.code}`,
                  earlier: 'done in the interrupted run' }[stage.state];
  const old = stage.state === 'done' && !current;
  const files = stage.files || [];
  return html`<section class=${'section stage ' + stage.state + (stage.code ? ' bad' : '') + (old ? ' old' : '')}>
    <div class="spread"><h2><span class="dot"><${StepIcon} name=${STAGE_ICONS[stage.stage] || 'right'} /></span>${stage.title}</h2>
      <span class="muted small row">${running
      ? html`<span class="spinner" aria-hidden="true"></span> ` : ''}${state}</span></div>
    ${running && stage.total !== null && html`<div class="bar" role="progressbar" aria-valuenow=${pct || 0}
      aria-valuemin="0" aria-valuemax="100"><div style=${`width:${pct || 0}%`}></div></div>
      <p class="small muted">${stage.done} of ${plural(stage.total, 'file')}</p>`}
    ${stage.state === 'done' && stage.done > 0 && html`<p class="small muted">${plural(stage.done, 'file')}${stage.elapsed >= 1
      ? ` in ${duration(Math.round(stage.elapsed))}` : ''}</p>`}
    ${Object.keys(stage.outcomes).length > 0 && html`<p class="small">${Object.entries(stage.outcomes)
      .map(([k, n]) => `${n} ${OUTCOME_LABELS[k] || k}`).join(' · ')}</p>`}
    ${stage.before > 0 && html`<p class="small">${saving(stage.before, stage.after)}</p>`}
    ${encodes.map((e) => html`<div class="encode">
      <span class="mono small">#${e.idx}${e.total ? '/' + e.total : ''} ${e.encoder.toUpperCase()}</span>
      <span class="path small">${baseName(e.src)}</span>
      <div class="bar thin"><div style=${`width:${e.percent || 0}%`}></div></div>
      <span class="small muted">${e.percent !== null ? Math.round(e.percent) + '%' : ''} ${e.speed || ''} ${e.eta !== null ? duration(e.eta) + ' left' : ''}</span>
    </div>`)}
    ${messages.length > 0 && html`<${Messages} messages=${messages} />`}
    ${Object.keys(stage.reasons || {}).length > 0 && html`<div class="reasons">
      <p class="small muted">Why these files were left as they are:</p>
      ${Object.entries(stage.reasons).sort((a, b) => b[1] - a[1]).map(([which, n]) => html`<${FileGroup} key=${which} stage=${stage}
        which=${which} label=${`${n} – ${whyText(which)}`} />`)}</div>`}
    ${stage.outcomes.dry > 0 && html`<${FileGroup} stage=${stage} which="dry" label=${`Show ${plural(stage.outcomes.dry, 'file')} that would be converted`} />`}
    ${running && files.length > 0 && html`<${FileList} files=${files.slice(-RUNNING_FILES)} />`}
    ${!running && files.length > 0 && html`<details><summary class="small muted">${stage.listed > files.length
      ? `Files: the last ${files.length} of ${stage.listed} (all are in the log)` : `Files (${files.length})`}</summary>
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
  const tiles = [[dry ? 'Would be converted' : 'Converted', dry ? sum('dry') : t.converted]];
  if (t.before > 0) {
    tiles.push([t.after <= t.before ? 'Space saved' : 'Space added', formatBytes(Math.abs(t.before - t.after)),
                saving(t.before, t.after)]);
  }
  const skipped = sum('skipped') + sum('cached');
  tiles.push(['Skipped', skipped]);
  if (sum('discarded')) tiles.push(['Kept: result larger', sum('discarded')]);
  if (sum('conflict')) tiles.push(['Name conflicts', sum('conflict')]);
  tiles.push(['Failed', t.failed]);
  if (elapsed >= 1) tiles.push(['Time', duration(Math.round(elapsed))]);
  return html`<section class="section">
    <h2><span class="dot"><${Icon} name="flag" size=${14} /></span>${dry ? 'Summary – preview' : code === 130 ? 'Summary – until it was stopped' : 'Summary'}</h2>
    <dl class="tiles">${tiles.map(([label, value, sub]) => html`<div class="tile" key=${label}><dt>${label}</dt><dd>${value}</dd>
      ${sub && html`<dd class="sub">${sub}</dd>`}</div>`)}</dl>
    ${sum('cached') > 0 && html`<p class="small muted">${plural(sum('cached'), 'file')} of the skipped ${sum('cached') === 1
      ? 'was' : 'were'} handled by earlier runs.</p>`}
    ${skipped + sum('discarded') > 0 && html`<p class="small muted">Each stage above says why files were left as they are.</p>`}
    ${t.failed > 0 && html`<p class="small muted">The originals of the failed files are kept; the log tab says why.</p>`}
    ${dry && html`<p class="small muted">Nothing was written or deleted.</p>`}
    ${dry && progress.stages.filter((s) => s.outcomes.dry > 0).map((s) => html`<${FileGroup} key=${s.stage} stage=${s} which="dry" label=${`${s.title}: ${plural(s.outcomes.dry, 'file')} that would be converted`} />`)}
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
    ${p.dryRun && html`<p class="note note-info">Preview only: nothing is written or deleted.</p>`}
    ${running && state.background && html`<p class="note note-info">Keeps running when you close this tab. A desktop
      notification says when it is done; its "Open" button brings this page back.</p>`}
    ${tab === 'log' ? html`<${LogView} lines=${log.lines} partial=${log.partial} />` : html`
      ${early.length > 0 && html`<section class="section"><h2>Before the stages</h2><${Messages} messages=${early} /></section>`}
      ${p.stages.map((s) => html`<${StageCard} key=${s.stage} stage=${s} current=${s.stage === p.current && running}
        encodes=${s.stage === 'video' ? p.encodes : []} messages=${p.messages.filter((m) => m.stage === s.stage)} />`)}
      ${state.phase === 'finished' && ran(p) && html`<${Summary} progress=${p} code=${state.code} />`}`}`;
}

// The workflow in the top bar: the settings, the stages, the summary, as
// keepbest's. The form doesn't know the run's stages yet: all of them.
const STAGES = [['images', 'Images'], ['gifs', 'GIFs'], ['clips', 'Short clips'], ['video', 'Videos']];

function Steps({ state }) {
  const p = state.progress;
  const finished = state.phase === 'finished';
  const setup = state.phase === 'setup' || !p;
  const stages = setup ? STAGES.map(([id, title]) => [id, title, ''])
    : p.stages.map((s) => [s.stage, s.title, s.state === 'running' && !finished ? 'now' : s.state === 'done' || s.state === 'earlier' ? 'done' : '']);
  const steps = [['settings', 'Settings', setup ? 'now' : 'done'], ...stages, ['summary', 'Summary', finished ? 'now' : '']];
  return html`<ol class="steps" aria-label="Workflow">${steps.map(([id, name, cls]) => html`<li key=${id}
    class=${'step ' + cls} aria-current=${cls === 'now' ? 'step' : undefined}><span class="step-go">
    <span class="dot"><${StepIcon} name=${cls === 'done' ? 'check' : id === 'settings' ? 'settings' : id === 'summary' ? 'flag' : STAGE_ICONS[id] || 'right'} /></span>
    <span class="step-name">${name}</span></span></li>`)}</ol>`;
}

const ENDINGS = { 0: 'The run has finished.', 1: 'The run could not start.', 2: 'A setting was not valid.',
                  3: 'The run has finished, but some files failed; their originals are kept.',
                  130: 'The run was stopped. Its progress is saved: the next start offers to resume it.',
                  255: 'The run stopped: an encoder vanished.' };

// After a preview the next step is usually the same run for real, with what
// the preview ran with; the form holds those values too, to change them first.
function Finished({ state, onAgain, onClose, onReal, onBack }) {
  const real = state.realRun;
  const leave = state.returnUrl ? `Back to ${state.returnName}` : 'Close';
  return html`<section class="section finished status">
    <img class="status-icon" src="/static/icon.svg" alt="" />
    <h1>${real ? 'The preview has finished.' : ENDINGS[state.code] || `The run ended with code ${state.code}.`}</h1>
    ${real && html`<p class="muted">Nothing was changed. A real run uses the same settings and folders${
      real.target ? `: the results go to ${real.target}` : ''}. ${real.deletes
      ? 'Originals go to the trash once their result is verified.' : 'The originals are kept.'}</p>`}
    ${!real && state.returnUrl && ran(state.progress) && html`<p class="muted">${state.returnName} shows these results next to its own.</p>`}
    <div class="row">
      ${real && html`<button class="btn btn-primary" onClick=${onReal}><${Icon} name="check" /> Run it for real</button>
        <button class="btn" onClick=${onBack}><${Icon} name="settings" /> Change settings or folder</button>`}
      ${!real && !state.returnUrl && html`<button class="btn" onClick=${onAgain}><${Icon} name="folder" /> Process another folder</button>`}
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
    if (what === 'delete' && !confirm(`Delete ${plural(ids.length, 'file')} for good? They can't be brought back.`)) return;
    setBusy(true);
    try {
      const r = await api(`/trash/${what}`, { ids });
      setData(r);
      setChosen(new Set());
      setNote([what === 'restore' ? `${plural(r.count, 'file')} restored.` : `${plural(r.count, 'file')} deleted for good.`,
               ...r.problems].join(' '));
    } catch (err) { onError(err.message); }
    setBusy(false);
  };
  const entries = data ? data.entries : [];
  const all = entries.length > 0 && chosen.size === entries.length;
  return html`<section class="stack">
    <div class="row"><button class="btn" onClick=${onClose}><${Icon} name="left" /> Back</button></div>
    <h1>Trash</h1>
    <p class="muted">Files media-optimizer and keepbest moved to the trash from ${data ? data.root : 'this folder'}.
      ${data && data.recycleBin ? 'Those in the NAS\'s recycle bin are listed too.'
        : 'The NAS\'s own recycle bin doesn\'t hold them: restore them here, or delete them for good.'}</p>
    ${data && (data.days
      ? html`<p class="note note-info"><strong>Automatic clean-up is on:</strong> media-optimizer deletes files for good after ${data.days === 1 ? 'a day' : `${data.days} days`} in the trash.</p>`
      : html`<p class="note note-gray"><strong>Automatic clean-up is off:</strong> media-optimizer deletes nothing here by itself. The option <code>--trash-days</code> switches it on.</p>`)}
    ${data && data.recycleBin && html`<p class="note note-gray">The NAS empties its recycle bin itself, as set there.</p>`}
    ${busyRun && html`<p class="note note-warn">A run is going on: change the trash when it has finished.</p>`}
    ${note && html`<p class="note note-info">${note}</p>`}
    ${!data ? html`<p class="muted">Looking in the trash…</p>` : entries.length === 0 ? html`<p class="muted">The trash is empty.</p>` : html`
      <div class="row">
        <label><input type="checkbox" checked=${all} onChange=${() => setChosen(all ? new Set() : new Set(entries.map((e) => e.id)))} /> All (${entries.length})</label>
        <button class="btn btn-primary" disabled=${busy || busyRun || !chosen.size} onClick=${() => act('restore')}><${Icon} name="undo" /> Restore</button>
        <button class="btn btn-danger" disabled=${busy || busyRun || !chosen.size} onClick=${() => act('delete')}><${Icon} name="trash" /> Delete for good</button>
      </div>
      <div class="card">${entries.map((e) => html`<label class="list-row" key=${e.id}>
        <input type="checkbox" checked=${chosen.has(e.id)} onChange=${() => toggle(e.id)} />
        <span class="grow"><span class="mono">${e.path}</span><br />
          <span class="small muted">${e.deleted.replace('T', ' ')}${e.folder ? ' · a folder' : ` · ${formatBytes(e.size)}`}</span></span>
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
      ? `Installing media-optimizer ${version}; this takes a minute or two, then it starts again.`
      : `media-optimizer ${version} is installed and starts again…`}</div>`;
  }
  const failed = state === 'failed';
  const where = 'Possible when no run is going on';
  return html`<div class="update" role="status">
    <div class="row">
      ${failed
        ? html`<span class="update-bad">The update to media-optimizer ${version} didn't work (exit code ${update.code}).</span>`
        : html`<span><b>media-optimizer ${version} is available</b> <span class="muted">(this is ${update.current})</span></span>`}
      ${update.installable && html`<button class="btn btn-small" disabled=${!update.ready || sending}
        title=${update.ready ? 'Install it with pipx, then media-optimizer starts again here' : where}
        onClick=${install}><${Icon} name="down" size=${14} /> ${failed ? 'Try again' : 'Update'}</button>`}
      <a class="small" href=${update.notes} target="_blank" rel="noopener noreferrer">What's new <${Icon} name="link" size=${13} /></a>
      ${!failed && html`<button class="btn btn-small" onClick=${() => setHidden(true)}>Not now</button>`}
      ${update.installable && !update.ready && html`<span class="small muted">Update: when the run has finished</span>`}
    </div>
    ${failed && html`<pre class="update-command mono">${update.output}</pre>
      <p class="small muted">All of pipx's output is in update.log in the state folder.</p>`}
    <details class="small" open=${failed}>
      <summary>${update.installable ? 'The command, to run it in a terminal' : 'How to update'}</summary>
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
  const logRef = useRef(log);
  const stick = useRef(true);
  const lastHeight = useRef(0);
  const ownScroll = useRef(false);
  const phaseRef = useRef(null);

  useEffect(() => {
    let alive = true;
    (async () => {
      let rev = 0;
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
  }, []);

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
    if (!confirm('Stop the run? Its progress is saved; the next start offers to resume it.')) return;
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

  if (!state) return html`<main><p class="muted">Connecting…</p></main>`;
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
          <button role="tab" aria-selected=${tab === 'progress'} class=${tab === 'progress' ? 'on' : ''} title="Progress" aria-label="Progress"
            onClick=${() => setTab('progress')}><${Icon} name="layers" /></button>
          <button role="tab" aria-selected=${tab === 'log'} class=${tab === 'log' ? 'on' : ''} title="Log" aria-label="Log"
            onClick=${() => setTab('log')}><${Icon} name="list" /></button>
        </div>`}
        ${server && !running && html`<button class=${'btn' + (trashing ? ' btn-on' : '')} title="What went to the trash"
          onClick=${() => setTrashing(!trashing)}><${Icon} name="trash" /><span class="btn-text">Trash</span></button>`}
        ${running && !background && html`<button class="btn" disabled=${state.stopping} title="Keep running in the background"
          onClick=${keepRunning}><${Icon} name="down" /><span class="btn-text">In the background</span></button>`}
        ${running && html`<button class="btn btn-danger" disabled=${state.stopping} title="Stop the run" onClick=${stop}>
          <${Icon} name="stop" /><span class="btn-text">${state.stopping ? 'Stopping…' : 'Stop'}</span></button>`}
        ${phase === 'setup' && !editing && html`<button class="btn" title="Change what every run starts from" onClick=${() => setEditing(true)}>
          <${Icon} name="settings" /><span class="btn-text">Defaults</span></button>`}
        ${phase === 'setup' && canClose && html`<button class="btn" title=${state.returnUrl ? `Back to ${state.returnName}` : 'Close media-optimizer'} onClick=${close}>
          <${Icon} name=${state.returnUrl ? 'left' : 'power'} /><span class="btn-text">${state.returnUrl ? `Back to ${state.returnName}` : 'Close'}</span></button>`}
        ${server && server.logout && html`<button class="btn" title="Log out of media-optimizer" onClick=${logout}>
          <${Icon} name="power" /><span class="btn-text">Log Out</span></button>`}
      </div>
    </header>
    <${UpdateNotice} update=${state.update} onError=${setError} /></div>
    <main class=${phase === 'setup' ? 'narrow' : ''}>
      ${trashing && !running && html`<${TrashView} onClose=${() => setTrashing(false)} onError=${setError} busyRun=${running} />`}
      <div hidden=${trashing && !running}>
      ${phase === 'setup' && editing && html`<${DefaultsView} onClose=${() => setEditing(false)} onError=${setError}
        onSaved=${() => loadSetup().then(() => setFormRun((n) => n + 1))} />`}
      ${phase === 'setup' && (setup ? html`<div class="form" hidden=${editing}><${SetupView} key=${setup.folder.source + '|' + setup.folder.target + '|' + formRun}
        setup=${setup} onSetup=${setSetup} onError=${setError} /></div>` : html`<p class="muted" hidden=${editing}>Looking at the folder…</p>`)}
      ${phase !== 'setup' && state.progress && html`<${RunView} state=${state} log=${log} tab=${tab} />`}
      ${phase === 'finished' && html`<${Finished} state=${state} onAgain=${again} onClose=${canClose ? close : null} onReal=${real} onBack=${back} />`}
      </div>
    </main>
    ${error && !closed && html`<div class="toasts"><div class="toast toast-error" role="alert"><span>${error}</span></div></div>`}
    <div class="overlay" hidden=${!closed}><div class="card status">
      <img class="status-icon" src="/static/icon.svg" alt="" />
      <h1>media-optimizer has ended</h1>
      <p class="muted">You can close this tab.</p>
    </div></div>
  `;
}

render(html`<${App} />`, document.getElementById('app'));
