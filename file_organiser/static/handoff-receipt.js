"use strict";

const CHUNK_BYTES = 8 * 1024 * 1024;
const PAGE_SIZE = 60;
const labels = {
  pending: "Unchecked",
  matched: "Matched",
  changed: "Changed",
  missing: "Missing",
  extra: "Extra",
  unreadable: "Unreadable",
};
const number = (n) => n.toLocaleString();
function formatBytes(n) {
  const units = ["B", "KiB", "MiB", "GiB", "TiB", "PiB"];
  let i = 0;
  while (n >= 1024 && i < units.length - 1) {
    n /= 1024;
    i++;
  }
  return i === 0 ? number(n) + " B" : n.toFixed(1) + " " + units[i];
}

// Never construct a navigation URL from untrusted paths. Only offer a local
// download for common media under the adjacent Files directory.
function localDownload(path) {
  const parts = path.split("/");
  if (
    !/\.(?:jpe?g|png|gif|webp|avif|mp3|wav|m4a|mp4|mov|webm|flac)$/i.test(path) ||
    /[\\:\u0000-\u001f\u007f]/.test(path) ||
    parts.some((p) => !p || p === "." || p === "..")
  )
    return "";
  return "./Files/" + parts.map(encodeURIComponent).join("/");
}

function checkCancelled(signal) {
  if (signal?.aborted) throw new DOMException("Check cancelled", "AbortError");
}

async function checkBytes(expected, file, signal, onProgress) {
  if (file.size !== expected.size) return "changed";
  // WebCrypto's digest takes a whole buffer. Verify larger files one
  // bounded block at a time against the sender's ordered block hashes.
  const hashes = file.size > CHUNK_BYTES ? expected.chunks : [expected.sha256];
  const count = Math.max(1, Math.ceil(file.size / CHUNK_BYTES));
  if (!Array.isArray(hashes) || hashes.length !== count) throw new Error("Incomplete block checksums.");
  for (let i = 0; i < count; i++) {
    checkCancelled(signal);
    let buffer, block;
    try {
      block = file.slice(i * CHUNK_BYTES, (i + 1) * CHUNK_BYTES);
      buffer = await block.arrayBuffer();
    } catch {
      return "unreadable";
    }
    checkCancelled(signal);
    if (buffer.byteLength !== block.size) return "unreadable";
    const hash = new Uint8Array(await globalThis.crypto.subtle.digest("SHA-256", buffer));
    checkCancelled(signal);
    const digest = Array.from(hash, (byte) => byte.toString(16).padStart(2, "0")).join("");
    if (digest !== hashes[i]) return "changed";
    if (count > 1) onProgress((i + 1) / count);
  }
  return "matched";
}

async function verifyDirectory(manifest, files, { signal, progress = () => {} } = {}) {
  if (!files.length) throw new Error("Choose the Files folder containing the received files.");
  if (manifest.chunk_bytes !== CHUNK_BYTES)
    throw new Error("This receipt uses an unsupported block size.");
  const byPath = new Map(),
    duplicates = new Set();
  const rows = [];
  for (const file of files) {
    const path = file.webkitRelativePath || "";
    if (!path.startsWith("Files/"))
      throw new Error("Choose the folder named Files beside this receipt.");
    const relative = path.slice(6);
    const key = relative.normalize("NFC");
    if (byPath.has(key)) {
      duplicates.add(key);
      rows.push({ path: relative, size: file.size, status: "extra" });
    } else byPath.set(key, file);
  }
  const counts = { matched: 0, changed: 0, missing: 0, unreadable: 0, extra: 0 };
  let verifiedBytes = 0;
  for (const [index, entry] of manifest.files.entries()) {
    checkCancelled(signal);
    const key = entry.path.normalize("NFC");
    const file = byPath.get(key);
    byPath.delete(key);
    const status = !file
      ? "missing"
      : duplicates.has(key)
        ? "changed"
        : await checkBytes(entry, file, signal, (portion) => progress(index + portion));
    checkCancelled(signal);
    if (status === "matched") verifiedBytes += entry.size;
    rows.push({ ...entry, status, actual: file?.size });
    progress(index + 1);
  }
  for (const file of byPath.values())
    rows.push({ path: file.webkitRelativePath.slice(6), size: file.size, status: "extra" });
  for (const row of rows) counts[row.status]++;
  const clean = counts.matched === manifest.files.length && !counts.extra;
  return {
    rows,
    summary: {
      checked_utc: new Date().toISOString(),
      result: clean ? "All selected files matched" : "Needs attention",
      expected_files: manifest.files.length,
      matched_bytes: verifiedBytes,
      ...counts,
    },
  };
}

function startReceipt() {
  const el = (id) => document.getElementById(id);
  const data = JSON.parse(el("expected").textContent);
  let rows = data.files,
    offset = 0,
    report = null,
    controller = null;
  function make(tag, text, style) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (style) node.className = style;
    return node;
  }
  function fileRow(item, print) {
    const details = make("details");
    const title = make("summary");
    const ext = item.path.match(/\.([a-z0-9]{1,5})$/i)?.[1] || "File";
    const style = /^(?:mp3|wav|mov|mp4|webm|flac|m4a)$/i.test(ext)
      ? "media"
      : /^(?:jpe?g|png|gif|webp|avif)$/i.test(ext)
        ? "image"
        : "";
    const state = item.status || "pending";
    const tag = make("span", ext, "ext " + style);
    tag.setAttribute("aria-hidden", "true");
    title.append(
      tag,
      make("bdi", item.path),
      make("span", formatBytes(item.size), "size"),
      make("span", labels[state], "badge " + state),
    );
    const body = make("div", undefined, "info");
    if (state === "extra") body.textContent = "This file was not listed in the delivery.";
    else {
      body.append(
        make("p", "Expected " + number(item.size) + " bytes · SHA-256"),
        make("code", item.sha256),
      );
      if (item.size > CHUNK_BYTES)
        body.append(
          make(
            "p",
            "Browser check uses " + number(item.chunks.length) + " ordered SHA-256 block checksums.",
          ),
        );
      if (state === "changed")
        body.append(
          make(
            "p",
            item.actual !== item.size
              ? "Received " + number(item.actual) + " bytes."
              : "Content differs or more than one path matches this name.",
          ),
        );
      const link = location.protocol === "file:" && localDownload(item.path);
      if (link && ["pending", "matched"].includes(state)) {
        const anchor = make("a", "Download local file");
        anchor.href = link;
        anchor.download = item.path.split("/").pop();
        const line = make("p");
        line.append(anchor);
        body.append(line);
      }
    }
    details.open = print;
    details.append(title, body);
    return details;
  }

  function render(print = false) {
    const filter = el("filter").value;
    const query = el("search").value.normalize("NFC").toLowerCase().trim();
    const visible = print
      ? rows
      : rows.filter((r) => {
          if (query && !r.path.normalize("NFC").toLowerCase().includes(query)) return false;
          return filter === "issues"
            ? r.status && r.status !== "matched"
            : !filter || r.status === filter;
        });
    const page = print ? visible : visible.slice(offset, offset + PAGE_SIZE);
    const list = el("rows");
    list.replaceChildren();
    if (!page.length) list.append(make("p", "No files match the current filters."));
    const block = document.createDocumentFragment();
    for (const row of page) block.append(fileRow(row, print));
    list.append(block);
    el("prev").disabled = offset === 0;
    el("next").disabled = offset + PAGE_SIZE >= visible.length;
    el("range").textContent =
      number(offset + 1) + "–" + number(offset + page.length) + " of " + number(visible.length);
    document.querySelector(".pager").hidden = visible.length <= PAGE_SIZE;
  }
  const reset = () => {
    offset = 0;
    render();
  };
  el("search").oninput = el("filter").onchange = reset;
  el("prev").onclick = () => {
    offset -= PAGE_SIZE;
    render();
  };
  el("next").onclick = () => {
    offset += PAGE_SIZE;
    render();
  };
  el("print").hidden = false;
  el("print").onclick = () => window.print();
  window.addEventListener("beforeprint", () => render(true));
  window.addEventListener("afterprint", () => render());
  el("save").onclick = () => {
    if (!report) return;
    const blob = new Blob([JSON.stringify(report, null, 2) + "\n"], { type: "application/json" });
    const link = make("a");
    link.href = URL.createObjectURL(blob);
    link.download = "delivery-check.json";
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  };
  const picker = el("folder");
  el("choose").onclick = () => picker.click();
  el("cancel").onclick = () => controller?.abort();
  function busy(active) {
    el("choose").hidden = active;
    el("cancel").hidden = el("progress").hidden = !active;
    el("clear").hidden = el("save").hidden = el("save-note").hidden = active || !report;
    el("print").disabled = active;
    el("filter").disabled = !report;
    picker.disabled = active;
  }
  function announce(title, description, result = "") {
    el("status").textContent = title;
    el("hint").textContent = description;
    el("check").dataset.result = result;
  }
  function clearResults() {
    report = null;
    rows = data.files;
    el("search").value = el("filter").value = "";
    el("choose").textContent = "Choose Files folder";
    reset();
  }
  const initialHint = el("hint").textContent;
  el("clear").onclick = () => {
    clearResults();
    announce("Check your delivery", initialHint);
    busy(false);
    el("choose").focus();
  };
  picker.onchange = async () => {
    if (controller || !picker.files.length) return;
    const files = Array.from(picker.files);
    picker.value = "";
    controller = new AbortController();
    clearResults();
    busy(true);
    const meter = el("progress");
    meter.value = 0;
    meter.max = Math.max(1, rows.length);
    announce("Checking files…", "Comparing the selected folder on this device.");
    try {
      const result = await verifyDirectory(data, files, {
        signal: controller.signal,
        progress: (value) => {
          meter.value = value;
        },
      });
      checkCancelled(controller.signal);
      rows = result.rows;
      report = result.summary;
      const issues = ["changed", "missing", "unreadable", "extra"]
        .filter((k) => report[k])
        .map((k) => number(report[k]) + " " + labels[k].toLowerCase());
      if (issues.length) {
        el("filter").value = "issues";
        announce(
          "Needs attention",
          number(report.matched) +
            " matched · " +
            issues.join(" · ") +
            ". Review the affected files below.",
          "issues",
        );
      } else
        announce(
          "All files matched",
          number(report.matched) +
            " checked · " +
            formatBytes(report.matched_bytes) +
            " matched the receipt.",
          "ok",
        );
      el("choose").textContent = "Check again";
    } catch (error) {
      if (controller.signal.aborted)
        announce("Check cancelled", "Choose the Files folder to start a new check.");
      else announce("Check unavailable", error.message, "issues");
    } finally {
      controller = null;
      busy(false);
      reset();
    }
  };
  document.querySelector(".filters").hidden = false;
  el("filter").disabled = true;
  if ("webkitdirectory" in picker && globalThis.crypto?.subtle) el("choose").hidden = false;
  else
    announce(
      "File list available",
      "For verification, open the receipt locally in a browser with folder selection and Web Crypto support.",
    );
  render();
}

if (typeof module !== "undefined" && module.exports)
  module.exports = { verifyDirectory, localDownload };
else startReceipt();
