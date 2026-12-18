/* Reusable checks over real Studio runs. Only the server computes verdicts. */
(() => {
  "use strict";
  const { el, button, icon, download, vector } = window.StudioUI;
  const rules = {
    contains: "Contains",
    excludes: "Excludes",
    equals: "Equals",
    max_length: "Max characters",
    nonempty: "Is not empty",
  };
  const size = (n, word) => n + " " + word + (n === 1 ? "" : "s");
  const nanoid = () =>
    Array.from(crypto.getRandomValues(new Uint8Array(16)), (v) =>
      v.toString(16).padStart(2, "0"),
    ).join("");
  const stamp = (seconds) =>
    new Date(seconds * 1000).toLocaleString(undefined, {
      month: "short",
      day: "numeric",
      hour: "numeric",
      minute: "2-digit",
      second: "2-digit",
    });
  const clone = (x) => JSON.parse(JSON.stringify(x));
  const portable = ({ name, cases }) => ({ name, cases });
  const exportJson = (value, name) =>
    download(JSON.stringify(value, null, 2) + "\n", name + ".json", "application/json");
  const finalNodes = (flow) => {
    const used = new Set(flow.nodes.flatMap((n) => n.depends_on));
    return flow.nodes.filter((n) => !used.has(n.id));
  };
  const check = (node, kind = "nonempty", value = "") => ({ node, kind, value });
  function suggested(flow) {
    const ids = new Set(flow.nodes.map((n) => n.id));
    if (["notes", "actions", "digest", "topics"].every((key) => ids.has(key)))
      return {
        name: "Meeting essentials",
        cases: [
          {
            name: "Keep the deadline",
            prompt: "Maya will ship the guide by Thursday. Luca will schedule the demo.",
            checks: [check("actions", "contains", "Thursday"), check("digest", "contains", "Luca")],
          },
          {
            name: "Remove duplicates",
            prompt: "Review the pilot.\nReview the pilot.",
            checks: [check("actions", "equals", "- [ ] Review the pilot.")],
          },
          {
            name: "Count recurring topics",
            prompt: "The pilot starts Monday. Pilot owners will share the pilot plan.",
            checks: [check("topics", "contains", "pilot × 3"), check("digest")],
          },
        ],
      };
    return {
      name: "Output checks",
      cases: [
        {
          name: "Sample input",
          prompt: flow.prompt || "Maya will review the plan by Friday.",
          checks: finalNodes(flow)
            .slice(0, 8)
            .map((n) => check(n.id)),
        },
      ],
    };
  }
  function select(label, options, value, change) {
    const input = el("select", "bd-input");
    input.setAttribute("aria-label", label);
    for (const [key, text] of options) input.add(new Option(text, key));
    input.value = value;
    input.onchange = () => {
      const next = input.value;
      input.value = value;
      change(next, input);
    };
    return input;
  }
  function field(label, input) {
    return el("label", "bd-field", el("span", "", label), input);
  }
  function input(label, value, limit, rows = 0) {
    const item = el(rows ? "textarea" : "input", "bd-input");
    item.maxLength = limit;
    item.value = value;
    item.required = true;
    if (rows) item.rows = rows;
    item.setAttribute("aria-label", label);
    return item;
  }
  function create(host) {
    const root = document.querySelector('[data-panel="tests"]');
    const dialog = el("dialog", "bd-dialog tl-dialog");
    document.body.append(dialog);
    const alert = el("div", "bd-alert");
    alert.setAttribute("role", "alert");
    alert.hidden = true;
    const content = el("div", "tl-content");
    root.replaceChildren(alert, content);
    const writable = host.canOperate();
    const post = (path, payload) =>
      host.api(path, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
    let state = null,
      busy = false,
      disposed = false,
      pending = null,
      batch = null,
      message = "";
    const api = host.api;
    const failure = (error) => {
      alert.textContent = error?.message || "Unable to load the test lab.";
      alert.hidden = false;
    };
    const disable = (b, condition) => {
      b.disabled = condition;
      return b;
    };
    const cancel = () => button("Cancel", () => dialog.close());
    const actions = (...controls) => el("div", "dialog-actions", ...controls);
    function modal(title, ...children) {
      const heading = el("h2", "", title);
      heading.id = "tl-label";
      dialog.setAttribute("aria-labelledby", heading.id);
      dialog.replaceChildren(
        el(
          "header",
          "detail-head",
          heading,
          button("Close", () => dialog.close(), "icon-button", "close", true),
        ),
        ...children,
      );
      if (!dialog.open) dialog.showModal();
      dialog.scrollTop = 0;
    }
    const confirmAction = (title, info, label, callback) =>
      modal(
        title,
        el("p", "", info),
        actions(
          cancel(),
          button(
            label,
            () => {
              dialog.close();
              callback();
            },
            "button primary",
          ),
        ),
      );
    function switchTo(callback) {
      if (state?.modified || batch)
        confirmAction(
          "Leave this test suite?",
          batch
            ? "Completed runs stay in Run history. You will lose the option to resume this batch."
            : "Unsaved changes to these tests will be lost.",
          "Discard and continue",
          () => {
            batch = null;
            callback();
          },
        );
      else callback();
    }
    async function work(action) {
      if (disposed || busy) return;
      busy = true;
      alert.hidden = true;
      message = "";
      content.inert = true;
      content.setAttribute("aria-busy", "true");
      try {
        await action();
      } catch (error) {
        if (!disposed) failure(error);
      } finally {
        busy = false;
        content.inert = false;
        content.removeAttribute("aria-busy");
        if (!disposed) draw();
      }
    }
    function currentReportLabel(r) {
      return "v" + r.workflow_version + " · " + r.passed + "/" + r.total + " · " + stamp(r.created);
    }
    async function loadSuite(suite, flow, versions, suites, pinned) {
      const reports = suite.id
        ? (await api("test-reports?suite_id=" + suite.id + "&suite_version=" + suite.version))
            .reports
        : [];
      const latest = reports.find((r) => r.workflow_id === flow.id);
      const report = pinned || (latest ? await api("test-reports/" + latest.id) : null);
      if (disposed) return;
      state = {
        suite: clone(suite),
        flow,
        versions,
        suites,
        reports,
        report,
        baseline: reports[0]?.id || "",
        index: Math.max(0, report?.cases.findIndex((c) => !c.passed) ?? 0),
        modified: false,
      };
      batch = null;
    }
    async function catalogFor(key) {
      const [{ versions }, { suites }] = await Promise.all([
        api("blueprints/" + key),
        api("test-suites?blueprint_id=" + key),
      ]);
      if (disposed) throw Error("Workspace changed.");
      for (const v of versions) host.remember(v);
      return { versions, suites };
    }
    async function capture(id) {
      const run = await api("runs/" + id);
      if (run.status !== "completed") throw Error("Choose a completed workflow run.");
      const key = run.workflow_id.match(/^bp-([a-f0-9]{32})-v\d+$/)?.[1];
      if (!key) throw Error("Choose a workflow created in Builder.");
      const { versions, suites } = await catalogFor(key);
      const flow = versions.find((v) => v.id === run.workflow_id);
      const outputs = finalNodes(flow);
      const checks = outputs.slice(0, 8).map((node) => {
        const text = run.nodes[node.id]?.output;
        return typeof text === "string" && text.trim() && Array.from(text).length <= 6000
          ? check(node.id, "equals", text)
          : check(node.id);
      });
      const suite = {
        name: "Recorded output",
        cases: [{ name: "Run " + id.slice(0, 8), prompt: run.prompt, checks }],
      };
      await loadSuite(suite, flow, versions, suites);
      if (disposed) return;
      state.modified = true;
      message =
        "Draft from a run · Review the input and expected outputs before sharing this suite." +
        (outputs.length > 8 ? " Only the first eight final agents are included." : "") +
        (checks.some((c) => c.kind === "nonempty")
          ? " Long or empty outputs use a nonempty check."
          : "");
    }
    async function openReport(id) {
      const report = await api("test-reports/" + id);
      const suite = await api(
        "test-suites/" + report.suite_id + "?version=" + report.suite_version,
      );
      const { versions, suites } = await catalogFor(suite.blueprint_id);
      const flow = versions.find((f) => f.id === report.workflow_id);
      if (!flow) throw Error("This workflow version is unavailable.");
      await loadSuite(suite, flow, versions, suites, report);
    }
    async function loadWorkflow(entry, selectedSuite) {
      const { versions, suites } = await catalogFor(entry.blueprint_id);
      const flow = versions.find((v) => v.id === entry.id) || versions[0];
      const first = suites.find((s) => s.id === selectedSuite) || suites[0];
      await loadSuite(first || suggested(flow), flow, versions, suites);
    }
    function show(id) {
      if (disposed || busy) return;
      const target = id?.match(/^(report|capture)\/([a-f0-9]{32})$/);
      if (target && (target[1] === "report" || writable)) {
        switchTo(() =>
          work(() => (target[1] === "report" ? openReport(target[2]) : capture(target[2]))),
        );
        return;
      }
      const choices = host.library();
      const flow =
        choices.find((v) => v.id === id) ||
        choices.find((v) => v.blueprint_id === state?.flow.blueprint_id) ||
        choices[0];
      if (!id && state && !state.modified && flow?.version > state.versions[0]?.version && !batch) {
        work(() => loadWorkflow(flow, state.suite.id));
        return;
      }
      if (state && (!id || state.flow.id === id)) {
        draw();
        return;
      }
      if (!flow) {
        draw();
        return;
      }
      switchTo(() => work(() => loadWorkflow(flow)));
    }
    async function save() {
      const { suite, flow } = state;
      if (suite.id && !state.modified) return;
      const next = await post("test-suites", {
        ...portable(suite),
        blueprint_id: flow.blueprint_id,
        suite_id: suite.id || null,
        base_version: suite.version || 0,
      });
      if (disposed) return;
      Object.assign(state, {
        suite: next,
        suites: [next, ...state.suites.filter((s) => s.id !== next.id)],
        modified: false,
        report: null,
        reports: [],
        baseline: "",
      });
      message = "Suite v" + next.version + " saved";
    }
    function modify() {
      state.modified = true;
      state.report = null;
      state.baseline = "";
      batch = null;
      alert.hidden = true;
      message = "";
      draw();
    }
    function editName(newSuite = false) {
      const name = input("Suite name", newSuite ? "Output checks" : state.suite.name, 80);
      const form = el("form", "tl-form", field("Suite name", name));
      const done = el("button", "button primary", newSuite ? "Create draft" : "Apply");
      form.append(actions(cancel(), done));
      form.onsubmit = (e) => {
        e.preventDefault();
        if (!name.value.trim()) return;
        if (newSuite)
          state = {
            ...state,
            index: 0,
            suite: {
              name: name.value.trim(),
              cases: [
                {
                  name: "Sample input",
                  prompt: state.flow.prompt || "Enter a test prompt.",
                  checks: [check(finalNodes(state.flow)[0].id)],
                },
              ],
            },
            reports: [],
          };
        else state.suite.name = name.value.trim();
        dialog.close();
        modify();
      };
      modal(newSuite ? "New suite" : "Rename suite", form);
      name.select();
    }
    function editCase(index, copy = false) {
      const { suite, flow } = state;
      const adding = index == null || copy;
      const item =
        index != null
          ? clone(suite.cases[index])
          : { name: "", prompt: "", checks: [check(finalNodes(flow)[0].id)] };
      if (copy) item.name = item.name.slice(0, 74) + " copy";
      const name = input("Case name", item.name, 80),
        prompt = input("Test input", item.prompt, 4000, 4);
      name.placeholder = "What should stay true?";
      prompt.placeholder = "Task sent to this workflow";
      const checks = el("div", "tl-rules");
      const add = button(
        "Add check",
        () => {
          item.checks.push(check(finalNodes(flow)[0].id));
          renderChecks();
          checks.lastChild.querySelector("select").focus();
        },
        "small-button",
        "plus",
      );
      function renderChecks() {
        checks.replaceChildren();
        add.disabled = item.checks.length >= 8;
        item.checks.forEach((c, i) => {
          const fields = flow.nodes.map((n) => [n.id, n.name + " · " + n.id]);
          if (!fields.some(([id]) => id === c.node)) fields.push([c.node, c.node + " (missing)"]);
          const target = select("Check " + (i + 1) + " agent", fields, c.node, (v, s) => {
            c.node = v;
            s.value = v;
          });
          const kind = select(
            "Check " + (i + 1) + " condition",
            Object.entries(rules),
            c.kind,
            (v, s) => {
              c.kind = v;
              c.value = "";
              s.value = v;
              update();
            },
          );
          const expected = el("div", "tl-expect");
          function update() {
            expected.replaceChildren();
            if (c.kind === "nonempty") return;
            const limit = c.kind === "max_length";
            const value = input(
              "Check " + (i + 1) + " value",
              c.value,
              limit ? 4 : 6000,
              limit ? 0 : 2,
            );
            if (limit) {
              value.type = "number";
              value.min = 1;
              value.max = 6000;
            }
            value.placeholder = limit ? "Maximum characters" : "Expected text · case sensitive";
            value.oninput = () => {
              c.value = value.value;
            };
            expected.append(value);
          }
          update();
          checks.append(
            el(
              "div",
              "tl-rule",
              target,
              kind,
              disable(
                button(
                  "Delete check " + (i + 1),
                  () => {
                    item.checks.splice(i, 1);
                    renderChecks();
                  },
                  "icon-button",
                  "trash",
                  true,
                ),
                item.checks.length === 1,
              ),
              expected,
            ),
          );
        });
      }
      renderChecks();
      const error = el("p", "bd-error");
      error.setAttribute("role", "alert");
      const form = el(
        "form",
        "tl-form",
        field("Case name", name),
        field("Test input", prompt),
        el("div", "tl-row", el("b", "", "Output checks"), add),
        checks,
        error,
        actions(cancel(), el("button", "button primary", adding ? "Add case" : "Apply changes")),
      );
      form.onsubmit = (e) => {
        e.preventDefault();
        item.name = name.value.trim();
        item.prompt = prompt.value;
        if (
          !item.name ||
          !item.prompt.trim() ||
          item.checks.some((c) => c.kind !== "nonempty" && !c.value.trim())
        ) {
          error.textContent = "Fill in each field.";
          return;
        }
        if (
          suite.cases.some(
            (c, i) => (adding || i !== index) && c.name.toLowerCase() === item.name.toLowerCase(),
          )
        ) {
          error.textContent = "Choose a different case name.";
          return;
        }
        state.index = adding ? suite.cases.length : index;
        suite.cases[state.index] = item;
        dialog.close();
        modify();
      };
      modal(adding ? "New test case" : "Edit case", form);
      name.focus();
    }
    function importSuite() {
      const file = el("input", "bd-input");
      file.type = "file";
      file.accept = "application/json,.json";
      const status = el("p", "bd-error");
      status.setAttribute("role", "alert");
      const submit = button(
        "Import & save",
        async () => {
          submit.disabled = true;
          try {
            const f = file.files[0];
            if (!f || !f.size || f.size > 2300000) throw Error("Choose a JSON file up to 2.3 MB.");
            const raw = JSON.parse(await f.text());
            if (!dialog.open || !file.isConnected || disposed) return;
            if (
              !Array.isArray(raw?.cases) ||
              typeof raw.name !== "string" ||
              Object.keys(raw).some((k) => !["name", "cases"].includes(k))
            )
              throw Error("Choose a portable suite containing name and cases.");
            dialog.close();
            work(async () => {
              const entry = await post("test-suites", {
                ...portable(raw),
                blueprint_id: state.flow.blueprint_id,
              });
              if (!disposed)
                await loadSuite(entry, state.flow, state.versions, [entry, ...state.suites]);
            });
          } catch (error) {
            status.textContent = error instanceof SyntaxError ? "Invalid JSON." : error.message;
            submit.disabled = false;
          }
        },
        "button primary",
      );
      modal(
        "Import test suite",
        el(
          "p",
          "",
          "The new suite and its inputs will be shared with this workspace. Importing never starts a run.",
        ),
        file,
        status,
        actions(cancel(), submit),
      );
    }

    // A retained request key per case lets a retry resume without repeating a provider call.
    function requestRun() {
      const { flow, suite } = state;
      const count = size(suite.cases.length, "case");
      const paid = flow.nodes.some((n) => n.operation === "agent");
      const warning = paid
        ? " Server agents may send inputs to providers, call tools and incur charges."
        : "";
      const unsaved = state.modified || !suite.id;
      if (paid || unsaved)
        confirmAction(
          "Run " + count + "?",
          (unsaved ? "The suite and its inputs will be saved to this workspace. " : "") +
            "Each case starts a separate run of " +
            flow.name +
            " v" +
            flow.version +
            "." +
            warning,
          batch ? "Resume tests" : unsaved ? "Save & run tests" : "Start tests",
          execute,
        );
      else execute();
    }
    function execute() {
      if (disposed || busy) return;
      pending = { stop: false, id: null, index: 0 };
      const job = pending;
      work(async () => {
        try {
          if (!batch) {
            await save();
            if (disposed) return;
            state.report = null;
            batch = {
              keys: state.suite.cases.map(() => nanoid()),
              ids: [],
              baseline: state.baseline || null,
            };
          }
          const { flow, suite } = state;
          const interrupted = () => job.stop || disposed;
          for (let i = batch.ids.length; i < suite.cases.length && !interrupted(); i++) {
            job.index = i;
            job.id = null;
            draw();
            const item = suite.cases[i];
            let run = await post("runs", {
              prompt: item.prompt,
              workflow_id: flow.id,
              request_key: batch.keys[i],
            });
            if (disposed) return;
            job.id = run.id;
            if (job.stop) {
              await post("runs/" + run.id + "/cancel", {});
              break;
            }
            while (["queued", "running"].includes(run.status) && !interrupted()) {
              await new Promise((done) => setTimeout(done, 350));
              if (!interrupted()) run = await api("runs/" + run.id);
            }
            if (interrupted()) break;
            job.id = null;
            if (run.status === "cancelled") {
              job.stop = true;
              break;
            }
            batch.ids.push(run.id);
          }
          if (disposed) return;
          if (job.stop) {
            message = "Stopped · Completed runs remain in Run history.";
            batch = null;
            return;
          }
          job.index = suite.cases.length;
          draw();
          const result = await post("test-reports", {
            suite_id: suite.id,
            suite_version: suite.version,
            workflow_id: flow.id,
            run_ids: batch.ids,
            baseline_id: batch.baseline,
          });
          if (disposed) return;
          state.report = result;
          state.baseline = result.id;
          const { cases, ...summary } = result;
          state.reports = [summary, ...state.reports.filter((r) => r.id !== result.id)].slice(
            0,
            50,
          );
          state.index = Math.max(
            0,
            cases.findIndex((c) => !c.passed),
          );
          message = "";
          batch = null;
        } finally {
          pending = null;
          if (!disposed) host.refreshRuns();
        }
      });
    }
    async function stop() {
      if (!pending || pending.stop) return;
      const job = pending;
      job.stop = true;
      draw();
      if (job.id)
        try {
          await post("runs/" + job.id + "/cancel", {});
        } catch (error) {
          if (!disposed) failure(error);
        }
    }
    async function reportsDialog() {
      const list = el("div", "tl-past", "Loading reports…");
      const suite = state.suite;
      modal(
        "Past reports",
        el("p", "", suite.name + " · Latest 50 across all suite versions"),
        list,
      );
      let reports;
      try {
        reports = (await api("test-reports?suite_id=" + suite.id)).reports;
      } catch (error) {
        list.textContent = error.message;
        return;
      }
      if (disposed || !dialog.open || !list.isConnected) return;
      list.replaceChildren();
      if (!reports.length) list.textContent = "No retained reports for this suite.";
      for (const r of reports) {
        const row = button(
          "Open report " + r.id,
          () => {
            dialog.close();
            work(() => openReport(r.id));
          },
          "tl-past-row",
        );
        row.replaceChildren(
          el(
            "span",
            "",
            el(
              "b",
              "",
              "Workflow v" +
                r.workflow_version +
                " · Suite v" +
                r.suite_version +
                " · " +
                stamp(r.created),
            ),
            el(
              "small",
              "",
              r.author + " · " + r.checks_passed + "/" + r.checks_total + " checks passed",
            ),
          ),
          badge(r.failed === 0, r.passed + "/" + r.total),
          icon("right"),
        );
        list.append(row);
      }
    }
    function badge(ok, text) {
      return el("span", "tl-badge " + (ok ? "ok" : "bad"), icon(ok ? "check" : "close"), text);
    }
    function wave() {
      const paths = Array.from({ length: 16 }, (_, i) =>
        vector("path", {
          d:
            "M-20 " +
            (142 + i * 3) +
            " C160 " +
            (140 - i * 9) +
            " 175 " +
            (-95 + i * 16) +
            " 350 " +
            (96 + i * 2) +
            " S555 " +
            (180 - i * 12) +
            " 680 " +
            (-30 + i * 4),
          fill: "none",
          stroke: "currentColor",
          "stroke-opacity": 0.18 + i * 0.013,
          "stroke-width": 0.85,
        }),
      );
      return vector(
        "svg",
        {
          class: "tl-wave",
          viewBox: "0 0 640 180",
          preserveAspectRatio: "none",
          "aria-hidden": "true",
        },
        ...paths,
      );
    }
    function hero() {
      const { suite, flow, report: r, reports } = state;
      const count = suite.cases.length;
      const checks = suite.cases.reduce((sum, c) => sum + c.checks.length, 0);
      const baseline = reports.find((b) => b.id === r?.baseline_id);
      let heading = "Ready to test",
        sub =
          size(count, "case") +
          "  ·  " +
          size(checks, "check") +
          "  ·  " +
          size(flow.nodes.length, "agent");
      let score = "—",
        label = "Pass rate",
        percent = 0;
      let tone = "";
      if (pending) {
        const done = pending.index;
        heading = pending.stop
          ? "Stopping tests…"
          : done === count
            ? "Grading results…"
            : "Running case " + (done + 1) + " of " + count;
        sub = suite.cases[done]?.name || "Reading retained run evidence";
        score = done + "/" + count;
        label = "Finished";
        percent = (done / count) * 100;
      } else if (r) {
        heading = r.failed
          ? size(r.failed, "case") + " failed"
          : r.total === 1
            ? "Case passed"
            : "All " + r.total + " cases passed";
        score = Math.round((r.passed / r.total) * 100) + "%";
        label = "Pass rate";
        percent = (r.passed / r.total) * 100;
        tone = r.failed ? "issue" : "passed";
        sub =
          r.checks_passed +
          " of " +
          size(r.checks_total, "check") +
          " passed · " +
          stamp(r.created);
      }
      const ring = el(
        "div",
        "tl-ring",
        el("div", "", el("strong", "", score), el("small", "", label)),
      );
      ring.style.setProperty("--tl-pct", percent + "%");
      const intro = el(
        "div",
        "tl-caption",
        el("div", "tl-kicker", icon("flask"), flow.name + " · v" + flow.version),
        el("h2", "", heading),
        el("p", "", sub),
      );
      if (!pending && r?.baseline_id)
        intro.append(
          el(
            "div",
            "tl-changes",
            el("span", "", size(r.regressions, "regression")),
            el("span", "", size(r.improvements, "improvement")),
            baseline ? "vs v" + baseline.workflow_version : "vs previous report",
          ),
        );
      const hero = el("section", "tl-hero " + tone, wave(), intro, ring);
      hero.setAttribute("aria-live", "polite");
      return hero;
    }
    function selectors() {
      const { suite, suites, flow, versions, baseline, reports } = state;
      const options = host.library().map((f) => [f.blueprint_id, f.name]);
      const workflow = select("Workflow", options, flow.blueprint_id, (id) =>
        switchTo(() => work(() => loadWorkflow(host.library().find((f) => f.blueprint_id === id)))),
      );
      const version = select(
        "Workflow version",
        versions.map((f, i) => [f.id, "v" + f.version + (i === 0 ? " · Latest" : "")]),
        flow.id,
        (id) => {
          if (batch) return;
          const target = versions.find((v) => v.id === id);
          if (state.modified || !suite.id) {
            state.flow = target;
            state.report = null;
            draw();
            return;
          }
          work(() => loadSuite(suite, target, versions, suites));
        },
      );
      const available = suites.map((s) => [s.id, s.name + " · v" + s.version]);
      if (isHistoric())
        available.unshift(["prior", suite.name + " · v" + suite.version + " (past)"]);
      if (!suite.id) available.unshift(["draft", suite.name + " · Draft"]);
      if (writable) available.push(["new", "+ New suite"], ["import", "Import JSON…"]);
      const choose = select(
        "Test suite",
        available,
        isHistoric() ? "prior" : suite.id || "draft",
        (id) =>
          switchTo(() => {
            if (id === "new") editName(true);
            else if (id === "import") importSuite();
            else
              work(() =>
                loadSuite(
                  suites.find((s) => s.id === id),
                  flow,
                  versions,
                  suites,
                ),
              );
          }),
      );
      const base = select(
        "Baseline for next run",
        [["", "No baseline"], ...reports.map((r) => [r.id, currentReportLabel(r)])],
        baseline,
        (v) => {
          state.baseline = v;
          draw();
        },
      );
      base.disabled = !writable || state.modified || !reports.length || !!batch;
      version.disabled = !!batch;
      return el(
        "section",
        "tl-fields",
        field("Workflow", workflow),
        field("Version", version),
        field("Test suite", choose),
        field("Baseline for next run", base),
      );
    }
    function evidence(c) {
      const pane = el("article", "tl-evidence");
      const { suite, flow, report, index } = state;
      const result = report?.cases[index];
      const row = el("div", "tl-row", el("h3", "", c.name));
      if (editable()) {
        const controls = el(
          "div",
          "tl-tools",
          button("Edit case", () => editCase(index), "small-button", "pencil"),
          disable(
            button("Duplicate case", () => editCase(index, true), "icon-button", "duplicate", true),
            suite.cases.length >= 10,
          ),
          disable(
            button(
              "Delete case",
              () =>
                confirmAction(
                  "Delete this case?",
                  c.name + " will be removed from the draft.",
                  "Delete case",
                  () => {
                    suite.cases.splice(index, 1);
                    state.index = Math.max(0, index - 1);
                    modify();
                  },
                ),
              "icon-button",
              "trash",
              true,
            ),
            suite.cases.length === 1,
          ),
        );
        row.append(controls);
      }
      pane.append(row);
      if (result) {
        const record = () => api("runs/" + result.run_id);
        const node = (result.checks.find((c) => !c.passed) || result.checks[0]).node;
        const links = el("div", "tl-tools");
        if (result.change && result.change !== "unchanged")
          links.append(badge(result.passed, result.passed ? "Improvement" : "Regression"));
        links.append(
          button(
            "Replay run",
            () =>
              work(async () => {
                const run = await record();
                if (!disposed) host.replay(run, flow, node);
              }),
            "small-button",
            "history",
          ),
        );
        if (report.baseline_id && report.baseline_available !== false)
          links.append(
            button(
              "Compare outputs",
              () =>
                work(async () => {
                  const previous = await api("test-reports/" + report.baseline_id);
                  const [a, b] = await Promise.all([
                    api("runs/" + previous.cases[index].run_id),
                    record(),
                  ]);
                  if (!disposed) host.compare(a, b, state.versions, node);
                }),
              "small-button",
              "compare",
            ),
          );
        pane.append(links);
        if (result.error) pane.append(el("p", "bd-error", result.error));
      }
      pane.append(
        el("h4", "", "Test input"),
        el("pre", "tl-prompt", c.prompt),
        el("h4", "", "Output checks"),
      );
      c.checks.forEach((rule, i) => {
        const outcome = result?.checks[i];
        const node = flow.nodes.find((n) => n.id === rule.node);
        const title = el(
          "div",
          "tl-assertion",
          el("strong", "", node?.name || rule.node + " · Missing"),
          el("span", "", rules[rule.kind]),
          rule.value ? el("code", "", rule.value) : null,
          outcome ? badge(outcome.passed, outcome.passed ? "Passed" : "Failed") : null,
        );
        if (!outcome) {
          pane.append(title);
          return;
        }
        const details = el("details", "tl-output", el("summary", "", title));
        if (!outcome.passed) {
          details.open = true;
          details.append(el("p", "bd-error", outcome.reason));
        }
        details.append(
          el("h4", "", "Actual output" + (outcome.truncated ? " · First 6,000 characters" : "")),
          el("pre", "tl-prompt", outcome.actual ?? "No output available."),
        );
        pane.append(details);
      });
      return pane;
    }

    function isHistoric() {
      return state.suites.some((s) => s.id === state.suite.id && s.version > state.suite.version);
    }
    function editable() {
      return writable && !batch && !isHistoric();
    }
    function casesPanel() {
      const { suite, index, report, modified } = state;
      const controls = el("div", "tl-row", el("h2", "", "Cases · " + suite.cases.length));
      if (editable())
        controls.append(
          disable(
            button("Add case", () => editCase(null), "small-button", "plus"),
            suite.cases.length >= 10,
          ),
        );
      const list = el("nav", "tl-list");
      list.setAttribute("aria-label", "Test cases");
      suite.cases.forEach((c, i) => {
        const result = report?.cases[i];
        const b = button(
          c.name,
          () => {
            state.index = i;
            draw();
            content.querySelector(".tl-case[aria-pressed=true]").focus({ preventScroll: true });
          },
          "tl-case",
        );
        b.setAttribute("aria-pressed", index === i);
        const status = pending
          ? pending.index > i
            ? "done"
            : pending.index === i
              ? "testing"
              : "waiting"
          : result
            ? result.passed
              ? "ok"
              : "bad"
            : "idle";
        const badge = el(
          "span",
          "tl-dot " + status,
          result && !pending
            ? icon(result.passed ? "check" : "close")
            : String(i + 1).padStart(2, "0"),
        );
        badge.setAttribute("aria-hidden", "true");
        b.replaceChildren(
          badge,
          el(
            "span",
            "",
            el("strong", "", c.name),
            el(
              "small",
              "",
              result && !pending
                ? (result.change === "regression"
                    ? "Regression"
                    : result.passed
                      ? "Passed"
                      : "Failed") +
                    " · " +
                    size(c.checks.length, "check")
                : size(c.checks.length, "check"),
            ),
          ),
          icon("right"),
        );
        list.append(b);
      });
      const info = el(
        "div",
        "tl-foot",
        el(
          "div",
          "",
          el("strong", "", suite.name),
          el(
            "small",
            "",
            suite.id
              ? "Suite v" + suite.version + (modified ? " · Edited" : "")
              : modified
                ? "Draft"
                : "Suggested · Unsaved",
          ),
        ),
      );
      if (editable())
        info.append(button("Rename suite", () => editName(), "icon-button", "pencil", true));
      const side = el("aside", "tl-side", controls, list, info);
      return el("section", "tl-cases", side, evidence(suite.cases[index]));
    }
    function draw() {
      if (disposed) return;
      const tools = el("div", "tl-tools");
      const head = el(
        "header",
        "bd-header",
        el(
          "div",
          "bd-identity",
          el("h1", "", "Test lab"),
          el("p", "", "Check agent outputs across workflow versions."),
        ),
        tools,
      );
      content.replaceChildren(head);
      if (!state) {
        const draft = host.draft();
        const panel = el(
          "section",
          "tl-hero tl-start",
          wave(),
          el(
            "div",
            "tl-caption",
            el("div", "tl-kicker", icon("flask"), "Get started"),
            el("h2", "", "Test " + draft.name),
            el(
              "p",
              "",
              writable
                ? "Save this workflow and its sample input to create your first test suite. You can review the cases before running them."
                : "Test suites appear here when an operator saves a workflow.",
            ),
          ),
        );
        if (writable)
          panel.querySelector(".tl-caption").append(
            button(
              "Save workflow & open tests",
              () =>
                work(async () => {
                  const entry = await host.saveDraft();
                  if (entry && !disposed) await loadWorkflow(entry);
                  else if (!disposed) host.edit();
                }),
              "button primary",
              "save",
            ),
          );
        tools.append(button("Open builder", () => host.edit(), "button secondary", "builder"));
        content.append(panel);
        return;
      }
      const { flow, suite, modified, report } = state;
      if (!root.hidden && location.hash.split("/")[0] === "#tests" && !batch) {
        const link = report ? "#tests/report/" + report.id : "#tests/" + flow.id;
        if (location.hash !== link) window.history.replaceState(null, "", link);
      }
      const edit = button(
        "Edit workflow",
        () => host.edit(flow),
        "button secondary",
        "builder",
        true,
      );
      const more = button(
        "Export tests",
        () => exportJson(portable(suite), "test-suite"),
        "button secondary",
        "download",
        true,
      );
      const history = button("Past reports", reportsDialog, "button secondary", "history");
      history.disabled = !suite.id || modified || !!batch;
      if (pending) {
        const done = pending.index === suite.cases.length;
        tools.append(
          disable(
            button(
              done ? "Grading…" : pending.stop ? "Stopping…" : "Stop tests",
              stop,
              "button secondary",
              "stop",
            ),
            done || pending.stop,
          ),
        );
        content.inert = false;
      } else {
        tools.append(edit, more, history);
        if (writable) {
          if (isHistoric())
            tools.append(
              button(
                "Copy as draft",
                () => {
                  state.suite = portable(state.suite);
                  state.reports = [];
                  modify();
                },
                "button secondary",
                "duplicate",
              ),
            );
          else if (batch)
            tools.append(button("End batch", () => switchTo(draw), "button secondary"));
          else if (!suite.id || modified)
            tools.append(button("Save suite", () => work(save), "button secondary", "save"));
          tools.append(
            button(
              batch ? "Resume tests" : "Run " + size(suite.cases.length, "case"),
              requestRun,
              "button primary",
              "run",
            ),
          );
        }
      }
      const controls = selectors();
      const body = casesPanel();
      controls.inert = body.inert = !!pending;
      content.append(controls, hero());
      if (!pending) {
        const info =
          message ||
          (isHistoric()
            ? "Viewing a past suite version. Select the latest version under Test suite to edit."
            : "") ||
          (!suite.id
            ? "Review the draft cases, then save or run the suite."
            : modified
              ? "Edited checks will start a new suite version."
              : !writable
                ? "View only"
                : flow.nodes.some((n) => n.operation === "agent")
                  ? "Server agents may use paid providers."
                  : "");
        if (info || report)
          content.append(
            el(
              "div",
              "tl-row tl-note",
              el(
                "span",
                "",
                info || (report ? "Select a check to inspect the recorded output." : ""),
              ),
              report
                ? el(
                    "div",
                    "tl-tools",
                    button(
                      "Copy report link",
                      async (e) => {
                        const link = new URL(location.href);
                        link.hash = "tests/report/" + report.id;
                        const b = e.currentTarget;
                        try {
                          await navigator.clipboard.writeText(link.href);
                          b.textContent = "Link copied";
                        } catch {
                          if (!disposed)
                            modal(
                              "Report link",
                              el(
                                "p",
                                "",
                                "Only workspace members with access can open this report.",
                              ),
                              input("Report URL", link.href, 4096),
                            );
                        }
                      },
                      "small-button",
                      "link",
                    ),
                    button(
                      "Download report",
                      () => exportJson(report, "report-" + report.id),
                      "small-button",
                      "download",
                    ),
                  )
                : null,
            ),
          );
      }
      content.append(body);
      const list = body.querySelector(".tl-list"),
        active = list.querySelector('[aria-pressed="true"]');
      if (active && list.scrollWidth > list.clientWidth)
        list.scrollLeft =
          active.getBoundingClientRect().left - list.getBoundingClientRect().left - 7;
    }
    function warn(event) {
      if (state?.modified || pending) {
        event.preventDefault();
        event.returnValue = "";
      }
    }
    window.addEventListener("beforeunload", warn);
    return {
      show,
      busy: () => busy,
      destroy() {
        disposed = true;
        dialog.close();
        dialog.remove();
        root.replaceChildren();
        window.removeEventListener("beforeunload", warn);
      },
    };
  }
  window.WorkflowTests = { create };
})();
