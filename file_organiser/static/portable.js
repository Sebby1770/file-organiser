"use strict";

// Never treat the folder preview as a content check. Any change to the input
// invalidates the check, the plan controls and the previous report.
function createPortableRecovery({ el, call, refresh, pickFolder, plural, saveResponse }) {
  const get = (id) => el("map-" + id);
  const modal = el("portable");
  const inputs = get("inputs");
  const path = get("path");
  const locations = get("locations");
  const error = get("error");
  const status = get("status");
  const output = get("output");
  const partial = get("partial");
  let preview = null,
    check = null,
    task = "",
    pending = false,
    inspecting = false;
  let omit = new Set();

  function reset() {
    preview = check = null;
    omit.clear();
    error.textContent = status.textContent = "";
    partial.checked = false;
    output.value = "";
    get("results").hidden = true;
  }
  function controls() {
    const locked = inspecting || pending;
    inputs.disabled = locked;
    get("close").disabled = pending;
    get("stop").hidden = !pending;
    for (const node of get("archives").querySelectorAll("input[data-id]")) node.disabled = locked;
    get("check").disabled = locked || !preview?.matched;
    get("report").disabled = get("select").disabled = get("all").disabled = locked;
    output.disabled = get("browse-output").disabled = partial.disabled = locked;
    const count = check?.report.recoverable ?? preview?.matched ?? 0;
    const incomplete = count < preview?.files;
    get("partial-label").hidden = !incomplete || !count;
    get("prepare").textContent = incomplete ? "Prepare partial recovery" : "Prepare recovery";
    get("prepare").disabled = locked || !count || (incomplete && !partial.checked);
  }

  function addLocation() {
    const row = document.createElement("div");
    row.className = "map-entry";
    const field = document.createElement("input");
    field.placeholder = "Select a folder";
    field.setAttribute("aria-label", "Archive location " + (locations.children.length + 1));
    field.spellcheck = false;
    field.oninput = reset;
    const browse = document.createElement("button");
    browse.type = "button";
    browse.className = "btn ghost";
    browse.textContent = "Browse";
    browse.onclick = async () => {
      const before = field.value;
      await pickFolder(field);
      if (field.value !== before) reset();
    };
    row.append(field, browse);
    if (!locations.children.length) field.id = "map-first";
    else {
      const remove = document.createElement("button");
      remove.type = "button";
      remove.textContent = "Remove";
      remove.className = "quiet";
      remove.onclick = () => {
        row.remove();
        reset();
      };
      row.append(remove);
    }
    locations.append(row);
  }
  addLocation();
  get("add").onclick = () => {
    if (locations.children.length >= 64) return;
    addLocation();
    locations.lastElementChild.firstChild.focus();
  };
  path.oninput = reset;
  get("pick").onclick = async () => {
    const before = path.value;
    await pickFolder(path, true);
    if (path.value !== before) reset();
  };
  get("browse-output").onclick = () => pickFolder(output);
  partial.onchange = controls;
  const request = () => ({
    manifest: path.value,
    folders: [...locations.querySelectorAll("input")]
      .map((input) => input.value)
      .filter((x) => x.trim()),
    omit: [...omit],
    checksum: preview?.checksum,
  });

  function display() {
    const report = check?.report;
    const count = report?.recoverable ?? preview.matched;
    const unavailable = preview.files - count;
    const percent = Math.floor((count * 100) / preview.files);
    get("ring").setAttribute("stroke-dasharray", percent + " 100");
    get("percent").textContent = percent + "%";
    get("basis").textContent = report ? "SHA-256 checked" : "Folder matches · contents unchecked";
    get("total").textContent =
      count.toLocaleString() + " of " + plural(preview.files) + (report ? " recoverable" : " matched");
    get("caption").textContent =
      fmt(report?.recoverable_bytes ?? preview.matched_bytes) +
      " of " +
      fmt(preview.bytes) +
      " · " +
      preview.archives.filter((a) => a.selected).length +
      " of " +
      preview.archives.length +
      " archives selected";
    get("redundant").textContent = (report?.redundant ?? preview.redundant).toLocaleString();
    get("missing").textContent = unavailable.toLocaleString();
    get("identity").textContent =
      "Scanned " +
      new Date(preview.observed).toLocaleString() +
      " · Map " +
      preview.checksum.slice(0, 12);
    get("checksum").textContent = preview.checksum;
    const list = get("archives");
    list.replaceChildren();
    for (const archive of preview.archives) {
      const label = document.createElement("label");
      const box = document.createElement("input");
      box.type = "checkbox";
      box.checked = archive.selected;
      box.setAttribute("aria-label", "Include archive " + archive.id.slice(0, 8));
      if (!archive.root) box.disabled = true;
      else box.dataset.id = archive.id;
      box.onchange = () => {
        if (box.checked) omit.delete(archive.id);
        else omit.add(archive.id);
        inspect(archive.id);
      };
      const detail = document.createElement("span");
      const title = document.createElement("strong");
      title.textContent =
        archive.id.slice(0, 8) + " · " + plural(archive.files) + " · " + fmt(archive.bytes);
      const location = document.createElement("small");
      location.textContent = archive.root || "Choose this archive or its parent folder above.";
      detail.append(title, location);
      const badge = document.createElement("span");
      const result = check?.archives[archive.id];
      badge.className =
        "chip" + (!archive.root || result?.failed ? " warn" : !archive.selected ? " neutral" : "");
      badge.textContent = !archive.root
        ? "Not found"
        : !archive.selected
          ? "Excluded"
          : result
            ? result.passed + " passed" + (result.failed ? " · " + result.failed + " failed" : "")
            : archive.unique
              ? "Only copy of " + archive.unique
              : "All duplicated";
      label.append(box, detail, badge);
      list.append(label);
    }
    const samples = check
      ? check.issues.map(
          (item) =>
            item.path +
            " · " +
            (item.recoverable
              ? "Alternate copy verified"
              : item.failed.length
                ? "No valid copy"
                : "No selected archive"),
        )
      : preview.missing_sample;
    get("all").hidden = !preview.archives.some((a) => a.root && !a.selected);
    const suggested = check?.suggested || [];
    get("suggestion").hidden = !suggested.length || suggested.length >= report?.archives_checked;
    if (!get("suggestion").hidden) {
      get("advice").textContent =
        "The same " +
        plural(count) +
        " can be recovered from " +
        suggested.length +
        (suggested.length === 1 ? " archive" : " archives") +
        " (" +
        suggested.map((id) => id.slice(0, 8)).join(", ") +
        "). Keep your other backups.";
    }
    get("issues").hidden = !samples.length;
    get("issue-title").textContent =
      (report ? "Files to review" : "Unmatched files") + " · " + samples.length + " shown";
    get("issue-rows").replaceChildren(
      ...samples.map((text) => {
        const li = document.createElement("li");
        li.textContent = text;
        return li;
      }),
    );
    get("report").hidden = !report;
    get("check").textContent = report ? "Test again" : "Test recovery";
    get("method").textContent = report
      ? report.checked_copies +
        " copies checked · " +
        report.failed_copies +
        " failed · " +
        new Date(report.checked_at).toLocaleTimeString()
      : "Read every selected copy and verify SHA-256. No files will be copied.";
    get("results").hidden = false;
    controls();
  }

  async function inspect(refocus) {
    if (pending || inspecting) return;
    error.textContent = "";
    if (!path.value.trim()) {
      error.textContent = "Choose a private recovery map first.";
      path.focus();
      return;
    }
    inspecting = true;
    check = null;
    partial.checked = false;
    status.textContent = "Looking for matching archive folders…";
    controls();
    try {
      preview = await call({ action: "map-inspect", ...request() });
      display();
    } catch (problem) {
      reset();
      error.textContent = problem.message;
    } finally {
      inspecting = false;
      status.textContent = "";
      controls();
      if (!refocus && preview) get("results").scrollIntoView({ block: "nearest" });
      if (refocus)
        get("archives")
          .querySelector('[data-id="' + refocus + '"]')
          ?.focus({ preventScroll: true });
    }
  }
  get("inspect").onclick = () => inspect();
  get("all").onclick = () => {
    omit.clear();
    inspect();
  };
  get("select").onclick = () => {
    if (!check?.suggested.length) return;
    omit = new Set(preview.archives.filter((a) => !check.suggested.includes(a.id)).map((a) => a.id));
    inspect();
  };
  get("report").onclick = async () => {
    if (!check) return;
    try {
      const response = await apiFetch(
        "/api/projects/recovery-report?task=" + encodeURIComponent(check.task),
      );
      if (!response.ok) throw Error((await response.json()).error);
      await saveResponse(response, "recovery-check.html");
    } catch (problem) {
      error.textContent = problem.message;
      error.scrollIntoView({ block: "nearest" });
    }
  };
  async function start(action) {
    if (!preview || pending || inspecting) return;
    pending = true;
    controls();
    error.textContent = "";
    status.textContent = "Reading archived files…";
    status.scrollIntoView({ block: "nearest" });
    try {
      const data = await call({
        action,
        ...request(),
        ...(action === "map-plan" ? { destination: output.value, allow_partial: partial.checked } : {}),
      });
      task = data.task.id;
      await refresh();
    } catch (problem) {
      error.textContent = problem.message;
      status.textContent = "";
      pending = false;
      controls();
    }
  }
  get("check").onclick = () => start("map-check");
  get("plan").onsubmit = (event) => {
    event.preventDefault();
    if (!get("prepare").disabled) start("map-plan");
  };
  get("stop").onclick = async () => {
    try {
      await call({ action: "pause" });
      status.textContent = "Stopping after the current read…";
    } catch (problem) {
      error.textContent = problem.message;
    }
  };
  modal.oncancel = (event) => {
    if (pending) event.preventDefault();
  };
  return {
    update(state) {
      if (!task) return;
      if (task !== state.id) {
        pending = false;
        task = "";
        reset();
        controls();
        error.textContent = "The active job changed. Check the archive folders again.";
        return;
      }
      if (state.status === "running") {
        status.textContent = "Checking archived files… " + plural(state.observed || 0) + " examined";
        return;
      }
      pending = false;
      task = "";
      status.textContent = "";
      if (state.error) {
        check = null;
        partial.checked = false;
        if (preview) display();
        error.textContent = state.error;
        error.scrollIntoView({ block: "nearest" });
      } else if (state.result?.kind === "map-check") {
        check = { ...state.result, task: state.id };
        partial.checked = false;
        display();
        get("results").scrollIntoView({ block: "nearest" });
      } else {
        modal.close();
        reset();
      }
      controls();
    },
  };
}
