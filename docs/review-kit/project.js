'use strict';
const StorageProject = (() => {
  const schema = 'file-organiser.storage-snapshot.v1';
  const types = {
    Images: 'jpg jpeg png gif bmp svg webp tif tiff ico heic heif raw cr2 cr3 nef arw dng avif',
    Videos: 'mp4 mov avi mkv flv wmv webm m4v braw r3d mxf mts',
    Audio: 'mp3 wav flac aac ogg m4a wma aiff',
    Documents: 'pdf doc docx txt rtf odt md tex pages', Ebooks: 'epub mobi azw azw3 fb2',
    Spreadsheets: 'xls xlsx csv ods tsv', Presentations: 'ppt pptx odp key',
    Archives: 'zip tar gz rar 7z bz2 xz iso img', Design: 'psd ai fig sketch xd indd afdesign',
    Models: 'obj fbx stl glb gltf blend', Code: 'py js ts jsx tsx java c cpp h hpp cs go rs rb php swift kt sh bash html css scss json xml yml yaml',
    Executables: 'exe msi dmg deb rpm appimage', Fonts: 'ttf otf woff woff2', Other: '',
  };
  const integer = n => Number.isSafeInteger(n) && n >= 0;
  const totals = snap => snap.groups.reduce((sum, row) => ({bytes: sum.bytes + row.bytes, files: sum.files + row.files}), {bytes: 0, files: 0});

  function parseSnapshot(value) {
    const bad = () => { throw new Error('Choose a Storage Review Kit snapshot JSON. Desktop users can create one with “Export storage snapshot”.'); };
    if (!value || value.schema !== schema || !['browser', 'desktop'].includes(value.source) || !integer(value.errors) || !Array.isArray(value.groups) || value.groups.length > Object.keys(types).length) bad();
    if (typeof value.captured !== 'string' || !/^\d{4}-\d\d-\d\dT/.test(value.captured) || !Number.isFinite(Date.parse(value.captured))) bad();
    const seen = new Set();
    const groups = value.groups.map(row => {
      if (!row || typeof row.type !== 'string' || !Object.hasOwn(types, row.type) || seen.has(row.type) || !integer(row.bytes) || !integer(row.files) || (!row.files && row.bytes)) bad();
      seen.add(row.type);
      return {type: row.type, bytes: row.bytes, files: row.files};
    });
    const snap = {schema, source: value.source, captured: new Date(value.captured).toISOString(), errors: value.errors, groups: groups.sort((a, b) => a.type.localeCompare(b.type))};
    const sum = totals(snap);
    if (!integer(sum.bytes) || !integer(sum.files)) bad();
    return snap;
  }

  const format = 'file-organiser.storage-project.v2';
  const limit = 200;
  function label(value) {
    if (typeof value !== 'string' || value.length > 80) throw new Error('Project labels must be at most 80 characters.');
    return value;
  }

  function parseHandoff(value, snapshot) {
    if (!value || typeof value.note !== 'string' || value.note.length > 2000) {
      throw new Error('Delivery notes must be text of at most 2,000 characters.');
    }
    if (value.plan === null) return {note: value.note, plan: null};
    const plan = value.plan;
    const available = new Set(snapshot.groups.map(row => row.type));
    if (!plan || !Array.isArray(plan.categories) ||
        plan.categories.some(type => typeof type !== 'string' || !available.has(type)) ||
        new Set(plan.categories).size !== plan.categories.length ||
        !Number.isInteger(plan.copies) || plan.copies < 1 || plan.copies > 5 ||
        ![0, 10, 20, 25, 50].includes(plan.reservePercent)) {
      throw new Error('The saved archive plan contains invalid file types, copies or free-space settings.');
    }
    archiveCapacity(snapshot, plan);
    return {note: value.note, plan: {
      categories: [...plan.categories].sort(), copies: plan.copies, reservePercent: plan.reservePercent,
    }};
  }

  function archiveCapacity(snapshot, plan) {
    const selected = snapshot.groups.filter(row => plan.categories.includes(row.type));
    const bytes = selected.reduce((sum, row) => sum + row.bytes, 0);
    const files = selected.reduce((sum, row) => sum + row.files, 0);
    // Reserve is a percentage of capacity, so 20% free means data uses 80%.
    const perCopy = Math.ceil(bytes / (1 - plan.reservePercent / 100));
    const capacity = perCopy * plan.copies;
    if (!Number.isSafeInteger(capacity)) throw new Error('The planned capacity exceeds the supported size.');
    return {bytes, files, perCopy, capacity};
  }

  class History {
    constructor() {
      this.entries = [];
      this.current = null;
      this.baseline = null;
    }

    find(stamp) {
      return this.entries.find(entry => entry.snapshot.captured === stamp);
    }

    add(value, asBaseline = false) {
      const snapshot = parseSnapshot(value);
      if (this.current && snapshot.source !== this.current.source) {
        throw new Error('Use the same scan method throughout a project. Start a new project to switch methods.');
      }
      if (asBaseline && (!this.current || snapshot.captured >= this.current.captured)) {
        throw new Error('Choose a current snapshot first, then an earlier baseline.');
      }
      let entry = this.find(snapshot.captured);
      if (entry) {
        if (JSON.stringify(entry.snapshot) !== JSON.stringify(snapshot)) throw new Error('Two different snapshots have the same timestamp.');
      } else {
        if (this.entries.length >= limit) throw new Error('This project holds up to 200 milestones. Save it and start another project.');
        entry = {snapshot, label: '', handoff: {note: '', plan: null}};
        this.entries.push(entry);
        this.entries.sort((a, b) => a.snapshot.captured.localeCompare(b.snapshot.captured));
      }
      if (asBaseline) this.baseline = entry.snapshot;
      else if (this.current !== entry.snapshot) this.select(entry.snapshot.captured);
      return entry;
    }

    select(stamp) {
      const entry = this.find(stamp);
      if (!entry) throw new Error('Choose a milestone from this project.');
      const index = this.entries.indexOf(entry);
      this.current = entry.snapshot;
      this.baseline = index ? this.entries[index - 1].snapshot : null;
    }

    compare(stamp) {
      if (stamp === null) {
        this.baseline = null;
        return;
      }
      const entry = this.find(stamp);
      if (!entry || !this.current || stamp >= this.current.captured) throw new Error('Choose an earlier milestone for comparison.');
      this.baseline = entry.snapshot;
    }

    serialize(settings) {
      return {schema: format, project: settings.project, studio: settings.studio, budget: settings.budget,
        milestones: this.entries.map(entry => ({...entry, handoff: parseHandoff(entry.handoff, entry.snapshot)})), current: this.current.captured, baseline: this.baseline?.captured ?? null};
    }

    static open(value) {
      if (!value || ![format, 'file-organiser.storage-project.v1'].includes(value.schema) || !Array.isArray(value.milestones) || !value.milestones.length || value.milestones.length > limit) {
        throw new Error('Choose a saved Storage Review Kit project file.');
      }
      const settings = {project: label(value.project), studio: label(value.studio), budget: value.budget};
      if (settings.budget !== null && (!Number.isFinite(settings.budget) || settings.budget < 0.01 || settings.budget > 1e9)) {
        throw new Error('The saved archive budget is invalid.');
      }
      const history = new History();
      for (const item of value.milestones) {
        if (!item) throw new Error('The project contains an invalid milestone.');
        const entry = history.add(item.snapshot);
        entry.label = label(item.label);
        entry.handoff = parseHandoff(item.handoff === undefined ? {note: '', plan: null} : item.handoff, entry.snapshot);
      }
      if (history.entries.length !== value.milestones.length) throw new Error('The project contains a repeated milestone.');
      history.select(value.current);
      history.compare(value.baseline);
      return {history, settings};
    }
  }
  return {History, types, schema, totals, archiveCapacity};
})();
if (typeof module !== 'undefined' && module.exports) module.exports = StorageProject;
