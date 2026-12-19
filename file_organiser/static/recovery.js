"use strict";

// The coverage query uses saved metadata. Only the prepare action reads files.
function createRecoveryView({
  el,
  act,
  pickFolder,
  scanLabel,
  plural,
  pageInfo,
  openJob,
  saveResponse,
}) {
  const selector = el("recovery-scan");
  const search = el("recovery-search");
  const filter = el("recovery-state");
  const destination = el("recovery-destination");
  const form = el("recovery-plan");
  const submit = el("recovery-prepare");
  const download = el("map-export");
  const feedback = el("map-export-status");
  download.onclick = async () => {
    if (busy || !reviewed || reviewed !== selector.value || action !== "rebuild") return;
    const chosen = reviewed;
    const params = new URLSearchParams({ project, scan: chosen });
    download.disabled = true;
    feedback.textContent = "Checking the recorded archive plans…";
    try {
      const response = await apiFetch("/api/projects/recovery-map?" + params);
      if (!response.ok) throw Error((await response.json()).error);
      if (chosen !== selector.value) return;
      await saveResponse(response, "private-recovery-" + chosen.slice(0, 8) + ".json");
      feedback.textContent = "Download started. Use Recover from map to check the archive folders.";
    } catch (error) {
      feedback.textContent = error.message;
    } finally {
      download.disabled = busy;
    }
  };
  const states = {
    single: ["One copy", "#86bbc6"],
    multiple: ["Multiple copies", "#b9db94"],
    missing: ["No match", "#ffc784"],
    conflict: ["Conflicting hashes", "#ff9887"],
  };
  let project = "",
    current = "",
    ready = false,
    busy = false,
    active = false;
  let offset = 0,
    ticket = 0,
    debounce,
    action = "",
    reviewed = "";

  function chooseScan(value) {
    selector.value = value;
    feedback.textContent = "";
    offset = 0;
    search.value = filter.value = destination.value = "";
    el("recovery-body").hidden = true;
    action = reviewed = "";
  }

  function update(data) {
    const priorProject = project,
      priorScan = selector.value;
    ({ project, current, ready, busy } = data);
    const scans = data.scans.filter((s) => s.status === "complete" && !s.scope && s.location);
    selector.replaceChildren(...scans.map((s) => new Option(scanLabel(s), s.id)));
    if (project === priorProject && scans.some((s) => s.id === priorScan)) selector.value = priorScan;
    else chooseScan(scans[0]?.id || "");
    if (!scans.length) selector.add(new Option("No full scan yet", ""));
    selector.disabled = !scans.length || busy;
    if (active) load();
  }
  function display(data) {
    const { files, counts, sizes } = data;
    const found = counts.single + counts.multiple;
    const percent = files ? Math.floor((found * 100) / files) : 0;
    el("recovery-percent").textContent = percent + "%";
    el("recovery-ratio").textContent = found.toLocaleString() + " of " + plural(files) + " matched";
    const strip = el("coverage-strip"),
      totals = el("coverage-counts");
    strip.replaceChildren();
    totals.replaceChildren();
    let start = 0;
    for (const [key, [name, color]] of Object.entries(states)) {
      if (key === "conflict" && !counts[key]) continue;
      const width = files ? (counts[key] * 100) / files : 0;
      const rect = document.createElementNS("http://www.w3.org/2000/svg", "rect");
      Object.entries({ x: start, y: 0, width, height: 10, fill: color }).forEach(([k, v]) =>
        rect.setAttribute(k, v),
      );
      start += width;
      strip.append(rect);
      const button = document.createElement("button");
      button.type = "button";
      button.setAttribute("aria-pressed", String(filter.value === key));
      button.innerHTML =
        '<span><svg width="10" height="10" aria-hidden="true"><circle cx="5" cy="5" r="5" fill="' +
        color +
        '"/></svg>' +
        name +
        "</span><strong>" +
        counts[key].toLocaleString() +
        "</strong><small>" +
        fmt(sizes[key]) +
        "</small>";
      button.onclick = () => {
        filter.value = filter.value === key ? "" : key;
        offset = 0;
        load();
      };
      totals.append(button);
    }
    let title,
      help,
      size = data.bytes;
    const previousAction = action;
    action = "";
    if (!files) {
      title = "Empty inventory";
      help = "Choose a scan containing regular files to prepare a rebuild.";
    } else if (counts.conflict) {
      title = "Check conflicting copies";
      help =
        "At least two archive records disagree on the content for the same file version. Verify the affected archives before rebuilding.";
    } else if (data.recorded_complete) {
      action = "rebuild";
      title = "Rebuild this milestone";
      help =
        "Create a new copy of all " +
        plural(files) +
        " from matching archives. You can leave the original folder disconnected. Connect your archive drives before preparing the plan.";
    } else if (current === selector.value && ready) {
      action = "fill-gaps";
      title = "Archive " + plural(counts.missing) + " without a match";
      size = sizes.missing;
      help =
        "Create a partial archive of every unmatched file from the working folder. Review the proposed set, including files previously excluded. Search filters only change the list below.";
    } else {
      title = "Incomplete historical coverage";
      help =
        "Some versions have no matching archive record. Verify any disconnected copies. To copy uncovered files from the working folder, choose its latest full scan.";
    }
    if (previousAction && action !== previousAction) {
      destination.value = "";
      if (filter.value || search.value || offset) {
        offset = 0;
        filter.value = search.value = "";
        load();
        return;
      }
    }
    el("recovery-action").textContent = title;
    el("recovery-help").textContent = help;
    el("recovery-size").textContent = fmt(size);
    el("recovery-destination-label").textContent =
      action === "rebuild" ? "Rebuild destination" : "Archive destination";
    submit.textContent = action === "rebuild" ? "Prepare rebuild" : "Prepare partial archive";
    form.hidden = !action;
    el("map-export-block").hidden = action !== "rebuild";
    download.disabled = busy;
    el("recovery-archives").hidden = !!action;
    el("recovery-rows").innerHTML = data.rows
      .map(
        (row) =>
          "<tr><td>" +
          esc(row.path) +
          "</td><td>" +
          fmt(row.size) +
          '</td><td><span class="chip ' +
          (row.state === "missing" || row.state === "conflict"
            ? "warn"
            : row.state === "single"
              ? "neutral"
              : "") +
          '">' +
          states[row.state][0] +
          "</span></td><td>" +
          row.sources
            .map(
              (id) =>
                '<button type="button" class="archive-link" data-archive="' +
                esc(id) +
                '" aria-label="Review archive ' +
                esc(id.slice(0, 8)) +
                '">' +
                esc(id.slice(0, 8)) +
                "</button>",
            )
            .join(" ") +
          "</td></tr>",
      )
      .join("");
    pageInfo("recovery", offset, data.total);
    reviewed = data.scan;
    submit.disabled = busy || reviewed !== selector.value;
    el("recovery-body").hidden = false;
  }
  async function load() {
    const request = ++ticket;
    download.disabled = true;
    clearTimeout(debounce);
    submit.disabled = true;
    const status = el("recovery-message");
    if (!selector.value) {
      status.textContent =
        "Run a complete project scan first. Partial scans and subfolder refreshes cannot define a full rebuild.";
      return;
    }
    if (busy) {
      status.textContent = "A project operation is running. Coverage will refresh when it finishes.";
      return;
    }
    const params = new URLSearchParams({
      project,
      scan: selector.value,
      search: search.value,
      state: filter.value,
      offset: String(offset),
    });
    status.textContent = "Checking the local archive records…";
    try {
      const response = await apiFetch("/api/projects/coverage?" + params);
      const data = await response.json();
      if (!active || ticket !== request) return;
      if (!data.ok) throw Error(data.error);
      status.textContent = "";
      display(data);
    } catch (error) {
      if (ticket === request) {
        status.textContent = error.message;
        el("recovery-body").hidden = true;
      }
    }
  }
  el("recovery-rows").onclick = (event) => {
    const link = event.target.closest("[data-archive]");
    if (link) openJob(link.dataset.archive);
  };
  selector.onchange = () => {
    chooseScan(selector.value);
    load();
  };
  search.oninput = () => {
    offset = 0;
    ticket++;
    submit.disabled = true;
    clearTimeout(debounce);
    debounce = setTimeout(load, 180);
  };
  filter.onchange = () => {
    offset = 0;
    load();
  };
  el("recovery-next").onclick = () => {
    offset += 100;
    load();
  };
  el("recovery-prev").onclick = () => {
    offset = Math.max(0, offset - 100);
    load();
  };
  el("recovery-browse").onclick = () => pickFolder(destination);
  form.onsubmit = async (event) => {
    event.preventDefault();
    if (!action || busy || submit.disabled || selector.value !== reviewed) return;
    submit.disabled = true;
    try {
      await act({ action, project, scan: reviewed, destination: destination.value });
    } finally {
      if (active && !busy) load();
    }
  };
  return {
    update,
    show(visible) {
      active = visible;
      if (active) load();
      else {
        ticket++;
        clearTimeout(debounce);
      }
    },
  };
}
