"use strict";

function createReviewInbox({ get, read, post, fail, formatDate, openDetail, revise }) {
  const panel = get("letter");
  const drop = get("drop");
  const input = get("upload");
  let serial = 0,
    refreshId = 0,
    current,
    locked = false;
  function make(tag, text, style) {
    const el = document.createElement(tag);
    if (text !== undefined) el.textContent = text;
    if (style) el.className = style;
    return el;
  }
  function action(name, handler, style = "btn") {
    const button = make("button", name, style);
    button.onclick = handler;
    return button;
  }
  function empty() {
    current = undefined;
    panel.replaceChildren(
      make("p", "From receipt to revision", "eyebrow"),
      make("h2", "Keep feedback with the files"),
      make(
        "p",
        "Each reply belongs to one completed delivery. File Organiser matches the decisions to your local file list.",
        "meta",
      ),
    );
    const steps = make("ol");
    for (const step of [
      "Send your package and its checksum separately.",
      "Ask the client to open Start here.html, review the files and return the downloaded JSON.",
      "Save the reply here. After editing and rescanning, start a new draft with just the requested changes.",
    ])
      steps.append(make("li", step));
    panel.append(steps);
  }
  function reset() {
    ++serial;
    ++refreshId;
    input.value = "";
    get("inbox-list").replaceChildren();
    empty();
  }
  async function refresh() {
    const ticket = ++refreshId;
    try {
      const { responses } = await read({ inbox: 1 });
      if (ticket !== refreshId) return;
      const container = get("inbox-list");
      container.replaceChildren();
      if (!responses.length) container.append(make("p", "No saved replies yet.", "meta"));
      for (const row of responses) {
        const b = action("", () => show(row.run, row.id), "ho-letter-link");
        b.append(
          make("strong", row.title),
          make(
            "span",
            row.reviewer +
              " · " +
              row.changes +
              (row.changes === 1 ? " change request" : " change requests"),
          ),
          make("small", formatDate(row.created)),
        );
        b.setAttribute("aria-pressed", String(current === row.id));
        container.append(b);
      }
    } catch (error) {
      if (ticket === refreshId) fail(error);
    }
  }
  function render(data, payload) {
    current = data.id;
    get("error").hidden = true;
    const status = data.saved ? "Saved " + formatDate(data.created) : "Preview · Not saved";
    const purpose = make("div", undefined, "ho-ticket");
    purpose.append(
      make("p", status, "eyebrow"),
      make("h2", data.title),
      make("p", "Feedback from " + data.reviewer),
    );
    const body = make("div", undefined, "ho-fields");
    const counts = make("div", undefined, "ho-decisions");
    for (const [total, label] of [
      [data.approved, "Approved"],
      [data.changes, "Changes requested"],
      [data.pending, "Undecided"],
    ]) {
      const stat = make("div");
      stat.append(make("strong", total.toLocaleString()), make("small", label));
      counts.append(stat);
    }
    body.append(counts);
    if (data.message) body.append(make("p", data.message, "ho-message ho-overall"));
    body.append(
      make(
        "p",
        (data.checked
          ? "The reviewer reported a matching file check. "
          : "No matching file check was reported. ") + "The reviewer’s identity is unverified.",
        "meta",
      ),
    );
    const buttons = make("div", undefined, "studio-actions");
    if (!data.saved) {
      const save = action("Save review", async () => {
        const ticket = ++serial;
        save.disabled = true;
        try {
          const result = await post({
            action: "feedback-save",
            payload,
            digest: data.id,
            run: data.run,
          });
          if (ticket === serial) render(result.review);
        } catch (error) {
          if (ticket === serial) {
            save.disabled = false;
            fail(error);
          }
        }
      });
      buttons.append(
        save,
        action(
          "Discard preview",
          () => {
            ++serial;
            empty();
            refresh();
          },
          "quiet",
        ),
      );
    } else {
      if (data.changes) {
        const start = action("Prepare requested changes", () => revise(data));
        start.id = "ho-revision";
        start.disabled = locked;
        buttons.append(start);
      }
      buttons.append(action("View delivery", () => openDetail(data.run), "btn ghost"));
    }
    body.append(buttons);
    const filters = make("div", undefined, "ho-compare");
    const search = make("input");
    search.type = "search";
    search.placeholder = "Find a file or comment";
    search.setAttribute("aria-label", "Find a file or comment");
    const filter = make("select");
    filter.setAttribute("aria-label", "Filter client decisions");
    filter.append(
      new Option("All decisions", ""),
      new Option("Changes requested", "changes"),
      new Option("Approved", "approved"),
    );
    filters.append(search, filter);
    const rows = make("div", undefined, "ho-decision-list");
    const more = action("Show more", () => append(), "quiet");
    let visible, offset;
    function append() {
      for (const item of visible.slice(offset, offset + 50)) {
        const card = make("article");
        const line = make("div", undefined, "ho-line");
        line.append(
          make("strong", item.path),
          make(
            "span",
            item.decision === "approved" ? "Approved" : "Changes requested",
            item.decision === "approved" ? "ho-approved" : "ho-flag",
          ),
        );
        card.append(line);
        if (item.path !== item.source) card.append(make("small", "Source · " + item.source));
        if (item.note) card.append(make("p", item.note, "ho-message"));
        rows.append(card);
      }
      offset += 50;
      more.hidden = visible.length <= offset;
    }
    function find() {
      const q = search.value.trim().toLowerCase();
      visible = data.items.filter(
        (it) =>
          (!filter.value || it.decision === filter.value) &&
          [it.path, it.note, it.source].some((s) => s.toLowerCase().includes(q)),
      );
      visible.sort((a, b) => Number(b.decision === "changes") - Number(a.decision === "changes"));
      rows.replaceChildren();
      if (!visible.length) rows.append(make("p", "No matching decisions.", "meta"));
      offset = 0;
      append();
    }
    search.oninput = filter.onchange = find;
    find();
    body.append(filters, rows, more);
    panel.replaceChildren(purpose, body);
    refresh();
    if (!get("replies").hidden) {
      panel.focus({ preventScroll: true });
      panel.scrollIntoView({ block: "nearest" });
    }
  }
  async function show(id, response) {
    const ticket = ++serial;
    get("error").hidden = true;
    try {
      const data = await read({ id, response });
      if (ticket === serial) render(data.review);
    } catch (error) {
      if (ticket === serial) fail(error);
    }
  }
  async function preview(file, run = "") {
    const ticket = ++serial;
    get("error").hidden = true;
    empty();
    try {
      if (!file || !file.size || file.size > 1024 * 1024)
        throw Error("Select one review JSON file up to 1 MiB.");
      const bytes = new Uint8Array(await file.arrayBuffer());
      if (ticket !== serial) return;
      let text = "";
      for (let i = 0; i < bytes.length; i += 16384)
        text += String.fromCharCode(...bytes.subarray(i, i + 16384));
      const payload = btoa(text);
      const { review } = await post({ action: "feedback-preview", payload, run });
      if (ticket === serial) render(review, payload);
    } catch (error) {
      if (ticket === serial) fail(error);
    }
  }
  function example(plan) {
    const items = plan.entries.slice(0, 4).map((_, index) => ({
      index,
      decision: index ? "approved" : "changes",
      note: index ? "Ready to use." : "Please include the revised credit line.",
    }));
    const content = JSON.stringify({
      format: "file-organiser-review-v1",
      reviewer: "Sample reviewer",
      token: plan.review_token,
      message: "Thanks for the first cut. Please send just the revised file when ready.",
      checked: false,
      items,
    });
    preview(new Blob([content]), plan.id);
  }
  get("inbox-refresh").onclick = refresh;
  get("import").onclick = () => input.click();
  input.onchange = () => {
    const file = input.files[0];
    input.value = "";
    if (file) preview(file);
  };
  drop.ondragover = (event) => {
    event.preventDefault();
    drop.classList.add("hover");
  };
  drop.ondragleave = () => drop.classList.remove("hover");
  drop.ondrop = (event) => {
    event.preventDefault();
    drop.classList.remove("hover");
    const files = event.dataTransfer.files;
    preview(files.length === 1 ? files[0] : null);
  };
  reset();
  return {
    refresh,
    show,
    reset,
    example,
    setLocked(value) {
      locked = value;
      if (get("revision")) get("revision").disabled = locked;
    },
  };
}
