// Optional extension to the original receipt. No storage, tracking or remote API.
"use strict";

function reviewPayload(token, reviewer, message, checked, decisions) {
  function clean(value, limit, multiline = false) {
    const input = value.trim();
    if (
      input.length > limit ||
      /[\u0000-\u001f\u007f-\u009f\u202a-\u202e\u2066-\u2069\ud800-\udfff]/u.test(
        multiline ? input.replaceAll("\n", "") : input,
      )
    )
      throw Error("Remove control characters or shorten your feedback.");
    return input;
  }
  const items = [];
  for (const [index, item] of decisions) {
    if (!item.decision && !item.note.trim()) continue;
    if (!["approved", "changes"].includes(item.decision))
      throw Error("Choose a decision for each file with a comment.");
    items.push({ index, decision: item.decision, note: clean(item.note, 500, true) });
  }
  if (!items.length) throw Error("Review at least one file to prepare your reply.");
  const name = clean(reviewer, 100);
  if (!name) throw Error("Enter your name before downloading the reply.");
  items.sort((a, b) => a.index - b.index);
  const reply =
    JSON.stringify({
      format: "file-organiser-review-v1",
      token,
      reviewer: name,
      message: clean(message, 2000, true),
      checked,
      items,
    }) + "\n";
  if (new TextEncoder().encode(reply).length > 1024 * 1024)
    throw Error("Your reply exceeds 1 MiB. Shorten some comments and try again.");
  return reply;
}

function previewType(path, size) {
  // Only local, matched media are rendered. Documents and active formats stay closed.
  const suffix = /\.([a-z0-9]+)$/i.exec(path);
  if (!suffix) return null;
  const ext = suffix[1].toLowerCase();
  if (size <= 32 * 1024 * 1024 && ["png", "jpg", "jpeg", "webp", "avif"].includes(ext))
    return ["img", "image/" + (ext === "jpg" ? "jpeg" : ext)];
  if (["mp4", "webm", "mov"].includes(ext))
    return ["video", ext === "mov" ? "video/quicktime" : "video/" + ext];
  if (["wav", "mp3", "m4a", "flac"].includes(ext))
    return ["audio", ext === "mp3" ? "audio/mpeg" : ext === "m4a" ? "audio/mp4" : "audio/" + ext];
  return null;
}

function startFeedback() {
  const get = (id) => document.getElementById(id);
  const panel = get("feedback");
  const files = JSON.parse(get("expected").textContent).files;
  const inventory = document.querySelector(".inventory");
  const choices = new Map(),
    matched = new Map();
  const batch = 30;
  let offset = 0,
    previewUrl = "",
    dirty = false;
  const make = (tag, text, style) => {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (style) node.className = style;
    return node;
  };
  panel.innerHTML =
    '<nav aria-label="Delivery views"><button id="review-mode">Review files</button><button id="inventory-mode">Files &amp; checksums</button></nav>' +
    '<div id="reply-grid"><section class="review-list"><div class="bar"><h2 id="review-heading">Your decisions</h2><span id="reply-totals" role="status"></span></div>' +
    '<p class="review-help" id="preview-hint">Check your Files folder above to unlock local media previews.</p>' +
    '<div class="reply-filters"><input id="review-search" type="search" aria-label="Find a file to review" placeholder="Search files">' +
    '<select id="review-filter" aria-label="Filter by decision"><option value="">All decisions</option><option value="pending">Undecided</option><option value="approved">Approved</option><option value="changes">Changes requested</option></select></div>' +
    '<div id="review-rows"></div><div id="review-pager" class="bar"><button id="review-prev">Previous</button><span id="review-range"></span><button id="review-next">Next</button></div></section>' +
    '<form id="reply-form"><p class="eyebrow">Return feedback</p><h2>Send your review</h2><div id="reply-counts"></div>' +
    '<label>Your name<input id="reviewer" required maxlength="100" autocomplete="off" placeholder="Name or team"></label>' +
    '<label>Overall note (optional)<textarea id="reply-message" rows="3" maxlength="2000" placeholder="Anything else to share?"></textarea></label>' +
    '<button class="reply-save" type="submit">Download review</button>' +
    '<p class="review-help">Send the JSON file back to the creator yourself. It includes your name, notes, decisions and check result. Closing this page clears your draft.</p>' +
    '<p id="reply-status" role="status"></p></form></div>' +
    '<dialog id="reply-viewer" aria-labelledby="media-name"><div class="bar"><h2 id="media-name"></h2><button id="close-media" autofocus>Close</button></div><div id="media-body"></div><div id="media-decision"></div><div class="bar" id="media-nav"><button id="media-back">Previous preview</button><small id="media-index" aria-live="polite"></small><button id="media-next">Next preview</button></div></dialog>';
  panel.hidden = false;
  function showReview(active) {
    get("review-mode").setAttribute("aria-pressed", String(active));
    get("inventory-mode").setAttribute("aria-pressed", String(!active));
    get("reply-grid").hidden = !active;
    inventory.hidden = active;
  }
  get("inventory-mode").onclick = () => showReview(false);
  get("review-mode").onclick = () => showReview(true);
  let printActive;
  window.addEventListener("beforeprint", () => {
    printActive = inventory.hidden;
    inventory.hidden = false;
  });
  window.addEventListener("afterprint", () => showReview(printActive));
  const viewer = get("reply-viewer");
  get("close-media").onclick = () => viewer.close();
  let gallery = [],
    currentIndex = 0;
  function release() {
    const previous = get("media-body").firstElementChild;
    if (previous) {
      previous.onerror = null;
      if (typeof previous.pause === "function") previous.pause();
      previous.remove();
    }
    if (previewUrl) URL.revokeObjectURL(previewUrl);
    previewUrl = "";
  }
  viewer.onclose = () => {
    release();
    get("media-decision").replaceChildren();
    const last = gallery[currentIndex];
    render();
    const trigger = get("review-rows").querySelector('[data-preview="' + last + '"]');
    if (trigger) trigger.focus({ preventScroll: true });
    else get("review-filter").focus({ preventScroll: true });
  };
  function openMedia(position) {
    if (position < 0 || position >= gallery.length) return;
    release();
    currentIndex = position;
    const index = gallery[position],
      item = files[index];
    const file = matched.get(item.path.normalize("NFC"));
    const type = previewType(item.path, item.size);
    const media = make(type[0]);
    if (type[0] === "img") media.alt = item.path;
    else {
      media.controls = true;
      media.preload = "metadata";
    }
    get("media-name").textContent = item.path;
    get("media-body").replaceChildren(media);
    get("media-decision").replaceChildren(decisionRow(item, index, true));
    get("media-index").textContent =
      position + 1 + " of " + gallery.length + " · " + formatBytes(item.size);
    get("media-back").disabled = position === 0;
    get("media-next").disabled = position === gallery.length - 1;
    media.onerror = () =>
      get("media-body").replaceChildren(make("p", "This browser could not preview the file."));
    previewUrl = URL.createObjectURL(file.slice(0, file.size, type[1]));
    media.src = previewUrl;
    if (!viewer.open) viewer.showModal();
  }
  get("media-back").onclick = () => openMedia(currentIndex - 1);
  get("media-next").onclick = () => openMedia(currentIndex + 1);
  viewer.onkeydown = (event) => {
    if (
      event.target.matches("textarea, video, audio") ||
      event.metaKey ||
      event.ctrlKey ||
      event.altKey
    )
      return;
    if (["ArrowRight", "ArrowLeft"].includes(event.key)) {
      event.preventDefault();
      openMedia(currentIndex + (event.key === "ArrowRight" ? 1 : -1));
    }
  };
  function summary() {
    let approved = 0,
      changes = 0;
    for (const item of choices.values()) {
      if (item.decision === "approved") approved++;
      if (item.decision === "changes") changes++;
    }
    get("reply-totals").textContent =
      number(approved + changes) + " of " + number(files.length) + " reviewed";
    get("reply-counts").textContent =
      approved + " approved · " + changes + (changes === 1 ? " change request" : " change requests");
  }
  function edited() {
    dirty = true;
    get("reply-status").textContent = "";
  }
  function decisionRow(file, index, inGallery = false) {
    const card = make("article");
    const current = choices.get(index) || { decision: "", note: "" };
    card.setAttribute("aria-label", file.path);
    const heading = make("div", undefined, "file-top");
    const name = make("strong");
    name.append(make("bdi", file.path));
    heading.append(name, make("small", formatBytes(file.size)));
    const type = previewType(file.path, file.size);
    const local = matched.get(file.path.normalize("NFC"));
    if (!inGallery && type && local) {
      const open = make("button", "Preview", "open-preview");
      open.setAttribute("aria-label", "Preview " + file.path);
      open.dataset.preview = index;
      open.onclick = () => openMedia(gallery.indexOf(index));
      heading.append(open);
    }
    const actions = make("div", undefined, "decision-buttons");
    const approve = make("button", "Approve"),
      change = make("button", "Request changes"),
      note = make("button", "Add note", "note-button");
    const comment = make("textarea");
    comment.setAttribute("aria-label", "Note for " + file.path);
    comment.maxLength = 500;
    comment.rows = 2;
    comment.placeholder = "Add a specific edit or comment (optional)";
    comment.value = current.note;
    function update() {
      card.dataset.choice = current.decision;
      approve.setAttribute("aria-pressed", String(current.decision === "approved"));
      change.setAttribute("aria-pressed", String(current.decision === "changes"));
      note.hidden = !!comment.value || !comment.hidden;
    }
    function decide(value) {
      current.decision = current.decision === value ? "" : value;
      choices.set(index, current);
      edited();
      if (current.decision === "changes") comment.hidden = false;
      update();
      summary();
      if (inGallery) {
        if (current.decision === "changes") comment.focus();
        return;
      }
      if (
        get("review-filter").value &&
        get("review-filter").value !== (current.decision || "pending")
      ) {
        if (current.decision === "changes" || current.note) comment.focus();
        else render();
      }
    }
    comment.hidden = !current.note && current.decision !== "changes";
    comment.oninput = () => {
      current.note = comment.value;
      choices.set(index, current);
      edited();
    };
    comment.onblur = (event) => {
      if (inGallery || card.contains(event.relatedTarget)) return;
      if (get("review-filter").value && get("review-filter").value !== (current.decision || "pending"))
        render();
    };
    approve.onclick = () => decide("approved");
    change.onclick = () => decide("changes");
    note.onclick = () => {
      comment.hidden = false;
      note.hidden = true;
      comment.focus();
    };
    actions.append(approve, change, note);
    update();
    if (!inGallery) card.append(heading);
    card.append(actions, comment);
    return card;
  }
  function render() {
    const filter = get("review-filter").value;
    const query = get("review-search").value.trim().normalize("NFC").toLowerCase();
    const visible = [];
    files.forEach((row, index) => {
      if (filter && filter !== (choices.get(index)?.decision || "pending")) return;
      if (row.path.toLowerCase().includes(query)) visible.push(index);
    });
    if (offset >= visible.length)
      offset = Math.max(0, Math.floor((visible.length - 1) / batch) * batch);
    gallery = visible.filter(
      (index) =>
        matched.has(files[index].path.normalize("NFC")) &&
        previewType(files[index].path, files[index].size),
    );
    const page = visible.slice(offset, offset + batch);
    const container = get("review-rows");
    container.replaceChildren(...page.map((index) => decisionRow(files[index], index)));
    if (!page.length) container.append(make("p", "No files match those filters.", "review-help"));
    get("review-pager").hidden = visible.length <= batch;
    get("review-range").textContent =
      offset + 1 + "–" + (offset + page.length) + " of " + visible.length;
    get("review-prev").disabled = offset === 0;
    get("review-next").disabled = offset + batch >= visible.length;
    summary();
  }
  get("review-search").oninput = get("review-filter").onchange = () => {
    offset = 0;
    render();
  };
  const move = (n) => {
    offset += n;
    render();
    get("review-heading").scrollIntoView({ block: "nearest" });
  };
  get("review-prev").onclick = () => move(-batch);
  get("review-next").onclick = () => move(batch);
  get("reply-form").oninput = edited;
  get("reply-form").onsubmit = (event) => {
    event.preventDefault();
    try {
      const verified = get("check").dataset.result === "ok";
      const text = reviewPayload(
        panel.dataset.token,
        get("reviewer").value,
        get("reply-message").value,
        verified,
        choices,
      );
      const url = URL.createObjectURL(new Blob([text], { type: "application/json" }));
      const link = make("a");
      link.href = url;
      link.download = "review-" + panel.dataset.token.slice(0, 10) + ".json";
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      get("reply-status").textContent = "Review prepared. Share the downloaded JSON with the creator.";
      dirty = false;
    } catch (error) {
      get("reply-status").textContent = error.message;
    }
  };
  window.addEventListener("beforeunload", (event) => {
    if (dirty) {
      event.preventDefault();
      event.returnValue = true;
    }
  });
  // Keep the legacy receipt verifier byte-for-byte stable for already approved plans.
  const picker = get("folder"),
    runCheck = picker.onchange,
    clear = get("clear").onclick;
  const hint = get("preview-hint"),
    initialHint = hint.textContent;
  get("clear").onclick = () => {
    clear();
    matched.clear();
    hint.textContent = initialHint;
    render();
  };
  picker.onchange = async () => {
    if (!picker.files.length || picker.disabled) return;
    const selected = Array.from(picker.files);
    matched.clear();
    render();
    get("reply-form").querySelector("button").disabled = true;
    try {
      await runCheck();
      const status = get("check").dataset.result;
      if (status === "ok") {
        for (const file of selected)
          matched.set(file.webkitRelativePath.slice(6).normalize("NFC"), file);
        hint.textContent =
          "All files matched. Preview supported images, audio and video on this device.";
      } else {
        hint.textContent = initialHint;
        if (status === "issues") showReview(false);
      }
    } finally {
      get("reply-form").querySelector("button").disabled = false;
      render();
    }
  };
  showReview(true);
  render();
}
if (typeof module !== "undefined" && module.exports) module.exports = { reviewPayload, previewType };
else startFeedback();
