"use strict";
(() => {
  const el = (id) => document.getElementById(id);
  const formatDate = (stamp) =>
    new Date(stamp).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
  const plural = (n) => n.toLocaleString() + (n === 1 ? " file" : " files");
  const signed = (n) => (n < 0 ? "−" : n > 0 ? "+" : "") + fmt(Math.abs(n));
  const kinds = ["added", "metadata changed", "removed"];
  const names = ["Added", "Changed", "Removed"];
  const attention = ["attention", "planning_failed", "paused", "interrupted"];
  const scanLabel = (row) =>
    (row.label || "Scan") +
    " · " +
    formatDate(row.created) +
    (row.scope ? " · subfolder" : row.status !== "complete" ? " · partial" : "") +
    " · " +
    row.id.slice(0, 6);
  const jobLabel = (job) => {
    const policy = JSON.parse(job.policy);
    if (policy.protection) return "Studio protection";
    if (policy.partial_recovery)
      return job.kind === "imported" ? "Reopened partial recovery" : "Partial recovery";
    if (job.kind === "rebuild" && policy.map_digest) return "Portable recovery";
    if (job.kind === "rebuild") return "Milestone rebuild";
    if (job.kind === "archive" && policy.gaps_only) return "Previously uncovered files";
    return job.kind === "restore"
      ? "Restore"
      : job.kind === "imported"
        ? "Reopened archive"
        : policy.since
          ? "Changes only"
          : "Archive";
  };
  let project = "",
    currentScan = "",
    visibleProject = "",
    activeView = "overview";
  let offset = 0,
    changeOffset = 0,
    revision = 0,
    comparisonRequest = 0;
  let timer,
    searchTimer,
    changeTimer,
    seenTask = "",
    lastJobs = "",
    firstLoad = true;
  let references = [],
    latestChanges,
    ready = false,
    busy = false;

  const recovery = createRecoveryView({
    el,
    act,
    pickFolder,
    plural,
    scanLabel,
    pageInfo,
    openJob,
    saveResponse,
  });
  const portable = createPortableRecovery({ el, call, refresh, pickFolder, plural, saveResponse });
  const library = createStudioLibrary({
    el,
    call,
    refresh,
    plural,
    formatDate,
    saveResponse,
    pickFolder,
    async go(id, panel, job) {
      choose(id);
      mode(true);
      await refresh();
      view(panel);
      if (job) openJob(job);
      else window.scrollTo(0, 0);
    },
    async restore(id, job, path, destination) {
      await call({ action: "restore", job, paths: [path], destination });
      el("lib-version").close();
      choose(id);
      mode(true);
      view("archives");
      await refresh();
    },
  });
  const handoffs = createHandoffWorkspace({
    el,
    call,
    refresh,
    pickFolder,
    plural,
    formatDate,
    openProject(id) {
      choose(id);
      mode(true);
      refresh();
    },
  });
  function mode(projects, source) {
    const delivery = projects === "handoff";
    el("handoff-area").hidden = !delivery;
    el("handoff-mode").setAttribute("aria-pressed", String(delivery));
    handoffs.show(delivery, source);
    const studio = projects === "studio";
    el("studio-area").hidden = !studio;
    el("storage-area").hidden = !!projects;
    el("project-area").hidden = projects !== true;
    el("storage-mode").setAttribute("aria-pressed", String(!projects));
    el("project-mode").setAttribute("aria-pressed", String(projects === true));
    el("studio-mode").setAttribute("aria-pressed", String(studio));
    try {
      sessionStorage.setItem(
        "workspaceMode",
        delivery ? "handoff" : studio ? "studio" : projects ? "projects" : "storage",
      );
    } catch {}
    library.show(studio);
  }
  el("handoff-mode").onclick = () => mode("handoff");
  el("project-deliver").onclick = () => mode("handoff", project);
  el("studio-mode").onclick = () => mode("studio");
  el("project-mode").onclick = () => {
    mode(true);
    refresh();
  };
  el("storage-mode").onclick = () => mode(false);
  function view(name) {
    activeView = name;
    document
      .querySelectorAll("[data-panel]")
      .forEach((node) => (node.hidden = node.dataset.panel !== name));
    document
      .querySelectorAll("#studio-nav button")
      .forEach((button) => button.setAttribute("aria-pressed", String(button.dataset.view === name)));
    recovery.show(name === "recovery");
    if (name === "changes") compare();
    if (name === "archives") filterJobs();
    el("start-archive").textContent = name === "archives" ? "New archive" : "Prepare archive";
  }
  document.querySelectorAll("[data-view]").forEach((node) => {
    node.onclick = () => {
      view(node.dataset.view);
      if (node.id === "start-archive") el("project-destination").focus();
    };
  });
  document.querySelectorAll("[data-dialog]").forEach((node) => {
    node.onclick = () => {
      const modal = el(node.dataset.dialog);
      modal.querySelector("[role=alert]").textContent = "";
      modal.showModal();
    };
  });
  document
    .querySelectorAll("[data-dismiss]")
    .forEach((node) => (node.onclick = () => node.closest("dialog").close()));
  function message(text, error = false) {
    el("project-notice").hidden = !text;
    el("project-notice").classList.toggle("error", error);
    el("project-status").textContent = text;
  }
  function pageInfo(id, start, total) {
    el(id + "-prev").disabled = start === 0;
    el(id + "-next").disabled = start + 100 >= total;
    el(id + "-page").textContent = total
      ? `${Math.min(start + 1, total).toLocaleString()}–${Math.min(start + 100, total).toLocaleString()} of ${total.toLocaleString()}`
      : "No matches";
  }
  function choose(id) {
    project = id;
    try {
      sessionStorage.setItem("activeProject", id);
    } catch {}
    offset = 0;
    currentScan = "";
    el("project-search").value = "";
    el("change-kind").value = "";
    el("change-search").value = "";
    el("project-relative").value = "";
    el("job-filter").value = "";
    el("project-detail").hidden = true;
    comparisonRequest++;
    view("overview");
  }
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
    const dialog = document.querySelector(".studio-dialog[open]");
    try {
      const data = await call(body);
      if (dialog) dialog.close();
      if (data.project) {
        if (body.action === "register") {
          choose(data.project.id);
          el("project-add").reset();
        }
        mode(true);
      }
      if (body.action === "import") mode(true);
      if (["plan", "restore", "fill-gaps", "rebuild"].includes(body.action))
        el("job-filter").value = "";
      message(
        data.message ||
          (data.project ? "Project saved. Scan the folder to begin." : "Operation started."),
      );
      await refresh();
    } catch (error) {
      if (dialog?.open) dialog.querySelector("[role=alert]").textContent = error.message;
      else message(error.message, true);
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
      if (!data.ok) throw Error(data.error);
    } catch (error) {
      if (token === revision) {
        message(error.message || "Reconnect to the local workspace.", true);
        if (el("portable").open || busy) timer = setTimeout(refresh, 2000);
      }
      return;
    }
    if (token !== revision) return;
    if (firstLoad) {
      firstLoad = false;
      let saved, workspace;
      try {
        saved = sessionStorage.getItem("activeProject");
        workspace = sessionStorage.getItem("workspaceMode");
      } catch {}
      if (workspace === "handoff" && !data.projects.length && !location.hash) mode("handoff");
      if (!project && data.projects.length) {
        choose((data.projects.find((row) => row.id === saved) || data.projects[0]).id);
        if (
          !document.querySelector("dialog[open]") &&
          !document.activeElement.closest("#storage-area, .modes") &&
          !scan &&
          !scanning &&
          !location.hash
        )
          mode(
            workspace === "handoff"
              ? "handoff"
              : workspace === "studio" || (!workspace && data.projects.length > 1 && !saved)
                ? "studio"
                : workspace !== "storage",
          );
        return refresh();
      }
    }
    el("project-choice").replaceChildren(...data.projects.map((p) => new Option(p.label, p.id)));
    el("project-choice").value = project;
    el("empty-project").hidden = !!data.project;
    document.querySelector(".library").hidden = !data.projects.length;
    busy = data.task.status === "running";
    portable.update(data.task);
    library.update(data.task);
    handoffs.update(data.task);
    el("project-deliver").disabled = !project || busy;
    el("project-pause").hidden = !busy;
    el("project-scan").disabled = !project || busy;
    el("first-scan-button").disabled = busy;
    el("project-choice").disabled = busy;
    document
      .querySelectorAll("[data-dialog], #project-subtree button")
      .forEach((node) => (node.disabled = busy));
    el("project-detail").hidden = !data.project;
    let focusJob = "";
    if (busy) {
      message(
        data.task.observed
          ? "Working · at least " + plural(data.task.observed) + " examined."
          : "Working in the background. You can pause at a checkpoint.",
      );
      timer = setTimeout(refresh, 1000);
    } else if (data.task.id && data.task.id !== seenTask) {
      seenTask = data.task.id;
      const result = data.task.result;
      message(
        data.task.error ||
          (result?.status === "planned"
            ? "Plan ready. Review the included files before copying."
            : result?.status === "verified"
              ? "Verification complete. Review the job for details."
              : "Operation completed."),
        !!data.task.error,
      );
      if (
        result?.status === "planned" &&
        result.project === project &&
        ["recovery", "archives"].includes(activeView)
      ) {
        focusJob = result.id;
        el("job-filter").value = "";
        view("archives");
      }
      if (
        result?.kind === "rebuild" &&
        result.status === "planned" &&
        JSON.parse(result.policy).map_digest
      ) {
        choose(result.project);
        view("archives");
        return refresh();
      }
      if (result?.kind === "imported" && result.project !== project) {
        choose(result.project);
        view("archives");
        return refresh();
      }
    }
    if (!data.project) return;
    const changedProject = visibleProject !== project;
    if (changedProject) {
      visibleProject = project;
      el("project-plan").reset();
    }
    if (!el("project-settings").open) {
      el("project-edit-label").value = data.project.label;
      el("project-edit-root").value = data.project.root;
    }
    el("project-name").textContent = data.project.label;
    el("project-location").textContent = data.project.root;
    el("project-location").title = data.project.root;
    const observed = data.inventory.scan;
    const updated = currentScan !== (observed?.id || "") || changedProject;
    currentScan = observed?.id || "";
    latestChanges = data.changes;
    references = data.timeline.filter((row) => ["partial", "complete"].includes(row.status));
    const latest = references.find((row) => row.id === currentScan);
    ready =
      !!observed &&
      observed.status === "complete" &&
      !observed.scope &&
      latest?.root === data.project.root;
    const waitingForRecovery =
      !observed &&
      data.jobs.some((j) => j.kind === "rebuild" && j.target === data.project.root && !j.verified);
    el("project-scan").disabled ||= waitingForRecovery;
    el("first-scan-button").disabled ||= waitingForRecovery;
    const needsScan = waitingForRecovery
      ? "Review your recovery in Archives & restores. The new project will be ready to scan after copying."
      : !observed
        ? "Scan the project to prepare an archive."
        : observed.scope
          ? "Only " +
            observed.scope +
            " was refreshed. Other folders retain earlier observations. Run a full scan before archiving."
          : latest?.root !== data.project.root
            ? "The project folder changed. Run a new full scan."
            : observed.status !== "complete"
              ? "Some paths were skipped. Resolve the exceptions and scan again before archiving."
              : "";
    el("project-exceptions").hidden = !waitingForRecovery && (!observed || ready);
    el("project-exceptions").textContent = [
      needsScan,
      ...(observed?.coverage.messages || []).slice(0, 5),
    ].join(" ");
    el("project-snapshot").disabled = !observed || !!observed.scope;
    el("project-milestone").hidden = !observed;
    el("project-plan").hidden = !ready;
    el("archive-requirements").textContent = needsScan;
    el("planner").hidden = waitingForRecovery;
    el("project-plan-button").disabled = !ready || busy;
    el("start-archive").disabled = !ready || busy;
    el("scan-first").hidden = !!observed || waitingForRecovery;
    el("dashboard").hidden = !observed;
    if (updated) {
      if (!changedProject && (el("project-since").value || el("project-category").value)) {
        el("project-destination").value = "";
        message("Scan changed. Choose your archive scope and destination again.");
      }
      el("milestone-label").value = latest?.label || "";
      el("milestone-note").value = latest?.note || "";
      el("project-category").replaceChildren(
        new Option("All file types", ""),
        ...(observed?.groups || []).map((g) => new Option(`${g.type} (${g.files})`, g.type)),
      );
      changeOffset = 0;
    }
    const since = el("project-since");
    const prior = updated ? "" : since.value;
    since.replaceChildren(
      new Option("All current files", ""),
      ...references
        .filter(
          (row) =>
            row.id !== currentScan &&
            row.status === "complete" &&
            !row.scope &&
            row.root === latest?.root &&
            row.location &&
            row.location === latest?.location,
        )
        .map((row) => new Option("Changes since " + scanLabel(row), row.id)),
    );
    since.value = prior;
    if (since.selectedIndex < 0) since.selectedIndex = 0;
    scopeNote();
    if (observed) breakdown(observed, data.changes);
    renderTimeline(data);
    const to = el("change-to"),
      target = updated ? "" : to.value;
    to.replaceChildren(...references.slice(0, -1).map((row) => new Option(scanLabel(row), row.id)));
    if (target && references.some((row) => row.id === target)) to.value = target;
    updateBaselines(updated ? "" : el("change-from").value);
    if (activeView === "changes" && (updated || !busy)) compare();
    el("project-file-list").innerHTML = data.inventory.rows
      .map(
        (row) =>
          `<tr><td>${esc(row.path)}</td><td>${fmt(row.size)}</td><td>${esc(row.category)}</td></tr>`,
      )
      .join("");
    pageInfo("project", offset, data.inventory.total);
    const jobKey = JSON.stringify([project, currentScan, data.project.root, busy, data.jobs]);
    if (lastJobs !== jobKey) {
      lastJobs = jobKey;
      displayJobs(data.jobs);
    }
    recovery.update({ project, current: currentScan, ready, busy, scans: references });
    if (focusJob) {
      const job = el("job-" + focusJob);
      if (job) {
        job.open = true;
        job.querySelector("summary").focus();
        job.scrollIntoView({ block: "start" });
      }
    }
  }

  function renderTimeline(data) {
    el("project-timeline").innerHTML =
      data.timeline
        .map(
          (item) =>
            `<li><strong>${esc(item.label || "Scan")}</strong> · ${esc(item.status)} ${esc(item.scope)}
      <time>${esc(formatDate(item.created))}</time>${esc(item.note)}</li>`,
        )
        .join("") || "<li>No scans yet</li>";
    el("project-events").innerHTML =
      data.activity
        .map(
          (item) =>
            `<li><strong>${esc(item.action)}</strong> · ${esc(item.kind)} ${esc(item.job.slice(0, 8))}
      <time>${esc(formatDate(item.created))}</time>${esc(item.detail)}</li>`,
        )
        .join("") || "<li>No operations yet</li>";
  }
  function breakdown(scan, changes) {
    const colors = ["#275744", "#d18452", "#89ae82", "#7388b8", "#dbb963", "#ab88ac"];
    const groups = [...scan.groups].sort((a, b) => b.bytes - a.bytes);
    if (groups.length > colors.length) {
      const rest = groups.splice(colors.length - 1);
      groups.push({
        type: "Remaining types",
        bytes: rest.reduce((n, g) => n + g.bytes, 0),
        files: rest.reduce((n, g) => n + g.files, 0),
      });
    }
    let start = 0;
    el("type-chart").innerHTML =
      '<circle cx="70" cy="70" r="59" stroke="#e8ecdf"/>' +
      groups
        .map((g, i) => {
          const fraction = scan.bytes ? (g.bytes / scan.bytes) * 100 : 0;
          const arc = `<circle cx="70" cy="70" r="59" pathLength="100" stroke="${colors[i]}" stroke-dasharray="${fraction} 100" stroke-dashoffset="${-start}" />`;
          start += fraction;
          return arc;
        })
        .join("");
    el("type-key").innerHTML =
      groups
        .map(
          (g, i) =>
            `<li><svg width="11" height="11" aria-hidden="true"><circle cx="5.5" cy="5.5" r="5" fill="${colors[i]}"/></svg>
        <span>${esc(g.type)} <small>${g.files.toLocaleString()}</small></span><strong>${fmt(g.bytes)}</strong></li>`,
        )
        .join("") || "<li>No files</li>";
    el("project-bytes").textContent = fmt(scan.bytes);
    el("project-files").textContent = plural(scan.files);
    el("project-coverage").textContent = ready
      ? "Full scan"
      : scan.scope
        ? "Subfolder only"
        : "Review scan";
    el("project-coverage").classList.toggle("warn", !ready);
    el("project-observed").textContent = formatDate(scan.created);
    const previous = references.find((row) => row.id === changes.since);
    el("change-growth").hidden = !previous;
    el("change-growth").textContent = previous ? signed(changes.net_bytes) + " net" : "";
    el("change-range").textContent = previous
      ? changes.full_pair
        ? previous.label || formatDate(previous.created)
        : "Limited coverage"
      : "One scan saved";
    const box = el("change-highlights");
    box.replaceChildren();
    if (!previous) {
      box.textContent = "Run another scan after editing the project to compare file counts and sizes.";
      return;
    }
    kinds.forEach((kind, i) => {
      const row = document.createElement("button");
      row.className = "change-row";
      row.innerHTML = `<span class="symbol">${["+", "~", "−"][i]}</span>${names[i]}<strong>${changes.counts[kind].toLocaleString()}</strong><span aria-hidden="true">→</span>`;
      row.onclick = () => {
        el("change-to").value = currentScan;
        updateBaselines(changes.since);
        el("change-kind").value = kind;
        el("change-search").value = "";
        changeOffset = 0;
        view("changes");
      };
      box.append(row);
    });
  }
  function updateBaselines(value) {
    const end = references.findIndex((row) => row.id === el("change-to").value);
    const from = el("change-from");
    from.replaceChildren(...references.slice(end + 1).map((row) => new Option(scanLabel(row), row.id)));
    if (value && [...from.options].some((option) => option.value === value)) from.value = value;
  }
  async function compare() {
    const ticket = ++comparisonRequest;
    const since = el("change-from").value,
      until = el("change-to").value;
    const kind = el("change-kind").value,
      search = el("change-search").value;
    const note = el("project-change-note");
    el("comparison-inputs").hidden = !until;
    el("archive-changes").hidden = true;
    el("comparison-results").hidden = !until;
    if (!until) {
      note.textContent = "Complete two project scans to compare them.";
      return;
    }
    note.textContent = "Comparing saved scans…";
    el("project-changes").replaceChildren();
    el("change-prev").disabled = el("change-next").disabled = true;
    try {
      let data = latestChanges;
      if (changeOffset || search || kind || until !== currentScan || since !== data.since) {
        const params = new URLSearchParams({
          project,
          since,
          until,
          kind,
          search,
          offset: String(changeOffset),
        });
        const response = await apiFetch("/api/projects/changes?" + params);
        data = await response.json();
        if (!data.ok) throw Error(data.error);
      }
      if (ticket !== comparisonRequest) return;
      const count = data.counts.added + data.counts["metadata changed"];
      const eligible =
        ready && !busy && data.full_pair && until === currentScan && count > 0 && !search && !kind;
      el("archive-changes").hidden = !eligible;
      note.textContent =
        data.message +
        (eligible
          ? " Archive " +
            plural(count) +
            " (" +
            fmt(data.copy_bytes) +
            ") from the latest scan. Removed paths are never copied."
          : !data.full_pair
            ? ""
            : search || kind
              ? " Clear filters to plan a changes-only archive."
              : until !== currentScan
                ? " Only the latest scan can be archived."
                : "");
      el("change-total").textContent = !kind ? signed(data.net_bytes) + " net" : "";
      el("project-changes").innerHTML = data.rows
        .map(
          (row) =>
            `<tr><td>${esc(row.path)}</td><td>${names[kinds.indexOf(row.change)]}</td><td>${row.before_size === null ? "—" : fmt(row.before_size)}</td><td>${row.after_size === null ? "—" : fmt(row.after_size)}</td></tr>`,
        )
        .join("");
      pageInfo("change", changeOffset, data.total);
    } catch (error) {
      if (ticket === comparisonRequest) note.textContent = error.message;
    }
  }
  function scopeNote() {
    const partial = !!el("project-since").value;
    el("scope-warning").hidden = !partial;
    el("scope-warning").textContent = partial
      ? "Partial archive. Only added or metadata-changed files matching your filters will be copied. Keep your earlier archive. Removed paths and files with matching metadata are omitted."
      : "";
  }
  el("project-since").onchange = scopeNote;
  el("archive-changes").onclick = () => {
    el("project-since").value = el("change-from").value;
    if (!el("project-since").value)
      return message("Refresh the project and select the baseline again.", true);
    el("project-category").value = "";
    el("project-exclude").value = "";
    scopeNote();
    view("archives");
    el("project-destination").focus();
  };
  el("change-to").onchange = () => {
    updateBaselines();
    changeOffset = 0;
    compare();
  };
  el("change-from").onchange = el("change-kind").onchange = () => {
    changeOffset = 0;
    compare();
  };
  el("change-search").oninput = () => {
    comparisonRequest++;
    changeOffset = 0;
    el("archive-changes").hidden = true;
    clearTimeout(changeTimer);
    changeTimer = setTimeout(compare, 180);
  };
  el("change-prev").onclick = () => {
    changeOffset = Math.max(changeOffset - 100, 0);
    compare();
  };
  el("change-next").onclick = () => {
    changeOffset += 100;
    compare();
  };
  el("first-scan-button").onclick = () => el("project-scan").click();
  function filterJobs() {
    const kind = el("job-filter").value;
    let showing = 0;
    for (const node of el("project-jobs").children) {
      node.hidden =
        kind !== "" &&
        !(kind === "review"
          ? attention.includes(node.dataset.status)
          : ["restore", "rebuild"].includes(kind)
            ? node.dataset.kind === kind
            : node.dataset.status === kind);
      if (!node.hidden) showing++;
    }
    el("jobs-empty").hidden = showing > 0;
  }
  el("job-filter").onchange = filterJobs;
  function openJob(id) {
    const entry = el("job-" + id);
    if (!entry) return;
    el("job-filter").value = "";
    view("archives");
    entry.open = true;
    entry.querySelector("summary").focus();
    entry.scrollIntoView({ block: "start" });
  }
  function displayJobs(jobs) {
    const list = el("recent-list"),
      container = el("project-jobs");
    const open = new Set([...container.children].filter((node) => node.open).map((node) => node.id));
    const flagged = jobs.filter((job) => attention.includes(job.status)).length;
    const issues = el("attention-jobs");
    issues.hidden = !flagged;
    issues.textContent = flagged + (flagged === 1 ? " job needs attention" : " jobs need attention");
    issues.onclick = () => {
      el("job-filter").value = "review";
      view("archives");
      el("job-filter").focus();
    };
    list.replaceChildren();
    container.replaceChildren();
    if (!jobs.length)
      list.innerHTML =
        '<p class="meta">No copies yet. Prepare an archive to review the file list and storage needed before you copy.</p>';
    jobs.forEach((job, index) => {
      const tone = attention.includes(job.status) ? "warn" : job.verified ? "" : "neutral";
      const summary = `<span class="copy-type">${esc(jobLabel(job))} <small>${esc(job.id.slice(0, 8))}</small></span>
        <span>${plural(job.files)} · ${fmt(job.bytes)}</span><time>${esc(formatDate(job.created))}</time>
        <span class="chip ${tone}">${esc(job.status.replaceAll("_", " "))}</span>`;
      const entry = document.createElement("details");
      entry.className = "job-wrap";
      entry.dataset.kind = job.kind;
      entry.dataset.status = job.status;
      entry.id = "job-" + job.id;
      entry.innerHTML = `<summary class="copy-row">${summary}<span aria-hidden="true">⌄</span></summary>`;
      entry.ontoggle = () => {
        if (entry.open && !entry.querySelector("article")) entry.append(jobCard(job, busy));
      };
      entry.open = open.has(entry.id) || (index === 0 && job.status === "planned");
      container.append(entry);
      if (index >= 4) return;
      const button = document.createElement("button");
      button.className = "copy-row";
      button.innerHTML = summary + '<span aria-hidden="true">→</span>';
      button.onclick = () => openJob(job.id);
      list.append(button);
    });
    filterJobs();
  }
  function jobCard(job, busy) {
    const card = document.createElement("article");
    card.className = "project-job";
    const policy = JSON.parse(job.policy);
    const selected = new Set();
    const title = jobLabel(job);
    const date = (stamp) => new Date(stamp).toLocaleString();
    const scope = policy.partial_recovery
      ? "Incomplete milestone · excluded files listed below"
      : job.kind === "rebuild"
        ? policy.scan
          ? "All recorded files · " + formatDate(policy.observed) + " · scan " + policy.scan.slice(0, 8)
          : "Rebuild preparation"
        : policy.gaps_only
          ? "Partial archive · previously uncovered files only"
          : job.kind === "imported"
            ? policy.changes_only
              ? "Partial archive · changes only"
              : "Rechecked against a private manifest"
            : policy.since
              ? "Partial archive · changes since scan " + policy.since.slice(0, 8)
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
    if (job.kind === "rebuild" && policy.sources) {
      const panel = document.createElement("div");
      panel.className = "rebuild-sources";
      panel.innerHTML =
        "<h4>Selected archives</h4>" +
        Object.entries(policy.sources)
          .map(
            ([id, entry]) =>
              "<p><strong>" +
              esc(id.slice(0, 8)) +
              " · " +
              plural(entry.files) +
              " · " +
              fmt(entry.bytes) +
              "</strong><br>" +
              esc(entry.root) +
              "</p>",
          )
          .join("");
      if (policy.map_digest) {
        const note = document.createElement("p");
        note.className = "meta";
        note.textContent =
          "Recovery map · " +
          policy.map_digest.slice(0, 16) +
          " · " +
          policy.failed_copies +
          (policy.failed_copies === 1
            ? " failed copy check during planning"
            : " failed copy checks during planning");
        panel.append(note);
      }
      if (policy.skipped?.length) {
        const note = document.createElement("p");
        note.className = "notice";
        note.textContent =
          "Skipped unavailable or damaged archives " +
          policy.skipped.map((id) => id.slice(0, 8)).join(", ") +
          ". Matching copies were found elsewhere.";
        panel.append(note);
      }
      card.append(panel);
    }
    const review = document.createElement("details");
    review.innerHTML =
      '<summary>Review files and exclusions</summary><div class="project-table"><table><thead><tr><th>Restore</th><th>Relative path</th><th>Size</th><th>State</th></tr></thead><tbody></tbody></table></div><div class="project-toolbar"><button type="button" class="btn ghost">Previous files</button><span></span><button type="button" class="btn ghost">Next files</button></div>';
    const restoreAll = document.createElement("input");
    restoreAll.type = "checkbox";
    const prepare = document.createElement("button");
    prepare.type = "submit";
    prepare.className = "btn";
    function updateSelection() {
      prepare.disabled = busy || (!selected.size && !restoreAll.checked);
      prepare.textContent = restoreAll.checked ? "Prepare full restore" : "Prepare selected restore";
      selection.textContent = restoreAll.checked
        ? "All " + plural(job.files) + " selected for restore"
        : selected.size
          ? plural(selected.size) + " selected for restore"
          : "Select files above or explicitly choose all files.";
    }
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

    async function files() {
      const ticket = ++request;
      try {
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
            if (row.archive) {
              const origin = document.createElement("small");
              origin.textContent = "Archive " + row.archive.slice(0, 8);
              tr.children[1].append(document.createElement("br"), origin);
            }
            const check = document.createElement("input");
            check.type = "checkbox";
            check.checked = restoreAll.checked || selected.has(row.path);
            check.disabled = !job.verified || restoreAll.checked;
            check.setAttribute("aria-label", `Select ${row.path} for restore`);
            check.onchange = () => {
              check.checked ? selected.add(row.path) : selected.delete(row.path);
              updateSelection();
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
        if (ticket === request) message(error.message, true);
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
    if (job.verified)
      button("Export private manifest", () =>
        download(job.id, "manifest", "private-archive-manifest.json"),
      );
    const outdated =
      !job.approved &&
      job.status === "planned" &&
      (Date.parse(job.expires) < Date.now() ||
        (job.kind === "archive" &&
          (policy.scan !== currentScan || job.source !== el("project-location").textContent)));
    if (outdated) {
      const warning = document.createElement("p");
      warning.className = "notice";
      warning.textContent = "This plan expired or the project changed. Prepare a new plan.";
      card.append(warning);
    }
    if (
      !outdated &&
      job.kind !== "imported" &&
      !["planning", "planning_failed", "verified"].includes(job.status)
    ) {
      if (policy.protection) {
        button(
          "Open protection plan",
          () => {
            library.openPlan(policy.protection);
            mode("studio");
          },
          busy,
        );
      } else
        button(
          job.approved ? "Resume / recheck copy" : "Approve and copy",
          () => confirmPlan(job, policy),
          busy,
        );
    }
    if (job.approved) button("Verify destination", () => act({ action: "verify", job: job.id }), busy);
    button("Preview verification report", () => previewReport(job.id), busy);
    card.append(actions);
    if (job.verified) {
      const restore = document.createElement("form");
      restore.className = "restore-form";
      restore.innerHTML =
        '<label>Restore destination folder<input type="text" required placeholder="Existing folder for this restore"></label>';
      const location = restore.querySelector("input");
      const all = document.createElement("label");
      all.className = "all-label";
      all.append(restoreAll, "Restore all " + plural(job.files));
      restoreAll.onchange = () => {
        selected.clear();
        updateSelection();
        if (review.open) files();
      };
      const browse = document.createElement("button");
      browse.className = "btn ghost";
      browse.type = "button";
      browse.textContent = "Choose destination";
      browse.onclick = () => pickFolder(location);
      restore.append(browse, all, prepare, selection);
      updateSelection();
      restore.onsubmit = (event) => {
        event.preventDefault();
        if (!restoreAll.checked && !selected.size) return;
        act({
          action: "restore",
          job: job.id,
          destination: location.value,
          all_files: restoreAll.checked,
          paths: restoreAll.checked ? undefined : [...selected],
        });
      };
      card.append(restore);
    }
    return card;
  }
  function confirmPlan(job, policy) {
    const modal = el("approval");
    const restore = job.kind === "restore";
    const rebuild = job.kind === "rebuild";
    el("approval-title").textContent = job.approved
      ? "Resume this copy?"
      : rebuild
        ? "Rebuild " + plural(job.files) + "?"
        : restore
          ? "Restore " + plural(job.files) + "?"
          : "Archive " + plural(job.files) + "?";
    el("approval-scope").textContent = policy.partial_recovery
      ? "Partial recovery. " +
        plural(policy.excluded_files) +
        " excluded. Only the verified subset will be copied."
      : rebuild
        ? "Rebuild every recorded file from " +
          formatDate(policy.observed) +
          ". The original project stays untouched."
        : policy.gaps_only
          ? "Only previously uncovered files. This is a partial archive."
          : restore
            ? policy.paths
              ? "Only your selected files will be restored."
              : "Every included file in the source archive will be restored."
            : policy.since
              ? "Changes only. Keep your earlier backup. This copy is a partial archive."
              : "This creates a new archive folder for the files in your plan.";
    const fields = [
      ["Included", plural(job.files) + " · " + fmt(job.bytes)],
      ["Excluded", plural(policy.excluded_files || 0)],
      ...(rebuild
        ? Object.entries(policy.sources).map(([key, source]) => [
            "Archive " + key.slice(0, 8),
            source.root + " · " + plural(source.files),
          ])
        : [["Source", job.source]]),
      ["Destination", job.target],
    ];
    if (policy.categories?.length) fields.push(["File types", policy.categories.join(", ")]);
    if (policy.exclude?.length) fields.push(["Excluded patterns", policy.exclude.join("; ")]);
    el("approval-detail").innerHTML = fields
      .map(([k, v]) => "<dt>" + esc(k) + "</dt><dd>" + esc(v) + "</dd>")
      .join("");
    modal.querySelector("details").open = false;
    el("approval-digest").textContent = job.plan_digest;
    el("approval-back").onclick = () => modal.close();
    el("approval-start").textContent = job.approved
      ? "Resume copy"
      : rebuild
        ? "Start rebuild"
        : restore
          ? "Start restore"
          : "Start copy";
    el("approval-start").onclick = () => {
      modal.close();
      act({ action: "run", job: job.id, approve: true, plan_digest: job.plan_digest });
    };
    modal.showModal();
  }

  let reportRequest = 0;
  function previewReport(job) {
    const modal = el("report-preview"),
      label = el("report-label"),
      save = el("report-download");
    label.checked = false;
    async function render() {
      const ticket = ++reportRequest;
      save.disabled = true;
      const params = new URLSearchParams({ job, label: label.checked ? "1" : "0" });
      const response = await apiFetch("/api/projects/report-preview?" + params);
      const data = await response.json();
      if (ticket !== reportRequest || !modal.open) return;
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
      message((await response.json()).error, true);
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
    el(button).onclick = () => pickFolder(el(input));
  }
  async function pickFolder(input, file = false) {
    const response = await apiFetch("/api/pick", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ file }),
    }).then((r) => r.json());
    if (response.ok) input.value = response.path;
    else if (response.error) {
      const modal = input.closest("dialog");
      if (input.closest("#handoff-area")) throw Error(response.error);
      if (modal) modal.querySelector("[role=alert]").textContent = response.error;
      else message(response.error, true);
    }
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
  el("project-plan").onsubmit = (event) => {
    event.preventDefault();
    act({
      action: "plan",
      since: el("project-since").value || undefined,
      scan: currentScan,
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
    choose(el("project-choice").value);
    message("");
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
    clearTimeout(searchTimer);
    searchTimer = setTimeout(refresh, 180);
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
