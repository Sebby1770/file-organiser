'use strict';
(() => {
  const id = name => document.getElementById(name);
  const demo = document.body.dataset.mode === 'demo';
  const {History, schema, types, totals, archiveCapacity} = StorageProject;
  const gib = 1024 ** 3;
  const suffixes = new Map(Object.entries(types).flatMap(([type, list]) => list.split(' ').filter(Boolean).map(ext => [ext, type])));
  let history = new History();
  let dirty = false;
  let generation = 0;
  let busy = false;

  function size(bytes) {
    const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB', 'PiB'];
    let n = Math.abs(bytes), unit = 0;
    while (n >= 1024 && unit < units.length - 1) { n /= 1024; unit++; }
    return `${Number(n.toFixed(unit ? 2 : 0)).toLocaleString()} ${units[unit]}`;
  }
  const signed = n => n > 0 ? `+${size(n)}` : n < 0 ? `−${size(n)}` : '0 B';
  const date = stamp => new Date(stamp).toLocaleDateString(undefined, {year:'numeric', month:'short', day:'numeric'});
  function render() {
    const {current, baseline} = history;
    const available = !!current;
    const valid = id('budget').validity.valid;
    const budget = id('budget').valueAsNumber * gib;
    id('print').disabled = id('download').disabled = !available || !valid || busy;
    id('snapshot').disabled = !available || busy;
    id('empty').hidden = available;
    id('report-body').hidden = !available;
    id('report-kind').textContent = demo ? 'Sample storage review · fictional data' : 'Project storage review';
    id('report-name').textContent = id('project').value.trim() || 'Project handoff';
    id('byline').textContent = id('studio').value.trim() ? `Prepared by ${id('studio').value.trim()}` : '';
    const sameDay = baseline && date(current.captured) === date(baseline.captured);
    const reportDate = stamp => sameDay ? new Date(stamp).toLocaleString() : date(stamp);
    id('date').textContent = available ? `Scan date · ${reportDate(current.captured)}` : '';
    id('save-project').disabled = !available || !valid || busy;
    id('history-panel').hidden = id('handoff-editor').hidden = !available;
    for (const control of id('handoff-editor').querySelectorAll('input, select, textarea')) control.disabled = busy;
    for (const key of ['current-choice', 'baseline-choice', 'milestone-name']) id(key).disabled = busy;
    if (!demo) id('remove-baseline').disabled = !baseline || busy;
    if (!available) return;
    renderHandoff();
    const now = totals(current);
    id('total').textContent = size(now.bytes);
    id('count').textContent = `${now.files.toLocaleString()} files`;
    id('delta').textContent = baseline ? signed(now.bytes - totals(baseline).bytes) : '—';
    id('baseline-date').textContent = baseline ? `Compared with ${reportDate(baseline.captured)}` : 'No baseline selected';
    id('headroom').textContent = valid && Number.isFinite(budget) ? size(budget - now.bytes) : '—';
    id('budget-caption').textContent = !valid ? 'Enter a valid budget in GiB' : !Number.isFinite(budget) ? 'No budget set' : `${budget >= now.bytes ? 'Remaining in' : 'Over'} ${size(budget)} budget`;

    const rows = new Map();
    for (const row of current.groups) rows.set(row.type, {...row, change: row.bytes});
    for (const prev of baseline?.groups || []) {
      const row = rows.get(prev.type) || {type: prev.type, files: 0, bytes: 0, change: 0};
      row.change -= prev.bytes;
      rows.set(row.type, row);
    }
    const sorted = [...rows.values()].sort((a,b) => b.bytes - a.bytes || a.type.localeCompare(b.type));
    const biggestChange = [...sorted].sort((a,b) => Math.abs(b.change) - Math.abs(a.change))[0];
    id('finding').textContent = baseline && biggestChange?.change ? `${biggestChange.type} changed the most, ${biggestChange.change > 0 ? 'up' : 'down'} ${size(biggestChange.change)}.`
      : baseline ? 'File type sizes are unchanged across these snapshots.' : now.bytes ? `${sorted[0].type} accounts for ${Math.round(100 * sorted[0].bytes / now.bytes)}% of the current size.` : 'No storage bytes were counted.';
    id('coverage').hidden = !current.errors && !baseline?.errors;
    id('coverage').textContent = `Partial coverage. Unreadable items: ${current.errors} in the current scan${baseline ? ` and ${baseline.errors} in the baseline` : ''}. Differences may reflect access changes.`;
    id('breakdown').replaceChildren(...sorted.map(row => {
      const tr = document.createElement('tr');
      for (const text of [row.type, size(row.bytes), baseline ? signed(row.change) : '—', row.files.toLocaleString()]) tr.insertCell().textContent = text;
      const bar = document.createElement('meter');
      bar.max = Math.max(now.bytes, 1); bar.value = row.bytes; bar.setAttribute('aria-label', `${row.type} share of total`);
      tr.cells[0].append(bar);
      return tr;
    }));
    id('scope').textContent = 'Figures use logical file sizes. A smaller folder may reflect files moved elsewhere. Disk space freed, backup completeness, and file contents are not measured.';
  }

  function refreshHandoff() {
    const entry = history.find(history.current.captured);
    const {note, plan} = entry.handoff;
    id('delivery-note').value = note;
    id('include-plan').checked = !!plan;
    id('plan-controls').hidden = !plan;
    id('archive-copies').value = String(plan?.copies || 1);
    id('archive-reserve').value = String(plan?.reservePercent || 0);
    id('archive-categories').replaceChildren(...entry.snapshot.groups.map(row => {
      const label = document.createElement('label');
      label.className = 'check-label';
      const check = document.createElement('input');
      check.type = 'checkbox';
      check.value = row.type;
      check.checked = !!plan?.categories.includes(row.type);
      label.append(check, document.createTextNode(`${row.type} · ${size(row.bytes)}`));
      return label;
    }));
  }

  function renderHandoff() {
    const entry = history.find(history.current.captured);
    const {note, plan} = entry.handoff;
    id('note-report').hidden = !note.trim();
    id('report-note').textContent = note;
    id('archive-report').hidden = !plan;
    id('plan-error').textContent = '';
    if (!plan) return;
    let estimate;
    try {
      estimate = archiveCapacity(entry.snapshot, plan);
    } catch (error) {
      id('plan-error').textContent = error.message + ' Reduce the number of copies or the free-space allowance.';
      id('save-project').disabled = id('download').disabled = id('print').disabled = true;
      id('archive-report').hidden = true;
      return;
    }
    id('archive-selection').textContent = plan.categories.length
      ? `Retain ${plan.categories.join(', ')} · ${estimate.files.toLocaleString()} files per copy`
      : 'No file types selected.';
    id('archive-data').textContent = size(estimate.bytes);
    id('archive-per-copy').textContent = size(estimate.perCopy);
    id('archive-total').textContent = size(estimate.capacity);
    id('archive-decimal').textContent = `${(estimate.perCopy / 1e9).toLocaleString(undefined, {maximumFractionDigits: 2})} GB in decimal units`;
    id('archive-assumptions').textContent = `${plan.copies} ${plan.copies === 1 ? 'copy' : 'copies'} · ${plan.reservePercent}% free per copy`;
  }

  function updatePlan() {
    const entry = history.find(history.current.captured);
    entry.handoff.plan = id('include-plan').checked ? {
      categories: Array.from(id('archive-categories').querySelectorAll('input:checked'), input => input.value),
      copies: Number(id('archive-copies').value),
      reservePercent: Number(id('archive-reserve').value),
    } : null;
    dirty = !demo;
    id('plan-controls').hidden = !entry.handoff.plan;
    render();
  }

  function sample() {
    const film = id('sample').value === 'film';
    const snap = (stamp, rows) => ({schema, source:'browser', captured: stamp, errors:0, groups: rows.map(([type, gb, files]) => ({type, bytes: gb * gib, files}))});
    history = new History();
    const first = history.add(snap('2026-03-25T12:00:00Z', film ? [['Videos',20,12],['Audio',2,12]] : [['Images',40,650]]));
    first.label = film ? 'Assembly' : 'First selects';
    const second = history.add(snap('2026-04-01T12:00:00Z', film ? [['Videos',40,24],['Audio',4,32],['Design',2,7]] : [['Images',80,1250],['Archives',8,3]]));
    second.label = film ? 'Rough cut' : 'Full shoot';
    const last = history.add(snap('2026-04-08T12:00:00Z', film ? [['Videos',60,31],['Audio',5,38],['Design',1,4]] : [['Images',50,780],['Archives',12,4]]));
    last.label = film ? 'Final delivery' : 'Edited archive';
    last.handoff = {
      note: film ? 'Final picture and audio delivery. Allow space for two archive copies.' : 'Edited image archive with the packaged delivery files.',
      plan: {categories: last.snapshot.groups.map(row => row.type), copies: 2, reservePercent: 20},
    };
    refreshHistory();
    id('project').value = film ? 'Short film delivery' : 'Spring photo archive';
    id('budget').value = film ? '64' : '80';
    render();
  }

  function reset() {
    generation++; busy = false; history = new History(); dirty = false;
    for (const key of ['project-file', 'folder', 'current-file', 'baseline-file']) id(key).value = '';
    for (const name of ['project','studio','budget']) id(name).value = '';
    id('status').textContent = '';
    if (demo) { id('sample').value = 'film'; sample(); } else { refreshHistory(); render(); }
  }

  async function load(input, target) {
    const files = input.files;
    if (!files.length) return;
    const token = ++generation;
    const isFolder = input.id === 'folder';
    const file = files[0];
    busy = true; render();
    id('status').textContent = isFolder ? 'Reading folder sizes…' : 'Reading snapshot…';
    try {
      let snap;
      if (isFolder) {
        const groups = new Map();
        for (let i = 0; i < files.length; i++) {
          if (i && i % 1000 === 0) {
            await new Promise(resolve => setTimeout(resolve, 0));
            if (token !== generation) return;
          }
          const f = files[i];
          if (f.webkitRelativePath.split('/').slice(1).some(part => part.startsWith('.'))) continue;
          const dot = f.name.lastIndexOf('.');
          const type = (dot > 0 && suffixes.get(f.name.slice(dot + 1).toLowerCase())) || 'Other';
          const row = groups.get(type) || {type, files: 0, bytes: 0};
          row.files++; row.bytes += f.size; groups.set(type, row);
        }
        snap = {schema, source:'browser', captured:new Date().toISOString(), errors:0, groups:[...groups.values()]};
      } else {
        if (target === 'project') {
          if (file.size > 2 * 1024 * 1024) throw new Error('Choose a project file under 2 MiB.');
          const saved = History.open(JSON.parse(await file.text()));
          if (token !== generation) return;
          if (!canDiscard()) {
            id('status').textContent = 'Kept the open project.';
            return;
          }
          history = saved.history;
          for (const [key, value] of Object.entries(saved.settings)) id(key).value = value ?? '';
          dirty = false;
          refreshHistory();
          id('status').textContent = 'Project opened.';
          return;
        }
        if (file.size > 65536) throw new Error('Snapshot is too large. Choose an aggregate storage snapshot under 64 KiB.');
        snap = JSON.parse(await file.text());
      }
      if (token !== generation) return;
      history.add(snap, target === 'baseline');
      dirty = true;
      refreshHistory();
      id('status').textContent = target === 'baseline' ? 'Comparison ready. Check that both snapshots describe the same project.' : 'Current snapshot loaded.';
    } catch (error) {
      if (token === generation) id('status').textContent = error instanceof SyntaxError ? 'That file is not valid JSON.' : error.message;
    } finally {
      if (token === generation) { input.value = ''; busy = false; render(); }
    }
  }

  function download(name, content, type) {
    const url = URL.createObjectURL(new Blob([content], {type}));
    const link = document.createElement('a'); link.href = url; link.download = name;
    document.body.append(link); link.click(); link.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  function canDiscard() {
    return !dirty || window.confirm('Discard unsaved project changes?');
  }

  function refreshHistory() {
    const {current, baseline, entries} = history;
    if (!current) return;
    refreshHandoff();
    const newest = entries.slice().reverse();
    const stamp = s => new Date(s.captured).toLocaleString(undefined, {dateStyle: 'medium', timeStyle: 'medium'});
    const option = entry => new Option(
      [entry.label, stamp(entry.snapshot), size(totals(entry.snapshot).bytes)].filter(Boolean).join(' · '), entry.snapshot.captured
    );
    id('current-choice').replaceChildren(...newest.map(option));
    id('current-choice').value = current.captured;
    const previous = newest.filter(entry => entry.snapshot.captured < current.captured);
    id('baseline-choice').replaceChildren(new Option('No comparison', ''), ...previous.map(option));
    id('baseline-choice').value = baseline?.captured || '';
    id('milestone-name').value = history.find(current.captured).label;
    id('history-count').textContent = entries.length === 1 ? '1 milestone' : `${entries.length} milestones`;
    const peak = Math.max(1, ...entries.map(entry => totals(entry.snapshot).bytes));
    id('timeline').replaceChildren(...entries.map(entry => {
      const bytes = totals(entry.snapshot).bytes;
      const item = document.createElement('li');
      const text = document.createElement('span');
      text.textContent = entry.label || date(entry.snapshot.captured);
      text.title = stamp(entry.snapshot);
      const bar = document.createElement('meter');
      bar.max = peak;
      bar.value = bytes;
      bar.setAttribute('aria-label', text.textContent);
      const total = document.createElement('span');
      total.textContent = size(bytes);
      item.append(text, bar, total);
      return item;
    }));
  }

  for (const name of ['project','studio','budget']) id(name).oninput = () => {
    dirty = !demo && !!history.current;
    render();
  };
  id('current-choice').onchange = event => {
    history.select(event.target.value);
    dirty = !demo;
    refreshHistory();
    render();
  };
  id('baseline-choice').onchange = event => {
    history.compare(event.target.value || null);
    dirty = !demo;
    render();
  };
  id('milestone-name').oninput = event => {
    history.find(history.current.captured).label = event.target.value;
    dirty = !demo;
  };
  id('milestone-name').onchange = refreshHistory;
  id('delivery-note').oninput = () => {
    history.find(history.current.captured).handoff.note = id('delivery-note').value;
    dirty = !demo;
    render();
  };
  id('include-plan').onchange = () => {
    if (id('include-plan').checked) {
      for (const input of id('archive-categories').querySelectorAll('input')) input.checked = true;
    }
    updatePlan();
  };
  for (const name of ['archive-copies', 'archive-reserve', 'archive-categories']) id(name).onchange = updatePlan;
  id('reset').onclick = () => { if (canDiscard()) reset(); };
  id('print').onclick = () => window.print();
  id('download').onclick = () => {
    const report = id('report').cloneNode(true);
    report.querySelectorAll('[hidden]').forEach(node => node.remove());
    const css = 'body{max-width:900px;margin:40px auto;padding:0 18px;color:#25382c;font:16px/1.5 system-ui,sans-serif}h2{font:38px Georgia,serif}.kicker,small,th,.footnote{color:#4b6256}.metrics{display:flex;flex-wrap:wrap;gap:24px;border-block:1px solid #bac9b5;padding:15px 0}.metrics strong,.metrics small{display:block}.metrics strong{font-size:24px}table{width:100%;border-collapse:collapse}th,td{padding:8px;border-bottom:1px solid #ddd;text-align:right}th:first-child,td:first-child,caption{text-align:left}meter{display:block}article{overflow-wrap:anywhere}.report-section{border-top:1px solid #bac9b5;margin-top:24px;padding-top:12px}h3{font-size:18px}.capacity-grid{display:flex;flex-wrap:wrap;gap:24px}.capacity-grid dd{margin:0;font-size:24px}.capacity-grid .help,.help{font-size:13px;color:#4b6256}#report-note{white-space:pre-wrap}';
    download('storage-review.html', `<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Storage review</title><style>${css}</style><main>${report.outerHTML}</main></html>`, 'text/html');
  };
  if (demo) {
    id('sample').onchange = sample;
    const offer = id('offer');
    try {
      const url = new URL(window.STORAGE_KIT_CHECKOUT);
      if (url.protocol === 'https:' && !url.username && !url.password) {
        offer.href = url.href; offer.textContent = 'Buy the offline kit ↗'; id('offer-note').textContent = 'Price and delivery details at checkout';
      }
    } catch { /* Unconfigured stores use the existing early-access form. */ }
  } else {
    id('inputs').hidden = false; id('samples').hidden = true; id('snapshot').hidden = false;
    for (const name of ['folder','current-file','baseline-file']) id(name).onchange = () => load(id(name), name === 'baseline-file' ? 'baseline' : 'current');
    id('project-file').onchange = () => load(id('project-file'), 'project');
    id('save-project').onclick = () => {
      const budget = id('budget').valueAsNumber;
      const settings = {project: id('project').value, studio: id('studio').value, budget: Number.isFinite(budget) ? budget : null};
      const slug = settings.project.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, '-').replace(/^-|-$/g, '');
      try {
        download(slug ? `storage-project-${slug}.json` : 'storage-project.json', JSON.stringify(history.serialize(settings), null, 2), 'application/json');
      } catch (error) {
        id('status').textContent = 'Check the archive plans in this project. ' + error.message;
        return;
      }
      dirty = false;
      id('status').textContent = 'Project downloaded. Open this file to continue later.';
    };
    window.addEventListener('beforeunload', event => {
      if (dirty) { event.preventDefault(); event.returnValue = true; }
    });
    id('remove-baseline').onclick = () => { history.compare(null); dirty = true; refreshHistory(); id('status').textContent = 'Baseline cleared.'; render(); };
    id('snapshot').onclick = () => download('storage-snapshot.json', JSON.stringify(history.current, null, 2), 'application/json');
  }
  reset();
})();
