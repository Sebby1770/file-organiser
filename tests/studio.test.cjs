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
