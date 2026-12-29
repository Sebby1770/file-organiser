"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { reviewPayload, previewType } = require("../file_organiser/static/handoff-feedback.js");

const token = "e".repeat(64);
function reply(entries, name = "Client", message = "") {
  return reviewPayload(token, name, message, false, new Map(entries));
}

test("review uses original positions, no private file data, and only explicit decisions", () => {
  const choices = [
    [18, { decision: "changes", note: "  Warm it up\nby 5% 🎨  ", path: "private.jpg" }],
    [5, { decision: "", note: " " }],
    [2, { decision: "approved", note: "" }],
  ];
  const result = reply(choices, "  Dana ", " Nice job ");
  assert.equal(reply(choices.reverse(), "Dana", "Nice job"), result);
  assert.deepEqual(JSON.parse(result), {
    format: "file-organiser-review-v1",
    token,
    reviewer: "Dana",
    message: "Nice job",
    checked: false,
    items: [
      { index: 2, decision: "approved", note: "" },
      { index: 18, decision: "changes", note: "Warm it up\nby 5% 🎨" },
    ],
  });
});

test("reject empty, ambiguous, oversized and unsafe feedback before download", () => {
  const one = (note = "") => [[0, { decision: "changes", note }]];
  assert.throws(() => reply([]), /at least one/);
  assert.throws(() => reply([[1, { decision: "", note: "Please edit" }]]), /decision/);
  assert.throws(() => reply(one(), " "), /name/);
  for (const name of ["a\nb", "a\u202eb", "x".repeat(101)])
    assert.throws(() => reply(one(), name), /control/);
  for (const note of ["x\0y", "a\u2066b", "\ud800", "x".repeat(501)])
    assert.throws(() => reply(one(note)), /control/);
  assert.throws(() => reply(one(), "Dana", "y".repeat(2001)), /shorten/);
  const huge = Array.from({ length: 800 }, (_, i) => [
    i,
    { decision: "approved", note: "猫".repeat(500) },
  ]);
  assert.throws(() => reply(huge), /1 MiB/);
});

test("limit image sizes and never open documents or active formats in the viewer", () => {
  const limit = 32 * 1024 ** 2;
  assert.deepEqual(previewType("a.b/a.JPG", limit), ["img", "image/jpeg"]);
  assert.deepEqual(previewType("music.m4a", 50), ["audio", "audio/mp4"]);
  assert.deepEqual(previewType("cut.MOV", 2 ** 34), ["video", "video/quicktime"]);
  assert.equal(previewType("big.png", limit + 1), null);
  for (const name of ["file.svg", "doc.pdf", "photo.jpg.html", "image.png.exe", "jpg", "video.mp4/foo"])
    assert.equal(previewType(name, 4), null);
});
