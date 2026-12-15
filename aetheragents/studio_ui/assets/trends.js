/* Display only measured intervals. The policy always uses the complete snapshot. */
(() => {
  "use strict";
  const ns = "http://www.w3.org/2000/svg";
  function svg(tag, attributes, ...children) {
    const node = document.createElementNS(ns, tag);
    for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
    node.append(...children);
    return node;
  }
  function element(tag, cls, ...children) {
    const node = document.createElement(tag);
    node.className = cls;
    node.append(...children);
    return node;
  }
  function cumulative(series) {
    const sums = { canary: { requests: 0, errors: 0 }, control: { requests: 0, errors: 0 } };
    return series.map((bucket) => {
      function add(arm) {
        const total = sums[arm];
        total.errors += bucket[arm].errors;
        total.requests += bucket[arm].requests;
        const rate = total.requests ? (100 * total.errors) / total.requests : null;
        return { ...total, rate };
      }
      return { end: bucket.end_s, canary: add("canary"), control: add("control") };
    });
  }
  let chartId = 0;
  window.ReleaseTrend = (e, totals, firstCrossing) => {
    const series = cumulative(e.series);
    const first = series[0].end,
      last = series.at(-1).end;
    const peak = Math.max(
      0.01,
      ...series.flatMap((p) => [p.control.rate || 0, p.canary.rate || 0]),
    );
    const unit = 10 ** Math.floor(Math.log10(peak / 3));
    const step = [1, 2, 2.5, 3, 4, 5, 6, 8, 10, 12].find((s) => s * unit * 3 >= peak * 1.06) * unit;
    const max = step * 3;
    const x = (end) => (100 * (end - first)) / (last - first);
    const y = (value) => 100 * (1 - value / max);
    const stamp = (seconds) => new Date(Date.parse(e.window_start) + seconds * 1000).toISOString();
    const secondsShown = series.some((p) => p.end % 60) || stamp(0).slice(17, 19) !== "00";
    const clock = (seconds) => stamp(seconds).slice(11, secondsShown ? 19 : 16);
    const gradient = "rv-fill-" + ++chartId;
    const plot = element("div", "trend-plot");
    const graph = svg(
      "svg",
      { viewBox: "0 0 100 100", preserveAspectRatio: "none", "aria-hidden": "true" },
      svg(
        "defs",
        {},
        svg(
          "linearGradient",
          { id: gradient, x1: 0, x2: 0, y1: 0, y2: 1 },
          svg("stop", { offset: "0%", "stop-color": "var(--signal)", "stop-opacity": 0.32 }),
          svg("stop", { offset: "100%", "stop-color": "var(--signal)", "stop-opacity": 0.015 }),
        ),
      ),
    );
    plot.append(graph);
    for (let i = 0; i <= 3; i++) {
      const value = i * step;
      const tick = element("span", "trend-tick", Number(value.toPrecision(4)) + "%");
      tick.style.top = y(value) + "%";
      plot.append(tick);
    }
    // Zero-volume leading buckets are gaps, not 0% readings.
    function draw(arm) {
      const points = series.filter((p) => p[arm].rate !== null);
      if (!points.length) return;
      const d = points.map((p, i) => (i ? "L" : "M") + x(p.end) + " " + y(p[arm].rate)).join(" ");
      if (arm === "canary")
        graph.append(
          svg("path", {
            d: d + " V100 H" + x(points[0].end) + " Z",
            fill: "url(#" + gradient + ")",
          }),
        );
      graph.append(
        svg("path", {
          d,
          fill: "none",
          stroke: "var(--" + arm + ")",
          "stroke-width": 2.4,
          "vector-effect": "non-scaling-stroke",
          "stroke-linejoin": "round",
          "stroke-linecap": "round",
        }),
      );
    }
    draw("canary");
    draw("control");
    const times = element("div", "trend-times");
    const ticks =
      secondsShown || last - first < 240
        ? [first, last]
        : [
            first,
            first + 60 * Math.round((last - first) / 180),
            first + 60 * Math.round((last - first) / 90),
            last,
          ];
    for (const tick of ticks) {
      const label = element("span", "", clock(tick));
      label.style.left = x(tick) + "%";
      times.append(label);
    }
    const rule = element("div", "trend-guide");
    const input = element("input", "trend-input");
    input.type = "range";
    input.min = 0;
    input.max = series.length - 1;
    input.setAttribute("aria-label", "Cumulative error rates by interval");
    const legend = element("div", "trend-key");
    const details = element("span", "trend-summary");
    const when = element("span", "trend-when");
    const markers = ["canary", "control"].map((arm) => {
      const dot = element("i", "trend-dot " + arm);
      rule.append(dot);
      const rate = element("b", "");
      legend.append(element("span", arm, arm === "canary" ? "Canary " : "Control ", rate));
      return { arm, rate, dot };
    });
    legend.append(when);
    plot.append(rule, input);
    const hint = element("div", "trend-hint");
    plot.append(hint);
    const trend = element("div", "trend", legend, plot, times);
    function show(index) {
      const p = series[index];
      input.value = index;
      rule.style.left = x(p.end) + "%";
      const dt = stamp(p.end);
      when.textContent = clock(p.end) + " UTC";
      const counts = [];
      for (const { arm, rate, dot } of markers) {
        const sample = p[arm];
        dot.hidden = sample.rate === null;
        dot.style.top = y(sample.rate) + "%";
        rate.textContent = sample.rate === null ? "—" : sample.rate.toFixed(2) + "%";
        counts.push(
          arm +
            " " +
            rate.textContent +
            " (" +
            sample.errors +
            " errors in " +
            sample.requests +
            " requests)",
        );
      }
      input.setAttribute("aria-valuetext", dt + " · " + counts.join(", "));
      const delta =
        p.canary.rate === null || p.control.rate === null ? null : p.canary.rate - p.control.rate;
      details.textContent =
        delta === null ? "No paired data" : (delta > 0 ? "+" : "") + delta.toFixed(2) + " pp";
      hint.style.left = x(p.end) > 50 ? "0" : "auto";
      hint.style.right = x(p.end) > 50 ? "auto" : "0";
      hint.replaceChildren(
        element("strong", "", when.textContent),
        ...markers.map(({ arm }) =>
          element(
            "div",
            arm,
            (arm === "canary" ? "Canary" : "Control") +
              " · " +
              p[arm].errors.toLocaleString() +
              " / " +
              p[arm].requests.toLocaleString(),
          ),
        ),
      );
      hint.setAttribute("aria-hidden", "true");
    }
    function reset() {
      show(series.length - 1);
    }
    function inspect(evt) {
      const rect = plot.getBoundingClientRect();
      const seconds = first + ((last - first) * (evt.clientX - rect.left)) / rect.width;
      let index = 0;
      series.forEach((p, i) => {
        if (Math.abs(p.end - seconds) < Math.abs(series[index].end - seconds)) index = i;
      });
      show(index);
    }
    plot.addEventListener("pointerdown", (evt) => {
      plot.setPointerCapture(evt.pointerId);
      input.focus({ preventScroll: true });
      inspect(evt);
    });
    plot.addEventListener("pointermove", inspect);
    plot.addEventListener("pointerleave", () => {
      if (document.activeElement !== input) reset();
    });
    input.addEventListener("input", () => show(input.valueAsNumber));
    input.addEventListener("blur", reset);
    input.addEventListener("keydown", (evt) => {
      if (evt.key === "Escape") input.blur();
    });
    reset();
    const trendButton = element("button", "", "Trend");
    const totalsButton = element("button", "", "Totals");
    const controls = element("div", "trend-switch", trendButton, totalsButton);
    const title = element("strong", "", e.cohort + " · Error rate");
    const head = element("div", "rv-chart-heading", title, controls);
    const label = element("div", "trend-caption", "Cumulative change ", details);
    const footer = totals.querySelector(".rv-legend");
    const inspectButton = footer.querySelector("button");
    const bottom = element("div", "trend-bottom", label, inspectButton);
    const shell = element("div", "rv-chart trend-shell", head, trend, bottom, totals);
    function toggle(active) {
      trendButton.setAttribute("aria-pressed", active);
      totalsButton.setAttribute("aria-pressed", !active);
      trend.hidden = bottom.hidden = !active;
      totals.hidden = active;
      (active ? bottom : footer).append(inspectButton);
      reset();
    }
    trendButton.onclick = () => toggle(true);
    totalsButton.onclick = () => toggle(false);
    toggle(true);
    const crossing = series.findIndex((p) => p.end === firstCrossing);
    let jump;
    if (crossing !== -1) {
      jump = element(
        "button",
        "rv-link trend-jump",
        "First crossing · " + clock(firstCrossing) + " →",
      );
      jump.title =
        "First interval at or above the error threshold with enough traffic in both groups";
      jump.addEventListener("click", () => {
        toggle(true);
        show(crossing);
        input.focus();
      });
    }
    return { shell, jump };
  };
})();
