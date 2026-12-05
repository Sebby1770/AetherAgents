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
    workflows: ["Workflow overview", "Run multi-agent workflows and inspect their execution."],
    history: ["Run history", "Inspect recent workflow runs, agent outputs and timing."],
    agents: ["Agent directory", "Explore the agents and responsibilities in this workspace."],
  };
  const stateNames = {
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
  let loading = false;
  let bearerKey = "";
  let reconnectRun = null;
  let catalogRequest = null;
  let detail = null;
  let view = "workflows";
  let runs = loadRuns();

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

  function saveRun(run) {
    // Merge recent entries from other tabs before replacing the bounded history.
    const merged = new Map([...loadRuns(), ...runs, run].map((entry) => [entry.id, entry]));
    runs = [...merged.values()].sort((a, b) => b.started - a.started).slice(0, savedLimit);
    try {
      localStorage.setItem(storeKey, JSON.stringify(runs));
    } catch {
      notice("Run history is available in this tab only. Browser storage is unavailable.");
    }
  }

  function currentWorkflow() {
    return workflows.find((w) => w.id === selectedId);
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
    view = Object.hasOwn(views, name) ? name : "workflows";
    all("[data-panel]").forEach((el) => {
      el.hidden = el.dataset.panel !== view;
    });
    all("[data-view]").forEach((el) => {
      const selected = el.dataset.view === view;
      el.classList.toggle("active", selected);
      el.classList.toggle("is-active", selected);
      if (selected) el.setAttribute("aria-current", "page");
      else el.removeAttribute("aria-current");
    });
    setText(
      "[data-current-view]",
      { workflows: "Workflows", history: "Run history", agents: "Agent directory" }[view],
    );
    setText("[data-page-title]", views[view][0]);
    setText("[data-page-description]", views[view][1]);
    document.title = `${views[view][0]} · AetherAgents Studio`;
    if (syncUrl && location.hash !== `#${view}`) history.pushState(null, "", `#${view}`);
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
        ...workflows.map((workflow) => new Option(workflow.name, workflow.id)),
      );
      select.value = selectedId;
    }
    setText("[data-workflow-name]", w?.name || "Workflow");
    setText(
      "[data-workspace-source]",
      w ? (w.source === "demo" ? "Offline demo" : "Python factory") : "Runtime offline",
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
    for (const btn of all('[data-action="run"]')) btn.disabled = !ready || Boolean(active);
    for (const btn of all('[data-action="cancel-run"]')) btn.hidden = !active;
    if ($("#workflow-select")) $("#workflow-select").disabled = !ready || Boolean(active);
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

  function openRun(run) {
    detail = { type: "run", id: run.id };
    const w = workflows.find((item) => item.id === run.workflowId);
    const meta = make("div", "detail-meta");
    meta.append(tag(run.status));
    if (run.sample) meta.append(make("span", "sample-label", "Example run"));
    else meta.append(make("span", "", `${shortTime(run.started)} · ${elapsed(run.duration)}`));
    const parts = [meta, section("Task prompt", run.prompt)];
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
    if (w && ready && !active) {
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
    if (!run.sample && run.status !== "running") {
      const download = make("button", "detail-action", "Download run JSON");
      download.type = "button";
      download.addEventListener("click", () => downloadRun(run));
      parts.push(download);
    }
    showDetail(run.name, parts);
  }

  function openRunDialog(prompt) {
    const w = currentWorkflow();
    if (!w || active || !ready) return;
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
    };
  }

  function applyEvent(run, event) {
    const w = currentWorkflow();
    if (event.type === "error")
      throw new Error(event.error?.message || "The runtime stopped the stream.");
    if (event.type === "started" || event.type === "result") {
      if (!event.result?.nodes || !w.nodes.every((n) => Object.hasOwn(event.result.nodes, n.id)))
        throw new Error("The runtime returned an incomplete workflow snapshot.");
      for (const n of w.nodes) run.nodes[n.id] = nodeSummary(event.result.nodes[n.id]);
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
        run.nodes[event.node_id] = nodeSummary(event.node);
      else throw new Error("Unrecognized workflow event.");
    }
    renderProgress();
    if ($("#detail-dialog")?.open && detail?.type === "node" && detail.workflowId === w.id) {
      const n = w.nodes.find((item) => item.id === detail.id);
      if (n) openNode(w, n);
    } else if ($("#detail-dialog")?.open && detail?.type === "run" && detail.id === run.id)
      openRun(run);
    return event.type === "result";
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

  function lockWorkspace(status) {
    ready = false;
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

  async function executeRun(prompt) {
    const w = currentWorkflow();
    if (!w || !ready || active) return;
    const controller = new AbortController();
    const run = {
      id: crypto.randomUUID?.() || `${Date.now()}-${Math.random().toString(36).slice(2)}`,
      workflowId: w.id,
      name: w.name,
      prompt,
      started: Date.now(),
      duration: null,
      status: "running",
      nodes: Object.fromEntries(w.nodes.map((n) => [n.id, { status: "pending" }])),
    };
    active = { run, controller };
    lastRun = run;
    $("#run-dialog").close();
    selectView("workflows");
    notice("");
    renderProgress();
    renderRuns();
    const began = performance.now();
    try {
      const response = await runtimeFetch(`./api/workflows/${encodeURIComponent(w.id)}/run`, {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/x-ndjson" },
        body: JSON.stringify({ prompt }),
        signal: controller.signal,
      });
      if (response.status === 401) {
        reconnectRun = { workflowId: w.id, prompt };
        askForKey();
        return;
      }
      if (!response.ok) throw new Error(await responseError(response));
      await readEvents(response, (event) => applyEvent(run, event));
    } catch (error) {
      const cancelled = controller.signal.aborted;
      run.status = cancelled ? "cancelled" : "failed";
      run.error = cancelled
        ? "Run cancelled by the user."
        : error.message || "Unable to complete this run.";
      for (const node of Object.values(run.nodes)) {
        if (node.status === "running" || node.status === "pending")
          node.status = cancelled ? "cancelled" : "interrupted";
      }
    } finally {
      run.duration = (performance.now() - began) / 1000;
      active = null;
      if (!reconnectRun) saveRun(run);
      renderProgress();
      renderRuns();
      if (run.status === "failed")
        notice(run.error || "A workflow node failed. Open the run for details.", () => {
          selectedId = w.id;
          renderWorkflow();
          openRunDialog(run.prompt);
        });
      if ($("#detail-dialog")?.open && detail?.type === "run" && detail.id === run.id) openRun(run);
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
      ready = true;
      setText("[data-runtime-status]", "Local runtime");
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
    const nav = event.target.closest("[data-view]");
    if (nav) {
      event.preventDefault();
      selectView(nav.dataset.view);
      return;
    }
    const action = event.target.closest("[data-action]")?.dataset.action;
    if (action === "run") openRunDialog();
    if (action === "cancel-run") active?.controller.abort();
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
  window.addEventListener("storage", (event) => {
    if (event.key === storeKey) {
      runs = loadRuns();
      renderRuns();
    }
  });
  window.addEventListener("pagehide", () => {
    if (bearerKey) lockWorkspace("Key required");
    bearerKey = "";
    $("#runtime-key").value = "";
    catalogRequest?.abort();
    active?.controller.abort();
  });
  window.addEventListener("pageshow", (event) => {
    if (event.persisted) loadWorkflows();
  });
  selectView(location.hash.slice(1), false);
  renderProgress();
  renderRuns();
  loadWorkflows();
})();
