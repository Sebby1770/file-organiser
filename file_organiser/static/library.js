"use strict";

function createStudioLibrary({
  el,
  call,
  refresh,
  plural,
  formatDate,
  saveResponse,
  pickFolder,
  go,
  restore,
}) {
  const $ = (name) => el("lib-" + name);
  const num = (n) => n.toLocaleString();
  const archives = (n) => num(n) + (n === 1 ? " archive" : " archives");
  const short = (path) => path.split(/[\\/]/).filter(Boolean).pop() || path;
  const active = () => !el("studio-area").hidden;
  const buckets = [
    ["several", "Multiple volumes", "#b9db94"],
    ["one", "One volume", "#86bbc6"],
    ["missing", "No match", "#ffc784"],
    ["conflict", "Conflicting", "#ffa495"],
  ];
  let page = "portfolio",
    data = null,
    sample = false,
    without = "",
    loading = false,
    busy = false,
    generation = 0,
    timer;
  let searchId = 0,
    offset = 0,
    digest = "",
    file = null,
    selection = new Set(),
    confirm = null,
    ticket = null,
    historyId = 0;
  function message(text, warn = false) {
    $("message").textContent = text;
    $("message").classList.toggle("lib-error", warn);
  }
  function endpoint(path, params = {}) {
    return (
      "/api/projects/" + path + "?" + new URLSearchParams({ ...params, sample: sample ? "1" : "0" })
    );
  }
  async function get(path, params) {
    const res = await apiFetch(endpoint(path, params));
    const value = await res.json();
    if (!res.ok || !value.ok) throw Error(value.error || "Unable to read the library.");
    return value;
  }
  const planner = createProtectionPlanner({
    get,
    call,
    endpoint,
    pickFolder,
    saveResponse,
    formatDate,
    plural,
    refresh,
    isSample: () => sample,
    isBusy: () => busy || loading,
    reload: load,
  });
  $("protect").onclick = () => {
    planner.create(without);
    tab("protect");
  };
  function settings() {
    return { without, days: $("days").value };
  }
  async function load() {
    if (!active()) return;
    const token = ++generation;
    loading = true;
    $("report").disabled = true;
    $("review").disabled = true;
    message("Reading local records…");
    try {
      const view = await get("studio", settings());
      if (!active() || token !== generation) return;
      data = view;
      message("");
      render();
    } catch (error) {
      if (token !== generation) return;
      data = null;
      $("body").hidden = true;
      message(error.message, true);
      without = "";
    } finally {
      if (token === generation) {
        loading = false;
        $("report").disabled = !data?.projects.length;
        controls();
      }
    }
  }
  function tab(name) {
    page = name;
    document
      .querySelectorAll("[data-library-panel]")
      .forEach((node) => (node.hidden = node.dataset.libraryPanel !== name));
    document
      .querySelectorAll("[data-library]")
      .forEach((node) => node.setAttribute("aria-pressed", String(node.dataset.library === name)));
    if (!data) return;
    if (name === "protect") planner.show(data);
    if (name === "find") search();
    if (name === "checks") history();
    $("report").textContent = without ? "Save simulation" : "Save report";
    $("report").hidden = name !== "portfolio";
  }
  function render() {
    const t = data.totals;
    $("intro").textContent =
      num(t.projects) +
      (t.projects === 1 ? " project · " : " projects · ") +
      plural(t.files) +
      " indexed · " +
      fmt(t.bytes) +
      " · " +
      archives(t.archives);
    $("body").hidden = !t.projects;
    $("empty").hidden = !!t.projects;
    $("nav").hidden = !t.projects;
    $("example").hidden = !sample;
    $("new").hidden = sample;
    $("sample").textContent = sample ? "Return to my library" : "Explore sample";
    const prior = $("project").value;
    $("project").replaceChildren(
      new Option("All projects", ""),
      ...data.projects.map((p) => new Option(p.label, p.id)),
    );
    if (data.projects.some((p) => p.id === prior)) $("project").value = prior;
    const ratio = t.files ? Math.floor((t.matched * 100) / t.files) : 0;
    $("percent").textContent = t.files ? ratio + "%" : "—";
    $("ratio").textContent =
      num(t.matched) + " of " + num(t.files) + (t.files === 1 ? " file" : " files");
    $("caption").textContent = without ? "Simulated archive coverage" : "Recorded archive coverage";
    let start = 0,
      segments = "";
    for (const [key, , color] of buckets) {
      const part = t.files ? (t[key] * 100) / t.files : 0;
      if (part)
        segments += `<circle cx="70" cy="70" r="58" pathLength="100" fill="none" stroke="${color}" stroke-width="14" stroke-dasharray="${part} 100" stroke-dashoffset="-${start}" transform="rotate(-90 70 70)"/>`;
      start += part;
    }
    $("ring").innerHTML =
      '<circle cx="70" cy="70" r="58" fill="none" stroke="#46695d" stroke-width="14"/>' + segments;
    $("legend").innerHTML = buckets
      .filter(([k]) => k !== "conflict" || t[k])
      .map(
        ([key, label, color]) =>
          `<div><svg width="11" height="11" aria-hidden="true"><circle cx="5.5" cy="5.5" r="5" fill="${color}"/></svg><span>${label}</span><b>${num(t[key])}</b></div>`,
      )
      .join("");
    $("basis").textContent = t.local_only
      ? plural(t.local_only) +
        (t.local_only === 1 ? " has" : " have") +
        " matches only on the original volume."
      : fmt(t.matched_bytes) + " matched across full inventories.";
    const groups = new Map();
    data.locations.forEach((l) => {
      if (!groups.has(l.volume)) groups.set(l.volume, []);
      groups.get(l.volume).push(short(l.folder));
    });
    $("without").replaceChildren(new Option("All locations available", ""));
    for (const [label, options] of [
      ["Exclude one folder", data.locations.map((l) => [l.folder, l.id])],
      [
        "Exclude a whole volume",
        [...groups].map(([volume, names]) => [names.join(" + ") + " · " + volume.slice(-6), volume]),
      ],
    ]) {
      const group = document.createElement("optgroup");
      group.label = label;
      options.forEach(([name, key]) => group.append(new Option(name, key)));
      $("without").append(group);
    }
    $("without").value = without;
    $("protect").textContent = without && t.lost ? "Protect these files →" : "Plan protection →";
    $("without").disabled = !data.locations.length;
    $("scope").querySelector('[value="lost"]').disabled = !without;
    if (!without && $("scope").value === "lost") {
      $("scope").value = "";
      offset = 0;
    }
    $("reset").hidden = !without;
    $("impact").hidden = !without;
    $("sites").hidden = !!without;
    $("sites").innerHTML = data.locations.length
      ? [...data.locations]
          .sort((a, b) => b.bytes - a.bytes)
          .map(
            (l) =>
              `<button type="button" class="lib-site" data-site="${l.id}" title="Simulate loss of ${esc(l.folder)}"><span>${esc(short(l.folder))}</span><small>${archives(l.archives)}</small><b>${fmt(l.bytes)}</b><span aria-hidden="true">↗</span></button>`,
          )
          .join("")
      : "<p class='meta'>Create a verified archive to model a loss.</p>";
    $("impact").innerHTML =
      `<strong>${plural(t.lost)} · ${fmt(t.lost_bytes)}</strong><p>Additional files without a match across ${data.projects.filter((p) => p.lost).length} affected projects.</p><button type="button" class="quiet">Show affected projects →</button>`;
    if (t.lost) {
      const list = document.createElement("button");
      list.className = "quiet";
      list.textContent = "See files at risk →";
      list.onclick = () => openSearch("lost");
      $("impact").append(list);
    }
    $("impact").querySelector("button").onclick = () => {
      $("filter").value = "";
      $("state").value = "affected";
      renderProjects();
      $("filter").focus();
    };
    $("state").querySelector('[value="affected"]').disabled = !without;
    if (!without && $("state").value === "affected") $("state").value = "";
    renderProjects();
    renderJobs();
    tab(page);
  }
  function renderProjects() {
    if (!data) return;
    const matches = data.projects.filter(
      (p) =>
        p.label.toLowerCase().includes($("filter").value.toLowerCase()) &&
        {
          "": true,
          scan: p.reason,
          gaps: p.missing || p.conflict,
          due: p.due,
          issues: p.issues,
          affected: p.lost,
        }[$("state").value],
    );
    $("project-count").textContent = "Projects · " + num(matches.length);
    $("projects").innerHTML =
      matches
        .map((p, index) => {
          const text =
            p.reason ||
            (p.lost
              ? num(p.lost) + " newly unmatched"
              : p.issues
                ? num(p.issues) + " need attention"
                : p.conflict
                  ? "Conflict"
                  : p.missing
                    ? num(p.missing) + " unmatched"
                    : !p.files
                      ? "Empty inventory"
                      : p.due
                        ? "Check due"
                        : "All matched");
          const width = p.files ? (100 * p.matched) / p.files : 0;
          const primary = p.issues ? "archives" : p.reason ? "overview" : "recovery";
          return `<button class="lib-row lib-project-row" type="button" data-project="${esc(p.id)}" data-dest="${primary}">
        <span class="lib-name"><i class="lib-folder hue-${index % 4}" aria-hidden="true"></i><span><b>${esc(p.label)}</b><small>${esc(p.milestone || (p.observed ? formatDate(p.observed) : "No inventory yet"))}</small></span></span>
        <span>${p.reason ? "—" : fmt(p.bytes)}<small>${archives(p.archives)}</small></span>
        <span>${p.files ? `<small>${num(p.matched)} of ${plural(p.files)}</small><svg width="100%" height="6" viewBox="0 0 100 6" preserveAspectRatio="none" aria-hidden="true"><rect width="100" height="6" fill="#e8eae2"/><rect width="${width}" height="6" fill="#438063"/></svg>` : "—"}</span>
        <span class="chip ${p.reason || !p.files ? "neutral" : p.missing || p.conflict || p.issues || p.due ? "warn" : ""}">${esc(text)}</span><span aria-hidden="true">→</span></button>`;
        })
        .join("") || '<p class="meta">No matching projects.</p>';
  }
  function openSearch(state, project = "") {
    $("project").value = project;
    $("scope").value = state;
    $("text").value = digest = "";
    offset = 0;
    tab("find");
    $("text").focus();
  }
  function filterSearch() {
    clearTimeout(timer);
    offset = 0;
    ++searchId;
    timer = setTimeout(search, 180);
  }
  async function search() {
    clearTimeout(timer);
    const token = ++searchId;
    const state = $("scope").value;
    const explanation = {
      lost:
        "Simulation · Removing " +
        $("without").selectedOptions[0]?.textContent +
        " would leave these files without a match. Archive history still lists the actual copies.",
      local: "These files have archive matches only on the recorded source volume.",
      conflict:
        "These archived copies match the scan metadata but have different checksums. Inspect the versions before restoring.",
      gaps: "These files lack a matching archive or have conflicting checksums. Earlier versions may still exist.",
    }[state];
    $("context").hidden = !explanation;
    $("context").textContent = explanation || "";
    $("hits").textContent = "Searching…";
    $("next").disabled = $("prev").disabled = true;
    $("digest").hidden = !digest;
    $("digest").textContent = "Content matches · " + digest.slice(0, 12) + " ×";
    try {
      const result = await get("catalog", {
        project: $("project").value,
        state,
        without: state === "lost" ? without : "",
        search: $("text").value,
        digest,
        offset: String(offset),
      });
      if (token !== searchId || !active()) return;
      $("hits").replaceChildren();
      for (const row of result.rows) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "lib-row lib-file-row";
        btn.innerHTML = `<b>${esc(row.path)}</b><span>${esc(row.label)}</span><span>${row.current_size !== null ? fmt(row.current_size) : row.reason ? "Scan required" : "Absent"}</span><span>${row.versions ? num(row.versions) + (row.versions === 1 ? " version" : " versions") : "No verified copy"}<small>${row.versions ? archives(row.copies) : ""}</small></span><span aria-hidden="true">→</span>`;
        btn.onclick = () => showFile(row);
        $("hits").append(btn);
      }
      if (!result.rows.length) $("hits").textContent = "No files matched these filters.";
      $("page").textContent = result.rows.length
        ? offset + 1 + "–" + (offset + result.rows.length)
        : "No results";
      $("prev").disabled = offset === 0;
      $("next").disabled = !result.more;
    } catch (error) {
      if (token === searchId) $("hits").textContent = error.message;
    }
  }
  async function showFile(row) {
    const modal = $("version");
    file = row;
    modal.querySelector("[role=alert]").textContent = "";
    $("filename").textContent = row.path;
    $("owner").textContent =
      row.label + " · Versions are grouped by SHA-256. Preparing a restore checks the selected copy.";
    $("restore").hidden = true;
    $("target").value = "";
    $("versions").textContent = "Looking up archives…";
    modal.showModal();
    try {
      const result = await get("versions", { project: row.project, path: row.path });
      if (file !== row || !modal.open) return;
      $("versions").replaceChildren();
      for (const version of result.versions) {
        const section = document.createElement("section");
        section.className = "lib-version-card";
        section.innerHTML = `<p><b>${fmt(version.size)}</b> · Archived ${esc(formatDate(version.copies[0].created))}</p><code>${esc(version.digest)}</code><button class="quiet" type="button">Find identical contents →</button>`;
        section.querySelector("button").onclick = () => {
          modal.close();
          $("project").value = $("scope").value = $("text").value = "";
          digest = version.digest;
          offset = 0;
          search();
        };
        for (const copy of version.copies) {
          const label = document.createElement("label");
          label.className = "lib-copy";
          label.innerHTML = `<input name="lib-version-copy" type="radio" value="${esc(copy.id)}" ${sample ? "disabled" : ""}><span><strong>${esc(copy.milestone || copy.id.slice(0, 8))}</strong> · Verified ${esc(formatDate(copy.verified))}<small>${esc(copy.destination)}</small></span>`;
          section.append(label);
        }
        $("versions").append(section);
      }
      if (!result.versions.length)
        $("versions").textContent = "No verified archive contains this path.";
      else if (sample)
        $("versions").append("Use your own library to restore files. Sample files are placeholders.");
      else $("restore").hidden = false;
      controls();
    } catch (error) {
      modal.querySelector("[role=alert]").textContent = error.message;
    }
  }
  function controls() {
    planner.controls();
    $("prepare").disabled = busy || !$("versions").querySelector("input:checked");
    $("review").disabled = loading || busy || !selection.size || selection.size > 1000;
    $("sample").disabled = $("try").disabled = busy || loading;
    $("new").disabled = busy;
    $("busy").hidden = !busy;
    $("selection").textContent =
      selection.size > 1000
        ? "Choose up to 1,000 archives per run."
        : archives(selection.size) +
          " · " +
          fmt((data?.archives || []).reduce((a, j) => a + (selection.has(j.id) ? j.bytes : 0), 0));
    for (const node of $("history").querySelectorAll("button[data-resume]")) node.disabled = busy;
  }
  function renderJobs() {
    const t = data.totals;
    $("due").textContent =
      archives(t.due) +
      " due for a fresh SHA-256 check. Only previously verified copies are listed. Review other jobs in Projects.";
    $("pick-due").disabled = !t.due;
    selection = new Set(data.archives.filter((j) => selection.has(j.id)).map((j) => j.id));
    $("jobs").innerHTML =
      data.archives
        .map(
          (job) => `<label class="lib-row lib-check-row">
      <input type="checkbox" value="${esc(job.id)}" ${selection.has(job.id) ? "checked" : ""}>
      <span><b>${esc(job.label)}</b> · ${esc(job.id.slice(0, 8))}<small>${esc(job.folder)}</small></span><span>${fmt(job.bytes)}<small>${plural(job.files)}</small></span>
      <span>${esc(formatDate(job.verified))}</span><span class="chip ${job.due ? "warn" : ""}">${job.due ? "Due" : "Checked"}</span></label>`,
        )
        .join("") || '<p class="meta">No verified archives yet.</p>';
    controls();
  }
  function review() {
    const jobs = data.archives.filter((j) => selection.has(j.id));
    if (!jobs.length) return;
    confirm = {
      action: "studio-check",
      sample,
      targets: jobs.map((j) => ({ job: j.id, plan_digest: j.plan_digest })),
    };
    $("confirm-title").textContent = "Check " + archives(jobs.length) + "?";
    $("confirm-text").textContent =
      "Read " +
      fmt(jobs.reduce((n, j) => n + j.bytes, 0)) +
      " and compare every selected file with its saved SHA-256. A mismatch marks the archive for review. Offline locations can be retried. No project files will be changed.";
    $("confirm-jobs").innerHTML = jobs
      .map(
        (j) =>
          `<p><strong>${esc(j.label)} · ${esc(j.id.slice(0, 8))}</strong><small>${esc(j.folder)}</small></p>`,
      )
      .join("");
    $("confirm").querySelector("[role=alert]").textContent = "";
    $("confirm").showModal();
  }
  async function run(body) {
    try {
      $("start").disabled = true;
      const response = await call(body);
      ticket = response.task.id;
      if ($("confirm").open) $("confirm").close();
      selection.clear();
      renderJobs();
      await refresh();
    } catch (error) {
      if ($("confirm").open) $("confirm").querySelector("[role=alert]").textContent = error.message;
      else message(error.message, true);
    } finally {
      $("start").disabled = false;
    }
  }
  async function history() {
    const token = ++historyId;
    try {
      const result = await get("checks");
      if (!active() || token !== historyId) return;
      const list = $("history");
      const open = new Set([...list.querySelectorAll("details[open]")].map((d) => d.dataset.key));
      list.replaceChildren();
      if (!result.runs.length) list.textContent = "No checks run from Studio yet.";
      result.runs.forEach((r, index) => {
        const details = document.createElement("details");
        details.dataset.key = r.id;
        details.innerHTML = `<summary>${esc(formatDate(r.updated))} · ${num(r.passed)} of ${archives(r.archives)} passed · ${esc(r.status)}</summary><div></div>`;
        const body = details.querySelector("div");
        details.ontoggle = async () => {
          if (!details.open || body.childElementCount) return;
          try {
            const info = await get("checks", { run: r.id });
            body.innerHTML = info.items
              .map(
                (item) =>
                  `<p><strong>${esc(item.label)} · ${esc(item.job.slice(0, 8))}</strong> · ${esc(item.status)}<small>${esc(item.error || item.destination)}</small></p>`,
              )
              .join("");
            if (info.status !== "complete" && info.status !== "running") {
              const resume = document.createElement("button");
              resume.className = "btn ghost";
              resume.dataset.resume = r.id;
              resume.textContent =
                info.status === "attention" ? "Retry unresolved checks" : "Resume checks";
              resume.disabled = busy;
              resume.onclick = () => run({ action: "studio-resume", run: r.id, sample });
              body.append(resume);
            }
          } catch (error) {
            body.textContent = error.message;
          }
        };
        details.open = open.has(r.id) || index === 0;
        list.append(details);
      });
    } catch (error) {
      if (token === historyId) message(error.message, true);
    }
  }
  $("versions").onchange = controls;
  $("restore").onsubmit = async (e) => {
    e.preventDefault();
    const target = $("versions").querySelector("input:checked");
    if (!target || busy || sample) return;
    $("prepare").disabled = true;
    try {
      await restore(file.project, target.value, file.path, $("target").value);
    } catch (error) {
      $("version").querySelector("[role=alert]").textContent = error.message;
    } finally {
      controls();
    }
  };
  $("browse").onclick = () => pickFolder($("target"));
  $("filter").oninput = $("state").onchange = renderProjects;
  $("without").onchange = () => {
    without = $("without").value;
    load();
  };
  $("reset").onclick = () => {
    without = "";
    load();
  };
  $("days").onchange = $("refresh").onclick = load;
  $("sites").onclick = (e) => {
    const site = e.target.closest("[data-site]");
    if (site) {
      without = site.dataset.site;
      load();
    }
  };
  $("projects").onclick = (e) => {
    const row = e.target.closest("[data-project]");
    if (!row) return;
    const id = row.dataset.project;
    const project = data.projects.find((p) => p.id === id);
    if (without && project?.lost) openSearch("lost", id);
    else if ($("state").value === "gaps") openSearch("gaps", id);
    else if (sample) openSearch("", id);
    else go(id, row.dataset.dest);
  };
  $("jobs").onchange = (e) => {
    if (e.target.checked) selection.add(e.target.value);
    else selection.delete(e.target.value);
    controls();
  };
  $("pick-all").onclick = () => {
    selection = new Set(data.archives.map((j) => j.id));
    renderJobs();
  };
  $("pick-due").onclick = () => {
    selection = new Set(data.archives.filter((j) => j.due).map((j) => j.id));
    renderJobs();
  };
  $("pick-none").onclick = () => {
    selection.clear();
    renderJobs();
  };
  $("review").onclick = review;
  $("start").onclick = () => run(confirm);
  $("reload").onclick = history;
  $("pause").onclick = async () => {
    try {
      await call({ action: "pause" });
    } catch (error) {
      message(error.message, true);
    }
  };
  $("report").onclick = async () => {
    try {
      await saveResponse(
        await apiFetch(endpoint("studio-report", settings())),
        without ? "studio-simulation.html" : "studio-coverage.html",
      );
    } catch (error) {
      message(error.message, true);
    }
  };
  $("text").oninput = filterSearch;
  $("project").onchange = $("scope").onchange = filterSearch;
  $("digest").onclick = () => {
    digest = "";
    offset = 0;
    search();
  };
  $("prev").onclick = () => {
    offset = Math.max(0, offset - 50);
    search();
  };
  $("next").onclick = () => {
    offset += 50;
    search();
  };
  document
    .querySelectorAll("[data-library]")
    .forEach((node) => (node.onclick = () => tab(node.dataset.library)));
  const focus = () => {
    tab("find");
    $("text").focus();
    $("text").select();
  };
  $("shortcut").onclick = focus;
  if (!/Mac/.test(navigator.platform)) $("shortcut").querySelector("kbd").textContent = "Ctrl K";
  document.addEventListener("keydown", (e) => {
    if (
      active() &&
      data?.projects.length &&
      (e.metaKey || e.ctrlKey) &&
      e.key.toLowerCase() === "k" &&
      !document.querySelector("dialog[open]")
    ) {
      e.preventDefault();
      focus();
    }
  });
  $("sample").onclick = $("try").onclick = async () => {
    if (busy || loading) return;
    loading = true;
    controls();
    try {
      if (!sample) {
        message("Creating six temporary projects…");
        await call({ action: "studio-sample" });
      }
      sample = !sample;
      planner.reset();
      selection.clear();
      without = digest = "";
      $("filter").value =
        $("state").value =
        $("text").value =
        $("project").value =
        $("scope").value =
          "";
      data = null;
      offset = 0;
      page = "portfolio";
      $("body").hidden = $("empty").hidden = true;
      await load();
    } catch (error) {
      loading = false;
      controls();
      message(error.message, true);
    }
  };
  return {
    openPlan(id) {
      sample = false;
      planner.reset(id);
      page = "protect";
    },
    show(visible) {
      ++generation;
      ++historyId;
      ++searchId;
      clearTimeout(timer);
      if (visible) load();
    },
    update(task) {
      busy = task.status === "running";
      planner.update(task);
      controls();
      if (!active()) return;
      if (busy) {
        $("progress").textContent =
          planner.progress(task) ||
          (ticket === task.id && task.observed
            ? "Checking files · " + num(task.observed) + " examined"
            : "A project operation is running.");
        if (page === "checks") history();
      } else if (ticket) {
        const done = task.id === ticket;
        ticket = null;
        load().then(() => {
          if (done && task.error) message(task.error, true);
          else if (done && task.result?.kind === "archive-checks")
            message("Verification run " + task.result.status + ". See the results below.");
        });
      }
    },
  };
}
