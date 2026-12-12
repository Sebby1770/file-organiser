"use strict";
(() => {
  const el = (id) => document.getElementById(id);
  let project = "";
  let offset = 0;
  let revision = 0;
  let timer;
  let seenTask = "";
  let inventoryTotal = 0;
  let categoryScan = "";
  let visibleProject = "";
  let currentScan = "";
  let lastJobs = "";
  let firstLoad = true;

  async function call(body) {
    const response = await apiFetch("/api/projects", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await response.json();
    if (!data.ok) throw Error(data.error);
    return data;
  }
  async function act(body) {
    try {
      const data = await call(body);
      if (data.project) {
        project = data.project.id;
        offset = 0;
      }
      el("project-status").textContent =
        data.message ||
        (data.project
          ? "Project saved. Scan the project to build its inventory."
          : "Operation started.");
      await refresh();
    } catch (error) {
      el("project-status").textContent = error.message;
    }
  }
  async function refresh() {
    const token = ++revision;
    clearTimeout(timer);
    const params = new URLSearchParams({
      project,
      offset: String(offset),
      search: el("project-search").value,
    });
    let data;
    try {
      data = await apiFetch("/api/projects?" + params).then((r) => r.json());
    } catch (error) {
      el("project-status").textContent = "Connection lost. Reopen the app to resume saved jobs.";
      return;
    }
    if (token !== revision) return;
    if (!data.ok) {
      el("project-status").textContent = data.error;
      return;
    }
    if (firstLoad) {
      firstLoad = false;
      if (!project && data.projects.length) {
        project = data.projects[0].id;
        return refresh();
      }
    }
    el("project-choice").replaceChildren(
      new Option("Choose a project", ""),
      ...data.projects.map((p) => new Option(p.label, p.id)),
    );
    el("project-choice").value = project;
    const busy = data.task.status === "running";
    el("project-pause").hidden = !busy;
    el("project-scan").disabled = !project || busy;
    el("project-plan-button").disabled =
      !data.inventory?.scan ||
      data.inventory.scan.status !== "complete" ||
      !!data.inventory.scan.scope ||
      busy;
    el("project-detail").hidden = !data.project;
    if (busy) {
      el("project-status").textContent = data.task.observed
        ? "Working · at least " + data.task.observed.toLocaleString() + " files examined."
        : "Working in the background. You can pause at a checkpoint.";
      timer = setTimeout(refresh, 1000);
    } else if (data.task.id && data.task.id !== seenTask) {
      seenTask = data.task.id;
      el("project-status").textContent = data.task.error || "Operation completed.";
      if (data.task.result?.kind === "imported" && data.task.result.project !== project) {
        project = data.task.result.project;
        el("archive-import").open = false;
        offset = 0;
        return refresh();
      }
    }
    if (!data.project) return;
    if (visibleProject !== project) {
      visibleProject = project;
      el("project-setup").open = false;
      el("project-edit-label").value = data.project.label;
      el("project-edit-root").value = data.project.root;
      el("project-plan").reset();
    }
    el("project-timeline").innerHTML = data.timeline
      .map(
        (item) =>
          `<li>${esc(item.label || "Scan")} · ${esc(new Date(item.created).toLocaleString())} · ${esc(item.status)} ${esc(item.scope || "")}<br>${esc(item.note)}</li>`,
      )
      .join("");
    el("project-events").innerHTML = data.activity
      .map(
        (item) =>
          `<li>${esc(new Date(item.created).toLocaleString())} · ${esc(item.kind)} ${esc(item.job.slice(0, 8))} · ${esc(item.action)} · ${esc(item.detail)}</li>`,
      )
      .join("");
    el("project-location").textContent = data.project.root;
    const scan = data.inventory.scan;
    el("project-files").textContent = scan ? scan.files.toLocaleString() : "—";
    el("project-bytes").textContent = scan ? fmt(scan.bytes) : "—";
    el("project-coverage").textContent = scan
      ? scan.status === "complete"
        ? "Complete"
        : `${scan.coverage.count} exceptions`
      : "Scan needed";
    el("project-snapshot").disabled = !scan || !!scan.scope;
    el("project-milestone").hidden = !scan;
    if (currentScan !== (scan?.id || "")) {
      currentScan = scan?.id || "";
      const saved = data.timeline.find((row) => row.id === currentScan);
      el("milestone-label").value = saved?.label || "";
      el("milestone-note").value = saved?.note || "";
    }
    el("project-observed").textContent = scan
      ? `Inventory observed ${new Date(scan.created).toLocaleString()}. Rescan after changing files.`
      : "";
    if (scan?.scope) {
      el("project-coverage").textContent = "Subfolder only";
      el("project-observed").textContent =
        `Refreshed ${scan.scope}. Other folders retain earlier observations. Run a full scan before archiving or exporting.`;
    }
    el("project-exceptions").hidden = !scan?.coverage.count;
    el("project-exceptions").textContent = scan?.coverage.messages.join(" · ") || "";
    if (categoryScan !== (scan?.id || "")) {
      categoryScan = scan?.id || "";
      el("project-category").replaceChildren(
        new Option("All file types", ""),
        ...(scan?.groups || []).map((g) => new Option(`${g.type} (${g.files})`, g.type)),
      );
    }
    inventoryTotal = data.inventory.total;
    el("project-file-list").innerHTML = data.inventory.rows
      .map(
        (row) =>
          `<tr><td>${esc(row.path)}</td><td>${fmt(row.size)}</td><td>${esc(row.category)}</td></tr>`,
      )
      .join("");
    el("project-page").textContent =
      `${Math.min(offset + 1, inventoryTotal)}–${Math.min(offset + 100, inventoryTotal)} of ${inventoryTotal}`;
    el("project-prev").disabled = offset === 0;
    el("project-next").disabled = offset + 100 >= inventoryTotal;
    el("project-change-note").textContent =
      data.changes.message + (data.changes.more ? " Showing the first 100 changes." : "");
    el("project-changes").innerHTML = data.changes.rows
      .map((row) => `<li>${esc(row.change)} · ${esc(row.path)}</li>`)
      .join("");
    const jobKey = JSON.stringify([project, busy, data.jobs]);
    if (lastJobs !== jobKey) {
      lastJobs = jobKey;
      el("project-jobs").replaceChildren(...data.jobs.map((job) => jobCard(job, busy)));
    }
  }
  function jobCard(job, busy) {
    const card = document.createElement("article");
    card.className = "project-job";
    const policy = JSON.parse(job.policy);
    const selected = new Set();
    const title =
      job.kind === "restore" ? "Restore" : job.kind === "imported" ? "Reopened archive" : "Archive";
    const date = (stamp) => new Date(stamp).toLocaleString();
    const scope =
      job.kind === "imported"
        ? "Rechecked against a private manifest"
        : policy.paths
          ? "Selected restore files"
          : policy.categories?.join(", ") || "All file types";
    const approval =
      job.kind === "imported"
        ? "Read-only archive"
        : job.approved
          ? "Approved " + date(job.approved)
          : job.expires
            ? "Approval expires " + date(job.expires)
            : "Approval unavailable";
    card.innerHTML = `<h3>${title} · ${esc(job.status.replaceAll("_", " "))}</h3>
      <p>${job.completed} of ${job.files} ${job.files === 1 ? "file" : "files"} verified · ${fmt(job.bytes)} · ${policy.excluded_files || 0} excluded</p>
      <p class="meta">${esc(job.target)}</p>
      <p class="meta">${job.verified ? "Verified " + esc(date(job.verified)) : "Verification incomplete"} · ${esc(job.id.slice(0, 8))}</p>
      <p class="meta">${esc(scope)} · ${esc(approval)}${policy.exclude?.length ? " · Exclude " + esc(policy.exclude.join("; ")) : ""}</p>
      <p class="job-error">${esc(job.error)}</p>`;
    const review = document.createElement("details");
    review.innerHTML =
      '<summary>Review included files and select files to restore</summary><div class="project-table"><table><thead><tr><th>Restore</th><th>Relative path</th><th>Size</th><th>State</th></tr></thead><tbody></tbody></table></div><div class="project-toolbar"><button type="button" class="btn ghost">Previous files</button><span></span><button type="button" class="btn ghost">Next files</button></div>';
    let page = 0;
    let request = 0;
    const filters = document.createElement("div");
    filters.className = "project-toolbar";
    filters.innerHTML =
      '<label>Search manifest<input type="search" placeholder="Relative file path"></label><label>Show<select><option value="0">Included files</option><option value="1">Excluded files and reasons</option></select></label>';
    review.querySelector("summary").after(filters);
    const search = filters.querySelector("input");
    const show = filters.querySelector("select");
    search.oninput = show.onchange = () => {
      page = 0;
      files();
    };
    const progress = document.createElement("progress");
    progress.max = Math.max(1, job.files);
    progress.value = job.completed;
    progress.setAttribute("aria-label", "Files verified");
    card.append(progress);
    if (policy.available_bytes !== undefined) {
      const space = document.createElement("p");
      space.className = "meta";
      space.textContent =
        fmt(policy.available_bytes) +
        " available when planned · " +
        fmt(policy.available_bytes - job.bytes) +
        " estimated remaining before filesystem overhead.";
      card.append(space);
    }
    const [previous, next] = review.querySelectorAll("button");
    const selection = document.createElement("p");
    selection.className = "meta";
    review.append(selection);
    async function files() {
      try {
        const ticket = ++request;
        const params = new URLSearchParams({
          job: job.id,
          offset: String(page),
          search: search.value,
          excluded: show.value,
        });
        const response = await apiFetch("/api/projects/job-files?" + params);
        const data = await response.json();
        if (ticket !== request) return;
        if (!data.ok) throw Error(data.error);
        const tbody = review.querySelector("tbody");
        tbody.replaceChildren(
          ...data.rows.map((row) => {
            const tr = document.createElement("tr");
            if (row.reason) {
              tr.innerHTML = `<td>—</td><td>${esc(row.path)}</td><td colspan="2">${esc(row.reason)}</td>`;
              return tr;
            }
            tr.innerHTML = `<td></td><td>${esc(row.path)}</td><td>${fmt(row.size)}</td><td>${esc(row.state)}</td>`;
            const check = document.createElement("input");
            check.type = "checkbox";
            check.checked = selected.has(row.path);
            check.disabled = !job.verified;
            check.setAttribute("aria-label", `Select ${row.path} for restore`);
            check.onchange = () => {
              check.checked ? selected.add(row.path) : selected.delete(row.path);
              selection.textContent = `${selected.size} files selected for restore`;
            };
            tr.firstChild.append(check);
            return tr;
          }),
        );
        previous.disabled = page === 0;
        next.disabled = page + 100 >= data.total;
        review.querySelector("span").textContent =
          `${Math.min(page + 1, data.total)}–${Math.min(page + 100, data.total)} of ${data.total}`;
      } catch (error) {
        selection.textContent = error.message;
      }
    }
    previous.onclick = () => {
      page = Math.max(0, page - 100);
      files();
    };
    next.onclick = () => {
      page += 100;
      files();
    };
    review.ontoggle = () => {
      if (review.open) files();
    };
    card.append(review);
    const actions = document.createElement("div");
    actions.className = "project-toolbar";
    function button(label, fn, disabled = false) {
      const control = document.createElement("button");
      control.type = "button";
      control.className = "btn ghost";
      control.textContent = label;
      control.disabled = disabled;
      control.onclick = fn;
      actions.append(control);
    }
    button("Export private manifest", () =>
      download(job.id, "manifest", "private-archive-manifest.json"),
    );
    if (job.kind !== "imported" && !["planning", "planning_failed", "verified"].includes(job.status)) {
      button(
        job.approved ? "Resume / recheck copy" : "Approve and copy",
        () => {
          if (
            window.confirm(
              `Copy ${job.files} ${job.files === 1 ? "file" : "files"} (${fmt(job.bytes)}) to ${job.target}? Sources are retained. Excluded files: ${policy.excluded_files || 0}. Plan fingerprint: ${job.plan_digest}.`,
            )
          )
            act({ action: "run", job: job.id, approve: true, plan_digest: job.plan_digest });
        },
        busy,
      );
    }
    if (job.approved) button("Verify destination", () => act({ action: "verify", job: job.id }), busy);
    button("Preview verification report", () => previewReport(job.id), busy);
    card.append(actions);
    if (job.verified) {
      const restore = document.createElement("form");
      restore.className = "project-fields";
      restore.innerHTML =
        '<label>Restore destination folder<input required placeholder="Existing folder for this restore"></label><button type="submit" class="btn ghost">Prepare restore</button><p class="meta">Select files above for a partial restore, or leave the selection empty to restore every included file. Review and approve the resulting plan before copying.</p>';
      restore.querySelector("button").disabled = busy;
      restore.onsubmit = (event) => {
        event.preventDefault();
        act({
          action: "restore",
          job: job.id,
          destination: restore.querySelector("input").value,
          paths: selected.size ? [...selected] : undefined,
        });
      };
      card.append(restore);
    }
    return card;
  }
  function previewReport(job) {
    const modal = el("report-preview"),
      label = el("report-label"),
      save = el("report-download");
    label.checked = false;
    let request = 0;
    async function render() {
      const ticket = ++request;
      save.disabled = true;
      const params = new URLSearchParams({ job, label: label.checked ? "1" : "0" });
      const response = await apiFetch("/api/projects/report-preview?" + params);
      const data = await response.json();
      if (ticket !== request || !modal.open) return;
      if (!data.ok) {
        el("report-fields").textContent = data.error;
        return;
      }
      el("report-fields").innerHTML = data.fields
        .map(([key, value]) => `<tr><th>${esc(key)}</th><td>${esc(value)}</td></tr>`)
        .join("");
      save.disabled = false;
      save.onclick = async () =>
        saveResponse(await apiFetch("/api/projects/receipt?" + params), "archive-verification.html");
    }
    el("report-fields").replaceChildren();
    el("report-close").onclick = () => modal.close();
    label.onchange = render;
    modal.showModal();
    render();
  }
  async function download(job, kind, name) {
    const response = await apiFetch(`/api/projects/${kind}?job=${encodeURIComponent(job)}`);
    await saveResponse(response, name);
  }
  async function saveResponse(response, name) {
    if (!response.ok) {
      el("project-status").textContent = (await response.json()).error;
      return;
    }
    const url = URL.createObjectURL(await response.blob());
    const a = document.createElement("a");
    a.href = url;
    a.download = name;
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  for (const [button, input] of [
    ["project-browse", "project-root"],
    ["destination-browse", "project-destination"],
    ["import-browse", "import-folder"],
  ]) {
    el(button).onclick = async () => {
      const response = await apiFetch("/api/pick", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      }).then((r) => r.json());
      if (response.ok) el(input).value = response.path;
    };
  }
  el("project-add").onsubmit = (event) => {
    event.preventDefault();
    act({ action: "register", path: el("project-root").value, label: el("project-label").value });
  };
  el("project-import").onsubmit = (event) => {
    event.preventDefault();
    act({ action: "import", path: el("import-folder").value, manifest: el("import-manifest").value });
  };
  el("project-edit").onsubmit = (event) => {
    event.preventDefault();
    act({
      action: "edit",
      project,
      label: el("project-edit-label").value,
      path: el("project-edit-root").value,
    });
  };
  el("project-subtree").onsubmit = (event) => {
    event.preventDefault();
    offset = 0;
    act({ action: "scan", project, subtree: el("project-relative").value });
  };
  el("project-milestone").onsubmit = (event) => {
    event.preventDefault();
    act({
      action: "milestone",
      project,
      scan: currentScan,
      label: el("milestone-label").value,
      note: el("milestone-note").value,
    });
  };
  for (const id of ["project-inventory", "project-history"]) {
    document.querySelector(`a[href="#${id}"]`).onclick = () => {
      el(id).open = true;
    };
  }
  el("project-plan").onsubmit = (event) => {
    event.preventDefault();
    act({
      action: "plan",
      project,
      destination: el("project-destination").value,
      categories: el("project-category").value ? [el("project-category").value] : undefined,
      exclude: el("project-exclude")
        .value.split(";")
        .map((s) => s.trim())
        .filter(Boolean),
    });
  };
  el("project-snapshot").onclick = async () =>
    saveResponse(
      await apiFetch(`/api/projects/snapshot?project=${encodeURIComponent(project)}`),
      "storage-snapshot.json",
    );
  el("project-choice").onchange = () => {
    project = el("project-choice").value;
    offset = 0;
    el("project-search").value = "";
    refresh();
  };
  el("project-refresh").onclick = refresh;
  el("project-scan").onclick = () => {
    offset = 0;
    act({ action: "scan", project });
  };
  el("project-pause").onclick = () => act({ action: "pause" });
  el("project-search").oninput = () => {
    offset = 0;
    refresh();
  };
  el("project-prev").onclick = () => {
    offset = Math.max(0, offset - 100);
    refresh();
  };
  el("project-next").onclick = () => {
    offset += 100;
    refresh();
  };
  refresh();
})();
