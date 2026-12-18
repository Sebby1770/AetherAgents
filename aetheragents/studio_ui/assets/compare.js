/* A read-only comparison of the run snapshots already visible in this workspace. */
(() => {
  "use strict";
  const stamps = new Intl.DateTimeFormat(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
    second: "2-digit",
  });
  const money = new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    maximumFractionDigits: 7,
  });
  const terminal = new Set(["completed", "cancelled", "failed"]);
  const limit = 12000;
  const text = (value) => (typeof value === "string" ? value : "");
  const workflow = (run) => run.workflowId ?? run.workflow_id;
  const blueprint = (run) => /^bp-([a-f0-9]{32})-v(\d+)$/.exec(workflow(run));
  const family = (run) => blueprint(run)?.[1] || workflow(run);
  const duration = (seconds) =>
    seconds > 0 && seconds < 0.0001
      ? "<0.1 ms"
      : seconds < 1
        ? +(seconds * 1000).toFixed(1) + " ms"
        : +seconds.toFixed(3) + " s";
  const numbers = (n) => n.toLocaleString();
  let dialog;

  const { el, icon, button } = window.StudioUI;
  function status(value) {
    const chip = el(
      "span",
      "run-status",
      value ? value[0].toUpperCase() + value.slice(1) : "Missing",
    );
    chip.dataset.status = value || "cancelled";
    return chip;
  }

  // Bound both the number of displayed characters and the alignment matrix. Long
  // replacements still show the common prefix/suffix and mark the entire middle.
  function diff(before, after) {
    const split = (value) => value.match(/[\p{L}\p{N}\p{M}_]+|[ \t]+|./gsu) || [];
    const a = split(before);
    const b = split(after);
    let i = 0,
      endA = a.length,
      endB = b.length;
    while (i < endA && i < endB && a[i] === b[i]) i++;
    while (endA > i && endB > i && a[endA - 1] === b[endB - 1]) {
      endA--;
      endB--;
    }
    const all = [document.createDocumentFragment(), document.createDocumentFragment()];
    const common = (words) => all.forEach((fragment) => fragment.append(words.join("")));
    function changed(left, right) {
      if (left.length) all[0].append(el("del", "", left.join("")));
      if (right.length) all[1].append(el("ins", "", right.join("")));
    }
    common(a.slice(0, i));
    const width = endB - i + 1;
    if ((endA - i + 1) * width > 160000 || i === endA || i === endB) {
      changed(a.slice(i, endA), b.slice(i, endB));
    } else {
      // Longest common subsequence, grouped before rendering to limit DOM work.
      const offset = i;
      const index = (x, y) => (x - offset) * width + y - offset;
      const lengths = new Uint16Array((endA - i + 1) * width);
      for (let x = endA - 1; x >= i; x--)
        for (let y = endB - 1; y >= i; y--) {
          lengths[index(x, y)] =
            a[x] === b[y]
              ? 1 + lengths[index(x + 1, y + 1)]
              : Math.max(lengths[index(x + 1, y)], lengths[index(x, y + 1)]);
        }
      let j = i;
      while (i < endA && j < endB) {
        const start = i;
        while (i < endA && j < endB && a[i] === b[j]) {
          i++;
          j++;
        }
        if (start < i) common(a.slice(start, i));
        const x = i,
          y = j;
        while (i < endA && j < endB && a[i] !== b[j]) {
          if (lengths[index(i + 1, j)] >= lengths[index(i, j + 1)]) i++;
          else j++;
        }
        changed(a.slice(x, i), b.slice(y, j));
      }
      changed(a.slice(i, endA), b.slice(j, endB));
    }
    common(a.slice(endA));
    return all;
  }

  function total(run, field) {
    const nodes = Object.values(run.nodes);
    if (!nodes.length || nodes.some((n) => n.status !== "completed" || !Number.isFinite(n[field])))
      return null;
    return nodes.reduce((sum, n) => sum + n[field], 0);
  }
  function metric(label, values, format) {
    const [a, b] = values;
    const cell = el("div", "cmp-metric", el("dt", "", label));
    if (values.every(Number.isFinite)) {
      const delta = Number((b - a).toFixed(7));
      const sign = delta > 0 ? "+" : delta < 0 ? "−" : "";
      cell.append(el("dd", "cmp-change", sign + format(Math.abs(delta))));
    } else cell.append(el("dd", "cmp-change", "—"));
    cell.append(
      el(
        "dd",
        "cmp-from",
        values.map((value) => (Number.isFinite(value) ? format(value) : "—")).join(" → "),
      ),
    );
    return cell;
  }

  function stage(id, names, pair) {
    const [a, b] = pair;
    const prompt = id === null;
    const content = (node) => text(prompt ? node?.prompt : node?.output);
    const partial = (node) =>
      Boolean(
        node?.outputTruncated || content(node).length > limit || text(node?.error).length > limit,
      );
    let kind = "same",
      label = "Identical";
    if (!a || !b) {
      kind = "changed";
      label = !a ? "Only B" : "Only A";
    } else if (
      content(a) !== content(b) ||
      text(a.error) !== text(b.error) ||
      (!prompt && a.status !== b.status)
    ) {
      kind = "changed";
      label = "Changed";
    } else if (partial(a) || partial(b)) {
      kind = "partial";
      label = "Partial";
    }
    return {
      id,
      title: prompt ? "Task prompt" : Array.from(new Set(names.filter(Boolean))).join(" → ") || id,
      pair,
      values: pair.map((n) => content(n).slice(0, limit)),
      partial: pair.map(partial),
      kind,
      label,
    };
  }

  function lock() {
    dialog?.close();
    dialog?.remove();
    dialog = null;
  }
  function open({ runs, selected, workflows = [], initialStage }) {
    lock();
    const modal = (dialog = el("dialog", "cmp-dialog"));
    const title = el("h2", "", "Compare runs");
    title.id = "cmp-heading";
    modal.setAttribute("aria-labelledby", title.id);
    const close = button("Close comparison", lock, "icon-button", "close", true);
    modal.append(el("header", "cmp-head", el("span", "cmp-logo", icon("compare")), title, close));
    modal.addEventListener(
      "close",
      () => {
        if (dialog === modal) lock();
      },
      { once: true },
    );
    modal.addEventListener("click", (event) => {
      if (event.target !== modal) return;
      const r = modal.getBoundingClientRect();
      if (
        event.clientX < r.left ||
        event.clientX > r.right ||
        event.clientY < r.top ||
        event.clientY > r.bottom
      )
        lock();
    });
    // Insights may open a retained snapshot older than the recent history list.
    const choices = selected ? [...runs, selected] : runs;
    const available = Array.from(
      new Map(
        choices.filter((r) => !r.sample && terminal.has(r.status)).map((r) => [r.id, r]),
      ).values(),
    );
    document.body.append(modal);
    if (available.length < 2) {
      modal.append(
        el(
          "p",
          "cmp-empty",
          "Finish two workflow runs to compare prompts, agent outputs and timing. Examples and runs in progress are excluded.",
        ),
      );
      modal.showModal();
      return;
    }

    const latest = available.find((run) => run.id === selected?.id) || available[0];
    const candidates = available.filter((run) => run.id !== latest.id);
    const previous =
      candidates.find((run) => family(run) === family(latest) && run.started <= latest.started) ||
      candidates.find((run) => family(run) === family(latest)) ||
      candidates[0];
    const picks = [previous, latest].map((run, i) => {
      const select = el("select");
      select.setAttribute("aria-label", i ? "Run B" : "Run A");
      for (const item of available) {
        const version = blueprint(item)?.[2];
        const time = Number.isFinite(item.started) ? stamps.format(item.started) : "Time unknown";
        const label = [item.name + (version ? " v" + version : ""), time, item.id.slice(0, 8)].join(
          " · ",
        );
        select.add(new Option(label, item.id));
      }
      select.value = run.id;
      select.addEventListener("change", update);
      return select;
    });
    function picker(i) {
      return el(
        "div",
        "cmp-picker",
        el("span", "cmp-side", i ? "B" : "A"),
        picks[i],
        el("span", "cmp-meta"),
      );
    }
    const swap = button(
      "Swap runs",
      () => {
        [picks[0].value, picks[1].value] = [picks[1].value, picks[0].value];
        update();
      },
      "cmp-swap",
      "compare",
      true,
    );
    const selectors = el("div", "cmp-pickers", picker(0), swap, picker(1));
    const metrics = el("dl", "cmp-metrics");
    const warning = el("p", "cmp-warning");
    const filters = el("div", "cmp-filter");
    const summary = el("span", "cmp-count");
    summary.setAttribute("role", "status");
    const stages = el("nav", "cmp-stages");
    stages.setAttribute("aria-label", "Comparison stages");
    const detail = el("article", "cmp-detail");
    const highlight = el("input");
    highlight.type = "checkbox";
    highlight.checked = true;
    highlight.onchange = () => modal.classList.toggle("cmp-plain", !highlight.checked);
    const tools = el(
      "div",
      "cmp-tools",
      filters,
      summary,
      el("label", "", highlight, "Highlight changes"),
    );
    const workspace = el("div", "cmp-workspace", stages, detail);
    modal.append(selectors, metrics, warning, tools, workspace);

    // A single column on small screens keeps long B outputs one tap away.
    const sides = el("div", "cmp-sides");
    function switchSide(side) {
      detail.dataset.side = side;
      for (const choice of sides.children)
        choice.setAttribute("aria-pressed", choice.dataset.side === side);
    }
    for (const [side, label] of [
      ["both", "Both"],
      ["a", "Run A"],
      ["b", "Run B"],
    ]) {
      const choice = button(label, () => switchSide(side), "");
      choice.dataset.side = side;
      sides.append(choice);
    }
    switchSide("both");

    let entries = [],
      current = initialStage,
      filter = "all",
      peak;
    for (const [id, label] of [
      ["all", "All"],
      ["changed", "Changed"],
      ["same", "Identical"],
    ]) {
      const item = button(
        label,
        () => {
          filter = id;
          render();
        },
        "",
      );
      item.dataset.filter = id;
      filters.append(item);
    }
    function update() {
      const pair = picks.map((p) => available.find((run) => run.id === p.value));
      picks.forEach((pick, i) => {
        for (const option of pick.options) option.disabled = option.value === picks[1 - i].value;
        const run = pair[i];
        const meta = pick.nextElementSibling;
        const excerpt = el("span", "cmp-excerpt", text(run.prompt));
        meta.replaceChildren(status(run.status), el("span", "", run.actor || "Local run"), excerpt);
        pick.title = pick.selectedOptions[0].text;
      });
      const ids = new Set(pair.flatMap((run) => Object.keys(run.nodes)));
      const labels = pair.map(
        (run) =>
          new Map(workflows.find((w) => w.id === workflow(run))?.nodes?.map((n) => [n.id, n.name])),
      );
      entries = [stage(null, [], pair)];
      for (const id of ids) {
        const nodes = pair.map((r) => (Object.hasOwn(r.nodes, id) ? r.nodes[id] : null));
        entries.push(
          stage(
            id,
            labels.map((names) => names.get(id)),
            nodes,
          ),
        );
      }
      peak = entries
        .slice(1)
        .reduce(
          (longest, entry) =>
            Math.max(
              longest,
              ...entry.pair.map((n) => (Number.isFinite(n?.duration) ? n.duration : 0)),
            ),
          0,
        );
      const n = entries.filter((e) => e.id !== null && e.kind === "changed").length;
      summary.textContent = n + " of " + ids.size + " stages changed";
      const warnings = [];
      if (workflow(pair[0]) !== workflow(pair[1]))
        warnings.push("Different workflows or versions. Stages are matched by ID.");
      if (entries.some((e) => e.partial.some(Boolean)))
        warnings.push("Some outputs are partial. Only retained text is shown.");
      warning.textContent = warnings.join(" ");
      warning.hidden = !warning.textContent;
      metrics.replaceChildren(
        metric(
          "Duration",
          pair.map((r) => r.duration),
          duration,
        ),
        metric(
          "Stage tokens",
          pair.map((r) => total(r, "tokens")),
          numbers,
        ),
        metric(
          "Stage cost",
          pair.map((r) => total(r, "cost_usd")),
          (n) => money.format(n),
        ),
      );
      render();
    }
    function render() {
      for (const item of filters.children)
        item.setAttribute("aria-pressed", item.dataset.filter === filter);
      const shown = entries.filter((row) => filter === "all" || row.kind === filter);
      stages.replaceChildren();
      workspace.classList.toggle("cmp-no-stages", !shown.length);
      if (!shown.length) {
        detail.replaceChildren(
          el(
            "p",
            "cmp-empty",
            "No " +
              (filter === "same" ? "identical" : "changed") +
              " stages or prompts in this pair.",
          ),
        );
        return;
      }
      const selectedIndex = Math.max(
        0,
        shown.findIndex((row) => row.id === current),
      );
      for (const [index, entry] of shown.entries()) {
        const item = button(el("strong", "", entry.title), () => inspect(index), "cmp-stage");
        item.append(el("span", "cmp-kind " + entry.kind, entry.label));
        if (entry.id !== null) {
          const timing = el("span", "cmp-bars");
          timing.setAttribute("aria-hidden", "true");
          const times = entry.pair.map((n) =>
            Number.isFinite(n?.duration) ? duration(n.duration) : "—",
          );
          item.title = entry.title + " · A " + times[0] + " · B " + times[1];
          for (const side of entry.pair) {
            const fill = el("i");
            fill.style.width =
              (peak && Number.isFinite(side?.duration) ? (100 * side.duration) / peak : 0) + "%";
            timing.append(fill);
          }
          item.append(timing);
        }
        item.addEventListener("keydown", (event) => {
          const target = {
            ArrowDown: index + 1,
            ArrowRight: index + 1,
            ArrowUp: index - 1,
            ArrowLeft: index - 1,
            Home: 0,
            End: shown.length - 1,
          }[event.key];
          if (!Number.isInteger(target)) return;
          event.preventDefault();
          const next = (target + shown.length) % shown.length;
          inspect(next);
          stages.children[next].focus();
        });
        stages.append(item);
      }
      function inspect(index) {
        const row = shown[index];
        current = row.id;
        Array.from(stages.children).forEach((item, i) => {
          item.tabIndex = i === index ? 0 : -1;
          if (i === index) item.setAttribute("aria-current", "true");
          else item.removeAttribute("aria-current");
        });
        // Reveal partially clipped tabs without scrolling the dialog itself.
        const active = stages.children[index];
        const box = active.getBoundingClientRect();
        const strip = stages.getBoundingClientRect();
        if (box.left < strip.left || box.right > strip.right)
          stages.scrollLeft += box.left - strip.left + (box.width - strip.width) / 2;
        if (box.top < strip.top || box.bottom > strip.bottom)
          stages.scrollTop += box.top - strip.top + (box.height - strip.height) / 2;
        showDetails(row);
      }
      inspect(selectedIndex);
    }
    function showDetails(row) {
      const prompt = row.id === null;
      const heading = el(
        "div",
        "cmp-stage-head",
        el("h3", "", row.title),
        el("span", "cmp-kind " + row.kind, row.label),
      );
      if (!prompt && row.title !== row.id) heading.append(el("code", "", row.id));
      const contents = diff(...row.values);
      const errors = diff(...row.pair.map((node) => text(node?.error).slice(0, limit)));
      const panels = row.pair.map((node, i) => {
        const name = i ? "Run B" : "Run A";
        const content = el("section", "cmp-output");
        content.setAttribute("aria-label", name);
        const head = el("header", "", el("b", "", name));
        if (!prompt && node) head.append(status(node.status));
        content.append(head);
        if (!node) {
          content.append(el("p", "", "Stage absent from this run."));
          return content;
        }
        if (!prompt) {
          content.append(
            el(
              "small",
              "",
              [
                Number.isFinite(node.duration) ? duration(node.duration) : "Time unknown",
                Number.isFinite(node.tokens) ? numbers(node.tokens) + " tokens" : "Tokens unknown",
                Number.isFinite(node.cost_usd) ? money.format(node.cost_usd) : "Cost unknown",
              ].join(" · "),
            ),
          );
        }
        if (row.values[i]) content.append(el("pre", "", contents[i]));
        else if (!node.error) content.append(el("p", "", "No output recorded."));
        if (node.error) content.append(el("pre", "cmp-error", errors[i]));
        if (row.partial[i]) content.append(el("small", "", "Partial text"));
        return content;
      });
      const panes = el("div", "cmp-outputs", ...panels);
      panes.tabIndex = 0;
      panes.setAttribute("role", "region");
      panes.setAttribute("aria-label", "Compared text");
      detail.replaceChildren(heading, sides, panes);
    }
    update();
    modal.append(
      el(
        "footer",
        "cmp-foot",
        "Changes show B minus A. Timing bars compare stage duration. A dash means the total is unavailable.",
      ),
    );
    modal.showModal();
  }
  window.RunCompare = Object.freeze({ open, lock });
})();
