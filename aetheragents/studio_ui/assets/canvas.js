/* Flow editor. Positions are view state. The order of each dependency list is executable data. */
(() => {
  "use strict";
  const { el, button, vector, icon } = window.StudioUI;
  const clamp = (x, a, b) => Math.min(b, Math.max(a, x));
  const mid = (a, b) => (a + b) / 2;
  function layout(nodes, vertical) {
    const rank = new Map();
    function level(node) {
      if (!rank.has(node.id)) {
        const deps = node.depends_on.map((id) => level(nodes.find((n) => n.id === id)));
        rank.set(node.id, deps.length ? Math.max(...deps) + 1 : 0);
      }
      return rank.get(node.id);
    }
    nodes.forEach(level);
    const layers = Array.from({ length: Math.max(...rank.values()) + 1 }, (_, index) =>
      nodes.filter((n) => level(n) === index),
    );
    const w = vertical ? 104 : 182,
      h = vertical ? 83 : 78;
    const dx = vertical ? 115 : 265,
      dy = vertical ? 142 : 133;
    const max = Math.max(...layers.map((layer) => layer.length));
    const width = w + dx * ((vertical ? max : layers.length) - 1);
    const height = h + dy * ((vertical ? layers.length : max) - 1);
    const points = new Map();
    layers.forEach((column, i) =>
      column.forEach((node, j) => {
        const centered = j + (max - column.length) / 2;
        points.set(node.id, {
          x: (vertical ? centered : i) * dx,
          y: (vertical ? i : centered) * dy,
        });
      }),
    );
    return { points, w, h, width, height };
  }
  function create({ select, toggle, add, operations, undo, redo }) {
    const root = el("div", "flow-canvas");
    const stage = el("div", "flow-stage");
    stage.setAttribute("role", "group");
    stage.setAttribute("aria-label", "Editable workflow graph");
    const lines = vector("svg", { class: "flow-edges", "aria-hidden": true });
    const plane = el("div", "flow-plane", lines);
    stage.append(plane);
    let nodes = [],
      geometry,
      vertical = false,
      chosen,
      zoom = 1,
      scale = 1,
      offset = { x: 0, y: 0 },
      linkFrom = null,
      drag = null,
      ignoreClick = false;
    const cards = new Map();
    const iconButton = (label, fn, symbol) => button(label, fn, "flow-tool", symbol, true);
    const arrange = iconButton("Auto arrange", () => draw(nodes, chosen, true), "arrange");
    const back = iconButton("Undo", undo, "undo"),
      forward = iconButton("Redo", redo, "redo");
    const toolbar = el(
      "div",
      "flow-toolbar",
      el("div", "flow-tools", back, forward, arrange),
      button("Add agent", add, "flow-add", "plus"),
    );
    const percent = button("Reset zoom", fit, "flow-tool flow-percent");
    percent.title = "Reset zoom";
    percent.setAttribute("aria-label", "Reset zoom");
    const scaleTools = el(
      "div",
      "flow-tools",
      iconButton("Zoom out", () => changeZoom(0.8), "minus"),
      percent,
      iconButton("Zoom in", () => changeZoom(1.25), "plus"),
      iconButton("Fit to view", fit, "fit"),
    );
    const hint = el("span", "flow-hint");
    hint.setAttribute("role", "status");
    const bottom = el("div", "flow-bottom", scaleTools, hint);
    root.append(toolbar, stage, bottom);
    function transform() {
      if (!geometry || !stage.clientWidth) return;
      const { width, height, w, h, points } = geometry;
      const xs = Array.from(points.values(), (p) => p.x),
        ys = Array.from(points.values(), (p) => p.y);
      const left = Math.min(...xs),
        top = Math.min(...ys);
      const right = Math.max(...xs) + w,
        base = Math.max(...ys) + h;
      const vw = stage.clientWidth,
        vh = stage.clientHeight;
      const margin = vertical ? 28 : 54;
      const automatic = Math.min((vw - margin) / width, (vh - 24) / height, 1.2);
      scale = clamp(automatic * zoom, 0.32, 2.1);
      const originX = (vw - width * scale) / 2,
        originY = (vh - height * scale) / 2;
      offset.x = clamp(offset.x, 44 - originX - right * scale, vw - 44 - originX - left * scale);
      offset.y = clamp(offset.y, 38 - originY - base * scale, vh - 38 - originY - top * scale);
      plane.style.transform =
        "translate(" +
        (originX + offset.x) +
        "px," +
        (originY + offset.y) +
        "px) scale(" +
        scale +
        ")";
      percent.textContent = Math.round(scale * 100) + "%";
    }
    function fit() {
      const { points, w, h } = geometry;
      const positions = Array.from(points.values());
      const minX = Math.min(...positions.map((p) => p.x)),
        minY = Math.min(...positions.map((p) => p.y));
      for (const p of positions) {
        p.x -= minX;
        p.y -= minY;
      }
      geometry.width = Math.max(...positions.map((p) => p.x)) + w;
      geometry.height = Math.max(...positions.map((p) => p.y)) + h;
      zoom = 1;
      offset = { x: 0, y: 0 };
      paint();
      transform();
    }
    function changeZoom(factor) {
      zoom = clamp(zoom * factor, 0.5, 5);
      transform();
    }
    function port(id, output) {
      const { x, y } = geometry.points.get(id);
      return vertical
        ? [x + geometry.w / 2, y + (output ? geometry.h : 0)]
        : [x + (output ? geometry.w : 0), y + geometry.h / 2];
    }
    function edge(from, to, color, accent, preview = false) {
      const [a, b] = from,
        [c, d] = to;
      const path = vertical
        ? "M" +
          a +
          " " +
          b +
          " C" +
          a +
          " " +
          mid(b, d) +
          " " +
          c +
          " " +
          mid(b, d) +
          " " +
          c +
          " " +
          d
        : "M" +
          a +
          " " +
          b +
          " C" +
          mid(a, c) +
          " " +
          b +
          " " +
          mid(a, c) +
          " " +
          d +
          " " +
          c +
          " " +
          d;
      lines.append(
        vector("path", {
          d: path,
          stroke: color,
          class: preview ? "flow-connecting" : accent ? "flow-lit" : "flow-wire",
        }),
      );
      if (!preview) {
        const dot = vector("circle", { r: 3, fill: color, class: "flow-particle" });
        dot.append(vector("animateMotion", { path, dur: "3.6s", repeatCount: "indefinite" }));
        lines.append(dot);
      }
    }
    function paint() {
      const { points } = geometry;
      lines.replaceChildren();
      for (const n of nodes) {
        const p = points.get(n.id),
          item = cards.get(n.id);
        item.style.left = p.x + "px";
        item.style.top = p.y + "px";
        for (const dep of n.depends_on) {
          const neighbor = nodes.find((a) => a.id === dep);
          const color =
            operations[n.operation === "combine" ? neighbor.operation : n.operation].color;
          edge(port(dep, true), port(n.id, false), color, n.id === chosen || dep === chosen);
        }
      }
    }
    function link(id) {
      linkFrom = id;
      root.classList.toggle("flow-linking", !!id);
      hint.textContent = id ? "Select a target · Esc to cancel" : "Drag to move · Connect from +";
      for (const [key, item] of cards) {
        item.classList.toggle("link-source", key === id);
        item.querySelector(".flow-output").setAttribute("aria-pressed", key === id);
      }
    }
    function pick(id) {
      if (linkFrom) {
        const from = linkFrom;
        link(null);
        if (from !== id) toggle(from, id);
      } else select(id);
    }
    function highlight(id) {
      chosen = id;
      for (const [key, item] of cards) {
        item.classList.toggle("is-chosen", key === id);
        item.querySelector(".flow-node").setAttribute("aria-pressed", key === id);
      }
      paint();
    }
    function draw(items, selection, reset = false) {
      nodes = items;
      chosen = selection;
      const compact = stage.clientWidth > 0 && stage.clientWidth < 555;
      if (reset || !geometry || compact !== vertical) {
        vertical = compact;
        geometry = layout(nodes, compact);
        zoom = 1;
        offset = { x: 0, y: 0 };
      }
      root.classList.toggle("flow-vertical", vertical);
      drag = null;
      plane.replaceChildren(lines);
      cards.clear();
      for (const n of items) {
        const op = operations[n.operation];
        const pickNode = button(n.name, () => pick(n.id), "flow-node");
        pickNode.setAttribute("aria-label", "Edit " + n.name);
        pickNode.replaceChildren(
          el("span", "flow-glyph", icon(n.operation)),
          el("span", "flow-text", el("strong", "", n.name), el("small", "", op.name)),
        );
        pickNode.title = n.name + " · " + op.name;
        const output = button(
          "Connect from " + n.name,
          () => link(linkFrom === n.id ? null : n.id),
          "flow-output",
          "plus",
          true,
        );
        const card = el("div", "flow-card", el("span", "flow-input"), pickNode, output);
        card.dataset.id = n.id;
        card.style.setProperty("--tint", op.color);
        card.style.width = geometry.w + "px";
        card.style.height = geometry.h + "px";
        plane.append(card);
        cards.set(n.id, card);
      }
      link(null);
      highlight(chosen);
      transform();
    }
    function rename(n) {
      const card = cards.get(n.id);
      card.querySelector("strong").textContent = n.name;
      card.querySelector(".flow-node").setAttribute("aria-label", "Edit " + n.name);
      card.querySelector(".flow-node").title = n.name + " · " + operations[n.operation].name;
      card.querySelector(".flow-output").setAttribute("aria-label", "Connect from " + n.name);
      card.querySelector(".flow-output").title = "Connect from " + n.name;
    }
    stage.addEventListener("pointerdown", (ev) => {
      if (ev.button !== 0 || !ev.isPrimary) return;
      ignoreClick = false;
      const id = ev.target.closest(".flow-card")?.dataset.id;
      const kind = ev.target.closest(".flow-output") ? "link" : id ? "move" : "pan";
      const start = kind === "move" ? geometry.points.get(id) : offset;
      drag = {
        id,
        kind,
        pointer: ev.pointerId,
        x: ev.clientX,
        y: ev.clientY,
        start: { ...start },
        moved: false,
      };
    });
    stage.addEventListener("pointermove", (ev) => {
      if (drag?.pointer !== ev.pointerId) return;
      const dx = ev.clientX - drag.x,
        dy = ev.clientY - drag.y;
      if (!drag.moved && Math.hypot(dx, dy) < 5) return;
      if (!drag.moved) {
        drag.moved = true;
        stage.setPointerCapture(ev.pointerId);
        stage.classList.add("dragging");
        if (drag.kind === "link") link(drag.id);
      }
      if (drag.kind === "pan") {
        offset = { x: drag.start.x + dx, y: drag.start.y + dy };
        transform();
      } else if (drag.kind === "move") {
        geometry.points.set(drag.id, {
          x: drag.start.x + dx / scale,
          y: drag.start.y + dy / scale,
        });
        paint();
      } else {
        const rect = plane.getBoundingClientRect();
        paint();
        edge(
          port(drag.id, true),
          [(ev.clientX - rect.left) / scale, (ev.clientY - rect.top) / scale],
          "#c4b6ff",
          true,
          true,
        );
      }
    });
    function finish(ev) {
      if (drag?.pointer !== ev.pointerId) return;
      stage.classList.remove("dragging");
      const previous = drag;
      drag = null;
      if (previous.moved) {
        ignoreClick = true;
        if (previous.kind === "link") {
          const target = document.elementFromPoint(ev.clientX, ev.clientY)?.closest(".flow-card");
          if (ev.type === "pointerup" && target && stage.contains(target)) pick(target.dataset.id);
          link(null);
        }
        paint();
      } else if (previous.kind === "pan") link(null);
    }
    stage.addEventListener("pointerup", finish);
    stage.addEventListener("pointercancel", finish);
    stage.addEventListener(
      "click",
      (e) => {
        if (ignoreClick && e.detail > 0) {
          e.stopPropagation();
          ignoreClick = false;
        }
      },
      true,
    );
    root.addEventListener("keydown", (e) => {
      if (e.key === "Escape") link(null);
    });
    const resize = new ResizeObserver(() => {
      if (!geometry || !stage.clientWidth) return;
      if (stage.clientWidth < 555 !== vertical) draw(nodes, chosen, true);
      else transform();
    });
    resize.observe(stage);
    return {
      root,
      draw,
      highlight,
      rename,
      history(canUndo, canRedo) {
        back.disabled = !canUndo;
        forward.disabled = !canRedo;
      },
      dispose() {
        resize.disconnect();
      },
    };
  }
  window.WorkflowCanvas = { create };
})();
