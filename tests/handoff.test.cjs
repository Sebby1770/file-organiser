const { deepStrictEqual: equal } = require("node:assert");
const test = require("node:test");
const { compareHandoffs } = require("../file_organiser/static/handoff.js");

test("differences reflect client paths and content, independent of project folders", () => {
  const entry = (path, sha256, source = "initial") =>
    Object.freeze({ path, sha256, source, size: 100 });
  const old = [entry("edit", "a"), entry("keep", "b"), entry("old", "c"), entry("move", "d")];
  const current = [entry("keep", "b", "new-source"), entry("edit", "q"), entry("moved", "d")];
  const { counts, included, omitted } = compareHandoffs(current, old);
  equal(counts, { Changed: 1, Unchanged: 1, Added: 1, Omitted: 2 });
  equal(
    included.map((r) => r.change),
    ["Unchanged", "Changed", "Added"],
  );
  equal(
    omitted.map((r) => r.path),
    ["old", "move"],
  );
  equal(
    current.map((r) => r.change),
    [undefined, undefined, undefined],
  );
});

test("recipient paths cannot shadow JavaScript object keys", () => {
  const before = [{ path: "__proto__", sha256: "abc", size: 3 }];
  const current = [...before, { path: "constructor", sha256: "abc", size: 3 }];
  equal(compareHandoffs(current, before).counts, { Added: 1, Changed: 0, Unchanged: 1, Omitted: 0 });
});
