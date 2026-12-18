/* Editable workflow definitions stay in memory until the operator saves a version. */
(() => {
  "use strict";
  const { el, icon, button, download } = window.StudioUI;
  const operations = {
    agent: {
      name: "Server agent",
      color: "#64dfec",
      hint: "Configured by your workspace operator.",
    },
    clean: {
      name: "Clean text",
      color: "#ac94ff",
      hint: "Normalise whitespace and remove blank lines.",
    },
    brief: {
      name: "Brief",
      color: "#57d8c3",
      hint: "Keep up to three sentences with recurring terms, in source order.",
    },
    checklist: {
      name: "Checklist",
      color: "#83b7ff",
      hint: "Turn each distinct sentence into a checklist item.",
    },
    keywords: {
      name: "Keywords",
      color: "#f1a0cf",
      hint: "Rank the eight most frequent terms with their counts.",
    },
    stats: {
      name: "Statistics",
      color: "#f5b887",
      hint: "Count words, distinct words, nonblank lines and characters.",
    },
    combine: {
      name: "Combine",
      color: "#ffbf80",
      hint: "Join input blocks in order and remove duplicate blocks.",
    },
  };
  const node = (id, name, operation, depends_on = []) => ({
    id,
    name,
    operation,
    depends_on,
    description: "",
  });
  const templates = [
    {
      name: "Meeting digest",
      description: "Turn meeting notes into a brief, a checklist and key topics.",
      prompt:
        "Prepare the onboarding pilot for Thursday.\nMaya will share the onboarding guide by Tuesday.\nLuca will confirm the pilot group and book the demo.\nCollect feedback from the pilot group on Friday.",
      nodes: [
        node("notes", "Notes", "clean"),
        node("summary", "Summary", "brief", ["notes"]),
        node("actions", "Action list", "checklist", ["notes"]),
        node("topics", "Key topics", "keywords", ["notes"]),
        node("digest", "Digest", "combine", ["summary", "actions", "topics"]),
      ],
    },
    {
      name: "Research snapshot",
      description: "Summarise an article alongside term frequency and reading statistics.",
      prompt: "Paste a passage or a research note here.",
      nodes: [
        node("excerpt", "Highlights", "brief"),
        node("terms", "Key terms", "keywords"),
        node("size", "Text metrics", "stats"),
        node("report", "Report", "combine", ["excerpt", "terms", "size"]),
      ],
    },
    {
      name: "Launch checklist",
      description: "Clean up a launch plan and turn it into a review checklist.",
      prompt:
        "Verify release checks. Confirm the on-call owner. Test the rollback plan. Share the release notes.",
      nodes: [
        node("prepare", "Launch plan", "clean"),
        node("review", "Checklist", "checklist", ["prepare"]),
      ],
    },
  ];
  const clone = (x) => JSON.parse(JSON.stringify(x));
  const uuid = () =>
    Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) =>
      byte.toString(16).padStart(2, "0"),
    ).join("");
  const validText = (s, limit, required = false) =>
    typeof s === "string" && Array.from(s).length <= limit && (!required || s.trim().length > 0);
  function depends(nodes, id, ancestor, seen = new Set()) {
    if (ancestor === id) return true;
    if (seen.has(id)) return false;
    seen.add(id);
    return nodes
      .find((n) => n.id === id)
      ?.depends_on.some((dep) => depends(nodes, dep, ancestor, seen));
  }
  function validate(def) {
    if (!validText(def.name, 80, true)) return "Give this workflow a name of up to 80 characters.";
    if (!validText(def.description, 400) || !validText(def.prompt, 4000))
      return "Check the workflow description and sample input lengths.";
    if (!Array.isArray(def.nodes) || !def.nodes.length || def.nodes.length > 12)
      return "Use between 1 and 12 agents.";
    const ids = new Set(def.nodes.map((n) => n.id));
    if (ids.size !== def.nodes.length || ids.has("input"))
      return "Each agent needs a unique ID other than input.";
    for (const n of def.nodes) {
      if (
        typeof n.id !== "string" ||
        !/^[a-z][a-z0-9_]{0,31}$/.test(n.id) ||
        !validText(n.name, 80, true) ||
        !validText(n.description, 500)
      )
        return "Check agent names, IDs and guidance lengths.";
      if (typeof n.operation !== "string" || !Object.hasOwn(operations, n.operation))
        return "Choose a supported operation for each agent.";
      if (n.operation === "agent") {
        if (
          typeof n.profile_id !== "string" ||
          !/^[a-z][a-z0-9_-]{0,63}$/.test(n.profile_id) ||
          typeof n.profile_revision !== "string" ||
          !/^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$/.test(n.profile_revision) ||
          n.description
        )
          return "Choose a server agent with a valid revision and no output note.";
      } else if (n.profile_id !== undefined || n.profile_revision !== undefined)
        return "Only server agents can have a profile.";
      const deps = n.depends_on;
      if (
        !Array.isArray(deps) ||
        deps.length > 6 ||
        new Set(deps).size !== deps.length ||
        deps.some((id) => !ids.has(id))
      )
        return "An agent can have up to six distinct inputs from this workflow.";
    }
    if (def.nodes.some((n) => n.depends_on.some((id) => depends(def.nodes, id, n.id))))
      return "That connection would create a loop. Choose another source.";
    return "";
  }
  function imported(raw) {
    const allowed = (item, keys) =>
      item &&
      typeof item === "object" &&
      !Array.isArray(item) &&
      Object.keys(item).every((k) => keys.includes(k) && item[k] !== null);
    if (
      !allowed(raw, ["name", "description", "prompt", "nodes"]) ||
      !Array.isArray(raw.nodes) ||
      raw.nodes.some(
        (n) =>
          !allowed(n, [
            "id",
            "name",
            "operation",
            "description",
            "depends_on",
            "profile_id",
            "profile_revision",
          ]) ||
          (n.depends_on !== undefined && !Array.isArray(n.depends_on)),
      )
    )
      throw Error("Choose a builder definition with only supported fields.");
    const def = definition(raw),
      err = validate(def);
    if (err) throw Error(err);
    return def;
  }
  function definition(source) {
    if (!Array.isArray(source?.nodes) || source.nodes.length > 12)
      throw Error("Choose a workflow JSON file exported by Builder.");
    return {
      name: source.name,
      description: source.description ?? "",
      prompt: source.prompt ?? "",
      nodes: source.nodes.map((n) => ({
        id: n.id,
        name: n.name,
        operation: n.operation,
        ...(n.profile_id !== undefined ? { profile_id: n.profile_id } : {}),
        ...(n.profile_revision !== undefined ? { profile_revision: n.profile_revision } : {}),
        description: n.description ?? "",
        depends_on: [...(n.depends_on ?? [])],
      })),
    };
  }
  function create(host) {
    const localOps = Object.entries(operations).filter(([id]) => id !== "agent");
    const profileFor = (n) =>
      host.profiles.find((p) => p.id === n.profile_id && p.revision === n.profile_revision);
    const needsProfile = (def) => def.nodes.some((n) => n.operation === "agent");
    const missing = (def) => def.nodes.find((n) => n.operation === "agent" && !profileFor(n));
    const root = document.querySelector('[data-panel="builder"]');
    const dialog = el("dialog", "bd-dialog");
    document.body.append(dialog);
    dialog.addEventListener("close", () => {
      if (!dialog.open) dialog.replaceChildren();
    });
    const alert = el("p", "bd-alert");
    alert.setAttribute("role", "alert");
    alert.hidden = true;
    const toast = el("div", "bd-toast");
    toast.setAttribute("role", "status");
    toast.hidden = true;
    const inspector = el("aside", "bd-inspector");
    inspector.setAttribute("aria-label", "Agent and workflow settings");
    let state,
      selected,
      base,
      original,
      template = true,
      tab = "agent",
      undo = [],
      redo = [],
      toastTimer,
      saveKey,
      disposed = false,
      saving = false;
    const canvas = window.WorkflowCanvas.create({
      select: pick,
      toggle: addEdge,
      add: addAgent,
      operations,
      undo: () => travel(undo, redo),
      redo: () => travel(redo, undo),
    });
    const titleText = el("span", "");
    const status = el("span", "bd-state");
    const nameButton = button("Open workflow library", library, "bd-title");
    nameButton.setAttribute("aria-label", "Open workflow library");
    nameButton.replaceChildren(titleText, icon("down"));
    const subtitle = el("p", "");
    const saveButton = button("Save version", () => save(), "button secondary", "save");
    const runButton = button("Save & run", () => runDialog(), "button primary", "run");
    const historyButton = button("Version history", versions, "button secondary", "history", true);
    const testButton = button(
      "Test workflow",
      testDialog,
      "button secondary bd-test",
      "flask",
      true,
    );
    testButton.append(el("span", "", "Test"));
    const exportButton = button("Export workflow", exportDialog, "button secondary", "code", true);
    const top = el(
      "header",
      "bd-header",
      el(
        "div",
        "bd-identity",
        el("div", "bd-titleline", el("h1", "", nameButton), status),
        subtitle,
      ),
      el(
        "div",
        "bd-actions",
        historyButton,
        exportButton,
        testButton,
        host.canOperate() ? saveButton : null,
        host.canOperate() ? runButton : null,
      ),
    );
    const sampleText = el("span", "");
    const promptButton = button("Edit sample input", inputDialog, "bd-sample");
    promptButton.setAttribute("aria-label", "Edit sample input");
    promptButton.replaceChildren(
      el("span", "bd-sample-icon", icon("file")),
      el("span", "bd-sample-body", el("b", "", "Sample input"), sampleText),
      icon("pencil"),
    );
    const content = el(
      "div",
      "bd-content",
      el("section", "bd-primary", canvas.root, promptButton),
      inspector,
    );
    const foot = el("footer", "bd-footer");
    root.replaceChildren(top, alert, content, foot, toast);
    const eq = () => JSON.stringify(state) === original;
    const current = () => state.nodes.find((n) => n.id === selected);
    const glyph = (n) => {
      const mark = el("span", "bd-mark", icon(n.operation));
      mark.style.setProperty("--tint", operations[n.operation].color);
      return mark;
    };
    function report(message = "") {
      alert.hidden = !message;
      alert.textContent = message;
    }
    function inform(message) {
      clearTimeout(toastTimer);
      toast.textContent = message;
      toast.hidden = false;
      toastTimer = setTimeout(() => (toast.hidden = true), 3500);
    }
    function refresh() {
      titleText.textContent = state.name.trim() || "Untitled workflow";
      nameButton.title = titleText.textContent + " · Open workflow library";
      status.textContent = base
        ? "v" + base.version + (eq() ? "" : " · Edited")
        : template && eq()
          ? "Starter"
          : "Draft";
      subtitle.textContent = state.description || "Connect agents and save a reusable workflow.";
      sampleText.textContent = state.prompt || "Add a prompt for the next run";
      const dirty = !base || !eq();
      historyButton.hidden = !base;
      historyButton.disabled = saving;
      testButton.hidden = !host.canOperate() && (!base || !eq());
      testButton.disabled = saving;
      saveButton.disabled = saving || !dirty;
      runButton.replaceChildren(icon("run"), dirty ? "Save & run" : "Run workflow");
      runButton.disabled = saving || host.busy();
      canvas.history(undo.length > 0, redo.length > 0);
      const total = state.nodes.reduce((a, n) => a + n.depends_on.length, 0);
      foot.replaceChildren(
        el(
          "span",
          "",
          icon("arrange"),
          state.nodes.length +
            " agent" +
            (state.nodes.length === 1 ? "" : "s") +
            " · " +
            total +
            " connection" +
            (total === 1 ? "" : "s"),
        ),
        el(
          "span",
          "",
          icon("check"),
          host.canOperate()
            ? needsProfile(state)
              ? missing(state)
                ? "Unavailable profile · Select a replacement"
                : "Server agents · Provider charges may apply"
              : "Offline operations · No API key needed"
            : "View only · Export a copy to keep edits",
        ),
      );
    }
    function render(reset = false) {
      if (!current()) selected = state.nodes[0].id;
      canvas.draw(state.nodes, selected, reset);
      settings();
      refresh();
    }
    function load(source, version = null, starter = false) {
      const def = definition(source);
      const problem = validate(def);
      if (problem) throw Error(problem);
      state = def;
      template = starter;
      base = version;
      selected = state.nodes[0].id;
      tab = "agent";
      undo = [];
      redo = [];
      saveKey = null;
      original = JSON.stringify(state);
      report();
      render(true);
    }
    function checkpoint() {
      undo.push({ state: clone(state), selected });
      if (undo.length > 60) undo.shift();
      redo = [];
      saveKey = null;
      report();
    }
    function travel(from, to) {
      if (!from.length || saving) return;
      to.push({ state, selected });
      ({ state, selected } = from.pop());
      saveKey = null;
      report();
      render(true);
    }
    function pick(id) {
      selected = id;
      tab = "agent";
      canvas.highlight(id);
      settings();
      if (matchMedia("(max-width: 980px)").matches) inspector.scrollIntoView({ block: "start" });
    }
    function addEdge(from, to) {
      const target = state.nodes.find((n) => n.id === to);
      if (!target || from === to) return;
      if (target.depends_on.includes(from)) {
        inform("Already connected. Remove the input in Agent settings.");
        return;
      }
      if (depends(state.nodes, from, to)) {
        inform("That connection would create a loop.");
        return;
      }
      if (target.depends_on.length >= 6) {
        inform("An agent can have up to six inputs.");
        return;
      }
      checkpoint();
      target.depends_on.push(from);
      selected = to;
      tab = "agent";
      render(true);
    }
    function createNode(op, copy = null, profile = null) {
      if (state.nodes.length >= 12) {
        inform("Maximum of 12 agents per workflow.");
        return;
      }
      const id = op + "_" + uuid().slice(0, 6);
      const n = copy
        ? { ...clone(copy), id, name: (copy.name + " copy").slice(0, 80) }
        : node(id, operations[op].name, op, [selected]);
      if (profile)
        Object.assign(n, {
          profile_id: profile.id,
          profile_revision: profile.revision,
          name: profile.name,
        });
      checkpoint();
      state.nodes.push(n);
      selected = id;
      tab = "agent";
      render(true);
    }
    function addAgent() {
      if (state.nodes.length >= 12) {
        inform("Maximum of 12 agents per workflow.");
        return;
      }
      const grid = el("div", "bd-options");
      for (const [key, op] of localOps) {
        const option = button(
          op.name,
          () => {
            dialog.close();
            createNode(key);
          },
          "bd-option",
        );
        option.replaceChildren(
          glyph({ operation: key }),
          el("span", "", el("strong", "", op.name), el("small", "", op.hint)),
        );
        grid.append(option);
      }
      const agents = el("div", "bd-options");
      for (const p of host.profiles) {
        const option = button(
          p.name,
          () => {
            dialog.close();
            createNode("agent", null, p);
          },
          "bd-option",
        );
        option.replaceChildren(
          glyph({ operation: "agent" }),
          el(
            "span",
            "",
            el("strong", "", p.name + " · " + p.revision),
            el("small", "", p.description),
          ),
        );
        agents.append(option);
      }
      const help = el(
        "details",
        "bd-profile-help",
        el("summary", "", "Connect a Python agent"),
        el(
          "p",
          "",
          "A workspace operator can supply a trusted Python file when starting Studio. From the repository, try this offline example.",
        ),
        el(
          "pre",
          "bd-code",
          "python -m aetheragents.studio --agent-file examples/studio_agents.py",
        ),
        el(
          "p",
          "",
          "Only load files you trust. Python profiles can use tools and paid providers. Keep credentials on the server.",
        ),
      );
      modal(
        "Add an agent",
        el(
          "p",
          "",
          "The new agent will receive output from " +
            current().name +
            ". You can change its inputs later.",
        ),
        grid,
        el("h3", "bd-profiles", "Server agents"),
        host.profileError ? el("p", "bd-error", host.profileError) : null,
        agents.childElementCount ? agents : help,
      );
    }
    function remove() {
      if (state.nodes.length === 1) return;
      checkpoint();
      state.nodes = state.nodes.filter((n) => n.id !== selected);
      for (const n of state.nodes) n.depends_on = n.depends_on.filter((dep) => dep !== selected);
      selected = state.nodes[0].id;
      render(true);
      inform("Agent removed. Use Undo to restore it.");
    }
    function field(label, input, note) {
      return el(
        "label",
        "bd-field",
        el("span", "", label),
        input,
        note ? el("small", "", note) : null,
      );
    }
    function edit(target, prop, label, max, placeholder = "", lines = 0) {
      const input = el(lines ? "textarea" : "input", "bd-input");
      if (lines) input.rows = lines;
      input.maxLength = max;
      input.placeholder = placeholder;
      input.value = target[prop];
      input.setAttribute("aria-label", label);
      let changed = false;
      input.addEventListener("blur", () => (changed = false));
      input.addEventListener("input", () => {
        if (!changed) {
          checkpoint();
          changed = true;
        }
        saveKey = null;
        target[prop] = input.value;
        if (prop === "name" && target.id) canvas.rename(target);
        report();
        refresh();
      });
      return field(label, input);
    }
    function sourceList(n) {
      const list = el("div", "bd-sources");
      if (!n.depends_on.length)
        list.append(button("Workflow input", inputDialog, "bd-source base", "file"));
      n.depends_on.forEach((id, i) => {
        const src = state.nodes.find((other) => other.id === id);
        const drop = button(
          "Disconnect " + src.name,
          () => {
            checkpoint();
            n.depends_on.splice(i, 1);
            render(true);
          },
          "bd-mini",
          "close",
          true,
        );
        const earlier = i
          ? button(
              "Move " + src.name + " up",
              () => {
                checkpoint();
                n.depends_on.splice(i - 1, 2, id, n.depends_on[i - 1]);
                render();
              },
              "bd-mini",
              "up",
              true,
            )
          : null;
        list.append(el("div", "bd-source", glyph(src), el("span", "", src.name), earlier, drop));
      });
      const available = state.nodes.filter(
        (other) => !depends(state.nodes, other.id, n.id) && !n.depends_on.includes(other.id),
      );
      const add = el("select", "bd-input");
      add.setAttribute("aria-label", "Connect input");
      add.add(new Option("Connect input…", ""));
      for (const src of available) add.add(new Option(src.name, src.id));
      add.addEventListener("change", () => {
        if (add.value) addEdge(add.value, n.id);
      });
      if (available.length && n.depends_on.length < 6) list.append(add);
      return el("div", "bd-field", el("span", "", "Receives from"), list);
    }
    function settings() {
      const tabs = el("div", "bd-tabs");
      for (const [key, label, symbol] of [
        ["agent", "Agent", "settings"],
        ["workflow", "Workflow", "arrange"],
      ]) {
        const b = button(
          label,
          () => {
            tab = key;
            settings();
            inspector.querySelector('[aria-pressed="true"]').focus({ preventScroll: true });
          },
          "bd-tab",
          symbol,
        );
        b.setAttribute("aria-pressed", tab === key);
        tabs.append(b);
      }
      const body = el("div", "bd-settings");
      inspector.replaceChildren(tabs, body);
      const n = current(),
        op = operations[n.operation];
      if (tab === "workflow") {
        body.append(
          edit(state, "name", "Workflow name", 80),
          edit(state, "description", "Description", 400, "Describe the workflow", 3),
          edit(state, "prompt", "Sample input", 4000, "Enter an example", 6),
          button("Make a draft copy", () => copyWorkflow(), "small-button", "duplicate"),
        );
      } else {
        const choose = el("select", "bd-input");
        choose.setAttribute("aria-label", "Operation");
        for (const [id, item] of localOps) choose.add(new Option(item.name, id));
        const group = el("optgroup", "");
        group.label = "Server agents";
        for (const p of host.profiles)
          group.append(new Option(p.name + " · " + p.revision, "agent:" + p.id));
        const profile = profileFor(n);
        if (n.operation === "agent" && !profile) {
          const unavailable = new Option(
            n.profile_id + " · " + n.profile_revision + " unavailable",
            "unavailable",
          );
          unavailable.disabled = true;
          group.append(unavailable);
        }
        if (group.childElementCount) choose.append(group);
        choose.value =
          n.operation === "agent"
            ? profile
              ? "agent:" + n.profile_id
              : "unavailable"
            : n.operation;
        choose.onchange = () => {
          const p = host.profiles.find((p) => "agent:" + p.id === choose.value);
          checkpoint();
          if (p)
            Object.assign(n, {
              operation: "agent",
              profile_id: p.id,
              profile_revision: p.revision,
              description: "",
            });
          else {
            n.operation = choose.value;
            delete n.profile_id;
            delete n.profile_revision;
          }
          render();
          inspector.querySelector("select")?.focus({ preventScroll: true });
        };
        const drop = button("Delete agent", remove, "bd-mini bd-delete", "trash", true);
        drop.disabled = state.nodes.length === 1;
        const copy = button(
          "Duplicate agent",
          () => createNode(n.operation, n),
          "bd-mini",
          "duplicate",
          true,
        );
        copy.disabled = state.nodes.length >= 12;
        body.append(
          el(
            "div",
            "bd-agent-head",
            glyph(n),
            el("div", "", el("strong", "", op.name), el("small", "", n.id)),
            copy,
            drop,
          ),
          edit(n, "name", "Agent name", 80),
          field(
            "Operation",
            choose,
            n.operation === "agent"
              ? profile?.description ||
                  "This revision is unavailable. Choose a replacement before running."
              : op.hint,
          ),
          sourceList(n),
          n.operation === "agent"
            ? el(
                "p",
                "bd-profile-note",
                icon("agent"),
                "Uses a server profile. This step can call providers and tools.",
              )
            : edit(n, "description", "Output note", 500, "Append guidance to this output…", 3),
        );
      }
      body.append(
        button(
          "Back to canvas",
          () => root.scrollIntoView({ block: "start" }),
          "bd-to-canvas",
          "up",
        ),
      );
    }

    function modal(title, ...items) {
      const close = button("Close", () => dialog.close(), "icon-button", "close", true);
      const heading = el("h2", "", title);
      heading.id = "bd-dialog-heading";
      dialog.setAttribute("aria-labelledby", heading.id);
      dialog.replaceChildren(el("header", "detail-head", heading, close), ...items.filter(Boolean));
      if (!dialog.open) dialog.showModal();
      dialog.scrollTop = 0;
    }
    const cancel = () => button("Cancel", () => dialog.close());
    function replace(workflow, entry = null, starter = false) {
      const apply = () => {
        load(workflow, entry, starter);
        if (entry && workflow.version !== entry.version) {
          original = JSON.stringify(definition(entry));
          refresh();
        }
        dialog.close();
      };
      if (eq()) apply();
      else
        modal(
          "Replace unsaved edits?",
          el("p", "", "Opening " + workflow.name + " will discard your current edits."),
          el(
            "div",
            "dialog-actions",
            cancel(),
            button("Discard and open", apply, "button primary"),
          ),
        );
    }
    function copyWorkflow() {
      const copy = { ...state, name: state.name.slice(0, 74) + " copy" };
      load(copy);
      tab = "workflow";
      settings();
      inform("Draft copy created. Save it to add it to the library.");
    }
    function library() {
      const blank = { name: "New workflow", nodes: [node("start", "First agent", "clean")] };
      const body = el("div", "bd-library");
      const entry = (w, record = null, starter = false) => {
        const option = button(w.name, () => replace(w, record, starter), "bd-option");
        option.replaceChildren(
          el("span", "bd-symbol", icon(starter ? "arrange" : "folder")),
          el(
            "span",
            "",
            el("strong", "", w.name),
            el(
              "small",
              "",
              (record ? "v" + record.version + " · " : "") +
                w.nodes.length +
                " agents · " +
                (w.description || "No description"),
            ),
          ),
          icon("right"),
        );
        return option;
      };
      const saved = host.library();
      if (saved.length)
        body.append(el("h3", "", "Saved workflows"), ...saved.map((w) => entry(w, w)));
      body.append(el("h3", "", "Starters"), ...templates.map((w) => entry(w, null, true)));
      const file = el("input", "sr-only");
      file.type = "file";
      file.accept = ".json,application/json";
      file.hidden = true;
      const problem = el("p", "bd-error");
      problem.setAttribute("role", "alert");
      file.onchange = async () => {
        const picked = file.files[0];
        if (!picked) return;
        try {
          if (picked.size > 131072) throw Error("Choose a workflow file of up to 128 KiB.");
          const raw = JSON.parse(await picked.text());
          if (!file.isConnected || !dialog.open || picked !== file.files[0]) return;
          replace(imported(raw));
        } catch (error) {
          problem.textContent =
            error instanceof SyntaxError || error instanceof TypeError
              ? "Invalid workflow JSON. Choose an exported definition."
              : error.message;
          file.value = "";
        }
      };
      modal(
        "Workflow library",
        el(
          "div",
          "bd-library-actions",
          button("New workflow", () => replace(blank), "button primary", "plus"),
          button("Import JSON", () => file.click(), "button secondary", "up"),
          file,
        ),
        problem,
        body,
      );
    }
    function inputDialog() {
      const input = el("textarea", "bd-input");
      input.rows = 8;
      input.maxLength = 4000;
      input.value = state.prompt;
      modal(
        "Sample input",
        field("Workflow input", input),
        el(
          "p",
          "",
          "This example is saved with the workflow. You can use a different input for each run.",
        ),
        el(
          "div",
          "dialog-actions",
          cancel(),
          button(
            "Apply input",
            () => {
              if (state.prompt !== input.value) {
                checkpoint();
                state.prompt = input.value;
                settings();
                refresh();
              }
              dialog.close();
            },
            "button primary",
          ),
        ),
      );
      input.focus();
    }
    function exportDialog() {
      const issue = validate(state);
      if (issue) {
        report(issue);
        return;
      }
      const json = JSON.stringify(state, null, 2);
      // Encode user-authored fields as a JSON string literal, never as executable code.
      const python = [
        "import json",
        ...(needsProfile(state)
          ? ["import sys", "from aetheragents.agent_profiles import load_agent_profiles"]
          : ["from aetheragents.blueprints import build_blueprint"]),
        "",
        "definition = json.loads(" + JSON.stringify(json) + ")",
        needsProfile(state)
          ? "graph = load_agent_profiles(sys.argv[1]).build(definition)"
          : "graph = build_blueprint(definition)",
        'result = graph.run(definition["prompt"] or "Enter your text")',
        "print(result.outputs)",
        "",
      ].join("\n");
      const code = el("pre", "bd-code");
      const buttons = el("div", "bd-tabs");
      const save = button("Download JSON", () => {}, "button primary", "download");
      const copy = button(
        "Copy",
        async () => {
          try {
            await navigator.clipboard.writeText(code.textContent);
            copy.textContent = "Copied";
          } catch {
            const selection = window.getSelection();
            selection.selectAllChildren(code);
            copy.textContent = "Text selected";
          }
        },
        "button secondary",
        "duplicate",
      );
      const hint = el("p", "");
      function show(asPython) {
        code.textContent = asPython ? python : json;
        copy.textContent = "Copy";
        hint.textContent = asPython
          ? needsProfile(state)
            ? "Pass a trusted profile file as the first argument. It runs Python code and may call providers."
            : "Run this script with the matching AetherAgents package installed."
          : "Import this definition into any Studio workspace. It includes the sample input.";
        buttons.firstChild.setAttribute("aria-pressed", !asPython);
        buttons.lastChild.setAttribute("aria-pressed", asPython);
        save.replaceChildren(icon("download"), asPython ? "Download Python" : "Download JSON");
        save.onclick = () =>
          download(
            code.textContent,
            (state.name.toLowerCase().replace(/[^a-z0-9]+/g, "-") || "workflow") +
              (asPython ? ".py" : ".json"),
            asPython ? "text/x-python" : "application/json",
          );
      }
      buttons.append(
        button("JSON", () => show(false), "bd-tab"),
        button("Python", () => show(true), "bd-tab"),
      );
      modal("Export workflow", buttons, hint, code, el("div", "dialog-actions", copy, save));
      show(false);
    }
    async function versions() {
      const list = el("div", "bd-library", "Reading versions…");
      modal(
        "Version history",
        el("p", "", "Restore an earlier definition as a draft. Saving creates a new version."),
        list,
      );
      try {
        const { versions } = await host.api("blueprints/" + base.blueprint_id);
        if (disposed || !dialog.open || !list.isConnected) return;
        list.replaceChildren();
        for (const v of versions) {
          const row = el(
            "div",
            "bd-version",
            el(
              "div",
              "",
              el("strong", "", "v" + v.version + " · " + v.name),
              el("small", "", v.author + " · " + new Date(v.created * 1000).toLocaleString()),
            ),
          );
          const use = button(
            v.version === versions[0].version ? "Open latest" : "Restore v" + v.version,
            () => {
              replace(v, versions[0]);
            },
            "small-button",
          );
          row.append(use);
          if (host.canOperate() && !host.busy())
            row.append(button("Run v" + v.version, () => runDialog(v), "small-button", "run"));
          list.append(row);
        }
      } catch (error) {
        if (!disposed) list.textContent = error.message;
      }
    }
    function testDialog() {
      if (base && eq()) {
        host.test(base);
        return;
      }
      modal(
        "Save before testing",
        el(
          "p",
          "",
          "Tests run against a saved version. The workflow and sample input will be visible in your workspace.",
        ),
        el(
          "div",
          "dialog-actions",
          cancel(),
          button(
            "Save & open tests",
            async () => {
              dialog.close();
              const entry = await save();
              if (entry && !disposed) host.test(entry);
            },
            "button primary",
            "flask",
          ),
        ),
      );
    }
    async function save() {
      if (disposed || saving || !host.canOperate()) return null;
      if (base && eq()) return base;
      const issue = validate(state);
      if (issue) {
        report(issue);
        return null;
      }
      if (missing(state)) {
        report("Replace unavailable agent profiles before saving.");
        return null;
      }
      saveKey ??= uuid();
      saving = true;
      root.inert = true;
      refresh();
      report();
      try {
        const entry = await host.api("blueprints", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            definition: state,
            blueprint_id: base?.blueprint_id || null,
            base_version: base?.version || 0,
            request_key: saveKey,
          }),
        });
        if (disposed) return null;
        base = entry;
        state = definition(entry);
        original = JSON.stringify(state);
        template = false;
        saveKey = null;
        host.published(entry);
        render();
        inform("Saved version " + base.version);
        return entry;
      } catch (error) {
        if (!disposed) report(error.message);
        return null;
      } finally {
        saving = false;
        root.inert = false;
        if (!disposed) refresh();
      }
    }
    function runDialog(pinned = null) {
      if (!host.canOperate() || host.busy()) return;
      const issue = missing(pinned || state)
        ? "This workflow needs an unavailable server agent. Check the selected profile and revision."
        : validate(pinned || state);
      if (issue) {
        report(issue);
        return;
      }
      const input = el("textarea", "bd-input");
      input.required = true;
      input.maxLength = 4000;
      input.rows = 6;
      input.value = (pinned || state).prompt;
      const willSave = !pinned && (!base || !eq());
      const start = el("button", "button primary", icon("run"), "Start run");
      start.type = "submit";
      const form = el(
        "form",
        "",
        field("Task prompt", input),
        el("div", "dialog-actions", cancel(), start),
      );
      input.oninput = () => input.setCustomValidity("");
      form.onsubmit = async (event) => {
        event.preventDefault();
        const value = input.value.trim();
        if (!value) {
          input.setCustomValidity("Enter a task prompt.");
          input.reportValidity();
          return;
        }
        dialog.close();
        const entry = pinned || (await save());
        if (!disposed && entry) host.start(entry, value);
      };
      modal(
        "Run " + (pinned || state).name,
        el(
          "p",
          "",
          willSave
            ? "Studio will save this workflow to the workspace before running it."
            : "Use saved version " +
                (pinned || base).version +
                ". This run keeps its own copy of the prompt.",
        ),
        needsProfile(pinned || state)
          ? el(
              "p",
              "bd-profile-note",
              "This run uses server agents. Inputs may be sent to providers, trigger tools and incur charges.",
            )
          : null,
        form,
      );
      input.focus();
    }
    function keys(e) {
      if (
        root.hidden ||
        saving ||
        document.querySelector("dialog[open]") ||
        e.target.closest("input,textarea,select,[contenteditable]")
      )
        return;
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z") {
        e.preventDefault();
        if (e.shiftKey) travel(redo, undo);
        else travel(undo, redo);
      }
    }
    function warn(e) {
      if (!eq()) {
        e.preventDefault();
        e.returnValue = true;
      }
    }
    document.addEventListener("keydown", keys);
    window.addEventListener("beforeunload", warn);
    const first = host.library()[0];
    load(first || templates[0], first || null, !first);
    return {
      refresh,
      draft: () => clone(state),
      saveDraft: save,
      open(entry) {
        if (entry.id !== base?.id) {
          const newest = host.library().find((w) => w.blueprint_id === entry.blueprint_id);
          replace(entry, newest && newest.version > entry.version ? newest : entry);
        }
      },
      destroy() {
        disposed = true;
        canvas.dispose();
        dialog.close();
        dialog.remove();
        window.removeEventListener("beforeunload", warn);
        document.removeEventListener("keydown", keys);
        clearTimeout(toastTimer);
        root.inert = false;
        root.replaceChildren();
      },
    };
  }
  window.StudioBuilder = { create };
})();
