const {test} = require('node:test');
const assert = require('node:assert/strict');
const {History} = require('../docs/review-kit/project.js');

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
