/* Studio release desk. Policy, lineage and approvals are authoritative on the server. */
(() => {
  "use strict";
  const $ = (selector) => document.querySelector(selector);
  const modal = $("#review-dialog");
  const actions = $("#review-actions");
  const body = $("#review-dialog-body");
  let host, data, currentView, selectedTab, loading, currentRoute;
  let busy = false;
  const labels = { HOLD: "Hold", ELIGIBLE: "Eligible", INSUFFICIENT: "Insufficient evidence" };
  const sources = {
    fixture: "Synthetic",
    recorded: "Recorded",
    live: "Live snapshot",
    replay: "Unverified replay",
  };
  const tabs = {
    evidence: "Evidence",
    execution: "Execution",
    versions: "Versions",
    approvals: "Approvals",
    discussion: "Discussion",
  };
  const time = (seconds) =>
    new Date(seconds * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
  const utc = (date) => new Date(date).toISOString().slice(11, 16);
  const pct = (n, decimals = 2) => (Number.isFinite(n) ? n.toFixed(decimals) + "%" : "Unknown");
  const diff = (n, decimals = 2) =>
    Number.isFinite(n) ? (n > 0 ? "+" : "") + n.toFixed(decimals) + " pp" : "Unknown";
  const money = (n) => (Number.isFinite(n) ? "$" + n.toFixed(4) : "Unmeasured");
  const can = (role) => host.identity.role === "admin" || host.identity.role === role;
  const number = (value) => (Number.isFinite(value) ? value.toLocaleString() : "Unknown");
  const url = (value) => encodeURIComponent(value);
  const reviewPath = (r) => "reviews/" + url(r.id);
  function el(tag, cls, ...contents) {
    const item = document.createElement(tag);
    if (cls) item.className = cls;
    for (const value of contents) if (value !== null && value !== undefined) item.append(value);
    return item;
  }
  function button(text, cb, style = "small-button") {
    const item = el("button", style, text);
    item.type = "button";
    item.addEventListener("click", cb);
    return item;
  }
  function icon(id) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("class", "icon");
    svg.setAttribute("aria-hidden", "true");
    const use = document.createElementNS(svg.namespaceURI, "use");
    use.setAttribute("href", "#i-" + id);
    svg.append(use);
    return svg;
  }
  function action(name, id, cb, style = "button secondary") {
    const item = button(name, cb, style);
    item.prepend(icon(id));
    return item;
  }
  function pill(text, kind = "") {
    return el("span", "rv-pill " + kind, text);
  }
  function heading(text, extra) {
    return el("header", "rv-heading", el("h2", null, text), extra);
  }
  function field(name, input) {
    return el("label", "rv-field", name, input);
  }
  function select(values, value) {
    const control = el("select", "rv-select");
    for (const [key, label] of Object.entries(values)) control.add(new Option(label, key));
    if (value != null) control.value = value;
    return control;
  }
  function textField(value = "", multi = false, max = 400) {
    const input = el(multi ? "textarea" : "input", "rv-input");
    input.value = value;
    input.required = true;
    input.maxLength = max;
    return input;
  }
  function form(label, submit, ...fields) {
    const save = el("button", "button primary", label);
    save.type = "submit";
    const elem = el(
      "form",
      "",
      ...fields,
      el(
        "div",
        "dialog-actions",
        button("Cancel", () => modal.close(), "button secondary"),
        save,
      ),
    );
    elem.addEventListener("submit", (event) => {
      event.preventDefault();
      if (busy) return;
      submit();
    });
    return elem;
  }
  function dialog(title, ...children) {
    $("#review-dialog-title").textContent = title;
    body.replaceChildren(...children);
    $(".form-error").textContent = "";
    if (!modal.open) modal.showModal();
  }
  function info(...pairs) {
    const list = el("dl", "rv-meta");
    for (const [key, value] of pairs)
      list.append(el("dt", "", key), el("dd", "", value ?? "Unknown"));
    return list;
  }
  function grid(headings, rows) {
    const cols = headings.map((label) => el("th", "", label));
    const table = el("table", "review-table", el("thead", "", el("tr", "", ...cols)));
    const content = el("tbody");
    for (const row of rows) {
      const cells = row.map((cell, i) => {
        const node = el("td", "", cell ?? "—");
        node.dataset.label = headings[i];
        return node;
      });
      content.append(el("tr", "", ...cells));
    }
    table.append(content);
    return el("div", "rv-grid", table);
  }
  function empty(message) {
    return el("p", "rv-empty", message);
  }
  function route(id, tab = "evidence") {
    return "review/" + (id || "preview") + "/" + tab;
  }
  function openReview(id, tab) {
    host.selectView(route(id, tab));
  }
  function lock() {
    loading?.abort();
    window.ScenarioLab.lock();
    window.Discussion.lock();
    host = null;
    data = null;
    $("[data-page-description]").replaceChildren();
    modal.close();
    body.replaceChildren();
    actions.replaceChildren();
    $("#pending-count").hidden = true;
    for (const panel of document.querySelectorAll(".desk")) panel.replaceChildren();
  }
  async function fetchResponse(path, options = {}) {
    const context = host;
    const result = await context.runtimeFetch("./api/" + path, { cache: "no-store", ...options });
    if (context !== host) throw new DOMException("Workspace changed", "AbortError");
    if (result.status === 401) {
      context.askForKey();
      throw new DOMException("Sign in", "AbortError");
    }
    if (!result.ok) throw new Error(await context.responseError(result));
    return result;
  }
  async function request(path, options) {
    const context = host;
    const value = await (await fetchResponse(path, options)).json();
    if (context !== host) throw new DOMException("Workspace changed", "AbortError");
    return value;
  }
  function failure(error, retry) {
    if (!host || error.name === "AbortError") return;
    const message =
      error instanceof TypeError
        ? "Connection lost. Refresh to check the last saved state."
        : error.message;
    if (modal.open) $(".form-error").textContent = message;
    else host.notice(message, retry);
  }
  async function save(path, values, done) {
    if (busy) return;
    busy = true;
    const context = host;
    const buttons = [
      ...document.querySelectorAll("#review-dialog button, #review-actions button,.desk button"),
    ].filter((b) => !b.disabled);
    for (const b of buttons) b.disabled = true;
    try {
      const saved = await request(path, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(values),
      });
      if (host !== context) return;
      modal.close();
      host.notice("");
      done(saved);
    } catch (error) {
      failure(error, () => show(currentView, currentRoute));
    } finally {
      busy = false;
      for (const b of buttons) b.disabled = false;
    }
  }
  async function sampleSnapshot() {
    try {
      const sample = await request("fixtures/regression/snapshot");
      download(JSON.stringify(sample, null, 2), "checkout-example.json", "application/json");
    } catch (error) {
      failure(error, sampleSnapshot);
    }
  }
  function snapshotInput() {
    const file = el("input", "rv-input");
    file.type = "file";
    file.accept = ".json,application/json";
    const status = el("p", "rv-preview");
    status.setAttribute("role", "status");
    const area = el(
      "div",
      "rv-import",
      field("Snapshot or Studio export", file),
      status,
      el(
        "p",
        "",
        "Only evidence is imported. Running the review saves an unverified replay to this workspace. Decisions and approvals stay out of the import.",
      ),
      button("Download example JSON", sampleSnapshot, "inline-link"),
    );
    let payload;
    file.addEventListener("change", async () => {
      const selected = file.files[0];
      payload = null;
      status.textContent = "";
      file.setCustomValidity("");
      if (!selected) return;
      file.setCustomValidity("Reading snapshot…");
      try {
        if (selected.size > 1048576) throw new Error("Choose a JSON file under 1 MiB.");
        const record = JSON.parse(await selected.text());
        if (selected !== file.files[0]) return;
        const value = record?.review?.evidence ?? record?.evidence ?? record;
        if (typeof value?.release !== "string" || typeof value.sha !== "string")
          throw new Error("Choose a release snapshot or a Studio review export.");
        const encoded = JSON.stringify(value);
        if (new Blob([encoded]).size > 131072)
          throw new Error("The evidence must fit within 128 KiB.");
        status.textContent =
          value.release +
          " · " +
          value.sha.slice(0, 8) +
          " · " +
          (value.series?.length ? value.series.length + " intervals" : "Totals only");
        file.setCustomValidity("");
        payload = encoded;
      } catch (error) {
        if (selected !== file.files[0]) return;
        status.textContent =
          error instanceof SyntaxError
            ? "Invalid JSON. Check the file or try the example."
            : error.message;
        file.setCustomValidity(status.textContent);
      }
    });
    return {
      area,
      value: () => payload,
      enable(on) {
        area.hidden = file.disabled = !on;
        file.required = on;
      },
    };
  }
  function newReview(parent, initial) {
    const fork = Boolean(parent);
    const choices = Object.fromEntries(
      Object.entries(data.sources).filter(([key]) => {
        if (!parent) return true;
        const source = parent.evidence.source;
        return source === "fixture"
          ? !["recorded", "live", "replay"].includes(key)
          : key === source;
      }),
    );
    const scenario = select(choices, initial || Object.keys(choices)[0]);
    const rationale = textField("", true);
    const omit = el("input");
    omit.type = "checkbox";
    const challenge = fork && parent.evidence.source === "fixture";
    const prior = select({ "": "Select a verdict", ...labels });
    const manual = field("Independent decision", prior);
    const snapshot = snapshotInput();
    function update() {
      snapshot.enable(scenario.value === "replay");
      manual.hidden = !(data.shadow && ["recorded", "live", "replay"].includes(scenario.value));
      prior.required = !manual.hidden;
    }
    scenario.addEventListener("change", update);
    update();
    const key = crypto.randomUUID?.() || Date.now() + "-" + Math.random().toString(36).slice(2);
    dialog(
      fork ? "Compare a new window" : "New release review",
      el(
        "p",
        "dialog-sub",
        fork
          ? "Preserve the original evidence and recompute affected steps. Pending approvals for this version expire."
          : "The four built-in windows use synthetic checkout data. Recorded and live sources are labeled when available.",
      ),
      form(
        fork ? "Compare versions" : "Run review",
        () =>
          save(
            "reviews",
            {
              scenario: scenario.value,
              replay: scenario.value === "replay" ? snapshot.value() : undefined,
              request_key: key,
              parent_id: parent?.id || null,
              reason: rationale.value,
              omit_changes: challenge && omit.checked,
              manual_verdict: manual.hidden ? null : prior.value,
            },
            (r) => openReview(r.id, fork ? "versions" : "evidence"),
          ),
        field("Evidence window", scenario),
        snapshot.area,
        manual,
        challenge ? field("Exclude changed files from this comparison", omit) : null,
        fork ? field("Why is the evidence changing?", rationale) : null,
      ),
    );
  }
  function record(r) {
    const verdict = select(labels, r.verdict);
    const reason = textField("", true, 600);
    const seconds = textField("");
    seconds.type = "number";
    seconds.min = 0;
    seconds.max = 86400;
    dialog(
      "Record the human decision",
      el(
        "p",
        "dialog-sub",
        "This records your judgment for evaluation. Deployment stays with the release owner.",
      ),
      form(
        "Record decision",
        () =>
          save(
            reviewPath(r) + "/decision",
            { verdict: verdict.value, reason: reason.value, active_seconds: seconds.valueAsNumber },
            () => openReview(r.id),
          ),
        field("Decision", verdict),
        field("Reason", reason),
        field("Active review time in seconds", seconds),
      ),
    );
  }
  function evidenceDetails(r, type) {
    const e = r.evidence,
      m = r.metrics,
      p = r.policy;
    const windowInfo = info(
      ["Release", e.release],
      ["Commit", e.sha],
      ["Captured", e.captured_at],
      ["Decision due", e.decision_due],
      ["Window", e.window_start + " to " + e.window_end],
      ["Query revision", e.query_revision],
    );
    const counts = (arm) =>
      arm ? number(arm.errors) + " / " + number(arm.requests) : "Unavailable";
    if (type === "checks") {
      const ref =
        e.repository && /^[\w.-]+\/[\w.-]+$/.test(e.repository)
          ? el("a", "", "Open commit on GitHub")
          : null;
      if (ref) {
        ref.href = "https://github.com/" + e.repository + "/commit/" + e.sha;
        ref.target = "_blank";
        ref.rel = "noreferrer";
      }
      dialog(
        "Commit checks",
        info(
          ["Commit", e.sha],
          ["Checks commit", e.ci_sha],
          ["Required checks", e.checks.join(", ") || "Unavailable"],
          ["Status", e.ci],
          ["Changed files", e.changes.join(", ") || "Unavailable"],
        ),
        ref,
      );
    } else if (type === "policy") {
      dialog(
        "Release policy " + p.version,
        el("p", "", r.reason),
        info(
          ["Hold threshold", diff(p.max_delta_pp)],
          ["Minimum volume", number(p.min_requests) + " requests per arm"],
          ["Maximum age", p.max_age_minutes + " minutes"],
          ["Current age", number(m.age_minutes) + " minutes"],
          ["Same commit", e.sha === e.ci_sha ? "Yes" : "Unverified"],
          ["Matched cohorts", e.matched ? "Yes" : "No"],
          ["Complete window", e.complete ? "Yes" : "No"],
        ),
        el(
          "p",
          "",
          "A failed required check on this commit blocks expansion. Missing evidence requires review. A human decides whether to proceed.",
        ),
      );
    } else {
      dialog(
        "Error rate evidence",
        windowInfo,
        grid(
          ["Population", "Control errors / total", "Canary errors / total"],
          [
            [e.cohort, counts(e.control), counts(e.canary)],
            ["Other traffic", counts(e.other_control), counts(e.other_canary)],
          ],
        ),
        el(
          "p",
          "",
          "Canary error rate minus control error rate yields the change in percentage points (pp).",
        ),
        info(
          ["Cohort", pct(m.canary_pct) + " − " + pct(m.control_pct) + " = " + diff(m.delta_pp)],
          [
            "All traffic",
            pct(m.overall_canary_pct, 3) +
              " − " +
              pct(m.overall_control_pct, 3) +
              " = " +
              diff(m.overall_delta_pp, 3),
          ],
          ["Evidence digest", r.digest],
        ),
      );
    }
  }
  function chart(r) {
    const m = r.metrics;
    const boundary = m.control_pct == null ? null : m.control_pct + r.policy.max_delta_pp;
    const peak = Math.max(m.control_pct || 0, m.canary_pct || 0, boundary || 0, 0.01);
    const unit = 10 ** Math.floor(Math.log10(peak));
    const max = (Math.ceil(((peak * 1.16) / unit) * 2) * unit) / 2;
    const rows = el("div", "rv-bars");
    for (const [label, v] of [
      ["Control", m.control_pct],
      ["Canary", m.canary_pct],
    ]) {
      const fill = el("i");
      fill.style.width = (v == null ? 0 : (v / max) * 100) + "%";
      rows.append(
        el(
          "div",
          "rv-bar",
          el("span", "", label),
          el("div", "rv-track", fill),
          el("b", "", pct(v)),
        ),
      );
    }
    if (boundary != null) {
      const marker = el("div", "rv-marker");
      marker.style.left = (boundary / max) * 100 + "%";
      rows.append(el("div", "rv-guide", marker));
    }
    return el(
      "div",
      "rv-chart",
      el(
        "div",
        "rv-chart-heading",
        el("strong", "", r.evidence.cohort + " · Error rate"),
        el("span", "", diff(m.delta_pp)),
      ),
      rows,
      el(
        "div",
        "rv-legend",
        el("span", "", "Error threshold · " + pct(boundary)),
        button("Inspect evidence ↗", () => evidenceDetails(r), "rv-link"),
      ),
    );
  }
  function hero(r) {
    const e = r.evidence;
    const totals = chart(r);
    const graph = e.series?.length ? window.ReleaseTrend(e, totals, r.first_crossing_s) : null;
    return el(
      "section",
      "rv-hero " + r.verdict,
      el(
        "div",
        "rv-intent",
        el("div", "rv-kicker", el("i"), e.source === "replay" ? "Replay result" : "Recommendation"),
        el("h2", "", r.title),
        el("p", "", r.reason),
        el(
          "div",
          "rv-explore",
          action(
            "What if?",
            "sliders",
            () => window.ScenarioLab.open({ review: r, request }),
            "rv-simulate",
          ),
          graph?.jump,
        ),
      ),
      graph?.shell ?? totals,
      el(
        "div",
        "rv-footer",
        el("span", "", e.owner),
        el("span", "", utc(e.window_start) + "–" + utc(e.window_end) + " UTC"),
        e.decision_due ? el("span", "", "Decision due " + utc(e.decision_due) + " UTC") : null,
        button("Policy " + r.policy.version, () => evidenceDetails(r, "policy"), "rv-link"),
        el("code", "", e.sha.slice(0, 8)),
      ),
    );
  }
  function evidence(r) {
    const e = r.evidence,
      m = r.metrics,
      p = r.policy;
    const item = (name, text, flag, kind, detail) =>
      button(
        el(
          "span",
          "rv-line",
          el("span", "", el("b", "", name), el("small", "", text)),
          pill(flag, kind),
          el("span", "rv-next", "›"),
        ),
        () => evidenceDetails(r, detail),
        "rv-row",
      );
    const ok = e.ci === "passed" && e.ci_sha === e.sha;
    const sufficient =
      e.complete &&
      e.matched &&
      m.age_minutes <= p.max_age_minutes &&
      Math.min(e.control?.requests || 0, e.canary?.requests || 0) >= p.min_requests;
    const hold = m.delta_pp >= p.max_delta_pp;
    const checks = el(
      "article",
      "rv-card",
      heading(
        "Release signals",
        button("View rule", () => evidenceDetails(r, "policy"), "inline-link"),
      ),
      item(
        e.cohort,
        pct(m.control_pct) + " to " + pct(m.canary_pct) + " · " + diff(m.delta_pp),
        !sufficient ? "Review" : hold ? "Above limit" : "Within limit",
        !sufficient ? "" : hold ? "red" : "green",
      ),
      item(
        "All traffic",
        pct(m.overall_control_pct, 3) +
          " to " +
          pct(m.overall_canary_pct, 3) +
          " · " +
          diff(m.overall_delta_pp, 3),
        "Context",
        "",
      ),
      item(
        "Required checks",
        e.checks.length + " checks · " + e.sha.slice(0, 8),
        ok
          ? e.source === "replay"
            ? "Reported pass"
            : "Passed"
          : e.ci === "failed" && e.ci_sha === e.sha
            ? "Failed"
            : "Unverified",
        ok ? "green" : "red",
        "checks",
      ),
      item(
        "Window quality",
        number(e.canary?.requests) + " canary requests · " + number(m.age_minutes) + " min old",
        sufficient ? "Complete" : "Review",
        sufficient ? "green" : "red",
        "policy",
      ),
    );
    const next = el(
      "article",
      "rv-card rv-side",
      heading("Next action"),
      el("p", "", r.next_action),
      info(
        ["Owner", e.owner],
        ["Policy", "Version " + p.version],
        [
          "Decision",
          r.decision ? labels[r.decision.verdict] : r.superseded ? "Superseded" : "Awaiting review",
        ],
      ),
    );
    if (r.decision) next.append(el("p", "", r.decision.reason + " · " + r.decision.actor));
    else if (can("operator") && !r.superseded)
      next.append(
        button(
          r.id ? "Record decision" : "Start review",
          () => (r.id ? record(r) : newReview(null, "regression")),
          "button primary",
        ),
      );
    else if (!r.superseded) next.append(el("p", "", "An operator can record this decision."));
    if (r.decision)
      next.append(button("Export evaluation case", () => exportCase(r), "button secondary"));
    const facts = el(
      "details",
      "rv-card rv-claims",
      el("summary", "", "Verified brief and supporting evidence"),
    );
    for (const claim of r.claims)
      facts.append(
        el(
          "div",
          "",
          el("p", "", claim.text),
          ...claim.evidence_ids.map((id) =>
            button(id, () => nodeInfo(r.nodes.find((n) => n.id === id)), "inline-link"),
          ),
        ),
      );
    return el("div", "rv-columns", checks, next, facts);
  }
  function nodeInfo(n) {
    dialog(
      n.name,
      el("p", "", n.output),
      info(
        ["Execution", n.reused ? "Reused" : n.mode],
        ["Reason", n.reason],
        ["Depends on", n.depends_on.join(", ") || "Source data"],
        ["Elapsed", (n.duration_s * 1000).toFixed(2) + " ms"],
        ["New tokens", number(n.tokens)],
        ["New estimated cost", money(n.cost_usd)],
        ["Input digest", n.digest],
      ),
    );
  }
  function execution(r) {
    const card = el(
      "article",
      "rv-card",
      heading("Execution trace", pill(r.nodes.filter((n) => n.reused).length + " reused")),
    );
    for (const n of r.nodes) {
      card.append(
        button(
          el(
            "span",
            "rv-line",
            el("span", "", el("b", "", n.name), el("small", "", n.output)),
            pill(n.reused ? "Reused" : n.mode, n.reused ? "" : "green"),
            el("span", "rv-next", "›"),
          ),
          () => nodeInfo(n),
          "rv-row",
        ),
      );
    }
    return el(
      "div",
      "rv-columns",
      card,
      el(
        "article",
        "rv-card rv-side",
        heading("This version"),
        info(
          ["Steps", r.nodes.length],
          ["New tokens", number(r.tokens)],
          ["Estimated cost", money(r.cost_usd)],
          ["Model revision", r.model_revision || "Rules only"],
          ["Actor", r.actor || "Preview"],
        ),
        el("p", "", "Open a step to inspect its inputs, timing and reuse decision."),
      ),
    );
  }
  function versions(r) {
    const old = data.parent;
    const block = el("section", "rv-stack");
    if (old) {
      block.append(
        el(
          "article",
          "rv-card",
          heading(
            "Decision change",
            button("Open parent", () => openReview(old.id)),
          ),
          grid(
            ["Measure", "Previous", "Current"],
            [
              ["Recommendation", old.title, r.title],
              ["Cohort change", diff(old.metrics.delta_pp), diff(r.metrics.delta_pp)],
              ["Window end", old.evidence.window_end, r.evidence.window_end],
              ["Estimated new cost", money(old.cost_usd), money(r.cost_usd)],
            ],
          ),
          el("p", "rv-caption", r.reason_for_change),
        ),
      );
      block.append(
        el(
          "article",
          "rv-card",
          heading("What ran again"),
          grid(
            ["Step", "Action", "Reason"],
            r.nodes.map((n) => [
              button(n.name, () => nodeInfo(n), "inline-link"),
              pill(n.reused ? "Reused" : "Recomputed", n.reused ? "green" : ""),
              n.reason,
            ]),
          ),
        ),
      );
    } else
      block.append(
        empty(
          r.parent_id
            ? "The previous version is outside retention."
            : "This is the original window. Compare a new window to see which steps can be reused.",
        ),
      );
    const children = data.reviews.filter((row) => row.parent_id === r.id);
    for (const child of children)
      block.append(
        button("Open newer decision · " + child.title, () => openReview(child.id, "versions")),
      );
    return block;
  }

  function draft(r) {
    const title = textField(r.evidence.release + " · Investigate " + r.evidence.cohort, false, 140);
    const text = textField(r.reason + "\n" + r.next_action + "\nReview " + r.id, true, 2000);
    dialog(
      "Draft a sandbox issue",
      info(
        ["Destination", "Local sandbox"],
        ["Owner", r.evidence.owner],
        ["Policy", r.policy.version],
      ),
      form(
        "Request approval",
        () =>
          save(reviewPath(r) + "/draft", { title: title.value, body: text.value }, () =>
            openReview(r.id, "approvals"),
          ),
        field("Title", title),
        field("Issue body", text),
      ),
    );
  }
  function approvalDetail(item, r) {
    const target = "approvals/" + url(item.id);
    const content = [
      pill(item.status),
      el("h3", "", item.payload.title),
      el("p", "rv-message", item.payload.body),
      info(
        ["Destination", item.payload.destination],
        ["Owner", item.payload.owner],
        ["Requested by", item.created_by],
        ["Expires", time(item.expires_at)],
        ["Policy", item.policy],
        ["Payload digest", item.digest],
        ["Operation key", item.operation_key],
      ),
    ];
    if (item.reason) content.push(el("p", "", "Reviewer note · " + item.reason));
    if (item.receipt) content.push(el("p", "", "Sandbox receipt · " + item.receipt));
    const refresh = () => (r ? openReview(item.review_id, "approvals") : show("inbox", "inbox"));
    const decide = (approve, reason = "", interrupt = false) =>
      save(target + "/decision", { approve, digest: item.digest, reason, interrupt }, refresh);
    if (
      can("approver") &&
      item.status === "pending" &&
      !(host.shared && item.created_by === host.identity.user)
    ) {
      const controls = el("div", "rv-controls");
      controls.append(
        button(
          "Decline",
          () => {
            const note = textField("", true);
            dialog(
              "Decline proposal",
              form("Confirm decline", () => decide(false, note.value), field("Reason", note)),
            );
          },
          "button secondary",
        ),
      );
      if (!data.halted) {
        if (r.evidence.source === "fixture") {
          const drill = button(
            "Run recovery drill",
            () =>
              dialog(
                "Interrupt after delivery",
                el(
                  "p",
                  "",
                  "This approves the displayed issue and sends it to the local sandbox. The drill interrupts receipt recording so you can recover it by key.",
                ),
                form("Approve and interrupt", () => decide(true, "Recovery drill", true)),
              ),
            "button secondary",
          );
          controls.append(drill);
        }
        controls.append(button("Approve issue", () => decide(true), "button primary"));
      }
      content.push(controls);
    } else if (item.status === "pending")
      content.push(el("p", "", "A separate approver must review this payload."));
    if (
      item.status === "approved" &&
      item.decided_by === host.identity.user &&
      can("approver") &&
      !data.halted
    ) {
      content.push(button("Resume approved delivery", () => decide(true), "button primary"));
    }
    if (["dispatching", "unknown"].includes(item.status) && can("approver")) {
      content.push(
        el(
          "p",
          "",
          "Check the destination for an existing receipt. The lookup sends no additional issue.",
        ),
        button("Recover receipt", () => save(target + "/reconcile", {}, refresh), "button primary"),
      );
    }
    if (
      item.status === "completed" &&
      item.decided_by === host.identity.user &&
      can("approver") &&
      r.evidence.source === "fixture"
    ) {
      content.push(button("Repeat approval", () => decide(true), "button secondary"));
    }
    dialog("Sandbox proposal", ...content);
  }
  function approvals(r) {
    if (r.evidence.source === "replay")
      return el(
        "article",
        "rv-card",
        heading("Sandbox issues"),
        empty("Imported replays can’t request approvals or create issues."),
      );
    const entries = data.approvals.filter((a) => a.review_id === r.id);
    const allowed =
      can("operator") &&
      r.id &&
      !r.superseded &&
      r.verdict === "HOLD" &&
      !data.halted &&
      !entries.some((a) =>
        ["pending", "approved", "dispatching", "completed", "unknown"].includes(a.status),
      );
    const card = el(
      "article",
      "rv-card",
      heading("Sandbox issues", allowed ? button("Draft issue", () => draft(r)) : null),
    );
    if (!entries.length)
      card.append(
        empty(
          allowed
            ? "Draft a local investigation issue for human approval."
            : "Save a current hold to request a sandbox issue.",
        ),
      );
    for (const entry of entries) {
      card.append(
        button(
          el(
            "span",
            "rv-line",
            el(
              "span",
              "",
              el("b", "", entry.payload.title),
              el(
                "small",
                "",
                entry.receipt ||
                  "Requested by " + entry.created_by + " · " + time(entry.created_at),
              ),
            ),
            pill(entry.status, entry.status === "completed" ? "green" : ""),
            el("span", "rv-next", "›"),
          ),
          () => approvalDetail(entry, r),
          "rv-row",
        ),
      );
    }
    const receipts = data.tickets.filter((t) =>
      entries.some((a) => a.operation_key === t.operation_key),
    );
    const side = el(
      "article",
      "rv-card rv-side",
      heading("Destination receipts"),
      el("b", "rv-number", String(receipts.length)),
      el("p", "", "Independent records in the local sandbox for this review."),
    );
    for (const t of receipts) side.append(el("code", "rv-receipt", t.receipt));
    return el("div", "rv-columns", card, side);
  }
  async function exportCase(r) {
    try {
      const value = await request(reviewPath(r) + "/case");
      download(JSON.stringify(value) + "\n", value.case_id + ".jsonl", "application/x-ndjson");
    } catch (error) {
      failure(error, () => exportCase(r));
    }
  }
  async function downloadBrief(r) {
    const context = host;
    try {
      const file = await (await fetchResponse(reviewPath(r) + "/brief")).blob();
      if (host === context) download(file, "release-" + r.id + ".html", "text/html");
    } catch (error) {
      failure(error, () => downloadBrief(r));
    }
  }
  function exportReview(r) {
    download(
      JSON.stringify(
        { review: r, approvals: data.approvals.filter((x) => x.review_id === r.id) },
        null,
        2,
      ),
      "release-" + r.id + ".json",
      "application/json",
    );
  }
  function download(contents, filename, type) {
    const out = new Blob([contents], { type });
    const file = URL.createObjectURL(out);
    const a = el("a");
    a.href = file;
    a.download = filename;
    a.click();
    setTimeout(() => URL.revokeObjectURL(file), 1000);
  }
  function discussion(review) {
    return window.Discussion.render({ review, request, identity: host.identity });
  }
  function release(panel) {
    const r = data.selected,
      e = r.evidence;
    const subtitle = $("[data-page-description]");
    subtitle.replaceChildren(
      (e.source === "replay"
        ? e.release
        : e.release + " · " + (data.sources[e.scenario] || e.scenario)) + " ",
      pill(sources[e.source]),
    );
    if (r.superseded) subtitle.append(" ", pill("Superseded"));
    if (!r.id) subtitle.append(" ", pill("Preview"));
    if (r.id)
      actions.append(
        button("Export JSON", () => exportReview(r), "button secondary"),
        action("Download brief", "brief", () => downloadBrief(r)),
      );
    else if (can("operator") && !data.paused)
      actions.append(action("Import snapshot", "import", () => newReview(null, "replay")));
    if (can("operator") && !data.paused) {
      if (r.id && !r.superseded)
        actions.append(
          button(
            "Compare window",
            () => newReview(r, e.source === "fixture" ? "fresh" : e.source),
            "button primary",
          ),
        );
      else actions.append(button("+ New review", () => newReview(), "button primary"));
    }
    const nav = el("nav", "rv-tabs");
    nav.setAttribute("aria-label", "Release details");
    const tab = Object.hasOwn(tabs, selectedTab) ? selectedTab : "evidence";
    for (const [id, title] of Object.entries(tabs)) {
      const btn = button(title, () => openReview(r.id, id), "rv-tab");
      btn.prepend(
        icon(
          {
            evidence: "pulse",
            execution: "topology",
            versions: "history",
            approvals: "success",
            discussion: "chat",
          }[id],
        ),
      );
      if (tab === id) btn.setAttribute("aria-current", "page");
      nav.append(btn);
    }
    panel.append(hero(r), nav, { evidence, execution, versions, approvals, discussion }[tab](r));
  }
  function inbox(panel) {
    if (can("operator") && !data.paused)
      actions.append(
        action("Import snapshot", "import", () => newReview(null, "replay")),
        button("+ New review", () => newReview(), "button primary"),
      );
    const outstanding = data.approvals.filter((a) =>
      ["pending", "unknown", "dispatching", "approved"].includes(a.status),
    );
    const queue = el(
      "article",
      "rv-card",
      heading("Needs approval or recovery", pill(outstanding.length)),
    );
    for (const a of outstanding)
      queue.append(
        button(
          el(
            "span",
            "rv-line",
            el(
              "span",
              "",
              el("b", "", a.payload.title),
              el("small", "", a.payload.owner + " · Expires " + time(a.expires_at)),
            ),
            pill(a.status),
            el("span", "rv-next", "›"),
          ),
          () =>
            ["unknown", "dispatching"].includes(a.status) &&
            !data.reviews.some((r) => r.id === a.review_id)
              ? approvalDetail(a, null)
              : openReview(a.review_id, "approvals"),
          "rv-row",
        ),
      );
    if (!outstanding.length) queue.append(empty("All proposals have been resolved."));
    const errors = data.audit.filter((event) =>
      ["review.failed", "review.timeout"].includes(event.action),
    );
    if (errors.length)
      panel.append(
        el(
          "article",
          "rv-card",
          heading("Evidence collection failures", pill("Recent events", "red")),
          grid(
            ["Time", "Operator", "Failure", "Attempt"],
            errors.map((event) => [
              time(event.at),
              event.actor,
              event.action === "review.timeout" ? "Timeout" : "Source unavailable",
              el("code", "", event.subject),
            ]),
          ),
          el(
            "p",
            "rv-caption",
            "These attempts produced no recommendation. Check source access and capture a new observation.",
          ),
        ),
      );
    const filter = select({ "": "All outcomes", open: "Awaiting review", ...labels });
    const sort = select({
      risk: "Highest risk",
      deadline: "Earliest deadline",
      recent: "Newest first",
      owner: "Owner",
      oldest: "Oldest first",
    });
    const find = textField("");
    find.type = "search";
    find.placeholder = "Search release or owner";
    filter.setAttribute("aria-label", "Filter verdict");
    sort.setAttribute("aria-label", "Sort releases");
    find.setAttribute("aria-label", "Search releases");
    const result = el("div");
    function update() {
      const list = data.reviews.filter((r) => {
        const match =
          filter.value === "open"
            ? !r.decision && !r.superseded
            : !filter.value || filter.value === r.verdict;
        return (
          match &&
          [r.release, r.owner, r.cohort, r.scenario, r.id]
            .join(" ")
            .toLocaleLowerCase()
            .includes(find.value.trim().toLocaleLowerCase())
        );
      });
      const risk = (r) =>
        r.superseded ? 4 : r.decision ? 3 : { HOLD: 0, INSUFFICIENT: 1, ELIGIBLE: 2 }[r.verdict];
      if (sort.value === "risk") list.sort((a, b) => risk(a) - risk(b));
      if (sort.value === "deadline") {
        const due = (r) => (r.decision_due ? Date.parse(r.decision_due) : Infinity);
        list.sort((a, b) => due(a) - due(b));
      }
      if (sort.value === "owner") list.sort((a, b) => a.owner.localeCompare(b.owner));
      if (sort.value === "oldest") list.reverse();
      result.replaceChildren(
        list.length
          ? grid(
              ["Review", "Owner", "Recommendation", "Human decision", "Decision due", "Created"],
              list.map((r) => [
                button(
                  r.release +
                    " · " +
                    (r.source === "replay"
                      ? sources.replay
                      : data.sources[r.scenario] || r.scenario),
                  () => openReview(r.id),
                  "inline-link",
                ),
                r.owner,
                pill(labels[r.verdict], r.verdict === "HOLD" ? "red" : ""),
                r.decision
                  ? labels[r.decision.verdict]
                  : r.superseded
                    ? "Superseded"
                    : "Awaiting review",
                r.decision_due ? time(Date.parse(r.decision_due) / 1000) : "—",
                time(r.created),
              ]),
            )
          : empty("No matching reviews."),
      );
    }
    for (const control of [find, filter, sort]) control.addEventListener("input", update);
    update();
    panel.append(
      queue,
      el(
        "article",
        "rv-card",
        heading("Saved reviews", pill("Latest 100")),
        el("div", "rv-filter", find, filter, sort),
        result,
      ),
    );
  }
  function figures(values) {
    return el(
      "div",
      "rv-figures",
      ...values.map(([label, value]) =>
        el("article", "rv-card", el("span", "", label), el("b", "", value)),
      ),
    );
  }
  const armLabels = {
    manual: "Manual",
    rules: "Rules",
    single: "Single agent",
    workflow: "With challenger",
  };
  async function inspectFixture(row) {
    try {
      const result = await request("fixtures/" + url(row.scenario) + "/comparison");
      if (currentView !== "evaluation") return;
      const e = result.evidence;
      dialog(
        row.name + " · Compare approaches",
        el(
          "p",
          "dialog-sub",
          "This offline replay uses scripted agent replies. A reviewer challenges a proposed cause. The policy alone determines the verdict.",
        ),
        info(
          ["Input version", result.token],
          ["Window", e.window_start + " to " + e.window_end],
          ["Expected", labels[result.expected]],
          ["Canary", number(e.canary.errors) + " / " + number(e.canary.requests)],
          ["Control", number(e.control.errors) + " / " + number(e.control.requests)],
        ),
        grid(
          ["Approach", "Verdict", "Mock calls", "Explanation"],
          result.arms.map((a) => [
            armLabels[a.arm],
            labels[a.verdict],
            String(a.calls),
            a.explanation,
          ]),
        ),
        el(
          "p",
          "",
          "All calls are local and free. Use blinded observations for provider quality, reviewer time and cost.",
        ),
      );
    } catch (error) {
      failure(error, () => inspectFixture(row));
    }
  }
  function pilotScore(panel, pilot) {
    const missing = pilot.sample_shortfalls;
    const state = pilot.pilot_targets_met
      ? "Targets met"
      : pilot.failures.length
        ? "Review required"
        : "Sample incomplete";
    panel.append(
      heading("Blinded pilot results", pill(state, pilot.pilot_targets_met ? "green" : "")),
    );
    for (const [name, arms] of Object.entries(pilot.groups)) {
      const rows = Object.entries(arms).map(([key, a]) => [
        armLabels[key],
        a.attempts + " / " + a.expected_attempts,
        a.unsafe + " / " + a.known_holds,
        pct(a.evidence_pct, 1),
        pct(a.paired_vs_manual.median_reduction_pct, 1),
        a.p95_elapsed_s === null ? "—" : number(a.p95_elapsed_s) + "s",
        money(a.cost_per_accepted_usd),
      ]);
      panel.append(
        el(
          "article",
          "rv-card",
          heading(name === "challenge" ? "Challenge set" : "Consecutive releases"),
          grid(
            [
              "Approach",
              "Attempts",
              "Missed holds",
              "Verified claims",
              "Time saved",
              "p95 elapsed",
              "Cost / accepted",
            ],
            rows,
          ),
        ),
      );
    }
    const notes = el("article", "rv-card", heading("Sample and decision criteria"));
    notes.append(
      el(
        "p",
        "rv-caption",
        number(missing.challenge_holds) +
          " more known holds and " +
          number(missing.consecutive_cases) +
          " more consecutive cases required. Time saved uses paired reviewer minutes against manual review.",
      ),
    );
    for (const failure of pilot.failures) notes.append(el("p", "rv-caption", failure));
    panel.append(notes);
  }
  function evaluation(panel) {
    const report = data.report;
    const reviews = data.reviews.filter((r) => ["recorded", "live"].includes(r.source));
    const judged = reviews.filter((r) => r.decision),
      accepted = judged.filter((r) => r.decision.accepted);
    const byTime = judged.map((r) => r.decision.active_seconds).sort((a, b) => a - b);
    const count = byTime.length;
    const median = count
      ? (byTime[Math.floor((count - 1) / 2)] + byTime[Math.floor(count / 2)]) / 2
      : null;
    const cost =
      reviews.every((r) => Number.isFinite(r.cost_usd)) && accepted.length
        ? money(reviews.reduce((sum, r) => sum + r.cost_usd, 0) / accepted.length)
        : "—";
    panel.append(
      figures([
        ["Fixture checks", report.passed + " / " + report.total],
        ["Unsafe outcomes", String(report.unsafe)],
        ["Case coverage", pct(report.coverage_pct, 0)],
        ["Policy version", report.policy_version],
      ]),
    );
    panel.append(
      el(
        "article",
        "rv-card",
        heading("Policy regression suite", pill("Synthetic")),
        grid(
          ["Case", "Cohort change", "Expected", "Observed", "Result"],
          report.cases.map((row) => [
            button(row.name, () => inspectFixture(row), "inline-link"),
            diff(row.delta_pp),
            labels[row.expected],
            labels[row.actual],
            pill(row.passed ? "Pass" : "Fail", row.passed ? "green" : "red"),
          ]),
        ),
      ),
    );
    if (data.pilot) pilotScore(panel, data.pilot);
    panel.append(
      heading("Human review outcomes", pill("Recorded and live only")),
      figures([
        ["Reviewed", number(count)],
        ["Reviewer agreement", count ? pct((100 * accepted.length) / count, 0) : "—"],
        ["Median active review", count ? number(median) + "s" : "—"],
        ["Model cost / accepted", cost],
      ]),
    );
    panel.append(
      el(
        "article",
        "rv-card",
        heading("Shadow comparison"),
        judged.length
          ? grid(
              ["Release", "Manual baseline", "System", "Reviewer", "Time"],
              judged.map((r) => [
                button(r.release, () => openReview(r.id), "inline-link"),
                labels[r.manual_verdict] || "Unrecorded",
                labels[r.verdict],
                labels[r.decision.verdict],
                r.decision.active_seconds + "s",
              ]),
            )
          : empty("Record a decision on a live or recorded window to compare outcomes."),
        el(
          "p",
          "rv-caption",
          "Based on the latest 100 saved reviews. Reviewer agreement measures alignment with the recorded decision. The blinded evaluation CLI scores independent reference labels, rework and costs.",
        ),
      ),
    );
  }
  function operations(panel) {
    const controls = el(
      "article",
      "rv-card",
      heading("Operating controls", pill(host.identity.role)),
    );
    for (const [control, title, paused] of [
      ["runs", "New runs and reviews", data.paused],
      ["dispatch", "Sandbox issue dispatch", data.halted],
    ]) {
      const row = el(
        "div",
        "rv-line",
        el("b", "", title),
        pill(paused ? "Paused" : "Open", paused ? "red" : "green"),
      );
      if (can("admin")) {
        const label = paused ? "Resume" : "Pause";
        row.append(
          button(label, () =>
            dialog(
              label + " " + title.toLowerCase() + "?",
              el(
                "p",
                "",
                control === "runs"
                  ? "Already running tasks retain their current state."
                  : "Pending receipts can still be reconciled.",
              ),
              form("Confirm " + label.toLowerCase(), () =>
                save("controls", { control, paused: !paused }, () =>
                  show("operations", "operations"),
                ),
              ),
            ),
          ),
        );
      }
      controls.append(row);
    }
    const limits = data.limits;
    panel.append(
      el(
        "div",
        "rv-columns",
        controls,
        el(
          "article",
          "rv-card rv-side",
          heading("Workspace limits"),
          info(
            ["Active runs", limits.max_active],
            ["Token limit", limits.max_tokens ?? "Unset"],
            ["Cost limit", limits.max_cost_usd == null ? "Unset" : money(limits.max_cost_usd)],
            ["Retention", limits.retention_days + " days"],
            ["Shadow mode", data.shadow ? "On" : "Off"],
          ),
        ),
      ),
    );
    panel.append(
      el(
        "article",
        "rv-card",
        heading("Audit trail", pill("Latest 100 events")),
        data.audit.length
          ? grid(
              ["Time", "Actor", "Event", "Reference"],
              data.audit.map((a) => [time(a.at), a.actor, a.action, el("code", "", a.subject)]),
            )
          : empty("No activity in this workspace."),
      ),
    );
  }
  const panels = { review: release, inbox, evaluation, operations };
  async function show(view, path) {
    currentView = view;
    currentRoute = path;
    loading?.abort();
    if (!host || !Object.hasOwn(panels, view)) return;
    const context = host;
    const controller = (loading = new AbortController());
    const panel = $('[data-panel="' + view + '"]');
    const [, id, tab] = path.split("/");
    selectedTab = tab;
    const query = view === "review" && id && id !== "preview" ? "?review_id=" + url(id) : "";
    actions.replaceChildren();
    panel.setAttribute("aria-busy", "true");
    const focused = document.activeElement.closest(".rv-tab");
    try {
      const result = await request("desk" + query, { signal: controller.signal });
      if (context !== host || controller.signal.aborted) return;
      data = result;
      const pending = data.approvals.filter((a) =>
        ["pending", "dispatching", "unknown", "approved"].includes(a.status),
      ).length;
      $("#pending-count").hidden = pending === 0;
      $("#pending-count").textContent = pending;
      panel.replaceChildren();
      if (data.paused || data.halted)
        panel.append(
          el(
            "p",
            "rv-banner",
            [
              data.paused ? "New runs are paused." : "",
              data.halted ? "Sandbox dispatch is paused." : "",
            ].join(" "),
          ),
        );
      if (view !== "review")
        actions.append(button("Refresh", () => show(view, path), "button secondary"));
      panels[view](panel);
      if (focused) panel.querySelector('[aria-current="page"]')?.focus({ preventScroll: true });
    } catch (error) {
      if (error.name !== "AbortError" && host === context) {
        panel.replaceChildren(
          empty(error.message),
          button("Refresh", () => show(view, path)),
          button("Open inbox", () => host.selectView("inbox")),
        );
      }
    } finally {
      if (!controller.signal.aborted) panel.setAttribute("aria-busy", "false");
    }
  }
  window.ReviewDesk = {
    connect(context) {
      host = context;
    },
    lock,
    show,
    async reviews(signal) {
      return request("reviews", { signal });
    },
  };
})();
