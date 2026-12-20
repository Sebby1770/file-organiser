"use strict";

// Read only the synthetic fixture shipped with the site.
function simulate(example, offline) {
  const counts = { matched: 0, lost: 0, gap: 0 };
  const projects = example.projects.map(({ name, files }) => {
    const rows = files.map(([path, locations]) => {
      const available = locations.filter((index) => !offline.has(index));
      const status = !locations.length ? "gap" : available.length ? "matched" : "lost";
      counts[status]++;
      return { path, status, available };
    });
    return { name, rows };
  });
  return { projects, counts };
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
    const { projects, counts } = simulate(example, offline);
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
        const status = row.available.map((i) => example.sites[i]).join(" + ") || labels[row.status];
        line.append(make("span", row.path), make("small", status, row.status === "lost" ? "risk" : ""));
        list.append(line);
      }
    });
  }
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

if (typeof module !== "undefined") module.exports = { simulate };
else
  fetch("./studio.json")
    .then((r) => r.json())
    .then(openStudio)
    .catch(() => {
      document.getElementById("loading").textContent =
        "The sample could not load. Reload this page to try again.";
    });
