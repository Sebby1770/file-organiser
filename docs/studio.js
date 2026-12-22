"use strict";

// Read only the synthetic fixture shipped with the site.
function simulate(example, offline, spare = new Set()) {
  let plannedBytes = 0;
  let protectedFiles = 0;
  const counts = { matched: 0, lost: 0, gap: 0 };
  const projects = example.projects.map(({ name, files }) => {
    const rows = files.map(([path, locations, size]) => {
      const key = JSON.stringify([name, path]);
      const planned = spare.has(key);
      if (planned) {
        plannedBytes += size;
        protectedFiles++;
      }
      const available = locations.filter((index) => !offline.has(index));
      const status = planned || available.length ? "matched" : locations.length ? "lost" : "gap";
      counts[status]++;
      return { key, path, status, available, planned };
    });
    return { name, rows };
  });
  return { projects, counts, plannedBytes, protectedFiles };
}

// Freeze the chosen paths so a new failure scenario tests the same plan.
function addCopies(view, status, spare) {
  for (const project of view.projects) {
    for (const file of project.rows) {
      if (file.status === status) spare.add(file.key);
    }
  }
}

function openStudio(example) {
  const byId = (id) => document.getElementById(id);
  const make = (tag, text, style) => {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    if (style) node.className = style;
    return node;
  };
  const offline = new Set();
  const spare = new Set();
  const labels = { matched: "matched", lost: "newly exposed", gap: "already unmatched" };
  const controls = example.sites.map((name, index) => {
    const button = make("button");
    button.type = "button";
    button.setAttribute("role", "switch");
    button.setAttribute("aria-label", name);
    const title = make("span", name);
    const status = make("small");
    title.append(status);
    button.append(title);
    button.onclick = () => {
      if (offline.has(index)) offline.delete(index);
      else offline.add(index);
      render();
    };
    byId("switches").append(button);
    return { button, status };
  });
  const groups = example.projects.map(({ name }) => {
    const item = make("details");
    const summary = make("summary");
    const strip = make("span", "", "strip");
    strip.setAttribute("aria-hidden", "true");
    const caption = make("small");
    summary.append(make("span", name), strip, caption);
    const list = make("div");
    item.append(summary, list);
    byId("projects").append(item);
    return { strip, caption, list };
  });
  function render() {
    const view = simulate(example, offline, spare);
    const { projects, counts, protectedFiles, plannedBytes } = view;
    const bytes =
      plannedBytes < 1048576
        ? (plannedBytes / 1024).toFixed(1) + " KiB"
        : (plannedBytes / 1048576).toFixed(2) + " MiB";
    byId("spare-stats").textContent = protectedFiles
      ? protectedFiles + " files planned · " + bytes
      : "No copies planned";
    byId("clear-plan").disabled = !protectedFiles;
    for (const status of ["gap", "lost"]) {
      const button = byId("add-" + status);
      button.disabled = !counts[status];
      button.textContent =
        (status === "gap" ? "Fill gaps" : "Protect exposed files") + " (" + counts[status] + ")";
      button.onclick = () => {
        addCopies(view, status, spare);
        render();
      };
    }
    controls.forEach(({ button, status }, i) => {
      status.textContent = offline.has(i) ? "Offline" : "Available";
      button.setAttribute("aria-checked", String(!offline.has(i)));
    });
    byId("reset").disabled = !offline.size;
    byId("whole").disabled = offline.size === controls.length;
    byId("state").textContent = offline.size
      ? offline.size + " of " + controls.length + " offline"
      : "All available";
    byId("score").textContent =
      counts.matched + " of " + (counts.matched + counts.gap + counts.lost) + " files matched";
    byId("legend").replaceChildren();
    byId("meter").replaceChildren();
    for (const [status, count] of Object.entries(counts)) {
      const label = make("span", count + " " + labels[status]);
      label.prepend(make("i", "", status));
      byId("legend").append(label);
      for (let i = 0; i < count; i++) byId("meter").append(make("i", "", status));
    }
    projects.forEach(({ rows }, i) => {
      const { strip, caption, list } = groups[i];
      const lost = rows.filter((r) => r.status === "lost").length;
      const matched = rows.filter((r) => r.status === "matched").length;
      caption.classList.toggle("risk", lost > 0);
      caption.textContent = !rows.length
        ? "No scan"
        : lost
          ? lost + " exposed"
          : matched + " of " + rows.length + " matched";
      strip.replaceChildren();
      list.replaceChildren();
      if (!rows.length)
        list.append(make("div", "A full inventory is needed for this project.", "file"));
      for (const row of rows) {
        strip.append(make("i", "", row.status));
        const line = make("div", "", "file");
        const locations = row.available.map((i) => example.sites[i]);
        if (row.planned) locations.push("Spare copy");
        const status = locations.join(" + ") || labels[row.status];
        line.append(make("span", row.path), make("small", status, row.status === "lost" ? "risk" : ""));
        list.append(line);
      }
    });
  }
  byId("clear-plan").onclick = () => {
    spare.clear();
    render();
  };
  byId("whole").onclick = () => {
    controls.forEach((_, i) => offline.add(i));
    render();
  };
  byId("reset").onclick = () => {
    offline.clear();
    render();
  };
  render();
  byId("loading").hidden = true;
  byId("lab").hidden = false;
}

if (typeof module !== "undefined") module.exports = { simulate, addCopies };
else
  fetch("./studio.json")
    .then((r) => r.json())
    .then(openStudio)
    .catch(() => {
      document.getElementById("loading").textContent =
        "The sample could not load. Reload this page to try again.";
    });
