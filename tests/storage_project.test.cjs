const {test} = require('node:test');
const assert = require('node:assert/strict');
const {History, archiveCapacity} = require('../docs/review-kit/project.js');

const settings = {project: 'Film', studio: 'Studio', budget: 64.5};
const snapshot = day => ({
  schema: 'file-organiser.storage-snapshot.v1', source: 'desktop',
  captured: `2026-04-0${day}T12:00:00.000Z`, errors: 0,
  groups: [{type: 'Videos', files: 2, bytes: day * 1024}],
});

test('out-of-order imports can compare any earlier pair, including after reopening', () => {
  const history = new History();
  const last = history.add(snapshot(3));
  history.add(snapshot(1), true);
  const middle = history.add(snapshot(2), true);
  middle.label = 'Private rough cut';
  assert.equal(history.current, last.snapshot);
  assert.equal(history.baseline, middle.snapshot);
  history.compare(snapshot(1).captured);
  const saved = history.serialize(settings);
  const restored = History.open(JSON.parse(JSON.stringify(saved)));
  assert.deepEqual(restored.history.serialize(restored.settings), saved);
  restored.history.select(snapshot(2).captured);
  assert.equal(restored.history.baseline.captured, snapshot(1).captured);
  restored.history.compare(null);
  assert.equal(History.open(restored.history.serialize(settings)).history.baseline, null);
});

test('imports discard file paths and deduplicate normalized category order and dates', () => {
  const history = new History();
  const data = snapshot(1);
  data.root = '/private/path';
  data.groups.push({type: 'Audio', files: 1, bytes: 1, name: 'secret.wav'});
  history.add(data).label = 'First scan';
  data.groups.reverse();
  data.captured = data.captured.replace('.000Z', 'Z');
  history.add(data);
  assert.equal(history.entries.length, 1);
  assert.equal(history.entries[0].label, 'First scan');
  assert.doesNotMatch(JSON.stringify(history.serialize(settings)), /private\/path|secret\.wav/);
});

test('invalid imports leave the active comparison intact', () => {
  const history = new History();
  history.add(snapshot(2));
  history.add(snapshot(1), true);
  const before = JSON.stringify(history.serialize(settings));
  for (const [item, earlier] of [
    [{...snapshot(1), source:'browser'}, false],
    [{...snapshot(1), errors: 2}, false],
    [snapshot(3), true],
    [{...snapshot(1), groups:[{type:'Private client', files:1, bytes:3}]}, false],
  ]) {
    assert.throws(() => history.add(item, earlier));
    assert.equal(JSON.stringify(history.serialize(settings)), before);
  }
});

test('opening a saved file validates settings, duplicates and selected dates', () => {
  const history = new History();
  history.add(snapshot(1));
  const saved = history.serialize(settings);
  for (const extra of [
    {baseline: saved.current}, {current: 'absent'}, {budget: -2},
    {milestones: [...saved.milestones, ...saved.milestones]}, {project: 123},
  ]) assert.throws(() => History.open({...saved, ...extra}));
});

test('archive planning reserves a fraction of capacity and excludes unselected categories', () => {
  const data = snapshot(1);
  data.groups = [
    {type: 'Videos', files: 10, bytes: 80 * 1024 ** 3},
    {type: 'Images', files: 2, bytes: 10 * 1024 ** 3},
  ];
  assert.deepEqual(archiveCapacity(data, {categories: ['Videos'], copies: 2, reservePercent: 20}), {
    bytes: 80 * 1024 ** 3, files: 10, perCopy: 100 * 1024 ** 3, capacity: 200 * 1024 ** 3,
  });
  assert.deepEqual(archiveCapacity(data, {categories: [], copies: 3, reservePercent: 0}), {
    bytes: 0, files: 0, perCopy: 0, capacity: 0,
  });
  const small = {...data, groups:[{type: 'Videos', files: 1, bytes: 1}]};
  assert.equal(archiveCapacity(small, {categories:['Videos'], copies: 1, reservePercent: 20}).perCopy, 2);
});

test('legacy projects open with blank handoff details and save in the new format', () => {
  const legacy = {
    schema: 'file-organiser.storage-project.v1', ...settings,
    milestones: [{snapshot: snapshot(1), label:'First'}],
    current: snapshot(1).captured, baseline: null,
  };
  const opened = History.open(legacy);
  assert.deepEqual(opened.history.entries[0].handoff, {note:'', plan:null});
  assert.equal(opened.history.serialize(opened.settings).schema, 'file-organiser.storage-project.v2');
});

test('each milestone retains its own notes and plan after save and reopen', () => {
  const history = new History();
  const first = history.add(snapshot(1));
  first.handoff = {note:'Original delivery', plan:null};
  const last = history.add(snapshot(2));
  last.handoff = {note:'Final delivery\nReview this with the client.', plan:{categories:['Videos'], copies:2, reservePercent:25}};
  const saved = history.serialize(settings);
  const reopened = History.open(JSON.parse(JSON.stringify(saved))).history;
  reopened.select(first.snapshot.captured);
  assert.deepEqual(reopened.find(reopened.current.captured).handoff, first.handoff);
  reopened.select(last.snapshot.captured);
  assert.deepEqual(reopened.find(reopened.current.captured).handoff, last.handoff);
});

test('invalid archive plans and notes cannot be imported or exported', () => {
  const history = new History();
  const entry = history.add(snapshot(1));
  const plan = {categories:['Videos'], copies:2, reservePercent:20};
  const invalid = [
    {note:'x'.repeat(2001), plan:null},
    {note:0, plan:null},
    {note:'', plan:{...plan, categories:['Private client']}},
    {note:'', plan:{...plan, categories:['Videos', 'Videos']}},
    {note:'', plan:{...plan, copies:0}},
    {note:'', plan:{...plan, copies:1.5}},
    {note:'', plan:{...plan, reservePercent:100}},
  ];
  const saved = history.serialize(settings);
  for (const handoff of invalid) {
    assert.throws(() => History.open({...saved, milestones:[{...entry, handoff}]}));
    entry.handoff = handoff;
    assert.throws(() => history.serialize(settings));
  }
});
