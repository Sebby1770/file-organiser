const { test } = require("node:test");
const assert = require("node:assert/strict");
const { createHash, webcrypto } = require("node:crypto");
globalThis.crypto ||= webcrypto;
const { verifyDirectory, localDownload } = require("../file_organiser/static/handoff-receipt.js");

const block = 8 * 1024 * 1024;
const hash = (bytes) => createHash("sha256").update(bytes).digest("hex");
const manifest = (...files) => ({ chunk_bytes: block, files });
const entry = (path, value) => {
  const bytes = Buffer.from(value),
    chunks = [];
  if (bytes.length > block)
    for (let i = 0; i < bytes.length; i += block) chunks.push(hash(bytes.subarray(i, i + block)));
  return { path, size: bytes.length, sha256: hash(bytes), chunks };
};
const file = (name, value) => {
  const blob = new Blob([value]);
  return { webkitRelativePath: "Files/" + name, size: blob.size, slice: blob.slice.bind(blob) };
};

test("recipient checks empty, nested and Unicode paths without exposing labels in the summary", async () => {
  const data = manifest(entry("Images/私.jpg", ""), entry("Café.mp3", "notes"));
  const { summary, rows } = await verifyDirectory(data, [
    file("Cafe\u0301.mp3", "notes"),
    file("Images/私.jpg", ""),
  ]);
  assert.equal(summary.matched, 2);
  assert.equal(summary.matched_bytes, 5);
  assert.equal(rows[0].status, "matched");
  assert.doesNotMatch(JSON.stringify(summary), /\.jpg|\.mp3|Caf|私|[a-f0-9]{64}/);
});

test("missing, modified, extra and unreadable are distinct, case-sensitive results", async () => {
  const data = manifest(
    entry("Present.txt", "ok"),
    entry("Missing.jpg", ""),
    entry("Changed.mov", "aa"),
    entry("Short.txt", "long"),
    entry("Broken.pdf", "x"),
  );
  const broken = file("Broken.pdf", "x");
  broken.slice = () => ({
    arrayBuffer: async () => {
      throw new Error("disconnected");
    },
  });
  const result = await verifyDirectory(data, [
    file("Present.txt", "ok"),
    file("missing.jpg", ""),
    file("Changed.mov", "bb"),
    file("Short.txt", "a"),
    broken,
  ]);
  assert.deepEqual(
    result.rows.map((r) => r.status),
    ["matched", "missing", "changed", "changed", "unreadable", "extra"],
  );
  assert.equal(result.summary.changed, 2);
  assert.equal(result.summary.result, "Needs attention");
});

test("large files are read in bounded blocks with a verified final partial block", async () => {
  const content = Buffer.alloc(block + 1, 42);
  const data = manifest(entry("Film.mov", content));
  const original = file("Film.mov", content);
  const reads = [];
  const slice = original.slice;
  original.slice = (start, end) => {
    reads.push([start, end]);
    return slice(start, end);
  };
  assert.equal((await verifyDirectory(data, [original])).summary.matched, 1);
  assert.deepEqual(reads, [
    [0, block],
    [block, block * 2],
  ]);
  content[block] = 1;
  assert.equal((await verifyDirectory(data, [file("Film.mov", content)])).summary.changed, 1);
  data.files[0].chunks.pop();
  await assert.rejects(verifyDirectory(data, [original]), /Incomplete/);
});

test("wrong folder, ambiguous Unicode paths and cancellation cannot yield success", async () => {
  const data = manifest(entry("Café.jpg", "x"));
  const image = file("Café.jpg", "x");
  await assert.rejects(verifyDirectory(data, []), /Files folder/);
  await assert.rejects(
    verifyDirectory(data, [{ ...image, webkitRelativePath: "Elsewhere/Café.jpg" }]),
    /named Files/,
  );
  const ambiguous = await verifyDirectory(data, [image, file("Cafe\u0301.jpg", "x")]);
  assert.equal(ambiguous.summary.matched, 0);
  assert.equal(ambiguous.summary.extra, 1);
  const controller = new AbortController();
  const large = Buffer.alloc(block + 8);
  await assert.rejects(
    verifyDirectory(manifest(entry("cut.mov", large)), [file("cut.mov", large)], {
      signal: controller.signal,
      progress: () => controller.abort(),
    }),
    { name: "AbortError" },
  );
});

test("downloads are confined to encoded local media paths", () => {
  assert.equal(localDownload("Film #1/Cut & rushes.mp4"), "./Files/Film%20%231/Cut%20%26%20rushes.mp4");
  for (const path of [
    "../Other.jpg",
    "/Else.mp3",
    "A/./B.mp4",
    "x.svg",
    "app.html",
    "javascript:hi.jpg",
    "A\\B.jpg",
    "file://x.jpg",
    "X/../X.png",
    "x\u0000.mov",
  ])
    assert.equal(localDownload(path), "");
});
