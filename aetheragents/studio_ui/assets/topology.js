/* The workflow canvas. DOM buttons provide keyboard access; SVG draws the edges. */
(() => {
  "use strict";

  const NS = "http://www.w3.org/2000/svg";
  const colors = ["#b799ff", "#71ddc7", "#8baeff", "#efbf7b"];
  const glyphs = [
    "M12 3 21 8l-9 5-9-5 9-5Zm-8.5 9L12 17l8.5-5M3.5 16 12 21l8.5-5",
    "M19.5 10A7.5 7.5 0 1 1 12 2.5M16 10A4 4 0 1 1 12 6m0 4 7-7m-3.5 0H19v3.5",
    "M3 17v-4m4 6V8m5 9V4m5 13v-7m4 9v-6",
    "m6 16 1-4L16.5 2.5l4 4L11 16l-5 1Zm9-12 4 4M4 21h16",
  ];
  const ids = ["intake", "researcher", "analyst", "editor"];
  const statuses = {
    pending: "Ready",
    running: "Running",
    completed: "Completed",
    failed: "Failed",
    blocked: "Blocked",
    cancelled: "Cancelled",
    interrupted: "Interrupted",
  };

  function element(tag, cls, value) {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    if (value !== undefined) el.textContent = value;
    return el;
  }

  function svg(tag, attributes) {
    const el = document.createElementNS(NS, tag);
    for (const [key, value] of Object.entries(attributes)) el.setAttribute(key, String(value));
    return el;
  }

  function icon(path, size = 18) {
    const el = svg("svg", {
      width: size,
      height: size,
      viewBox: "0 0 24 24",
      fill: "none",
      stroke: "currentColor",
      "stroke-width": 1.65,
      "stroke-linecap": "round",
      "stroke-linejoin": "round",
      "aria-hidden": true,
    });
    el.append(svg("path", { d: path }));
    return el;
  }

  function layersFor(nodes) {
    const placed = new Set();
    const layers = [];
    while (placed.size < nodes.length) {
      const next = nodes.filter(
        (n) => !placed.has(n.id) && n.depends_on.every((id) => placed.has(id)),
      );
      if (!next.length) return []; // A graph supplied outside Studio may be invalid.
      layers.push(next);
      next.forEach((n) => placed.add(n.id));
    }
    return layers;
  }

  // Seeded, resolution-independent contour field behind the route diagram.
  function paintField(canvas, width, height) {
    const ratio = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.round(width * ratio);
    canvas.height = Math.round(height * ratio);
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.scale(ratio, ratio);
    let seed = 1709;
    const random = () => (seed = (Math.imul(1664525, seed) + 1013904223) >>> 0) / 4294967296;
    function glow(x, y, rx, ry, color) {
      ctx.save();
      ctx.translate(x * width, y * height);
      ctx.scale(rx * width, ry * height);
      const g = ctx.createRadialGradient(0, 0, 0, 0, 0, 1);
      g.addColorStop(0, color);
      g.addColorStop(1, "transparent");
      ctx.fillStyle = g;
      ctx.fillRect(-1, -1, 2, 2);
      ctx.restore();
    }
    glow(0.36, 1, 0.62, 0.72, "rgba(101,64,192,.22)");
    glow(0.91, 0.06, 0.42, 0.8, "rgba(103,59,158,.22)");
    glow(0.03, 0.52, 0.29, 0.9, "rgba(55,65,146,.18)");

    // Thin fans of colored filaments wrap around the workflow from below.
    for (let i = 0; i < 46; i += 1) {
      const k = i / 45;
      const g = ctx.createLinearGradient(0, height, width, 0);
      g.addColorStop(0, "rgba(91,133,222,.04)");
      g.addColorStop(0.23, "rgba(133,119,236," + (0.2 + 0.08 * Math.cos(i * 0.6)) + ")");
      g.addColorStop(0.6, "rgba(143,92,229,.14)");
      g.addColorStop(1, "rgba(141,110,229,.03)");
      ctx.beginPath();
      for (let j = 0; j <= 90; j += 1) {
        const t = j / 90;
        const sweep = 0.89 + 0.17 * Math.sin(6.1 * t + 1.2) - 0.24 * Math.sin(3.4 * t + k * 2);
        const folded = Math.sin(9.4 * t + k * 1.7) * (0.055 + 0.065 * k);
        const y = height * (sweep + folded + k * 0.24);
        if (j === 0) ctx.moveTo(0, y);
        else ctx.lineTo(t * width, y);
      }
      ctx.strokeStyle = g;
      ctx.lineWidth = 0.62;
      ctx.stroke();
    }
    for (let i = 0; i < Math.min(175, Math.round((width * height) / 1900)); i += 1) {
      const x = random() * width,
        y = random() * height,
        power = random();
      ctx.fillStyle = "rgba(208,196,255," + (0.14 + power * 0.31) + ")";
      ctx.beginPath();
      ctx.arc(x, y, power > 0.91 ? 1 : 0.55, 0, 2 * Math.PI);
      ctx.fill();
    }
    // Sparse registration crosses give the graph the scale of a working canvas.
    for (const [x, y] of [
      [0.035, 0.12],
      [0.33, 0.19],
      [0.66, 0.69],
      [0.96, 0.16],
      [0.33, 0.79],
      [0.77, 0.28],
    ]) {
      ctx.strokeStyle = "rgba(184,168,224,.28)";
      ctx.lineWidth = 0.85;
      ctx.beginPath();
      ctx.moveTo(width * x - 2.5, height * y);
      ctx.lineTo(width * x + 2.5, height * y);
      ctx.moveTo(width * x, height * y - 2.5);
      ctx.lineTo(width * x, height * y + 2.5);
      ctx.stroke();
    }
  }

  let mounted;
  function mount(host) {
    const instance = {
      host,
      zoom: 1,
      workflow: Symbol("initial workflow"),
      layers: [],
      cards: new Map(),
      edges: [],
      width: 0,
      height: 0,
    };
    const canvas = element("canvas", "tp-field");
    canvas.setAttribute("aria-hidden", "true");
    const frame = element("div", "tp-view");
    frame.setAttribute("role", "group");
    frame.setAttribute("aria-label", "Workflow dependency graph");
    const scroll = element("div", "tp-scroll");
    const world = element("div", "tp-world");
    const paths = svg("svg", { class: "tp-routes", "aria-hidden": true, focusable: false });
    const tools = element("div", "tp-toolbar");
    tools.setAttribute("role", "group");
    tools.setAttribute("aria-label", "Canvas zoom");
    const zoomLabel = element("output", "tp-scale", "100%");
    zoomLabel.setAttribute("aria-label", "Canvas scale");
    function tool(label, path, action) {
      const button = element("button", "tp-control");
      button.type = "button";
      button.title = label;
      button.setAttribute("aria-label", label);
      button.append(icon(path, 15));
      button.addEventListener("click", action);
      return button;
    }
    const minus = tool("Zoom out", "M5 12h14", () => zoomTo(instance.zoom - 0.25));
    const plus = tool("Zoom in", "M5 12h14m-7-7v14", () => zoomTo(instance.zoom + 0.25));
    const fit = tool("Fit workflow to canvas", "M9 4H4v5m11-5h5v5M4 15v5h5m11-5v5h-5", () =>
      zoomTo(1),
    );
    function zoomTo(value) {
      const cx = (scroll.scrollLeft + scroll.clientWidth / 2) / (scroll.scrollWidth || 1);
      const cy = (scroll.scrollTop + scroll.clientHeight / 2) / (scroll.scrollHeight || 1);
      instance.zoom = Math.max(0.75, Math.min(1.75, value));
      position(instance);
      scroll.scrollLeft = scroll.scrollWidth * cx - scroll.clientWidth / 2;
      scroll.scrollTop = scroll.scrollHeight * cy - scroll.clientHeight / 2;
    }
    tools.append(minus, zoomLabel, plus, element("span", "tp-tool-separator"), fit);
    world.append(paths);
    scroll.append(world);
    frame.append(canvas, scroll, tools);
    host.replaceChildren(frame);
    Object.assign(instance, { canvas, frame, scroll, world, paths, tools, zoomLabel, minus, plus });
    instance.observer = new ResizeObserver(() => {
      const width = frame.clientWidth,
        height = frame.clientHeight;
      if (!width || !height || (width === instance.width && height === instance.height)) return;
      instance.width = width;
      instance.height = height;
      paintField(canvas, width, height);
      position(instance);
    });
    instance.observer.observe(frame);
    return instance;
  }

  function build(instance, workflow) {
    const { world, paths, cards } = instance;
    instance.workflow = workflow;
    instance.zoom = 1;
    instance.scroll.scrollTo(0, 0);
    instance.edges = [];
    world.replaceChildren(paths);
    paths.replaceChildren();
    cards.clear();
    const nodes = workflow?.nodes || [];
    instance.layers = layersFor(nodes);
    if (!instance.layers.length) {
      world.append(element("p", "tp-empty", "No workflow graph available."));
      return;
    }
    nodes.forEach((node, index) => {
      const slot = ids.includes(node.id) ? ids.indexOf(node.id) : index % colors.length;
      const button = element("button", "tp-node");
      button.type = "button";
      button.style.setProperty("--tp-hue", colors[slot]);
      const emblem = element("span", "tp-emblem");
      emblem.append(icon(glyphs[slot], 21));
      const text = element("span", "tp-labels");
      const name = element("span", "tp-name", node.name || node.id);
      const role = element("span", "tp-role", node.role || "Agent");
      text.append(name, role);
      const indicator = element("span", "tp-indicator");
      button.append(emblem, text, indicator);
      const source = nodes.some((other) => other.depends_on.includes(node.id));
      if (source) button.append(element("span", "tp-port tp-port-out"));
      if (node.depends_on.length) button.append(element("span", "tp-port tp-port-in"));
      button.addEventListener("click", () =>
        button.dispatchEvent(
          new CustomEvent("studio:inspect-node", {
            bubbles: true,
            detail: { id: node.id },
          }),
        ),
      );
      world.append(button);
      cards.set(node.id, { button, role, node, color: colors[slot] });
    });
    const defs = svg("defs", {});
    paths.append(defs);
    for (const node of nodes) {
      for (const predecessor of node.depends_on) {
        const from = cards.get(predecessor),
          to = cards.get(node.id);
        if (!from || !to) continue;
        const id = "tp-edge-" + instance.edges.length;
        const gradient = svg("linearGradient", { id, gradientUnits: "userSpaceOnUse" });
        gradient.append(
          svg("stop", { offset: 0, "stop-color": from.color }),
          svg("stop", { offset: 1, "stop-color": to.color }),
        );
        defs.append(gradient);
        const path = svg("path", { class: "tp-edge", fill: "none", stroke: "url(#" + id + ")" });
        paths.append(path);
        instance.edges.push({ path, gradient, from: predecessor, to: node.id });
      }
    }
  }

  function position(instance) {
    const { width, height, layers, zoom, cards, paths, world } = instance;
    if (!width || !height) return;
    instance.zoomLabel.value = Math.round(zoom * 100) + "%";
    instance.minus.disabled = zoom <= 0.75;
    instance.plus.disabled = zoom >= 1.75;
    const narrow = width < 590;
    instance.frame.classList.toggle("tp-vertical", narrow);
    const maxLayer = Math.max(1, ...layers.map((layer) => layer.length));
    const baseW = Math.max(width, narrow ? 146 * maxLayer + 28 : 162 * layers.length + 42);
    const baseH = Math.max(height, narrow ? 91 * layers.length + 64 : 80 * maxLayer + 64);
    world.style.width = Math.max(width, baseW * zoom) + "px";
    world.style.height = Math.max(height, baseH * zoom) + "px";
    const offsetX = Math.max(0, (width - baseW * zoom) / 2);
    const offsetY = Math.max(0, (height - baseH * zoom) / 2);
    const cw = Math.min(
      narrow ? 159 : 204,
      narrow ? (baseW - 14 * (maxLayer + 1)) / maxLayer : ((baseW - 72) / layers.length) * 0.78,
    );
    const ch = narrow ? 56 : 61;
    const left = narrow ? 7 : Math.max(24, baseW * 0.048),
      top = narrow ? 22 : 25;
    const bottom = narrow ? 54 : 45;
    for (let column = 0; column < layers.length; column++) {
      const layer = layers[column];
      for (let row = 0; row < layer.length; row++) {
        const card = cards.get(layer[row].id);
        const along = layers.length === 1 ? 0.5 : column / (layers.length - 1);
        const across = (row + 0.5) / layer.length;
        const x = narrow
          ? left + (baseW - left * 2) * across
          : left + cw / 2 + along * (baseW - left * 2 - cw);
        const y = narrow
          ? top + ch / 2 + along * (baseH - top - bottom - ch)
          : top + (baseH - top - bottom) * across;
        card.x = x * zoom + offsetX;
        card.y = y * zoom + offsetY;
        Object.assign(card.button.style, {
          top: card.y + "px",
          left: card.x + "px",
          width: cw + "px",
          height: ch + "px",
          transform: "translate(-50%, -50%) scale(" + zoom + ")",
        });
      }
    }
    paths.setAttribute("width", world.style.width);
    paths.setAttribute("height", world.style.height);
    for (const edge of instance.edges) {
      const from = cards.get(edge.from),
        to = cards.get(edge.to);
      const x1 = from.x + (narrow ? 0 : (cw * zoom) / 2),
        y1 = from.y + (narrow ? (ch * zoom) / 2 : 0);
      const x2 = to.x - (narrow ? 0 : (cw * zoom) / 2),
        y2 = to.y - (narrow ? (ch * zoom) / 2 : 0);
      const dx = (x2 - x1) * 0.56,
        dy = (y2 - y1) * 0.56;
      edge.path.setAttribute(
        "d",
        narrow
          ? "M" +
              x1 +
              "," +
              y1 +
              " C" +
              x1 +
              "," +
              (y1 + dy) +
              " " +
              x2 +
              "," +
              (y2 - dy) +
              " " +
              x2 +
              "," +
              y2
          : "M" +
              x1 +
              "," +
              y1 +
              " C" +
              (x1 + dx) +
              "," +
              y1 +
              " " +
              (x2 - dx) +
              "," +
              y2 +
              " " +
              x2 +
              "," +
              y2,
      );
      for (const [key, val] of Object.entries({ x1, y1, x2, y2 }))
        edge.gradient.setAttribute(key, val);
    }
  }

  function render(workflow, states = {}) {
    const host = document.getElementById("topology");
    if (!host) return;
    if (!mounted || mounted.host !== host) {
      mounted?.observer.disconnect();
      mounted = mount(host);
    }
    if (mounted.workflow !== workflow) build(mounted, workflow);
    for (const [id, { button, role, node }] of mounted.cards) {
      const state = Object.hasOwn(statuses, states[id]) ? states[id] : "pending";
      button.dataset.state = state;
      const label = state === "pending" ? node.role || "Agent" : statuses[state];
      if (role.textContent !== label) role.textContent = label;
      button.setAttribute(
        "aria-label",
        (node.name || id) + ", " + statuses[state] + ". Inspect agent",
      );
      button.title = (node.description || node.name || id) + " · " + statuses[state];
    }
    for (const edge of mounted.edges) {
      edge.path.classList.toggle("tp-edge-live", states[edge.to] === "running");
    }
    position(mounted);
  }

  window.StudioTopology = { render };
})();
