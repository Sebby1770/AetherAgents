/* Aggregated workspace telemetry. Never infer absent usage from a zero-cost example. */
(() => {
  "use strict";
  const { el, button, icon } = window.StudioUI;
  const counts = {
    completed: "Completed",
    failed: "Failed",
    cancelled: "Cancelled",
    active: "Active",
  };
  const count = (item, key) => (key === "active" ? item.queued + item.running : item[key]);
  const num = (n) => (n == null ? "—" : n.toLocaleString());
  const pct = (n) =>
    n == null ? "—" : n.toLocaleString(undefined, { maximumFractionDigits: 2 }) + "%";
  function time(n) {
    if (n == null) return "—";
    if (n < 0.001 && n > 0) return "<1 ms";
    if (n < 1) return Math.round(n * 1000) + " ms";
    return n.toFixed(2) + " s";
  }
  const version = (row) => row.workflow_id.match(/^bp-\w+-v(\d+)$/)?.[1];
  const title = (row) =>
    (row.workflow_name || row.name) + (version(row) ? " · v" + version(row) : "");
  const date = (stamp) =>
    new Date(stamp).toLocaleDateString(undefined, {
      month: "short",
      day: "numeric",
      timeZone: "UTC",
    });
  function delta(n, unit = "") {
    if (n == null) return "No prior baseline";
    if (n === 0) return "No change";
    return (
      (n > 0 ? "+" : "−") +
      (unit === "time" ? time(Math.abs(n)) : num(Math.abs(n)) + unit) +
      " vs prior"
    );
  }
  function card(label, value, hint, symbol) {
    return el(
      "article",
      "ins-stat",
      el("h3", "", icon(symbol), label),
      el("strong", "", value),
      el("small", "", hint),
    );
  }
  function activity(data) {
    const chart = el("div", "ins-bars");
    const peak = Math.max(1, ...data.daily.map((d) => d.total));
    const summary = el("div", "ins-day");
    const bars = [];
    function select(i) {
      const row = data.daily[i];
      for (const [j, b] of bars.entries()) {
        b.setAttribute("aria-pressed", i === j);
        b.tabIndex = i === j ? 0 : -1;
      }
      summary.replaceChildren(
        el("strong", "", date(row.date) + " · " + num(row.total) + " runs"),
        ...Object.entries(counts).map(([key, label]) =>
          el("span", "ins-key " + key, label + " " + num(count(row, key))),
        ),
      );
    }
    data.daily.forEach((row, i) => {
      const bar = button(date(row.date), () => select(i), "ins-bar");
      bar.setAttribute(
        "aria-label",
        date(row.date) +
          " UTC, " +
          row.total +
          " runs, " +
          Object.entries(counts)
            .map(([key, label]) => label + " " + count(row, key))
            .join(", "),
      );
      const stack = el("span", "ins-stack");
      for (const key of Object.keys(counts)) {
        const block = el("i", key);
        block.style.height = (count(row, key) / peak) * 100 + "%";
        stack.append(block);
      }
      bar.replaceChildren(stack, el("small", "", date(row.date)));
      bar.addEventListener("focus", () => select(i));
      bar.addEventListener("pointerenter", () => {
        if (!chart.contains(document.activeElement)) select(i);
      });
      bar.addEventListener("keydown", (event) => {
        if (["ArrowRight", "ArrowLeft"].includes(event.key)) {
          event.preventDefault();
          bars[(i + bars.length + (event.key === "ArrowLeft" ? -1 : 1)) % bars.length].focus();
        }
      });
      bars.push(bar);
      chart.append(bar);
    });
    chart.classList.toggle("month", data.days === 30);
    select(Math.max(0, data.daily.length - 1));
    return el(
      "section",
      "ins-panel ins-trend",
      el(
        "header",
        "ins-title",
        el("h2", "", "Daily activity"),
        el(
          "small",
          "",
          "Peak " + num(Math.max(...data.daily.map((row) => row.total))) + " runs · UTC",
        ),
      ),
      chart,
      summary,
    );
  }
  function usage(data) {
    const u = data.usage;
    const cost =
      u.cost_usd == null
        ? "—"
        : u.cost_usd.toLocaleString("en-US", {
            style: "currency",
            currency: "USD",
            minimumFractionDigits: 2,
            maximumFractionDigits: 6,
          });
    const metric = (label, value, known) =>
      el(
        "div",
        "ins-usage-row",
        el("span", "", label),
        el("b", "", value),
        el(
          "small",
          "",
          num(known) + " of " + num(u.completed_nodes) + " completed stages reported",
        ),
      );
    return el(
      "article",
      "ins-panel ins-usage",
      el("h2", "", "Reported usage"),
      metric("Tokens", num(u.tokens), u.token_nodes),
      metric("Cost", cost, u.cost_nodes),
      el(
        "p",
        "",
        num(u.sampled_runs) +
          " of " +
          num(data.summary.total) +
          " runs sampled. Missing readings are excluded.",
      ),
    );
  }
  function rank(data) {
    const list = el("div", "ins-list");
    const tabs = el("div", "bd-tabs");
    let sort = "activity";
    const ordering = el("select", "bd-input");
    ordering.setAttribute("aria-label", "Sort breakdown");
    ordering.add(new Option("Most active", "activity"));
    ordering.add(new Option("Slowest first", "duration"));
    ordering.add(new Option("Most failures", "failed"));
    let page = "workflows";
    for (const key of ["workflows", "agents"])
      tabs.append(
        button(
          key === "agents" ? "Agents" : "Workflows",
          () => {
            page = key;
            draw();
          },
          "bd-tab",
        ),
      );
    function draw() {
      tabs.firstChild.setAttribute("aria-pressed", page === "workflows");
      tabs.lastChild.setAttribute("aria-pressed", page === "agents");
      const agents = page === "agents";
      const rows = [...data[page]];
      if (sort === "failed") rows.sort((a, b) => b.failed - a.failed);
      if (sort === "duration") rows.sort((a, b) => (b.median_s ?? -1) - (a.median_s ?? -1));
      function identity(row) {
        const duplicate = rows.some(
          (other) => other.workflow_id !== row.workflow_id && title(other) === title(row),
        );
        const suffix = duplicate
          ? version(row)
            ? row.workflow_id.slice(3, 11)
            : row.workflow_id
          : "";
        const caption = [agents ? title(row) : "", suffix].filter(Boolean).join(" · ");
        return el(
          "td",
          "",
          el("strong", "", agents ? row.name : title(row)),
          caption ? el("small", "", caption) : null,
        );
      }
      const headings = [
        agents ? "Agent" : "Workflow",
        "Completed",
        "Failed",
        "Median time",
        agents ? "Tokens" : "Completion",
      ];
      list.replaceChildren(
        el(
          "div",
          "ins-scroll",
          el(
            "table",
            "",
            el("thead", "", el("tr", "", ...headings.map((label) => el("th", "", label)))),
            el(
              "tbody",
              "",
              ...rows.map((row) =>
                el(
                  "tr",
                  "",
                  identity(row),
                  el("td", "", num(row.completed)),
                  el("td", row.failed ? "ins-bad" : "", num(row.failed)),
                  el("td", "", time(row.median_s)),
                  el("td", "", agents ? num(row.tokens) : pct(row.completion_pct)),
                ),
              ),
            ),
          ),
        ),
        el(
          "p",
          "ins-note",
          agents
            ? "Up to ten most active agents in the usage sample. Times include completed stage executions."
            : "Up to ten most active workflows. Each published version is counted separately.",
        ),
      );
      for (const cell of list.querySelectorAll("tbody td"))
        cell.dataset.field = headings[cell.cellIndex];
      if (!rows.length) list.replaceChildren(el("p", "ins-note", "No measured stages yet."));
    }
    ordering.onchange = () => {
      sort = ordering.value;
      draw();
    };
    draw();
    return el("section", "ins-panel ins-ranking", el("header", "ins-title", tabs, ordering), list);
  }
  function create(host) {
    let days = 7,
      controller,
      disposed = false;
    const root = document.querySelector('[data-panel="insights"]');
    const body = el("div", "ins-body");
    const period = el("select", "bd-input");
    period.setAttribute("aria-label", "Reporting period");
    for (const n of [7, 30]) period.add(new Option("Last " + n + " days", n));
    period.onchange = () => {
      days = Number(period.value);
      show();
    };
    const refresh = button("Refresh insights", show, "button secondary", "refresh", true);
    const hint = el("p", "", "Measured workflow outcomes across this workspace.");
    root.replaceChildren(
      el(
        "header",
        "bd-header",
        el("div", "bd-identity", el("h1", "", "Workflow insights"), hint),
        el("div", "bd-actions", period, refresh),
      ),
      body,
    );
    function display(data) {
      const s = data.summary;
      hint.textContent =
        "Updated " +
        new Date(data.as_of).toLocaleTimeString() +
        " · " +
        (data.partial
          ? "Partial coverage due to retention or volume"
          : "Runs started during the selected UTC dates");
      body.replaceChildren(
        el(
          "section",
          "ins-stats",
          card("Total runs", num(s.total), delta(data.delta.total), "arrange"),
          card(
            "Completion",
            pct(s.completion_pct),
            delta(data.delta.completion_pp, " pp"),
            "check",
          ),
          card("Median time", time(s.median_s), delta(data.delta.median_s, "time"), "history"),
          card(
            "Failed",
            num(s.failed),
            num(s.active) + " active · " + num(s.cancelled) + " cancelled",
            "insights",
          ),
        ),
      );
      if (!s.total) {
        body.append(
          el(
            "section",
            "ins-panel ins-empty",
            icon("insights"),
            el("h2", "", "No runs in this period"),
            el("p", "", "Run a workflow to see real measurements for this workspace."),
            button("Open workflows", () => host.selectView("workflows"), "button primary", "run"),
          ),
        );
        return;
      }
      body.append(el("div", "ins-columns", activity(data), usage(data)));
      if (data.failures.length) {
        const failures = el("section", "ins-panel", el("h2", "", "Recent failures"));
        for (const row of data.failures) {
          const open = button(
            "Inspect run",
            async () => {
              open.disabled = true;
              try {
                await host.inspect(row.id);
              } catch (error) {
                if (!disposed) open.textContent = "Unavailable · Retry";
              } finally {
                open.disabled = false;
              }
            },
            "small-button",
          );
          failures.append(
            el(
              "div",
              "ins-failure",
              el("span", "", title(row)),
              el("small", "", new Date(row.started).toLocaleString()),
              open,
            ),
          );
        }
        body.append(failures);
      }
      body.append(
        rank(data),
        el(
          "p",
          "ins-note",
          "Completion counts completed and failed runs. Latency covers completed runs only. The 95th percentile is " +
            time(s.p95_s) +
            ".",
        ),
      );
    }
    function hide() {
      controller?.abort();
    }
    async function show() {
      hide();
      const mine = (controller = new AbortController());
      body.setAttribute("aria-busy", "true");
      refresh.disabled = true;
      try {
        const data = await host.api("insights?days=" + days, { signal: mine.signal });
        if (!mine.signal.aborted) display(data);
      } catch (error) {
        if (!mine.signal.aborted) body.replaceChildren(el("p", "bd-alert", error.message));
      } finally {
        if (controller === mine) {
          refresh.disabled = false;
          body.removeAttribute("aria-busy");
        }
      }
    }
    return {
      show,
      hide,
      destroy() {
        disposed = true;
        hide();
        root.replaceChildren();
      },
    };
  }
  window.StudioInsights = { create };
})();
