"use strict";

function createProtectionPlanner({
  get,
  call,
  endpoint,
  pickFolder,
  saveResponse,
  formatDate,
  plural,
  refresh,
  isSample,
  isBusy,
  reload,
}) {
  const $ = (name) => document.getElementById("pr-" + name);
  const goals = {
    gaps: "Fill archive gaps",
    loss: "Outage protection",
    separate: "Copy to another volume",
  };
  const descriptions = {
    gaps: "Copy only files with no matching archive, including edits that changed since the last archive.",
    loss: "Copy files that would lose their last recorded match. Existing gaps are a separate goal.",
    separate:
      "Copy files without a match away from their original volume. Choose a different destination volume.",
  };
  const num = (n) => n.toLocaleString();
  const sum = (rows, key) => rows.reduce((n, r) => n + (r[key] || 0), 0);
  const short = (path) => path.split(/[\\/]/).filter(Boolean).pop() || path;
  const count = (n) => num(n) + (n === 1 ? " project" : " projects");
  let dataset,
    preview,
    plan,
    current = "",
    selected = null,
    omitted = new Set(),
    sequence = 0,
    pageSequence = 0,
    historySequence = 0;
  let ticket = "",
    operation = "",
    sending = false,
    offset = 0,
    timer,
    pathTimer;
  function notify(text = "") {
    $("notice").textContent = text;
    $("notice").hidden = !text;
  }
  function reset(id = "") {
    current = id;
    ++sequence;
    ++pageSequence;
    ++historySequence;
    clearTimeout(pathTimer);
    clearTimeout(timer);
    preview = plan = dataset = null;
    omitted.clear();
    selected = null;
    $("path").value = $("budget").value = "";
    $("goal").value = "gaps";
    notify();
  }
  function create(without = "") {
    reset();
    if (without) {
      $("goal").value = "loss";
      omitted = new Set(without.split(","));
    }
  }
  function options() {
    return {
      goal: $("goal").value,
      without: $("goal").value === "loss" ? [...omitted].sort().join(",") : "",
      destination: isSample() ? "" : $("path").value.trim(),
      sample: isSample(),
    };
  }
  const displayPath = (path) => (isSample() ? short(path) : path);
  const candidates = () => preview?.projects.filter((p) => !p.reason && p.files) || [];
  const chosen = () => candidates().filter((p) => selected?.has(p.id));
  function budget() {
    if ($("budget").validity.badInput) return NaN;
    if (!$("budget").value) return null;
    const value = Math.floor($("budget").valueAsNumber * 1048576);
    return Number.isSafeInteger(value) && value >= 0 ? value : NaN;
  }
  function limit() {
    return Math.min(budget() ?? Infinity, preview?.target?.free ?? Infinity);
  }
  function controls() {
    const busy = sending || isBusy();
    $("prepare").disabled =
      busy || !preview?.target || !chosen().length || !(sum(chosen(), "bytes") <= limit());
    $("fit").disabled = !preview || !Number.isFinite(limit()) || busy;
    $("approve").disabled = $("start").disabled =
      busy || !plan || ["complete", "running"].includes(plan.status);
    $("new").disabled = busy;
    $("all").disabled = !candidates().length || busy;
  }
  function summary() {
    if (!preview) return controls();
    const rows = chosen(),
      goal = preview.goal;
    const copies = sum(rows, "files"),
      bytes = sum(rows, "bytes");
    const projects = preview.projects;
    const base = sum(projects, "baseline"),
      total = sum(projects, "total");
    const pct = (n) => (total ? Math.min(100, (100 * n) / total) : 0);
    $("caption").textContent =
      goal === "loss"
        ? "Projected matches during outage"
        : goal === "separate"
          ? "Matches away from source volume"
          : "Projected archive matches";
    $("score").textContent = num(base + copies) + " of " + plural(total);
    $("meter").innerHTML =
      '<rect width="100" height="4" fill="#49695b"/><rect width="' +
      pct(base) +
      '" height="4" fill="#a9cbbd"/><rect x="' +
      pct(base) +
      '" width="' +
      pct(copies) +
      '" height="4" fill="#ffcb82"/>';
    $("legend").innerHTML =
      "<span>" +
      num(base) +
      " existing</span><span>+" +
      num(copies) +
      " planned</span><span>" +
      num(total - base - copies) +
      " remaining</span>";
    $("selection").textContent = fmt(bytes) + " · " + plural(copies) + " · " + count(rows.length);
    $("all").textContent =
      rows.length === candidates().length && rows.length ? "Clear selection" : "Select all";
    const over = bytes > limit();
    $("capacity").textContent = Number.isNaN(limit())
      ? "Enter a valid limit."
      : over
        ? fmt(bytes - limit()) + " over the limit or available space."
        : Number.isFinite(limit())
          ? isSample() && budget() === null
            ? "Using the temporary sample vault."
            : fmt(limit() - bytes) + " remaining before filesystem overhead."
          : "Choose a folder to check its available space.";
    $("capacity").classList.toggle("pr-error", over || Number.isNaN(limit()));
    $("caution").hidden = !rows.some((p) => p.same_volume);
    $("caution").textContent =
      "This destination shares a source volume. A volume failure could affect both copies.";
    controls();
  }
  function rows() {
    $("rows").replaceChildren();
    for (const p of preview.projects) {
      const available = !p.reason && p.files > 0;
      const row = document.createElement(available ? "label" : "div");
      row.className = "pr-row" + (available ? "" : " pr-muted");
      const input = document.createElement("input");
      input.type = "checkbox";
      input.checked = available && selected.has(p.id);
      input.disabled = !available;
      input.onchange = () => {
        if (input.checked) selected.add(p.id);
        else selected.delete(p.id);
        summary();
      };
      const reason =
        p.reason ||
        (available
          ? plural(p.files) + " to copy"
          : p.conflicts
            ? "Review conflicts"
            : preview.goal === "loss"
              ? "No new losses"
              : "No copies needed");
      row.innerHTML =
        '<i class="lib-folder" aria-hidden="true"></i><span><b>' +
        esc(p.label) +
        "</b><small>" +
        esc(reason) +
        "</small></span><span>" +
        (available ? fmt(p.bytes) : "—") +
        "</span>";
      row.prepend(input);
      $("rows").append(row);
    }
    const conflicts = sum(preview.projects, "conflicts");
    $("skipped").textContent =
      (conflicts ? plural(conflicts) + " with conflicting checksums excluded. " : "") +
      "Uses the latest full scans. Incomplete projects stay outside this calculation.";
    summary();
  }
  function locations() {
    const groups = new Map();
    const list = $("locations");
    list.replaceChildren();
    const add = (value, text, title) => {
      const label = document.createElement("label");
      label.title = title;
      const box = document.createElement("input");
      box.type = "checkbox";
      box.checked = omitted.has(value);
      box.onchange = () => {
        if (box.checked) omitted.add(value);
        else omitted.delete(value);
        selected = null;
        estimate();
      };
      label.append(box, document.createTextNode(text));
      list.append(label);
    };
    for (const loc of dataset.locations) {
      const name = short(loc.folder);
      add(loc.id, name, loc.folder);
      if (!groups.has(loc.volume)) groups.set(loc.volume, []);
      groups.get(loc.volume).push(name);
    }
    for (const [id, names] of groups)
      add(
        id,
        (groups.size === 1 ? "Entire volume" : "Volume · " + id.slice(-6)) + " · " + names.join(", "),
        names.join(", "),
      );
    if (!list.childElementCount) list.textContent = "Create a verified archive first.";
  }
  function clearPreview() {
    preview = null;
    $("rows").replaceChildren();
    $("score").textContent = "—";
    for (const name of ["meter", "legend", "selection", "skipped", "capacity"])
      $(name).replaceChildren();
    $("caution").hidden = true;
    controls();
  }
  async function estimate() {
    clearTimeout(pathTimer);
    const token = ++sequence;
    const params = options();
    clearPreview();
    $("outage").hidden = params.goal !== "loss";
    $("explain").textContent = descriptions[params.goal];
    if (params.goal === "loss" && !params.without) {
      notify("Choose the locations to simulate losing.");
      return;
    }
    notify("");
    $("rows").textContent = "Calculating from saved records…";
    try {
      const result = await call({ ...params, action: "protection-preview" });
      if (sequence !== token) return;
      preview = result;
      if (selected === null) selected = new Set(candidates().map((p) => p.id));
      rows();
    } catch (error) {
      if (sequence !== token) return;
      $("rows").textContent = "";
      notify(error.message);
    }
  }
  async function history() {
    const token = ++historySequence;
    const list = $("history");
    list.replaceChildren();
    try {
      const result = await get("protection");
      if (token !== historySequence) return;
      if (!result.plans.length)
        list.textContent = "Prepared plans will appear here. You can leave and resume later.";
      for (const item of result.plans) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "lib-row";
        btn.innerHTML =
          "<span><b>" +
          esc(goals[item.goal]) +
          "</b><small>" +
          esc(formatDate(item.created)) +
          " · " +
          item.id.slice(0, 8) +
          "</small></span><span>" +
          plural(item.files) +
          " · " +
          fmt(item.bytes) +
          "</span><span class='chip " +
          (item.status === "complete" ? "" : "neutral") +
          "'>" +
          esc(item.status) +
          "</span><span aria-hidden='true'>→</span>";
        btn.onclick = () => {
          current = item.id;
          show(dataset);
          $("title").scrollIntoView({ block: "center" });
        };
        list.append(btn);
      }
    } catch (error) {
      if (token === historySequence) list.textContent = error.message;
    }
  }
  async function files() {
    clearTimeout(timer);
    const token = ++pageSequence;
    const item = plan.jobs.find((j) => j.id === $("job").value);
    $("folder").textContent = displayPath(item.source) + " → " + displayPath(item.target);
    $("files").textContent = "Reading plan…";
    $("prev").disabled = $("next").disabled = true;
    try {
      const result = await get("protection", {
        run: current,
        job: item.id,
        excluded: $("filter").value,
        offset: String(offset),
        search: $("text").value,
      });
      if (token !== pageSequence) return;
      $("files").innerHTML =
        result.rows
          .map(
            (row) =>
              "<div><span>" +
              esc(row.path) +
              "</span><small>" +
              esc(row.reason || fmt(row.size) + " · " + row.state) +
              "</small></div>",
          )
          .join("") || "No matching paths.";
      $("page").textContent = result.total
        ? offset + 1 + "–" + (offset + result.rows.length) + " of " + num(result.total)
        : "No results";
      $("prev").disabled = !offset;
      $("next").disabled = offset + result.rows.length >= result.total;
    } catch (error) {
      if (token === pageSequence) $("files").textContent = error.message;
    }
  }
  async function review() {
    const token = ++sequence;
    ++pageSequence;
    clearTimeout(pathTimer);
    plan = null;
    $("review").hidden = true;
    controls();
    try {
      const result = await get("protection", { run: current });
      if (token !== sequence) return;
      plan = result;
      const done = plan.status === "complete";
      $("review").hidden = false;
      $("title").textContent = done ? "Protection results" : "Review protection plan";
      $("scope").textContent =
        goals[plan.goal] +
        " · " +
        count(plan.jobs.length) +
        (plan.excluded.length
          ? " · Simulated loss of " +
            plan.excluded.map((l) => (l.folder ? displayPath(l.folder) : l.volume)).join(", ")
          : "");
      $("job").replaceChildren(
        ...plan.jobs.map((j) => new Option(j.label + " · " + plural(j.files), j.id)),
      );
      $("status").textContent = "Plan " + plan.id.slice(0, 8) + " · " + plan.status;
      $("total").textContent = plural(plan.files) + " · " + fmt(plan.bytes);
      $("count").textContent = plural(plan.verified_files) + " in currently verified archives";
      $("target").textContent = displayPath(plan.target.destination);
      const comparison =
        plan.goal === "loss"
          ? "During the outage"
          : plan.goal === "separate"
            ? "Off the source volume"
            : "Across full inventories";
      $("impact").textContent =
        plan.current === null
          ? "The inventory or locations changed. Refresh Studio to see current coverage."
          : comparison +
            " · " +
            num(plan.before) +
            " before → " +
            num(done ? plan.current : plan.before + plan.files) +
            (done ? " now" : " projected") +
            " of " +
            plural(plan.total);
      $("jobs").replaceChildren();
      for (const job of plan.jobs) {
        const button = document.createElement("button");
        button.type = "button";
        button.innerHTML =
          "<span>" +
          esc(job.label) +
          "</span><small>" +
          esc(job.status) +
          " · " +
          fmt(job.bytes) +
          "</small>";
        button.onclick = () => {
          $("job").value = job.id;
          changeJob();
          $("job").focus();
        };
        $("jobs").append(button);
      }
      const warning = [
        plan.error,
        plan.conflicts ? plural(plan.conflicts) + " with conflicting checksums excluded." : "",
        plan.same_volume ? "Destination shares a source volume." : "",
        done && plan.verified_files !== plan.files
          ? "Some archives no longer have a successful verification. Check them in Projects."
          : "",
      ]
        .filter(Boolean)
        .join(" ");
      $("warning").hidden = !warning;
      $("warning").textContent = warning;
      $("proof").textContent =
        "Plan digest · " +
        plan.digest +
        (!done ? " · Unapproved archives expire " + formatDate(plan.jobs[0].expires) : "");
      $("approve").hidden = done;
      $("approve").textContent = plan.status === "planned" ? "Review and copy" : "Review and resume";
      controls();
      changeJob();
    } catch (error) {
      if (token === sequence) notify(error.message);
    }
  }
  function changeJob() {
    offset = 0;
    $("text").value = $("filter").value = "";
    files();
  }
  function show(data) {
    dataset = data;
    notify();
    history();
    $("new").hidden = !current;
    $("build").hidden = !!current;
    $("review").hidden = true;
    if (current) return review();
    $("title").textContent = "Protection planner";
    $("sample").hidden = !isSample();
    $("destination").hidden = isSample();
    locations();
    estimate();
  }
  async function submit(body) {
    if (sending || isBusy()) return;
    sending = true;
    notify();
    controls();
    try {
      const response = await call(body);
      ticket = response.task.id;
      operation = body.action;
      await refresh();
    } catch (error) {
      notify(error.message);
    } finally {
      sending = false;
      controls();
    }
  }
  $("prepare").onclick = () =>
    submit({
      ...options(),
      action: "protection-plan",
      projects: chosen().map((p) => p.id),
      budget: budget(),
    });
  $("approve").onclick = () => {
    const pending = plan.jobs.filter((j) => !j.verified);
    $("confirm-title").textContent =
      plan.status === "planned" ? "Copy and verify?" : "Resume this plan?";
    $("confirm-text").textContent =
      count(pending.length) +
      " remaining · up to " +
      plural(sum(pending, "files")) +
      " · " +
      fmt(sum(pending, "bytes")) +
      ". " +
      ($("warning").hidden ? "" : $("warning").textContent);
    $("confirm-path").textContent = displayPath(plan.target.destination);
    $("confirm").showModal();
  };
  $("start").onclick = () => {
    $("confirm").close();
    submit({
      action: "protection-run",
      sample: isSample(),
      run: plan.id,
      plan_digest: plan.digest,
      approve: true,
    });
  };
  $("receipt").onclick = async () => {
    try {
      await saveResponse(
        await apiFetch(endpoint("protection-report", { run: current })),
        "protection-summary.html",
      );
    } catch (error) {
      notify(error.message);
    }
  };
  $("new").onclick = () => {
    const data = dataset;
    create();
    show(data);
  };
  $("job").onchange = changeJob;
  $("filter").onchange = () => {
    offset = 0;
    files();
  };
  $("text").oninput = () => {
    offset = 0;
    ++pageSequence;
    clearTimeout(timer);
    timer = setTimeout(files, 160);
  };
  $("prev").onclick = () => {
    offset = Math.max(0, offset - 100);
    files();
  };
  $("next").onclick = () => {
    offset += 100;
    files();
  };
  $("goal").onchange = () => {
    selected = null;
    estimate();
  };
  $("budget").oninput = summary;
  $("all").onclick = () => {
    selected =
      chosen().length === candidates().length ? new Set() : new Set(candidates().map((p) => p.id));
    rows();
  };
  $("fit").onclick = () => {
    let remaining = limit();
    selected.clear();
    for (const project of candidates().sort((a, b) => a.bytes - b.bytes)) {
      if (project.bytes <= remaining) {
        selected.add(project.id);
        remaining -= project.bytes;
      }
    }
    rows();
  };
  $("path").oninput = () => {
    ++sequence;
    clearTimeout(pathTimer);
    clearPreview();
    pathTimer = setTimeout(estimate, 350);
  };
  $("browse").onclick = async () => {
    try {
      await pickFolder($("path"));
      estimate();
    } catch (error) {
      notify(error.message);
    }
  };
  return {
    show,
    create,
    reset,
    controls,
    progress(task) {
      if (ticket !== task.id) return "";
      const prepare = operation === "protection-plan";
      return (
        (prepare ? "Preparing protection plan" : "Copying and verifying") +
        (task.observed ? " · " + plural(task.observed) + (prepare ? " reviewed" : " verified") : "")
      );
    },
    update(task) {
      if (!ticket || task.status === "running") return;
      const done = task.id === ticket;
      ticket = "";
      if (done && task.result?.kind === "protection") current = task.result.id;
      const message = done ? task.error : "";
      reload().then(() => {
        if (message) notify(message);
        if ($("title").getClientRects().length) $("title").scrollIntoView({ block: "nearest" });
      });
    },
  };
}
