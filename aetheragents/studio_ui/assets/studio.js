/* AetherAgents Studio. The server owns workflow execution. This client renders its events. */
(() => {
  "use strict";

  const $ = (selector) => document.querySelector(selector);
  const all = (selector) => [...document.querySelectorAll(selector)];
  const mountPath = new URL(".", document.baseURI).pathname;
  const storeKey = `aetheragents.studio.history.v1:${mountPath}`;
  const savedLimit = 30;
  const promptLimit = 4000;
  const views = {
    builder: ["Workflow builder", "Design, version and run an offline agent workflow."],
    tests: ["Test lab", "Run test cases and compare workflow versions."],
    insights: [
      "Workflow insights",
      "Explore outcomes, processing time and usage across this workspace.",
    ],
    review: ["Release review", "Inspect the rollout evidence and record a decision."],
    inbox: ["Review inbox", "Find pending approvals and revisit earlier releases."],
    evaluation: ["Evaluations", "Compare verified policy outcomes with expected decisions."],
    operations: ["Operations", "Manage workspace limits, access and incident controls."],
    workflows: ["Workflow overview", "Run multi-agent workflows and inspect their execution."],
    history: ["Run history", "Inspect recent workflow runs, agent outputs and timing."],
    agents: ["Agent directory", "Explore the agents and responsibilities in this workspace."],
  };
  const stateNames = {
    queued: "Queued",
    pending: "Pending",
    running: "Running",
    completed: "Completed",
    failed: "Failed",
    blocked: "Blocked",
    cancelled: "Cancelled",
    interrupted: "Interrupted",
  };
  const templateSymbols = { "research-brief": "◈", "release-plan": "▤", "incident-review": "◎" };
  const examplePrompts = {
    "research-brief": "Prepare a research brief on offline agent evaluations.",
    "release-plan": "Plan a release for a new reporting dashboard.",
    "incident-review": "Review a service interruption during deployment.",
  };
  const timeFormat = new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" });
  const dateFormat = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric" });
  let workflows = [];
  let selectedId = "";
  let active = null;
  let lastRun = null;
  let ready = false;
  let identity = null;
  let shared = false;
  let loading = false;
  let bearerKey = "";
  let reconnectRun = null;
  let catalogRequest = null;
  let detail = null;
  let view = "workflows";
  let runs = [];
  let submitting = false;
  let historyRequest = 0;
  let builder = null,
    testing = null,
    insights = null;
  const savedVersions = new Map();
  const compare = (selected) => window.RunCompare.open({ runs: recentRuns(), selected, workflows });
  const { button: control } = window.StudioUI;
  const compareButton = control("Compare runs", () => compare(null), "button secondary", "compare");
  const editButton = control(
    "Edit in builder",
    () => {
      const entry = currentWorkflow();
      selectView("builder");
      if (entry?.blueprint_id) builder?.open(entry);
    },
    "button secondary",
    "builder",
  );
  compareButton.disabled = true;
  $("#workflow-actions").prepend(editButton, compareButton);
  async function workspaceRequest(path, options = {}) {
    const person = identity;
    const check = () => {
      if (!ready || !person || identity !== person)
        throw new DOMException("Workspace changed", "AbortError");
    };
    check();
    const response = await runtimeFetch("./api/" + path, { cache: "no-store", ...options });
    check();
    if (response.status === 401) {
      askForKey();
      throw new DOMException("Sign in", "AbortError");
    }
    if (!response.ok) throw new Error(await responseError(response));
    const value = await response.json();
    check();
    return value;
  }
  function published(entry) {
    const prior = workflows.find((w) => w.blueprint_id === entry.blueprint_id);
    if (prior) {
      savedVersions.set(prior.id, prior);
      if (prior.version > entry.version) return;
    }
    const list = workflows.filter((w) => w.blueprint_id !== entry.blueprint_id);
    const first = list.findIndex((w) => w.blueprint_id);
    list.splice(first === -1 ? list.length : first, 0, entry);
    workflows = list;
    if (!active && !submitting) selectedId = entry.id;
    renderDirectory();
    renderWorkflow();
  }
  function connectTools(profiles, profileError) {
    builder?.destroy();
    testing?.destroy();
    insights?.destroy();
    savedVersions.clear();
    compareButton.disabled = false;
    const library = () => workflows.filter((w) => w.blueprint_id);
    builder = window.StudioBuilder.create({
      profiles,
      profileError,
      test: (entry) => selectView("tests/" + entry.id),
      canOperate,
      busy: () => Boolean(active || submitting),
      api: workspaceRequest,
      library,
      published,
      start(entry, prompt) {
        if (active || submitting) {
          notice("Wait for the active workflow to finish.");
          return;
        }
        savedVersions.set(entry.id, entry);
        selectedId = entry.id;
        renderWorkflow();
        executeRun(prompt);
      },
    });
    testing = window.WorkflowTests.create({
      library,
      canOperate,
      api: workspaceRequest,
      edit(entry) {
        selectView("builder");
        if (entry) builder.open(entry);
      },
      refreshRuns: () => restoreRuns(),
      replay: (record, flow, id) => replay(fromServer(record), flow, id),
      compare: (a, b, versions, initialStage) =>
        window.RunCompare.open({
          runs: [fromServer(a), fromServer(b)],
          selected: fromServer(b),
          workflows: versions,
          initialStage,
        }),
      saveDraft: () => builder.saveDraft(),
      draft: () => builder.draft(),
      remember(entry) {
        savedVersions.set(entry.id, entry);
      },
    });
    if (view === "tests") testing?.show(location.hash.slice(1).split("/").slice(1).join("/"));
    insights = window.StudioInsights.create({
      api: workspaceRequest,
      selectView,
      inspect: async (id) =>
        openRun(fromServer(await workspaceRequest("runs/" + encodeURIComponent(id)))),
    });
    if (view === "insights") insights.show();
  }

  function make(tag, className, content) {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (content !== undefined) el.textContent = content;
    return el;
  }

  function setText(selector, value) {
    for (const el of all(selector)) el.textContent = value;
  }

  function loadRuns() {
    // Pre-upgrade history is read only in an unprotected local workspace.
    if (!ready || shared || bearerKey) return [];
    try {
      const parsed = JSON.parse(localStorage.getItem(storeKey) || "[]");
      if (!Array.isArray(parsed)) return [];
      return parsed
        .filter(
          (r) =>
            r &&
            typeof r.id === "string" &&
            typeof r.name === "string" &&
            typeof r.workflowId === "string" &&
            typeof r.prompt === "string" &&
            Number.isFinite(r.started) &&
            Number.isFinite(new Date(r.started).getTime()) &&
            Number.isFinite(r.duration) &&
            ["completed", "failed", "cancelled"].includes(r.status) &&
            r.nodes &&
            typeof r.nodes === "object" &&
            !Array.isArray(r.nodes) &&
            Object.values(r.nodes).every((n) => n && Object.hasOwn(stateNames, n.status)),
        )
        .slice(0, savedLimit);
    } catch {
      return [];
    }
  }

  function fromServer(record) {
    return { ...record, workflowId: record.workflow_id, durable: true };
  }

  function canOperate() {
    return ready && ["admin", "operator"].includes(identity?.role);
  }

  function running(run) {
    return run.status === "queued" || run.status === "running";
  }

  function saveRun(run) {
    runs = [run, ...runs.filter((r) => r.id !== run.id)]
      .sort((a, b) => b.started - a.started)
      .slice(0, savedLimit);
  }

  function connection(message = "") {
    const region = $("#run-connection");
    if (region) {
      region.textContent = message;
      region.hidden = !message;
    }
  }

  function detachRun() {
    historyRequest++;
    active?.controller.abort();
    active = null;
    lastRun = null;
    runs = [];
    submitting = false;
    $("#run-submit").disabled = false;
    $("#run-prompt").value = "";
    $("#detail-content").replaceChildren();
    connection();
  }

  async function restoreRuns(signal) {
    const request = ++historyRequest;
    const person = identity;
    try {
      const response = await runtimeFetch("./api/runs", { signal, cache: "no-store" });
      if (request !== historyRequest || person !== identity) return;
      if (response.status === 401) {
        askForKey();
        return;
      }
      if (!response.ok) throw new Error(await responseError(response));
      const data = await response.json();
      if (request !== historyRequest || person !== identity || !ready) return;
      const incoming = data.runs.map(fromServer);
      runs = [...incoming, ...loadRuns()]
        .filter((run) => run.id !== active?.run.id)
        .sort((a, b) => b.started - a.started)
        .slice(0, savedLimit);
      const pending = runs.find(
        (r) =>
          running(r) && r.actor === person.user && workflows.some((w) => w.id === r.workflowId),
      );
      if (pending && !active && !submitting) attachRun(pending);
      renderRuns();
    } catch (error) {
      if (request !== historyRequest || person !== identity || signal?.aborted) return;
      connection("Run history is temporarily unavailable. Refresh to reconnect.");
    }
  }

  function currentWorkflow() {
    return workflows.find((w) => w.id === selectedId) || savedVersions.get(selectedId);
  }
  function elapsed(seconds) {
    if (!Number.isFinite(seconds)) return "—";
    if (seconds < 60) return `${seconds.toFixed(1)}s`;
    return `${Math.floor(seconds / 60)}m ${Math.floor(seconds % 60)}s`;
  }
  function shortTime(stamp) {
    if (!stamp) return "—";
    const date = new Date(stamp);
    const day =
      date.toDateString() === new Date().toDateString() ? "Today" : dateFormat.format(date);
    return `${day}, ${timeFormat.format(date)}`;
  }
  function sampleRuns() {
    if (runs.length || active || workflows.some((w) => w.source === "local")) return [];
    return workflows
      .filter((w) => w.source === "demo" && Object.hasOwn(examplePrompts, w.id))
      .map((w) => ({
        id: `sample-${w.id}`,
        name: w.name,
        workflowId: w.id,
        prompt: examplePrompts[w.id] || w.prompt,
        status: "completed",
        sample: true,
        nodes: Object.fromEntries(w.nodes.map((n) => [n.id, { status: "completed" }])),
      }));
  }
  function recentRuns() {
    if (!ready) return [];
    return active ? [active.run, ...runs].slice(0, savedLimit) : runs;
  }
  function runList() {
    return ready ? [...recentRuns(), ...sampleRuns()] : [];
  }
  function notice(message, retry = null, action = "Try again") {
    const el = $("#studio-notice");
    if (!el) return;
    el.replaceChildren();
    el.hidden = !message;
    if (!message) return;
    el.append(document.createTextNode(message));
    if (retry) {
      const button = make("button", "notice-action", action);
      button.type = "button";
      button.addEventListener("click", retry);
      el.append(" ", button);
    }
  }

  function selectView(name, syncUrl = true) {
    const route = name.split("/")[0];
    view = Object.hasOwn(views, route) ? route : "builder";
    const isDesk = ["review", "inbox", "evaluation", "operations"].includes(view);
    const standalone = ["builder", "insights", "tests"].includes(view);
    $("#page-intro").hidden = standalone;
    $("#workflow-actions").hidden = isDesk || standalone;
    compareButton.hidden = view !== "history";
    editButton.hidden = view !== "workflows";
    $("#review-actions").hidden = !isDesk;
    document.body.dataset.view = view;
    all("[data-panel]").forEach((el) => {
      el.hidden = el.dataset.panel !== view;
    });
    all("button[data-view]").forEach((el) => {
      const selected = el.dataset.view === view;
      el.classList.toggle("active", selected);
      el.classList.toggle("is-active", selected);
      if (selected) el.setAttribute("aria-current", "page");
      else el.removeAttribute("aria-current");
    });
    setText("[data-current-view]", view === "workflows" ? "Workflows" : views[view][0]);
    setText("[data-page-title]", views[view][0]);
    setText("[data-page-description]", views[view][1]);
    document.title = `${views[view][0]} · AetherAgents Studio`;
    if (syncUrl && location.hash !== "#" + name) history.pushState(null, "", "#" + name);
    if (ready) {
      window.ReviewDesk.show(view, name);
      if (view === "insights") insights?.show();
      else insights?.hide();
      if (view === "tests") testing?.show(name.split("/").slice(1).join("/"));
      if (view === "builder") builder?.refresh();
    }
    const drawerWasOpen = document.body.classList.contains("nav-open");
    toggleNav(false);
    if (drawerWasOpen) $("#main").focus();
  }

  function toggleNav(open) {
    document.body.classList.toggle("nav-open", open);
    const toggle = $("#nav-toggle");
    toggle.setAttribute("aria-expanded", String(open));
    toggle.setAttribute("aria-label", open ? "Close navigation" : "Open navigation");
    if (open) $('#sidebar [aria-current="page"]').focus();
    const backdrop = $("#nav-backdrop");
    if (backdrop) backdrop.hidden = !open;
  }

  function renderWorkflow() {
    const w = currentWorkflow();
    const select = $("#workflow-select");
    if (select) {
      select.replaceChildren(
        ...(w && !workflows.includes(w) ? [w, ...workflows] : workflows).map(
          (flow) => new Option(flow.name + (flow.version ? " · v" + flow.version : ""), flow.id),
        ),
      );
      select.value = selectedId;
    }
    editButton.textContent = w?.blueprint_id ? "Edit in builder" : "Open builder";
    editButton.disabled = !ready;
    setText("[data-workflow-name]", w?.name || "Workflow");
    setText(
      "[data-workspace-source]",
      identity ? identity.user + " · " + identity.role : "Runtime offline",
    );
    renderProgress();
    renderStats();
  }

  function displayedRun() {
    if (active?.run.workflowId === selectedId) return active.run;
    if (lastRun?.workflowId === selectedId) return lastRun;
    return null;
  }

  function renderProgress() {
    const w = currentWorkflow();
    const run = displayedRun();
    const states = Object.fromEntries(
      Object.entries(run?.nodes || {}).map(([id, n]) => [id, n.status]),
    );
    window.StudioTopology?.render(w || null, states);
    renderOutput(w, run);
    if (view === "builder") builder?.refresh();
    for (const btn of all('[data-action="run"]'))
      btn.disabled = !canOperate() || submitting || Boolean(active);
    for (const btn of all('[data-action="cancel-run"]')) btn.hidden = !active || !canOperate();
    if ($("#workflow-select"))
      $("#workflow-select").disabled = !ready || submitting || Boolean(active);
  }

  function renderOutput(flow, run) {
    const panel = $("#workflow-output");
    const visible = run?.status === "completed" && flow?.source === "blueprint";
    panel.hidden = !visible;
    if (!visible) {
      panel.replaceChildren();
      delete panel.dataset.run;
      return;
    }
    if (panel.dataset.run === run.id) return;
    panel.dataset.run = run.id;
    const { el, icon, button, download } = window.StudioUI;
    const sources = new Set(flow.nodes.flatMap((n) => n.depends_on));
    const results = flow.nodes.filter((n) => !sources.has(n.id));
    const tabs = el("select", "bd-input");
    tabs.setAttribute("aria-label", "Show agent output");
    for (const n of [...results, ...flow.nodes.filter((n) => sources.has(n.id))])
      tabs.add(new Option(n.name + (sources.has(n.id) ? "" : " · Final output"), n.id));
    const copy = button(
      "Copy output",
      async () => {
        const value = text.textContent;
        try {
          await navigator.clipboard.writeText(value);
          if (text.textContent === value) copy.textContent = "Copied";
        } catch {
          window.getSelection().selectAllChildren(text);
          copy.textContent = "Text selected";
        }
      },
      "small-button",
      "duplicate",
    );
    const text = el("pre", "");
    text.tabIndex = 0;
    const save = button(
      "Save text",
      () => download(text.textContent, "output-" + tabs.value + ".txt", "text/plain"),
      "small-button",
      "download",
    );
    tabs.onchange = () => {
      text.textContent = displayOutput(run.nodes[tabs.value]) || "";
      copy.replaceChildren(icon("duplicate"), "Copy output");
    };
    tabs.onchange();
    panel.replaceChildren(
      el(
        "header",
        "",
        el("h2", "", icon("check"), "Workflow output"),
        tabs,
        el("div", "", copy, save),
        run.durable
          ? el(
              "div",
              "",
              button("Replay run", () => replay(run, flow, tabs.value), "small-button", "history"),
              canOperate()
                ? button(
                    "Create test",
                    () => {
                      if (testing.busy()) {
                        notice("Wait for the current test to finish.");
                        return;
                      }
                      selectView("tests/capture/" + run.id);
                    },
                    "small-button",
                    "flask",
                  )
                : null,
            )
          : null,
      ),
      text,
    );
  }

  function renderStats() {
    const recent = recentRuns();
    const successful = recent.filter((run) => run.status === "completed").length;
    const finished = recent.filter((run) => run.status === "completed" || run.status === "failed");
    setText('[data-metric="agents"]', String(currentWorkflow()?.nodes.length || 0));
    setText('[data-metric="runs"]', String(recent.length));
    setText(
      '[data-metric="success"]',
      finished.length ? `${Math.round((100 * successful) / finished.length)}%` : "—",
    );
    setText(
      '[data-metric="duration"]',
      finished.length
        ? elapsed(finished.reduce((s, r) => s + r.duration, 0) / finished.length)
        : "—",
    );
  }

  function tag(status) {
    const el = make("span", "run-status", stateNames[status] || "Unknown");
    el.dataset.status = status;
    return el;
  }

  function renderTable(body, entries, emptyMessage) {
    if (!body) return;
    const rows = entries.map((r) => {
      const row = make("tr", "run-row");
      const nameCell = make("td");
      const wrap = make("div", "run-identity");
      const symbol = make("span", "run-icon", templateSymbols[r.workflowId] || "◇");
      symbol.setAttribute("aria-hidden", "true");
      symbol.dataset.workflow = r.workflowId;
      const copy = make("div", "run-copy");
      const title = make("span", "run-name", r.name);
      if (r.sample) title.append(" ", make("span", "sample-label", "Example"));
      copy.append(title);
      const subtitle = make("span", "run-prompt", r.prompt);
      subtitle.title = r.prompt;
      copy.append(subtitle);
      wrap.append(symbol, copy);
      nameCell.append(wrap);
      const statusCell = make("td");
      statusCell.append(tag(r.status));
      const durationCell = make("td", "run-duration", elapsed(r.duration));
      const timeCell = make("td", "run-time");
      if (r.sample) timeCell.textContent = "—";
      else {
        const time = make("time", "", shortTime(r.started));
        time.dateTime = new Date(r.started).toISOString();
        timeCell.append(time);
      }
      const actionCell = make("td");
      const button = make("button", "row-detail", "›");
      button.type = "button";
      button.setAttribute(
        "aria-label",
        `Inspect ${r.name} ${r.sample ? "example" : "run"} details`,
      );
      button.addEventListener("click", () => openRun(r));
      actionCell.append(button);
      row.append(nameCell, statusCell, durationCell, timeCell, actionCell);
      row.addEventListener("click", (event) => {
        if (!event.target.closest("button")) openRun(r);
      });
      return row;
    });
    if (!rows.length) {
      const tr = make("tr");
      const td = make(
        "td",
        "empty-row",
        emptyMessage ||
          (ready
            ? "No runs yet. Run a workflow to see its results here."
            : "No workflow runs to display."),
      );
      td.colSpan = 5;
      tr.append(td);
      rows.push(tr);
    }
    body.replaceChildren(...rows);
  }

  function renderRuns() {
    const list = runList();
    renderTable($("#recent-runs"), list.slice(0, 4));
    const query = $("#history-search").value.trim().toLocaleLowerCase();
    const status = $("#history-status").value;
    const filtered = list.filter(
      (run) =>
        (!status || run.status === status) &&
        (!query || (run.name + " " + run.prompt).toLocaleLowerCase().includes(query)),
    );
    renderTable(
      $("#history-runs"),
      filtered,
      query || status ? "No runs match these filters." : "",
    );
    setText("#history-count", filtered.length + (filtered.length === 1 ? " entry" : " entries"));
    renderStats();
  }

  $("#history-search").addEventListener("input", renderRuns);
  $("#history-status").addEventListener("change", renderRuns);

  function renderDirectory() {
    const list = $("#agent-list");
    if (!list) return;
    const items = workflows.flatMap((w) =>
      w.nodes.map((n) => {
        const card = make("button", "agent-card");
        card.type = "button";
        card.dataset.nodeType = n.id;
        card.append(
          make("span", "agent-role", w.name),
          make("strong", "agent-name", n.name),
          make("span", "agent-description", n.description || n.role),
        );
        card.addEventListener("click", () => openNode(w, n));
        return card;
      }),
    );
    list.replaceChildren(...items);
  }

  function section(label, value, formatted = false) {
    const block = make("section", "detail-section");
    block.append(make("h3", "", label), make(formatted ? "pre" : "p", "", value));
    return block;
  }

  function showDetail(title, children) {
    setText("#detail-title", title);
    $("#detail-content").replaceChildren(...children);
    const dialog = $("#detail-dialog");
    if (!dialog.open) dialog.showModal();
  }

  function displayOutput(node) {
    if (!node.outputTruncated) return node.output;
    return node.output + "\n\n[Studio retained the first 12,000 characters.]";
  }

  function executionLabel(snapshot) {
    const values = [stateNames[snapshot.status] || "Pending"];
    if (Number.isFinite(snapshot.duration)) values.push(elapsed(snapshot.duration));
    if (Number.isFinite(snapshot.tokens)) values.push(snapshot.tokens.toLocaleString() + " tokens");
    if (Number.isFinite(snapshot.cost_usd)) {
      values.push(
        "$" +
          snapshot.cost_usd.toLocaleString("en-US", {
            minimumFractionDigits: 2,
            maximumFractionDigits: 7,
          }),
      );
    } else if (snapshot.status === "completed" && Object.hasOwn(snapshot, "cost_usd")) {
      values.push("Price unknown");
    }
    if (snapshot.attempt > 1) values.push("Attempt " + snapshot.attempt);
    return values.join(" · ");
  }

  function downloadRun(run) {
    const json = JSON.stringify(run, null, 2);
    const url = URL.createObjectURL(new Blob([json], { type: "application/json" }));
    const link = make("a");
    link.href = url;
    link.download = "aetheragents-run-" + run.id + ".json";
    link.click();
    // Give browsers time to start reading the object URL before releasing it.
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function openNode(w, n) {
    detail = { type: "node", workflowId: w.id, id: n.id };
    const run = displayedRun();
    const snap = run?.workflowId === w.id ? run.nodes[n.id] : null;
    const deps = n.depends_on.map((id) => w.nodes.find((other) => other.id === id)?.name || id);
    const parts = [
      section(w.name, n.role),
      section("Responsibility", n.description),
      section("Receives input from", deps.length ? deps.join(" and ") : "Workflow prompt"),
    ];
    if (snap) {
      parts.push(section("Execution", executionLabel(snap)));
      if (snap.output) parts.push(section("Agent output", displayOutput(snap), true));
      if (snap.error) parts.push(section("Error", snap.error));
    }
    showDetail(n.name, parts);
  }

  async function readRunEvents(id, signal, onEvent) {
    const person = identity;
    const response = await runtimeFetch("./api/runs/" + encodeURIComponent(id) + "/events", {
      signal,
      cache: "no-store",
    });
    if (signal.aborted || person !== identity) return;
    if (response.status === 401) {
      askForKey();
      return;
    }
    if (!response.ok) throw new Error(await responseError(response));
    await readEvents(response, (event) => person !== identity || signal.aborted || onEvent(event));
  }
  function replay(run, workflow, initialStage) {
    window.RunReplay.open({
      run,
      workflow,
      initialStage,
      loadEvents: (signal, onEvent) => readRunEvents(run.id, signal, onEvent),
    });
  }
  function executionTimeline(run, workflow) {
    const panel = make("details", "run-timeline");
    panel.append(make("summary", "", "Execution timeline"));
    const list = make("ol");
    panel.append(list);
    let controller;
    panel.addEventListener("toggle", async () => {
      if (!panel.open) {
        controller?.abort();
        return;
      }
      controller = new AbortController();
      const person = identity;
      const signal = controller.signal;
      list.replaceChildren();
      try {
        await readRunEvents(run.id, signal, (event) => {
          if (person !== identity || !panel.isConnected) return true;
          const name = workflow?.nodes.find((n) => n.id === event.node_id)?.name || event.node_id;
          const label = event.type.replace("node_", "").replaceAll("_", " ");
          const time = new Date(event.at).toLocaleTimeString();
          let text = `${time} · Attempt ${event.attempt} · ${name ? name + " " : ""}${label}`;
          if (event.reused?.length) text += " · Reused " + event.reused.join(", ");
          if (event.error?.message) text += " · " + event.error.message;
          list.append(make("li", "", text));
          return event.type === "result" || event.type === "error";
        });
      } catch (error) {
        if (!signal.aborted) list.append(make("li", "", error.message));
      }
    });
    return panel;
  }

  function openRun(run) {
    detail = { type: "run", id: run.id };
    const w =
      workflows.find((item) => item.id === run.workflowId) || savedVersions.get(run.workflowId);
    const meta = make("div", "detail-meta");
    meta.append(tag(run.status));
    if (run.sample) meta.append(make("span", "sample-label", "Example run"));
    else meta.append(make("span", "", `${shortTime(run.started)} · ${elapsed(run.duration)}`));
    const parts = [meta, section("Task prompt", run.prompt)];
    if (run.durable && !running(run))
      meta.append(control("Replay run", () => replay(run, w), "detail-action", "history"));
    if (run.sample)
      parts.push(
        section(
          "Example workflow",
          w?.description || "Run this workflow to generate your own results.",
        ),
      );
    if (run.error) parts.push(section("Run message", run.error));
    for (const [nodeId, snapshot] of Object.entries(run.nodes)) {
      const name = w?.nodes.find((n) => n.id === nodeId)?.name || nodeId;
      const text =
        displayOutput(snapshot) ||
        snapshot.error ||
        (run.sample ? w?.nodes.find((n) => n.id === nodeId)?.description : "") ||
        stateNames[snapshot.status];
      parts.push(section(`${name} · ${executionLabel(snapshot)}`, text, Boolean(snapshot.output)));
    }
    if (run.durable) {
      if (
        canOperate() &&
        run.status === "completed" &&
        /^bp-[a-f0-9]{32}-v\d+$/.test(run.workflowId)
      ) {
        const create = control(
          "Create test",
          () => {
            $("#detail-dialog").close();
            selectView("tests/capture/" + run.id);
          },
          "detail-action",
          "flask",
        );
        create.disabled = testing?.busy() ?? true;
        meta.append(create);
      }
      parts.push(section("Run ID", run.id));
      if (running(run) && w && active?.run.id !== run.id) {
        const follow = make("button", "detail-action", "Follow run");
        follow.type = "button";
        follow.addEventListener("click", () => {
          $("#detail-dialog").close();
          selectView("workflows");
          attachRun(run);
        });
        parts.push(follow);
      } else if (!running(run)) {
        parts.push(executionTimeline(run, w));
      }
    }
    if (w && canOperate() && !active && !running(run)) {
      const button = make("button", "detail-action", run.sample ? "Run this example" : "Run again");
      button.type = "button";
      button.addEventListener("click", () => {
        $("#detail-dialog").close();
        selectedId = w.id;
        renderWorkflow();
        selectView("workflows");
        openRunDialog(run.prompt);
      });
      parts.push(button);
    }
    if (!run.sample && !running(run)) {
      const download = make("button", "detail-action", "Download run JSON");
      download.type = "button";
      download.addEventListener("click", () => downloadRun(run));
      parts.push(
        control("Compare runs", () => compare(run), "detail-action"),
        download,
      );
    }
    showDetail(run.name, parts);
  }

  function openRunDialog(prompt) {
    const w = currentWorkflow();
    if (!w || active || submitting || !canOperate()) return;
    $("#run-profile-notice").hidden = !w.nodes.some((node) => node.operation === "agent");
    $("#run-prompt").value = typeof prompt === "string" ? prompt : w.prompt;
    $("#run-prompt").setCustomValidity("");
    $("#run-dialog").showModal();
    $("#run-prompt").focus();
  }

  function nodeSummary(node) {
    return {
      status: node.status,
      output: (node.result?.output || "").slice(0, 12000),
      error: node.error ? String(node.error).slice(0, 1000) : "",
      outputTruncated: (node.result?.output || "").length > 12000,
      duration: node.result?.duration_s ?? null,
      tokens: node.result?.usage?.total_tokens ?? null,
      cost_usd: node.result?.cost_usd ?? null,
    };
  }

  function applyEvent(run, event) {
    const w = currentWorkflow();
    if (event.run_id !== run.id || event.seq !== run.seq + 1) {
      throw new Error("Unexpected event sequence.");
    }
    run.attempt = event.attempt;
    run.duration = Math.max(0, (event.at - run.started) / 1000);
    if (event.type === "error") {
      const cancelled = event.error?.type === "cancelled";
      run.status = cancelled ? "cancelled" : "failed";
      run.error = event.error?.message || "The runtime stopped the stream.";
      for (const n of Object.values(run.nodes)) {
        if (["pending", "running"].includes(n.status))
          n.status = cancelled ? "cancelled" : "interrupted";
      }
    } else if (event.type === "started" || event.type === "result") {
      if (!event.result?.nodes || !w.nodes.every((n) => Object.hasOwn(event.result.nodes, n.id)))
        throw new Error("The runtime returned an incomplete workflow snapshot.");
      run.status = "running";
      for (const n of w.nodes) {
        const attempt = run.nodes[n.id]?.attempt;
        run.nodes[n.id] = { ...nodeSummary(event.result.nodes[n.id]), attempt };
      }
      if (event.type === "result") {
        run.status = Object.values(run.nodes).every((n) => n.status === "completed")
          ? "completed"
          : "failed";
      }
    } else {
      if (!Object.hasOwn(run.nodes, event.node_id))
        throw new Error("Unknown workflow node in runtime stream.");
      if (event.type === "node_started") run.nodes[event.node_id].status = "running";
      else if (["node_completed", "node_failed", "node_blocked"].includes(event.type) && event.node)
        run.nodes[event.node_id] = { ...nodeSummary(event.node), attempt: event.attempt };
      else throw new Error("Unrecognized workflow event.");
    }
    run.seq = event.seq;
    renderProgress();
    if (event.type === "started") renderRuns();
    if ($("#detail-dialog")?.open && detail?.type === "node" && detail.workflowId === w.id) {
      const n = w.nodes.find((item) => item.id === detail.id);
      if (n) openNode(w, n);
    } else if ($("#detail-dialog")?.open && detail?.type === "run" && detail.id === run.id)
      openRun(run);
    return event.type === "result" || event.type === "error";
  }

  async function readEvents(response, onEvent) {
    if (!response.body) throw new Error("This browser cannot read the workflow stream.");
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let pending = "";
    let ended = false;
    const process = (line) => {
      if (line.trim()) ended = onEvent(JSON.parse(line)) || ended;
    };
    try {
      while (!ended) {
        const { value, done } = await reader.read();
        pending += decoder.decode(value, { stream: !done });
        const lines = pending.split("\n");
        pending = lines.pop();
        for (const line of lines) {
          process(line);
          if (ended) break;
        }
        if (done) {
          if (!ended) process(pending);
          break;
        }
      }
      if (!ended) throw new Error("Connection ended before a final result arrived.");
    } finally {
      await reader.cancel().catch(() => {});
      reader.releaseLock();
    }
  }

  async function responseError(response) {
    if (response.status === 429)
      return "The runtime is busy. Try again when another run has finished.";
    try {
      const body = await response.json();
      if (typeof body.detail === "string") return body.detail;
      if (Array.isArray(body.detail)) return body.detail.map((d) => d.msg).join(". ");
      if (typeof body.error?.message === "string") return body.error.message;
    } catch {
      /* A proxy may return HTML instead of a JSON error. */
    }
    return `The runtime returned HTTP ${response.status}.`;
  }

  function runtimeFetch(path, options) {
    const headers = new Headers(options.headers);
    if (bearerKey) headers.set("Authorization", `Bearer ${bearerKey}`);
    return fetch(path, { ...options, headers, mode: "same-origin", redirect: "error" });
  }

  function openAuthDialog() {
    const dialog = $("#auth-dialog");
    if (!dialog.open) dialog.showModal();
    $("#runtime-key").focus();
  }

  function searchEntries() {
    const entries = Object.entries(views).map(([id, [title, hint]]) => ({
      kind: "Page",
      title,
      hint,
      keywords: id,
      open: () => selectView(id),
    }));
    for (const w of workflows) {
      if (w.blueprint_id)
        entries.push({
          kind: "Workflow",
          title: w.name,
          hint: "Version " + w.version + " · " + w.description,
          keywords: w.blueprint_id,
          open: () => {
            selectView("builder");
            builder?.open(w);
          },
        });
      for (const n of w.nodes)
        entries.push({
          kind: "Agent",
          title: n.name,
          hint: w.name + " · " + n.role,
          keywords: n.description,
          open: () => openNode(w, n),
        });
    }
    for (const r of runs)
      entries.push({
        kind: "Run",
        title: r.name,
        hint: [r.status, new Date(r.started).toLocaleString(), r.prompt].join(" · "),
        keywords: r.id,
        open: () => openRun(r),
      });
    return entries;
  }

  function lockWorkspace(status) {
    ready = false;
    detachRun();
    compareButton.disabled = true;
    window.RunCompare.lock();
    window.RunReplay.lock();
    testing?.destroy();
    testing = null;
    builder?.destroy();
    builder = null;
    insights?.destroy();
    insights = null;
    savedVersions.clear();
    window.WorkspaceSearch.lock();
    window.ReviewDesk.lock();
    identity = null;
    workflows = [];
    lastRun = null;
    $("#run-dialog").close();
    $("#detail-dialog").close();
    setText("[data-runtime-status]", status);
    $("[data-runtime-status]").dataset.connected = "false";
    renderWorkflow();
    renderRuns();
    renderDirectory();
  }

  function askForKey() {
    const message = bearerKey
      ? "The runtime rejected this key. Enter a valid API key to reconnect."
      : "";
    bearerKey = "";
    lockWorkspace("Key required");
    setText("#auth-message", message);
    notice("Connect to this runtime with its API key.", openAuthDialog, "Connect runtime");
    openAuthDialog();
  }

  function attachRun(run) {
    active?.controller.abort();
    if (active) saveRun(active.run);
    runs = runs.filter((r) => r.id !== run.id);
    selectedId = run.workflowId;
    lastRun = run;
    if (running(run)) {
      active = { run, controller: new AbortController() };
      followEvents(active);
    } else {
      active = null;
      saveRun(run);
    }
    renderWorkflow();
    renderRuns();
  }

  async function followEvents(subscription) {
    const { run, controller } = subscription;
    let retry = 0;
    while (active === subscription && !controller.signal.aborted) {
      try {
        const response = await runtimeFetch(`./api/runs/${run.id}/events?after=${run.seq}`, {
          signal: controller.signal,
          cache: "no-store",
        });
        if (active !== subscription) return;
        if (response.status === 401) {
          askForKey();
          return;
        }
        if ([403, 404].includes(response.status)) {
          active = null;
          lastRun = null;
          connection("This run is no longer available.");
          renderProgress();
          renderRuns();
          return;
        }
        if (!response.ok) throw new Error(await responseError(response));
        connection();
        await readEvents(response, (event) => {
          if (active !== subscription) return true;
          retry = 0;
          return applyEvent(run, event);
        });
        if (active !== subscription) return;
        active = null;
        historyRequest++;
        saveRun(run);
        renderProgress();
        renderRuns();
        if (run.status === "failed") {
          notice(run.error || "A workflow node failed. Open the run for details.");
        }
        if ($("#detail-dialog")?.open && detail?.type === "run" && detail.id === run.id)
          openRun(run);
        return;
      } catch (error) {
        if (controller.signal.aborted || active !== subscription) return;
        connection(`Connection interrupted after event ${run.seq}. Reconnecting…`);
        await new Promise((resolve) => setTimeout(resolve, Math.min(10000, 500 * 2 ** retry++)));
      }
    }
  }

  async function cancelRun() {
    if (!active || !canOperate()) return;
    const subscription = active;
    try {
      const response = await runtimeFetch(`./api/runs/${subscription.run.id}/cancel`, {
        method: "POST",
        signal: subscription.controller.signal,
      });
      if (active !== subscription) return;
      if (response.status === 401) return askForKey();
      if (!response.ok) throw new Error(await responseError(response));
      const state = await response.json();
      if (active !== subscription) return;
      connection();
      attachRun(fromServer(state));
      if ($("#detail-dialog")?.open && detail?.id === state.id) openRun(lastRun);
    } catch (error) {
      if (active === subscription)
        notice(error.message || "Cancellation could not be confirmed.", cancelRun);
    }
  }

  async function executeRun(
    prompt,
    requestKey = crypto.randomUUID?.() || `${Date.now()}-${Math.random().toString(36).slice(2)}`,
  ) {
    const w = currentWorkflow();
    if (!w || !canOperate() || active || submitting) return;
    const person = identity;
    historyRequest++;
    submitting = true;
    $("#run-submit").disabled = true;
    $("#run-dialog").close();
    selectView("workflows");
    notice("");
    renderProgress();
    try {
      const response = await runtimeFetch("./api/runs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ workflow_id: w.id, prompt, request_key: requestKey }),
      });
      if (person !== identity) return;
      if (response.status === 401) {
        if (!shared) reconnectRun = { workflowId: w.id, prompt };
        askForKey();
        return;
      }
      if (!response.ok) throw new Error(await responseError(response));
      const state = await response.json();
      if (person !== identity) return;
      connection();
      attachRun(fromServer(state));
    } catch (error) {
      if (person === identity)
        notice(error.message || "Run creation could not be confirmed.", () => {
          if (identity !== person || active) return;
          selectedId = w.id;
          renderWorkflow();
          executeRun(prompt, requestKey);
        });
    } finally {
      if (person === identity) {
        submitting = false;
        $("#run-submit").disabled = false;
        renderProgress();
      }
    }
  }

  async function loadWorkflows() {
    if (loading || active) return;
    loading = true;
    catalogRequest = new AbortController();
    $("#auth-submit").disabled = true;
    setText("[data-runtime-status]", "Connecting");
    try {
      const response = await runtimeFetch("./api/workflows", {
        headers: { Accept: "application/json" },
        cache: "no-store",
        signal: catalogRequest.signal,
      });
      if (response.status === 401) {
        askForKey();
        return;
      }
      if (!response.ok) throw new Error(await responseError(response));
      const data = await response.json();
      if (!Array.isArray(data.workflows) || data.workflows.length === 0)
        throw new Error("No workflows are available.");
      workflows = data.workflows;
      if (!workflows.some((w) => w.id === selectedId)) selectedId = workflows[0].id;
      identity = data.identity;
      shared = data.shared;
      ready = true;
      await restoreRuns(catalogRequest.signal);
      if (!ready) return;
      setText(
        "[data-workspace-name]",
        identity.workspace === "local" ? "Local workspace" : identity.workspace,
      );
      window.ReviewDesk.connect({
        identity,
        shared,
        runtimeFetch,
        responseError,
        askForKey,
        selectView,
        notice,
      });
      let profiles = [],
        profileError = "";
      try {
        profiles = (await workspaceRequest("agent-profiles", { signal: catalogRequest.signal }))
          .profiles;
      } catch (error) {
        if (!ready) return;
        profileError = error.message;
      }
      connectTools(profiles, profileError);
      window.WorkspaceSearch.connect({ entries: searchEntries, selectView });
      window.ReviewDesk.show(view, location.hash.slice(1));
      setText("[data-runtime-status]", shared ? identity.role : "Local runtime");
      notice("");
      $("#auth-dialog").close();
    } catch (error) {
      ready = false;
      workflows = [];
      bearerKey = "";
      setText("[data-runtime-status]", "Disconnected");
      const message =
        error.name === "AbortError"
          ? "Connection cancelled."
          : error instanceof TypeError || error instanceof SyntaxError
            ? "Cannot connect to the Studio runtime. Start it with python -m aetheragents.studio, then reconnect."
            : error.message;
      setText("#auth-message", message);
      notice(message, loadWorkflows);
    } finally {
      loading = false;
      catalogRequest = null;
      $("#auth-submit").disabled = false;
      for (const el of all("[data-runtime-status]")) el.dataset.connected = String(ready);
      renderWorkflow();
      renderRuns();
      renderDirectory();
    }
    if (ready && reconnectRun) {
      const draft = reconnectRun;
      reconnectRun = null;
      if (selectedId === draft.workflowId) openRunDialog(draft.prompt);
    }
  }

  document.addEventListener("click", (event) => {
    const nav = event.target.closest("button[data-view]");
    if (nav) {
      event.preventDefault();
      selectView(nav.dataset.view);
      return;
    }
    const action = event.target.closest("[data-action]")?.dataset.action;
    if (action === "run") openRunDialog();
    if (action === "cancel-run") cancelRun();
    if (action === "history") selectView("history");
    if (action === "refresh") loadWorkflows();
    if (action === "close-dialog") event.target.closest("dialog")?.close();
  });
  document.addEventListener("studio:inspect-node", (event) => {
    const w = currentWorkflow();
    const n = w?.nodes.find((node) => node.id === event.detail?.id);
    if (n) openNode(w, n);
  });
  $("#workflow-select").addEventListener("change", (event) => {
    if (active) {
      event.target.value = selectedId;
      return;
    }
    selectedId = event.target.value;
    renderWorkflow();
  });
  $("#run-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const input = $("#run-prompt");
    const prompt = input.value.trim();
    if (!prompt || prompt.length > promptLimit) {
      input.setCustomValidity(`Enter a task between 1 and ${promptLimit} characters.`);
      input.reportValidity();
      return;
    }
    executeRun(prompt);
  });
  $("#run-prompt").addEventListener("input", (event) => event.target.setCustomValidity(""));
  $("#detail-dialog").addEventListener("close", () => {
    detail = null;
  });
  $("#auth-form").addEventListener("submit", (event) => {
    event.preventDefault();
    if (loading) return;
    const input = $("#runtime-key");
    const key = input.value.trim();
    input.value = "";
    if (!key) {
      setText("#auth-message", "Enter your runtime API key.");
      input.focus();
      return;
    }
    bearerKey = key;
    setText("#auth-message", "Connecting…");
    loadWorkflows();
  });
  $("#auth-dialog").addEventListener("close", () => {
    $("#runtime-key").value = "";
    if (!ready && catalogRequest && bearerKey) catalogRequest.abort();
  });
  for (const dialog of all("dialog"))
    dialog.addEventListener("click", (event) => {
      if (event.target !== dialog) return;
      const rect = dialog.getBoundingClientRect();
      if (
        event.clientX < rect.left ||
        event.clientX > rect.right ||
        event.clientY < rect.top ||
        event.clientY > rect.bottom
      )
        dialog.close();
    });
  $("#nav-toggle")?.addEventListener("click", () =>
    toggleNav(!document.body.classList.contains("nav-open")),
  );
  $("#nav-backdrop")?.addEventListener("click", () => {
    toggleNav(false);
    $("#nav-toggle").focus();
  });
  $(".skip").addEventListener("click", (event) => {
    event.preventDefault();
    toggleNav(false);
    $("#main").focus();
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && document.body.classList.contains("nav-open")) {
      toggleNav(false);
      $("#nav-toggle")?.focus();
    }
  });
  window.addEventListener("hashchange", () => selectView(location.hash.slice(1), false));
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && ready && !loading && !submitting) restoreRuns();
  });
  window.addEventListener("pagehide", () => {
    if (bearerKey || shared) lockWorkspace("Key required");
    bearerKey = "";
    $("#runtime-key").value = "";
    catalogRequest?.abort();
    detachRun();
  });
  window.addEventListener("pageshow", (event) => {
    if (event.persisted) loadWorkflows();
  });
  selectView(location.hash.slice(1), false);
  renderProgress();
  renderRuns();
  loadWorkflows();
})();
