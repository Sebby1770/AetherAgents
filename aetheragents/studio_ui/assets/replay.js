/* Read-only playback of a terminal run's ordered event journal. */
(() => {
  "use strict";
  const { el, button, icon, vector } = window.StudioUI;
  const colors = ["#b89dff", "#67e2ce", "#8abaff", "#ffbf81", "#eb99d4"];
  const terminal = (event) => event.type === "result" || event.type === "error";
  const label = (text) => text.charAt(0).toUpperCase() + text.slice(1);
  const ms = (n) => (n < 1000 ? Math.round(n) + " ms" : Number((n / 1000).toFixed(3)) + " s");
  const price = new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    maximumFractionDigits: 7,
  });
  let session;
  function lock() {
    const prev = session;
    session = null;
    prev?.abort();
  }

  // Compact each event as it arrives. The start and terminal snapshots can
  // contain another copy of every output. Only individual stage events need it.
  async function collect(run, loadEvents, signal) {
    const events = [];
    await loadEvents(signal, (e) => {
      if (e.run_id !== run.id || e.seq !== events.length + 1)
        throw Error("The recorded sequence has a gap.");
      if (events.length >= 5000) throw Error("Replay supports up to 5,000 recorded events.");
      const { type, seq, at, node_id, attempt, reused } = e;
      if (
        ![
          "started",
          "node_started",
          "node_completed",
          "node_blocked",
          "node_failed",
          "result",
          "error",
        ].includes(type)
      )
        throw Error("The recording contains an unsupported event.");
      const result = e.node?.result;
      const text = result?.output;
      events.push({
        type,
        seq,
        at,
        attempt,
        reused,
        id: node_id,
        error: e.error?.message || e.node?.error,
        output: typeof text === "string" ? text.slice(0, 12000) : null,
        partial: text?.length > 12000,
        tokens: result?.usage?.total_tokens,
        cost: result?.cost_usd,
        duration: result?.duration_s,
      });
      return terminal(e);
    });
    if (
      !events.length ||
      !terminal(events.at(-1)) ||
      (Number.isInteger(run.seq) && events.length !== run.seq)
    )
      throw Error("The recording is incomplete.");
    return events;
  }

  function timeline(events, run, workflow) {
    const meta = new Map(
      workflow?.id === run.workflowId ? workflow.nodes.map((n) => [n.id, n]) : [],
    );
    const stages = new Map(
      Object.keys(run.nodes).map((id, index) => [
        id,
        {
          name: meta.get(id)?.name || id,
          index,
          id,
          deps: meta.get(id)?.depends_on,
          spans: [],
        },
      ]),
    );
    const active = new Map();
    const last = events.at(-1);
    let peak = 0;
    let timed = Number.isFinite(run.started) && last.at > run.started;
    let previous = run.started;
    for (const e of events) {
      if (!Number.isFinite(e.at) || e.at < previous) timed = false;
      previous = e.at;
      const stage = stages.get(e.id);
      if (e.type === "started") {
        // A replacement worker starts a new attempt, but the previous
        // worker's stop time is unknown. Keep just its start marker.
        for (const span of active.values()) span.interrupted = e;
        active.clear();
        e.title = e.attempt > 1 || e.reused?.length ? "Resumed" : "Started";
      } else if (e.type === "error") {
        for (const span of active.values()) {
          span.end = e;
          span.status = run.status === "cancelled" ? "cancelled" : "interrupted";
        }
        active.clear();
        e.title = label(run.status);
      } else if (e.type === "result") {
        e.title = label(run.status);
      } else {
        if (!stage) throw Error("A recorded stage is missing from the run.");
        if (e.type === "node_started") {
          const span = { start: e };
          stage.spans.push(span);
          active.set(e.id, span);
        } else {
          // A blocked node may have a terminal event without starting.
          const span = active.get(e.id) || {};
          if (!span.start) stage.spans.push(span);
          span.end = e;
          span.status = e.type.slice(5);
          active.delete(e.id);
        }
        e.title = stage.name + " " + e.type.slice(5);
      }
      e.active = active.size;
      peak = Math.max(peak, active.size);
    }
    const total = last.at - run.started;
    const position = (e) =>
      timed
        ? (100 * (e.at - run.started)) / total
        : (100 * (e.seq - 1)) / Math.max(1, events.length - 1);
    const offset = (e) => (timed ? ms(e.at - run.started) : "#" + e.seq);
    return { stages, peak, timed, position, offset, total };
  }

  // Keep the selected event visible when changing orientation or resizing the dialog.
  function reveal(list, item) {
    if (!item) return;
    const box = list.getBoundingClientRect(),
      row = item.getBoundingClientRect();
    if (row.top < box.top || row.bottom > box.bottom)
      list.scrollTop += row.top - box.top - (box.height - row.height) / 2;
  }

  function makeChart(events, info, seek) {
    const { stages, timed, total, position } = info;
    const axis = el("div", "rp-axis");
    const spanLabels = timed ? [0, 0.25, 0.5, 0.75, 1].map((n) => ms(n * total)) : ["Event order"];
    axis.append(...spanLabels.map((s) => el("span", "", s)));
    const chart = el("div", "rp-chart");
    const graph = el("div", "rp-graph", axis, chart);
    const grid = el("div", "rp-grid");
    chart.append(grid);
    const cursor = el("i", "rp-cursor");
    grid.append(cursor);
    const links = vector("svg", {
      viewBox: "0 0 1000 " + Math.max(1, stages.size) * 100,
      preserveAspectRatio: "none",
      "aria-hidden": true,
    });
    grid.append(links);
    for (const stage of stages.values()) {
      const lane = el("span", "rp-lane");
      const name = el("span", "rp-name", el("i"), el("span", "", stage.name));
      const time = el("span", "rp-duration");
      const row = button(
        "",
        () => {
          const span = stage.spans.at(-1);
          seek((span?.end || span?.start || events.at(-1)).seq - 1, stage.id);
        },
        "rp-row",
      );
      row.style.setProperty("--accent", colors[stage.index % colors.length]);
      row.replaceChildren(name, lane, time);
      row.setAttribute("aria-label", "Inspect " + stage.name);
      row.title = stage.name;
      chart.append(row);
      stage.row = row;
      stage.time = time;
      for (const span of stage.spans) {
        const x = position(span.start || span.end);
        const y = position(span.end || span.start);
        const bar = el("span", "rp-bar");
        bar.style.left = x + "%";
        bar.style.width = y - x + "%";
        bar.dataset.status = span.status || "interrupted";
        lane.append(bar);
        span.bar = bar;
        if (!span.start) continue;
        for (const id of stage.deps || []) {
          const prev = stages.get(id);
          const event = prev?.spans.find(
            (s) => s.status === "completed" && s.end.seq < span.start.seq,
          )?.end;
          if (!event) continue;
          const start = position(event) * 10,
            end = x * 10,
            center = (start + end) / 2;
          const a = prev.index * 100 + 50,
            b = stage.index * 100 + 50;
          links.append(
            vector("path", {
              d: `M ${start} ${a} C ${center} ${a} ${center} ${b} ${end} ${b}`,
              "vector-effect": "non-scaling-stroke",
            }),
          );
        }
      }
    }
    function update(event, selected) {
      cursor.style.left = position(event) + "%";
      for (const stage of stages.values()) {
        const current = selected === stage.id;
        stage.row.setAttribute("aria-pressed", String(current));
        let elapsed = "—";
        for (const span of stage.spans) {
          const first = span.start || span.end;
          const complete = span.end && event.seq >= span.end.seq;
          const pending = event.seq < first.seq;
          span.bar.classList.toggle("rp-future", pending);
          const interrupted = span.interrupted && span.interrupted.seq <= event.seq;
          span.bar.classList.toggle("rp-playing", !pending && !complete && !interrupted);
          if (!pending) {
            if (timed && span.start && span.end)
              elapsed = ms((complete ? span.end : event).at - first.at);
            else if (complete) elapsed = label(span.status);
            else elapsed = interrupted ? "Interrupted" : "Running";
          }
        }
        stage.time.textContent = elapsed;
        if (current) reveal(graph, stage.row);
      }
    }
    return { graph, update };
  }

  function player(run, workflow, events, body, signal, initialStage) {
    const info = timeline(events, run, workflow);
    const { stages, peak, timed, offset } = info;
    const last = events.length - 1;
    const final = [...events]
      .reverse()
      .find((e) => e.type === (run.status === "failed" ? "node_failed" : "node_completed"));
    let index = last,
      timer;
    const stop = () => {
      clearTimeout(timer);
      timer = null;
      play.setAttribute("aria-label", "Play replay");
      play.title = "Play replay";
      play.replaceChildren(icon("run"));
    };
    function step() {
      seek(index === last ? 0 : index + 1, undefined, true);
      if (index === last) stop();
      else timer = setTimeout(step, 900);
    }
    const play = button(
      "Play replay",
      () => {
        if (timer) {
          stop();
          return;
        }
        play.setAttribute("aria-label", "Pause replay");
        play.title = "Pause replay";
        play.replaceChildren(
          vector(
            "svg",
            { class: "icon", viewBox: "0 0 24 24", "aria-hidden": true },
            vector("path", { d: "M8 5v14M16 5v14", "stroke-width": 4 }),
          ),
        );
        step();
      },
      "rp-play",
      "run",
      true,
    );
    signal.addEventListener("abort", stop, { once: true });
    const back = button("Previous event", () => seek(index - 1), "rp-skip", "back", true);
    const next = button("Next event", () => seek(index + 1), "rp-skip", "back", true);
    const slider = el("input", "rp-seek");
    slider.type = "range";
    slider.min = 1;
    slider.max = events.length;
    slider.step = 1;
    play.disabled = slider.disabled = events.length < 2;
    slider.setAttribute("aria-label", "Replay event");
    slider.oninput = () => seek(Number(slider.value) - 1);
    const counter = el("span", "rp-counter");
    const buttons = el("div", "rp-controls", back, play, next, slider, counter);
    const chart = makeChart(events, info, seek);
    const live = el("strong");
    live.setAttribute("aria-live", "polite");
    const activity = el("span", "rp-activity");
    const board = el("div", "rp-board", el("header", "", live, activity), chart.graph, buttons);
    const log = el("div", "rp-log");
    log.setAttribute("role", "group");
    log.setAttribute("aria-label", "Recorded events");
    const entries = events.map((e, i) => {
      const item = button("", () => seek(i), "rp-event");
      item.tabIndex = -1;
      if (Number.isFinite(e.at)) item.title = e.title + " · " + new Date(e.at).toLocaleTimeString();
      item.replaceChildren(
        el("span", "", String(e.seq).padStart(2, "0")),
        el("span", "", e.title),
        el("span", "", offset(e)),
      );
      log.append(item);
      return item;
    });
    const detail = el("section", "rp-detail");
    body.replaceChildren(board, el("div", "rp-below", log, detail));
    if (!timed) board.append(el("p", "", "Timing unavailable. Positions follow event order."));
    function seek(i, id, playing = false) {
      if (!playing) stop();
      entries[index].removeAttribute("aria-current");
      entries[index].tabIndex = -1;
      index = Math.max(0, Math.min(i, last));
      const e = events[index];
      const target = id ?? e.id ?? (e.type === "result" ? final?.id : undefined);
      const stage = stages.get(target);
      const span = stage?.spans.find((s) => s.end === e || s.start === e) || stage?.spans.at(-1);
      const item = entries[index];
      item.setAttribute("aria-current", "step");
      item.tabIndex = 0;
      reveal(log, item);
      chart.update(e, target);
      live.textContent = e.title + " · " + offset(e);
      activity.textContent = e.active + " running · " + peak + " at peak";
      counter.textContent = e.seq + " / " + events.length;
      slider.value = e.seq;
      slider.setAttribute(
        "aria-valuetext",
        e.seq + " of " + events.length + ", " + live.textContent,
      );
      back.disabled = index === 0;
      next.disabled = index === last;
      inspect(e, stage, span);
    }
    function inspect(e, stage, span) {
      const result = span?.end && span.end.seq <= e.seq ? span.end : null;
      const stamp = el(
        "span",
        "rp-stamp",
        e.attempt === 0 ? "In queue" : "Attempt " + (e.attempt ?? "—"),
      );
      const title = el(
        "h3",
        "",
        stage?.name || (e.type === "error" ? "Run message" : "Task prompt"),
      );
      const header = el("header", "", title, stamp);
      const facts = [];
      if (stage) {
        facts.push(
          result ? label(span.status) : span ? "Running" : label(run.nodes[stage.id].status),
        );
        if (Number.isFinite(result?.duration)) facts.push("Agent " + ms(result.duration * 1000));
        if (Number.isFinite(result?.tokens)) facts.push(result.tokens.toLocaleString() + " tokens");
        if (Number.isFinite(result?.cost)) facts.push(price.format(result.cost));
      }
      if (e.reused?.length)
        facts.push("Reused " + e.reused.map((k) => stages.get(k)?.name || k).join(", "));
      let content = e.error || run.prompt;
      if (stage) {
        content =
          result?.error ??
          result?.output ??
          (result
            ? "No output recorded."
            : span
              ? "Waiting for output."
              : "No stage events recorded.");
        if (result?.partial) content += "\n\n[Showing the first 12,000 characters.]";
      }
      const output = el("pre", "", content);
      output.tabIndex = 0;
      detail.replaceChildren(
        header,
        ...(facts.length ? [el("p", "rp-facts", facts.join(" · "))] : []),
      );
      detail.scrollTop = 0;
      if (stage?.deps?.length) {
        const deps = el("div", "rp-deps", "Inputs");
        for (const key of stage.deps) {
          const source = stages.get(key);
          if (source)
            deps.append(
              button(
                source.name,
                () => {
                  source.row.click();
                  source.row.focus({ preventScroll: true });
                },
                "rp-dep",
              ),
            );
        }
        detail.append(deps);
      }
      detail.append(output);
    }
    body.addEventListener("keydown", (event) => {
      if (event.target === slider || event.ctrlKey || event.metaKey || event.altKey) return;
      if (
        event.target.closest(".rp-event") &&
        ["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)
      ) {
        event.preventDefault();
        const current = entries.indexOf(event.target.closest(".rp-event"));
        seek(
          event.key === "Home"
            ? 0
            : event.key === "End"
              ? last
              : current + (event.key === "ArrowUp" ? -1 : 1),
        );
        entries[index].focus({ preventScroll: true });
      } else if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
        event.preventDefault();
        seek(index + (event.key === "ArrowLeft" ? -1 : 1));
        slider.focus({ preventScroll: true });
      }
    });
    const focus =
      initialStage &&
      [...events]
        .reverse()
        .find(
          (e) => e.id === initialStage && (e.type === "node_completed" || e.type === "node_failed"),
        );
    seek(focus ? focus.seq - 1 : last);
    const resize = new ResizeObserver(() => {
      reveal(log, entries[index]);
      reveal(chart.graph, chart.graph.querySelector('[aria-pressed="true"]'));
    });
    resize.observe(log);
    resize.observe(chart.graph);
    signal.addEventListener("abort", () => resize.disconnect(), { once: true });
  }
  function open({ run, workflow, loadEvents, initialStage }) {
    lock();
    const controller = new AbortController();
    session = controller;
    const { signal } = controller;
    const modal = el("dialog", "rp-dialog");
    const title = el("h2", "", "Run replay");
    title.id = "rp-heading";
    modal.setAttribute("aria-labelledby", title.id);
    const version = run.workflowId?.match(/^bp-[a-f0-9]+-v(\d+)$/)?.[1];
    const meta = el(
      "div",
      "rp-meta",
      title,
      el(
        "span",
        "",
        [run.name, version && "v" + version, run.id.slice(0, 8)].filter(Boolean).join(" · "),
      ),
    );
    const body = el("div", "rp-body");
    const status = el("span", "run-status", label(run.status));
    status.dataset.status = run.status;
    modal.append(
      el(
        "header",
        "rp-head",
        el("span", "rp-mark", icon("history")),
        meta,
        status,
        button("Close replay", lock, "icon-button", "close", true),
      ),
      body,
    );
    controller.signal.addEventListener(
      "abort",
      () => {
        modal.close();
        modal.remove();
      },
      { once: true },
    );
    modal.addEventListener(
      "close",
      () => {
        if (!signal.aborted) lock();
      },
      { once: true },
    );
    modal.addEventListener("click", (e) => {
      if (e.target !== modal) return;
      const r = modal.getBoundingClientRect();
      if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom)
        lock();
    });
    async function load() {
      body.replaceChildren(el("p", "rp-empty", "Loading recorded events…"));
      try {
        const events = await collect(run, loadEvents, signal);
        if (!signal.aborted) player(run, workflow, events, body, signal, initialStage);
      } catch (error) {
        if (!signal.aborted)
          body.replaceChildren(
            el(
              "div",
              "rp-empty",
              el("p", "", error.message),
              button("Retry replay", load, "button secondary", "refresh"),
            ),
          );
      }
    }
    document.body.append(modal);
    modal.showModal();
    load();
  }
  window.RunReplay = Object.freeze({ open, lock });
})();
