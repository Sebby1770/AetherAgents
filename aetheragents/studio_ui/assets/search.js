/* The palette is ephemeral. Keep queries and results inside the current workspace. */
(() => {
  "use strict";
  const trigger = document.querySelector("#find-trigger");
  const dialog = document.querySelector("#find-dialog");
  const input = document.querySelector("#find-text");
  const list = document.querySelector("#find-options");
  const status = dialog.querySelector('[role="status"]');
  if (!/Mac|iPhone|iPad/.test(navigator.platform))
    trigger.querySelector("kbd").textContent = "Ctrl K";
  let source,
    session,
    items = [],
    matches = [],
    active = 0,
    info = "";
  function select(index) {
    list.children[active]?.setAttribute("aria-selected", "false");
    active = index;
    const selected = list.children[active];
    if (!selected) {
      input.removeAttribute("aria-activedescendant");
      return;
    }
    selected.setAttribute("aria-selected", "true");
    selected.scrollIntoView({ block: "nearest" });
    input.setAttribute("aria-activedescendant", selected.id);
  }
  function render(keepSelection = false) {
    const previous = keepSelection ? matches[active] : undefined;
    const terms = input.value.trim().toLowerCase().split(/\s+/);
    matches = items.filter(({ title, hint, kind, keywords }) => {
      const text = [title, hint, kind, keywords].join(" ").toLowerCase();
      return terms.every((word) => text.includes(word));
    });
    list.replaceChildren();
    matches.forEach(({ title, hint, kind }, i) => {
      const option = document.createElement("div");
      option.id = "find-match-" + i;
      option.setAttribute("role", "option");
      option.setAttribute("aria-selected", "false");
      const label = document.createElement("span");
      const strong = document.createElement("strong");
      strong.textContent = title;
      const sub = document.createElement("small");
      sub.textContent = hint;
      const category = document.createElement("span");
      category.textContent = kind;
      label.append(strong, sub);
      option.append(label, category);
      option.addEventListener("click", () => choose(i));
      list.append(option);
    });
    if (!matches.length) {
      const empty = document.createElement("p");
      empty.textContent = "No matches. Try a different name or commit.";
      list.append(empty);
    }
    status.textContent = info || (matches.length === 1 ? "1 result" : matches.length + " results");
    select(matches.length ? Math.max(0, matches.indexOf(previous)) : -1);
  }
  function choose(i) {
    const action = matches[i]?.open;
    if (!action) return;
    dialog.close();
    action();
  }
  function clear() {
    session?.abort();
    session = null;
    input.value = "";
    list.replaceChildren();
    matches = [];
    items = [];
    status.textContent = "";
    input.removeAttribute("aria-activedescendant");
  }
  async function open() {
    if (!source || document.querySelector("dialog[open]")) return;
    clear();
    const current = (session = new AbortController());
    items = source.entries();
    info = "Loading releases…";
    dialog.showModal();
    input.focus();
    render();
    try {
      const latest = await window.ReviewDesk.reviews(current.signal);
      if (current !== session || !dialog.open) return;
      for (const r of latest) {
        items.push({
          kind: "Release",
          title: r.release + " · " + r.title,
          hint: [
            r.source,
            r.owner,
            r.sha.slice(0, 8),
            new Date(r.created * 1000).toLocaleString(),
          ].join(" · "),
          keywords: [
            r.sha,
            r.id,
            r.cohort,
            r.scenario,
            r.actor,
            r.verdict,
            r.decision?.verdict,
          ].join(" "),
          open: () => source.selectView("review/" + r.id + "/evidence"),
        });
      }
      info = "";
    } catch (error) {
      if (current !== session || !dialog.open) return;
      info = "Releases unavailable";
    }
    render(true);
  }
  input.addEventListener("input", () => render());
  input.addEventListener("keydown", (evt) => {
    if (!matches.length || evt.isComposing) return;
    if (evt.key === "Enter") {
      evt.preventDefault();
      choose(active);
    }
    if (["ArrowDown", "ArrowUp"].includes(evt.key)) {
      evt.preventDefault();
      select((active + (evt.key === "ArrowDown" ? 1 : -1) + matches.length) % matches.length);
    }
  });
  document.addEventListener("keydown", (evt) => {
    if ((evt.metaKey || evt.ctrlKey) && evt.key.toLowerCase() === "k" && source && !evt.altKey) {
      if (document.querySelector("dialog[open]") && !dialog.open) return;
      evt.preventDefault();
      if (!evt.repeat) dialog.open ? dialog.close() : open();
    }
  });
  trigger.addEventListener("click", open);
  dialog.addEventListener("close", () => {
    if (!dialog.open) clear();
  });
  window.WorkspaceSearch = {
    connect(context) {
      source = context;
      trigger.disabled = false;
    },
    lock() {
      source = null;
      trigger.disabled = true;
      dialog.close();
      clear();
    },
  };
})();
