const { test } = require("node:test");
const assert = require("node:assert/strict");
const { simulate } = require("../docs/studio.js");
const example = require("../docs/studio.json");

test("every combination of folder outages conserves the latest inventory", () => {
  const lostByMask = [0, 10, 0, 10, 5, 15, 11, 21];
  for (const [mask, lost] of lostByMask.entries()) {
    const offline = new Set([0, 1, 2].filter((i) => mask & (1 << i)));
    const { counts, projects } = simulate(example, offline);
    assert.deepEqual(counts, { lost, matched: 21 - lost, gap: 6 });
    assert.equal(projects.length, 6);
    assert.equal(projects.find((p) => p.name === "Winter research").rows.length, 0);
  }
});

test("two locations protect the field recordings until both are lost", () => {
  const recordings = (offline) =>
    simulate(example, new Set(offline)).projects.find((p) => p.name === "Forest field notes").rows;
  assert.ok(recordings([1]).every((r) => r.status === "matched"));
  assert.ok(recordings([1, 2]).every((r) => r.status === "lost"));
  assert.ok(recordings([]).every((r) => r.available.length === 2));
});

test("a spare plan keeps the chosen paths as the simulated outage changes", () => {
  const { addCopies } = require("../docs/studio.js");
  const spare = new Set();
  const offline = new Set([0]);
  const view = () => simulate(example, offline, spare);
  addCopies(view(), "lost", spare);
  assert.deepEqual(view().counts, { matched: 21, lost: 0, gap: 6 });
  assert.equal(view().protectedFiles, 10);
  offline.clear();
  assert.equal(view().protectedFiles, 10);
  for (const index of [0, 1, 2]) offline.add(index);
  assert.equal(view().counts.lost, 11);
  addCopies(view(), "lost", spare);
  addCopies(view(), "gap", spare);
  assert.deepEqual(view().counts, { matched: 27, lost: 0, gap: 0 });
  assert.equal(view().plannedBytes, 4653151);
  spare.clear();
  assert.equal(view().counts.matched, 0);
});
