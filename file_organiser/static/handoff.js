"use strict";

// Compare only outgoing names and bytes. Sharing the same source path doesn't mean
// the recipient saw the same file. Omitted rows are never added to a new plan.
function compareHandoffs(current, previous) {
  const old = new Map(previous.map((row) => [row.path, row]));
  const counts = { Added: 0, Changed: 0, Unchanged: 0, Omitted: 0 };
  const included = current.map((row) => {
    const earlier = old.get(row.path);
    const change = !earlier
      ? "Added"
      : earlier.sha256 === row.sha256 && earlier.size === row.size
        ? "Unchanged"
        : "Changed";
    old.delete(row.path);
    counts[change]++;
    return { ...row, change };
  });
  const omitted = [...old.values()].map((row) => ({ ...row, change: "Omitted" }));
  counts.Omitted = omitted.length;
  return { included, omitted, counts };
}
if (typeof module !== "undefined") module.exports = { compareHandoffs };

function createHandoffWorkspace({ el, call, refresh, pickFolder, plural, formatDate, openProject }) {
  const get = (name) => el("ho-" + name);
  const tabs = [...get("tabs").querySelectorAll("button")];
  const chosen = new Map();
  let sample = false,
    projects = [],
    source,
    plan,
    pending,
    busy = false;
  let selectedOnly = false,
    page,
    timer,
    section = "compose";
  let listingVersion = 0,
    requestVersion = 0;

  function fail(error) {
    get("error").textContent = error.message || "Reconnect to File Organiser and try again.";
    get("error").hidden = false;
    if (!el("handoff-area").hidden) get("error").focus();
  }
  async function read(query = {}) {
    const params = new URLSearchParams({ ...query, sample: sample ? "1" : "0" });
    const data = await apiFetch("/api/projects/handoffs?" + params).then((r) => r.json());
    if (!data.ok) throw Error(data.error);
    return data;
  }
  const inbox = createReviewInbox({
    get,
    read,
    fail,
    formatDate,
    openDetail,
    post: (body) => call({ ...body, sample }),
    revise: (response) => reuse({ id: response.run, title: response.title }, response),
  });
  function switchTo(name) {
    if (name === "replies") inbox.refresh();
    get("error").hidden = true;
    section = name;
    for (const tab of tabs) {
      tab.setAttribute("aria-pressed", String(tab.dataset.hoTab === name));
      get(tab.dataset.hoTab).hidden = tab.dataset.hoTab !== name;
      if (tab.dataset.hoTab === "detail") tab.hidden = !plan;
    }
  }
  function summaries(rows) {
    const events = get("events");
    events.replaceChildren();
    if (!rows.length) {
      events.textContent = "Prepare your first handoff in Compose.";
      return;
    }
    for (const row of rows) {
      const item = document.createElement("button");
      item.className = "ho-event";
      const label = projects.find((p) => p.id === row.project)?.label || "Previous project";
      item.innerHTML =
        "<span><strong>" +
        esc(row.title) +
        "</strong><small>" +
        esc(label) +
        " · " +
        esc(formatDate(row.created)) +
        "</small></span><span>" +
        plural(row.files) +
        " · " +
        fmt(row.bytes) +
        "</span><b>" +
        esc(row.status) +
        " →</b>";
      item.onclick = () => openDetail(row.id);
      events.append(item);
    }
  }
  async function load(preferred = "", startOver = false) {
    const version = ++requestVersion;
    get("error").hidden = true;
    try {
      const data = await read();
      if (version !== requestVersion) return;
      projects = data.projects;
      summaries(data.history);
      get("empty").hidden = !!projects.length;
      get("builder").hidden = !projects.length;
      get("project").replaceChildren(...projects.map((p) => new Option(p.label, p.id)));
      const next =
        projects.find((p) => p.id === (preferred || source?.id)) ||
        projects.find((p) => !p.reason) ||
        projects[0];
      const changed =
        source?.id !== next?.id || source?.scan !== next?.scan || source?.reason !== next?.reason;
      if (startOver || changed) {
        const lost = !startOver && chosen.size > 0;
        await reset(next);
        if (version !== requestVersion) return;
        if (lost) fail(Error("Project or scan changed. Please select the files again."));
      } else if (next) get("project").value = next.id;
      if (section === "detail" && plan && !pending) openDetail(plan.id);
      return true;
    } catch (error) {
      if (version === requestVersion) fail(error);
    }
  }
  function reset(next) {
    source = next;
    ++listingVersion;
    clearTimeout(timer);
    chosen.clear();
    page = undefined;
    get("caution").textContent =
      "Bulk selection skips flagged names. Check the file contents yourself.";
    selectedOnly = false;
    get("form").reset();
    get("dest-field").hidden = sample;
    get("dest").required = !sample;
    get("search").value = "";
    get("folder").replaceChildren(new Option("All folders", ""));
    get("type").replaceChildren(new Option("All types", ""));
    get("rows").replaceChildren();
    get("total").textContent = "";
    get("project").value = next?.id || "";
    get("scan").textContent = next?.observed ? "Scanned " + formatDate(next.observed) : "";
    get("catalogue").hidden = !!next?.reason;
    get("stale").hidden = !next?.reason;
    get("stale").querySelector("p").textContent =
      (next?.reason || "") + ". A new full project scan is required.";
    get("scan-link").hidden = sample;
    if (next && sample) {
      get("title").value = next.label + " · Final selection";
      get("sender").value = "Coastline Studio";
      get("message").value =
        "Here are the final files for your review. Please check the folder after downloading.";
    }
    preview();
    if (next && !next.reason) return list(0);
  }
  function filters() {
    return {
      project: source.id,
      scan: source.scan,
      search: get("search").value.trim(),
      folder: get("folder").value,
      category: get("type").value,
    };
  }
  async function list(offset, bulk = false) {
    clearTimeout(timer);
    const revision = ++listingVersion;
    try {
      if (selectedOnly) {
        const all = [...chosen.values()];
        page = { rows: all.slice(offset, offset + 50), total: all.length, offset };
      } else {
        const data = await read({ ...filters(), offset, bulk: bulk ? "1" : "0" });
        if (revision !== listingVersion) return;
        if (bulk) {
          const additions = data.rows.filter((r) => !chosen.has(r.path));
          if (additions.length + chosen.size > 5000) throw Error("Select at most 5,000 files.");
          additions.forEach((r) => chosen.set(r.path, r));
          const skipped = data.total - data.rows.length;
          get("caution").textContent =
            plural(additions.length) +
            " added. " +
            "Skipped " +
            skipped +
            " flagged or unavailable. Review file contents before sharing.";
          // A new query may have been typed while a page was loading.
          return list(0);
        }
        page = data;
        if (data.folders) {
          const options = (items) =>
            items.map(
              (r) =>
                new Option((r.name === "." ? "Project root" : r.name) + " (" + r.files + ")", r.name),
            );
          get("folder").replaceChildren(new Option("All folders", ""), ...options(data.folders));
          get("type").replaceChildren(new Option("All types", ""), ...options(data.categories));
        }
      }
      renderPage();
    } catch (error) {
      if (revision === listingVersion) fail(error);
    }
  }
  function renderPage() {
    const { rows, total, offset } = page;
    const container = get("rows");
    container.replaceChildren();
    if (!rows.length)
      container.textContent = selectedOnly ? "No files selected." : "No files match this search.";
    for (const row of rows) {
      const label = document.createElement("label");
      label.className = "ho-row";
      const parts = row.path.split("/");
      const name = parts.pop();
      const ext = name.includes(".") ? name.split(".").pop().slice(0, 5) : "file";
      const warning = row.blocked || row.warning;
      label.innerHTML =
        '<input type="checkbox"><span class="ho-ext">' +
        esc(ext) +
        "</span><span><strong>" +
        esc(name) +
        "</strong><small>" +
        esc(parts.join("/") || "Project root") +
        "</small>" +
        (warning ? '<small class="ho-flag">' + esc(warning) + "</small>" : "") +
        '</span><span class="meta">' +
        fmt(row.size) +
        "</span>";
      const check = label.querySelector("input");
      check.checked = chosen.has(row.path);
      check.disabled = !!row.blocked;
      check.onchange = () => {
        if (check.checked && chosen.size >= 5000) {
          check.checked = false;
          fail(Error("Select at most 5,000 files."));
          return;
        }
        if (check.checked) chosen.set(row.path, row);
        else chosen.delete(row.path);
        if (selectedOnly) list(offset && offset >= chosen.size ? offset - 50 : offset);
        preview();
      };
      container.append(label);
    }
    get("total").textContent = total
      ? offset + 1 + "–" + (offset + rows.length) + " of " + plural(total)
      : "0 files";
    get("prev").hidden = get("next").hidden = total <= 50;
    get("prev").disabled = !offset;
    get("next").disabled = offset + rows.length >= total;
    preview();
  }
  function preview() {
    const rows = [...chosen.values()];
    get("preview").textContent = get("title").value.trim() || "Your delivery";
    get("from").textContent = get("sender").value.trim();
    get("stat").textContent =
      plural(rows.length) +
      " · " +
      fmt(rows.reduce((sum, r) => sum + r.size, 0)) +
      "  /  Offline receipt";
    get("layout-hint").textContent =
      get("layout").value === "folders"
        ? "Recipients see the folder names in each selected path."
        : "Original folder names are omitted. Duplicate output names will stop the plan.";
    const warnings = rows.filter((r) => r.warning).length;
    get("alert").hidden = !warnings;
    get("alert").textContent = plural(warnings) + " flagged for review. Check that you can share them.";
    get("clear").disabled = !rows.length;
    get("selected").textContent = "Selected (" + rows.length + ")";
    get("selected").setAttribute("aria-pressed", String(selectedOnly));
    get("bulk").hidden = selectedOnly;
    get("bulk").disabled = !page?.total;
    for (const name of ["search", "folder", "type"])
      get(name).disabled = selectedOnly || !!source?.reason;
    get("plan").disabled = !rows.length || busy || !!pending;
  }
  get("project").onchange = () => reset(projects.find((p) => p.id === get("project").value));
  get("scan-link").onclick = () => openProject(source.id);
  get("search").oninput = () => {
    ++listingVersion;
    clearTimeout(timer);
    timer = setTimeout(() => list(0), 150);
  };
  get("folder").onchange = get("type").onchange = () => list(0);
  get("prev").onclick = () => list(page.offset - 50);
  get("next").onclick = () => list(page.offset + 50);
  get("bulk").onclick = () => list(0, true);
  get("clear").onclick = () => {
    chosen.clear();
    selectedOnly = false;
    list(0);
    preview();
  };
  get("selected").onclick = () => {
    selectedOnly = !selectedOnly;
    list(0);
    preview();
  };
  get("form").oninput = preview;
  get("form").onsubmit = (e) => {
    e.preventDefault();
    start("plan", {
      project: source.id,
      scan: source.scan,
      paths: [...chosen.keys()],
      title: get("title").value,
      sender: get("sender").value,
      message: get("message").value,
      layout: get("layout").value,
      destination: sample ? "" : get("dest").value,
    });
  };

  async function reuse(data, response) {
    const version = ++requestVersion;
    try {
      const [fresh, delivery] = await Promise.all([
        read({ repeat: data.id, response: response?.id || "" }),
        response ? read({ id: data.id }) : data,
      ]);
      if (version !== requestVersion) return;
      get("repeat-title").textContent = response
        ? "Prepare requested changes?"
        : "Reuse this selection?";
      get("repeat-summary").textContent =
        (response ? "Requested by " + response.reviewer + ". " : "") +
        plural(fresh.rows.length) +
        " still available for selection. This replaces your draft with current versions of those files. Review them again before copying.";
      get("repeat-excluded").hidden = !fresh.skipped.length;
      get("repeat-count").textContent = plural(fresh.skipped.length) + " left out";
      get("repeat-list").innerHTML = fresh.skipped
        .map((r) => "<li>" + esc(r.path) + " · " + esc(r.reason) + "</li>")
        .join("");
      get("repeat-start").disabled = !fresh.rows.length;
      get("repeat-start").onclick = async () => {
        get("repeat").close();
        plan = null;
        switchTo("compose");
        if (!(await load(fresh.project, true))) return;
        if (source?.id !== fresh.project || source.scan !== fresh.scan || source.reason) {
          fail(Error("Project or scan changed. Reopen the handoff and check the latest inventory."));
          return;
        }
        fresh.rows.forEach((row) => chosen.set(row.path, row));
        get("layout").value = delivery.layout;
        selectedOnly = true;
        list(0);
        get("caution").textContent =
          (response ? "Changes requested by " + response.reviewer + " for " : "Selection from ") +
          data.title +
          ". These are current versions. Review their contents before sharing.";
        get("tabs").scrollIntoView({ block: "nearest" });
      };
      get("repeat").showModal();
    } catch (error) {
      if (version === requestVersion) fail(error);
    }
  }

  async function openDetail(id, archive) {
    const version = ++requestVersion;
    try {
      const data = await read({ id });
      if (version !== requestVersion) return;
      plan = data;
      const complete = plan.status === "complete";
      const warnings = plan.entries.filter((e) => e.warning).length;
      const expired = Date.parse(plan.expires) <= Date.now();
      const label = complete
        ? "Package ready"
        : expired
          ? "Approval expired"
          : plan.status === "planned"
            ? "Review before copying"
            : plan.status;
      const detail = get("detail");
      detail.innerHTML =
        '<div class="ho-grid"><section class="sheet-card"><div class="ho-line"><h2>Recipient files</h2><span class="meta">' +
        plural(plan.files) +
        " · " +
        fmt(plan.bytes) +
        "</span></div>" +
        '<p class="meta">Bold names appear under Files. Source paths below them are private to this view.</p>' +
        '<div class="ho-compare"><select id="ho-baseline" aria-label="Compare with a previous handoff"><option value="">Compare with a previous handoff</option></select><select id="ho-change" aria-label="Show changes" hidden></select></div><p class="meta" id="ho-diff-note" role="status"></p>' +
        '<input type="search" id="ho-find" placeholder="Find by outgoing or original path" aria-label="Find in package"><div id="ho-paths"></div><button class="quiet" id="ho-more">Show more</button></section>' +
        '<section class="sheet-card ho-summary"><div class="ho-ticket"><p class="eyebrow">' +
        esc(label) +
        "</p><h2>" +
        esc(plan.title) +
        "</h2><p>" +
        esc(plan.sender) +
        "</p></div>" +
        '<div class="ho-fields"><p class="ho-message">' +
        esc(plan.message) +
        "</p><p><strong>Package folder</strong><small>" +
        esc(plan.target) +
        "</small></p>" +
        (warnings
          ? '<p class="ho-flag">' +
            plural(warnings) +
            " flagged by name. Check their contents before sharing.</p>"
          : "") +
        (plan.error ? '<p class="ho-flag">' + esc(plan.error) + "</p>" : "") +
        (complete
          ? '<div class="studio-actions"><button class="btn" id="ho-zip">Create verified ZIP</button><button class="quiet" id="ho-reveal">Show package folder</button></div><div id="ho-zip-result" role="status"></div>' +
            "<p>Share the ZIP or the complete folder. Send the <strong>Delivery.json checksum</strong> separately so your client can check it before opening files.</p>" +
            "<code>" +
            esc(plan.checksum) +
            '</code><div class="studio-actions"><button class="btn ghost" id="ho-copy">Copy checksum</button><button class="quiet" id="ho-recheck">Verify this package</button></div><button class="btn ghost" id="ho-reuse">Reuse selection</button><div id="ho-feedback-links"></div>'
          : '<p class="meta">' +
            plan.completed +
            " of " +
            plan.files +
            " copied · " +
            (expired ? "Expired " : "Approval expires ") +
            esc(formatDate(plan.expires)) +
            "</p>" +
            "<p>Review names, contents and the note. This folder will include a readable receipt. Files are not encrypted.</p>" +
            (expired
              ? "<p>Start a new plan from a current scan.</p>"
              : '<button class="btn" id="ho-approve">' +
                (plan.status === "planned" ? "Create package" : "Resume package") +
                "</button>") +
            "<details><summary>Plan digest</summary><code>" +
            esc(plan.plan_digest) +
            "</code></details>") +
        "</div></section></div>";
      let comparison;
      const filter = get("change");
      const baseline = get("baseline");
      baseline.parentElement.hidden = !data.previous.length;
      for (const prior of data.previous)
        baseline.add(
          new Option(
            prior.title + " · " + formatDate(prior.created) + " · " + prior.id.slice(0, 6),
            prior.id,
          ),
        );
      filter.onchange = () => get("find").oninput();
      baseline.onchange = async () => {
        const value = baseline.value;
        comparison = null;
        filter.hidden = true;
        get("diff-note").textContent = "";
        get("find").oninput();
        if (!value) return;
        try {
          const earlier = await read({ id: value });
          if (!baseline.isConnected || baseline.value !== value) return;
          comparison = compareHandoffs(data.entries, earlier.entries);
          const { counts } = comparison;
          filter.replaceChildren(
            new Option("All included (" + data.files + ")", ""),
            ...Object.entries(counts).map(([label, n]) => new Option(label + " (" + n + ")", label)),
          );
          filter.hidden = false;
          get("diff-note").textContent =
            counts.Added +
            " added · " +
            counts.Changed +
            " changed · " +
            counts.Unchanged +
            " unchanged · " +
            counts.Omitted +
            " omitted. Compared by delivery path and checksum. Filters only change this view.";
          get("find").oninput();
        } catch (error) {
          if (baseline.isConnected && baseline.value === value) fail(error);
        }
      };
      let results, shown;
      const paths = get("paths");
      const append = () => {
        for (const entry of results.slice(shown, shown + 50)) {
          const item = document.createElement("div");
          item.className = "ho-path";
          item.innerHTML =
            "<span><strong>" +
            esc(entry.path) +
            "</strong><small>" +
            (entry.change ? entry.change + " · " : "") +
            (entry.change === "Omitted" ? "Earlier source " : "From ") +
            esc(entry.source) +
            "</small>" +
            (entry.warning ? '<small class="ho-flag">' + esc(entry.warning) + "</small>" : "") +
            '</span><span class="meta">' +
            fmt(entry.size) +
            "</span>";
          paths.append(item);
        }
        shown += 50;
        get("more").hidden = shown >= results.length;
      };
      get("more").onclick = append;
      get("find").oninput = () => {
        const q = get("find").value.trim().toLowerCase();
        const rows = !comparison
          ? data.entries
          : filter.value === "Omitted"
            ? comparison.omitted
            : comparison.included;
        results = rows.filter(
          (r) =>
            (!comparison || !filter.value || filter.value === r.change) &&
            (r.path.toLowerCase().includes(q) || r.source.toLowerCase().includes(q)),
        );
        paths.textContent = results.length ? "" : "No matching files.";
        shown = 0;
        append();
      };
      get("find").oninput();
      if (complete) {
        get("reuse").onclick = () => reuse(data);
        get("zip").onclick = () => {
          get("zip-text").textContent =
            data.title + " · " + plural(data.files) + " · " + fmt(data.bytes);
          get("zip-target").textContent = data.target + ".zip";
          get("zip-start").onclick = () => {
            get("zip-confirm").close();
            start("zip", { run: id, checksum: data.checksum });
          };
          get("zip-confirm").showModal();
        };
        if (archive?.id === id) {
          const result = get("zip-result");
          result.className = "ho-zip";
          result.innerHTML =
            "<strong>" +
            (archive.reused ? "Existing ZIP verified" : "ZIP created and verified") +
            " · " +
            fmt(archive.archive_bytes) +
            "</strong><small>" +
            esc(archive.path) +
            "</small>" +
            '<div class="studio-actions"><button id="ho-show-zip" class="btn ghost">Show ZIP</button><button class="quiet" id="ho-check-zip">Check ZIP again</button></div>' +
            "<details><summary>ZIP file SHA-256</summary><code>" +
            esc(archive.archive_sha256) +
            "</code></details>";
          get("show-zip").onclick = () =>
            call({ action: "handoff-reveal", sample, run: id, container: "zip" }).catch(fail);
          get("check-zip").onclick = () => start("check", { run: id, container: "zip" });
        }
        if (data.review_token) {
          const links = get("feedback-links");
          links.innerHTML =
            '<h3>Client feedback</h3><p class="meta">Ask your client to extract the package, review the files in Start here.html and send back the downloaded JSON.</p>' +
            '<div class="studio-actions"><button id="ho-see-replies" class="quiet">Open feedback (' +
            data.responses.length +
            ")</button>" +
            (sample
              ? '<button id="ho-demo-reply" class="btn ghost">Try sample feedback</button>'
              : "") +
            "</div>";
          get("see-replies").onclick = () => {
            switchTo("replies");
            if (data.responses.length) inbox.show(data.id, data.responses[0].id);
            else {
              inbox.reset();
              inbox.refresh();
            }
          };
          if (sample)
            get("demo-reply").onclick = () => {
              switchTo("replies");
              inbox.example(data);
            };
        }
        get("reveal").onclick = () => call({ action: "handoff-reveal", sample, run: id }).catch(fail);
        get("copy").onclick = async () => {
          try {
            await navigator.clipboard.writeText(data.checksum);
            get("copy").textContent = "Copied";
          } catch {
            fail(Error("Select and copy the checksum above manually."));
          }
        };
        get("recheck").onclick = () => start("check", { run: id });
      } else if (!expired) {
        get("approve").onclick = () => {
          get("approve-text").textContent =
            data.title +
            " · " +
            plural(data.files) +
            " · " +
            fmt(data.bytes) +
            ". " +
            (warnings ? warnings + " flagged by name. " : "") +
            "I have reviewed the outgoing files and note.";
          get("approve-target").textContent = data.target;
          get("start").onclick = () => {
            get("confirm").close();
            start("run", { run: id, approve: true, plan_digest: data.plan_digest });
          };
          get("confirm").showModal();
        };
      }
      switchTo("detail");
      controls();
      if (!el("handoff-area").hidden) get("tabs").scrollIntoView({ block: "nearest" });
    } catch (error) {
      if (version === requestVersion) fail(error);
    }
  }
  function showResult(data) {
    switchTo("verify");
    get("result").innerHTML =
      '<div class="ho-note"><p class="eyebrow">' +
      (data.status === "verified"
        ? data.container === "zip"
          ? "ZIP verified"
          : "Files match"
        : "Needs attention") +
      "</p><h3>" +
      esc(data.title) +
      "</h3><p>" +
      data.matched +
      " of " +
      plural(data.files) +
      " matched.</p><p>Package including receipt · " +
      data.changed +
      " changed · " +
      data.missing +
      " missing · " +
      data.extra +
      " extra</p>" +
      '<p class="meta">This checks files and the receipt against the manifest. It cannot confirm who sent them or whether they are safe to open.</p><code>' +
      esc(data.checksum) +
      "</code>" +
      (data.container === "zip"
        ? "<details><summary>ZIP file SHA-256 · " +
          fmt(data.archive_bytes) +
          "</summary><code>" +
          esc(data.archive_sha256) +
          "</code></details>"
        : "") +
      "</div>" +
      data.issues
        .map(
          (i) =>
            '<p class="ho-path"><strong>' +
            esc(i.path) +
            "</strong><span>" +
            esc(i.state) +
            " · " +
            esc(i.reason) +
            "</span></p>",
        )
        .join("") +
      (data.truncated ? "<p>Showing the first 100 issues.</p>" : "");
  }
  get("verify-form").onsubmit = (e) => {
    e.preventDefault();
    start("check", { path: get("path").value, checksum: get("checksum").value.trim() });
  };
  get("verify-form").oninput = () => get("result").replaceChildren();
  get("choose-zip").onclick = () => {
    get("result").replaceChildren();
    pickFolder(get("path"), true).catch(fail);
  };
  get("choose-folder").onclick = () => {
    get("result").replaceChildren();
    pickFolder(get("path")).catch(fail);
  };
  get("browse").onclick = () => pickFolder(get("dest")).catch(fail);
  function controls() {
    const locked = busy || !!pending;
    inbox.setLocked(locked);
    for (const id of [
      "new",
      "refresh",
      "sample",
      "try",
      "check",
      "approve",
      "recheck",
      "zip",
      "check-zip",
      "reuse",
      "project",
    ]) {
      if (get(id)) get(id).disabled = locked;
    }
    get("progress").hidden = !locked;
    get("pause").hidden = !pending;
    for (const field of get("form").elements) {
      if (field.id !== "ho-plan") field.disabled = !!pending;
    }
    for (const field of get("verify-form").elements) field.disabled = locked;
    get("catalogue").inert = !!pending;
    preview();
  }
  async function start(action, fields) {
    if (pending || busy) return;
    ++requestVersion;
    get("error").hidden = true;
    clearTimeout(timer);
    ++listingVersion;
    get("result").replaceChildren();
    pending = { action };
    get("pause").textContent = action === "run" ? "Pause" : "Cancel";
    get("pause").disabled = true;
    get("progress").querySelector("p").textContent = "Starting…";
    controls();
    try {
      const answer = await call({ action: "handoff-" + action, sample, ...fields });
      pending.id = answer.task.id;
      get("pause").disabled = false;
      refresh();
    } catch (error) {
      pending = null;
      controls();
      fail(error);
    }
  }
  get("pause").onclick = () => {
    get("pause").disabled = true;
    call({ action: "pause", task: pending.id }).catch(fail);
  };
  function update(task) {
    busy = task.status === "running";
    controls();
    if (busy) {
      const message =
        {
          plan: "Reading selected files",
          run: "Copying and verifying",
          check: "Checking the package",
          zip: "Preparing and checking the ZIP",
        }[pending?.action] || "Project operation in progress";
      get("progress").querySelector("p").textContent =
        message + (task.observed ? " · " + plural(task.observed) + " processed" : "…");
    }
    if (!pending?.id || busy) return;
    const previous = pending;
    pending = null;
    controls();
    if (previous.id !== task.id)
      return fail(Error("The active task changed. Refresh Recent to see your plans."));
    if (task.error) {
      return fail(Error(task.error));
    }
    if (previous.action === "check") showResult(task.result);
    else openDetail(task.result.id, previous.action === "zip" ? task.result : null);
  }
  for (const tab of tabs)
    tab.onclick = () => {
      ++requestVersion;
      switchTo(tab.dataset.hoTab);
      if (section === "history" || section === "detail") load();
    };
  function newPlan(id) {
    plan = null;
    switchTo("compose");
    load(id, true);
  }
  function changeLibrary(value, id = "") {
    inbox.reset();
    sample = value;
    get("sample").textContent = sample ? "Return to my library" : "Explore sample";
    get("demo").hidden = get("verify-demo").hidden = !sample;
    get("verify-form").hidden = sample;
    get("verify-form").reset();
    get("result").replaceChildren();
    get("detail").replaceChildren();
    get("events").replaceChildren();
    get("builder").hidden = get("empty").hidden = true;
    reset(undefined);
    newPlan(id);
  }
  get("try").onclick = get("sample").onclick = async () => {
    if (sample) return changeLibrary(false);
    get("sample").disabled = get("try").disabled = true;
    try {
      await call({ action: "studio-sample" });
      changeLibrary(true);
    } catch (error) {
      fail(error);
    } finally {
      controls();
    }
  };
  get("new").onclick = () => newPlan(source?.id);
  get("refresh").onclick = () => (section === "replies" ? inbox.refresh() : load());
  return {
    update,
    show(visible, id) {
      if (!visible) return;
      if (!pending) refresh();
      if (id && !pending) changeLibrary(false, id);
      else load();
    },
  };
}
