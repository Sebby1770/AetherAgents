/* Review discussions are scoped to one saved snapshot. Drafts live only in this tab. */
(() => {
  "use strict";
  const topics = {
    general: "General",
    telemetry: "Telemetry",
    checks: "Commit checks",
    policy: "Policy",
    actions: "Follow-up actions",
  };
  const verbs = {
    start: "started a thread",
    reply: "replied",
    resolve: "resolved the thread",
    reopen: "reopened the thread",
  };
  const date = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });
  let active;

  function node(tag, className, ...children) {
    const value = document.createElement(tag);
    if (className) value.className = className;
    value.append(...children);
    return value;
  }
  function button(label, onClick, style = "small-button") {
    const value = node("button", style, label);
    value.type = "button";
    value.addEventListener("click", onClick);
    return value;
  }
  function key() {
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    return Array.from(bytes, (value) => value.toString(16).padStart(2, "0")).join("");
  }
  function avatar(name) {
    const initials = name
      .trim()
      .split(/\s+/)
      .slice(0, 2)
      .map((part) => Array.from(part)[0])
      .join("");
    const value = node("span", "dc-avatar", initials.toLocaleUpperCase());
    value.setAttribute("aria-hidden", "true");
    return value;
  }
  function stamp(seconds) {
    const value = node("time", "dc-stamp", date.format(seconds * 1000));
    value.dateTime = new Date(seconds * 1000).toISOString();
    return value;
  }
  function lock() {
    if (!active) return;
    active.abort();
    active = null;
  }

  function render({ review, request, identity }) {
    lock();
    const root = node("section", "dc-board");
    root.setAttribute("aria-label", "Discussion for this review");
    const title = node("h2", "", "Discussion");
    const count = node("span", "dc-count");
    const actions = node("div", "dc-actions");
    const toolbar = node("header", "dc-toolbar", node("div", "dc-title", title, count), actions);
    const message = node("p", "dc-notice");
    message.setAttribute("role", "status");
    const content = node("div", "dc-content");
    root.append(toolbar, message, content);
    if (!review.id) {
      content.append(
        node(
          "div",
          "dc-empty",
          node("h3", "", "Discuss this release with your team"),
          node(
            "p",
            "",
            "Start a review to ask a question, share evidence or track an open issue. Each discussion stays with its review version.",
          ),
        ),
      );
      return root;
    }

    let state,
      selected,
      writing = false,
      composing = false,
      query = "",
      filter = "all",
      topic = "general";
    const drafts = new Map();
    const pending = new Map();
    const scope = new AbortController();
    active = scope;
    const endpoint = "reviews/" + encodeURIComponent(review.id) + "/discussion";
    let version = 0;
    const refresh = button("Refresh discussion", () => load());
    const start = button(
      "New discussion",
      () => {
        composing = true;
        selectThread(null, true);
      },
      "button primary",
    );
    start.hidden = true;
    actions.append(refresh, start);
    function announce(text = "", error = false) {
      message.textContent = text;
      message.classList.toggle("dc-error", error);
    }
    function fail(error) {
      if (!scope.signal.aborted && error.name !== "AbortError") {
        announce(
          error instanceof TypeError
            ? "Connection interrupted. Retry to confirm this action or refresh the discussion."
            : error.message,
          true,
        );
      }
    }
    function update(next) {
      state = next;
      count.textContent = next.open_count + " open · " + next.resolved_count + " resolved";
      start.hidden = next.read_only;
      if (next.read_only) {
        composing = false;
        drafts.clear();
        pending.clear();
        announce(
          next.archived
            ? "This version was superseded. Its discussion is read-only."
            : "You have read-only access to this discussion.",
        );
      }
      draw();
    }
    async function load() {
      if (writing) return;
      const token = ++version;
      refresh.disabled = true;
      root.setAttribute("aria-busy", "true");
      announce("Loading discussion…");
      try {
        const next = await request(endpoint, { signal: scope.signal });
        if (scope.signal.aborted || token !== version) return;
        announce();
        update(next);
      } catch (error) {
        fail(error);
      } finally {
        if (token === version) {
          refresh.disabled = false;
          root.setAttribute("aria-busy", "false");
        }
      }
    }
    async function submit(action, thread, text = "") {
      if (writing || scope.signal.aborted || state.read_only) return;
      const values = { action };
      if (thread) {
        values.thread_id = thread.id;
        values.version = thread.version;
      } else values.topic = topic;
      if (text) values.message = text;
      const signature = JSON.stringify(values);
      const slot = thread?.id || "new";
      if (pending.get(slot)?.signature !== signature)
        pending.set(slot, { signature, request_key: key() });
      writing = true;
      ++version;
      root.setAttribute("aria-busy", "true");
      const controls = Array.from(root.querySelectorAll("button,input,textarea,select"));
      for (const control of controls) control.disabled = true;
      announce("Saving…");
      try {
        const result = await request(endpoint, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          signal: scope.signal,
          body: JSON.stringify({ ...values, request_key: pending.get(slot).request_key }),
        });
        if (scope.signal.aborted) return;
        pending.delete(slot);
        const id = thread?.id;
        if (action === "reply" || action === "start") drafts.delete(slot);
        composing = false;
        if (action === "start") topic = "general";
        query = "";
        filter = "all";
        selected =
          id ||
          result.threads.find(
            (t) =>
              !state.threads.some((item) => item.id === t.id) &&
              t.events[0].actor === identity.user,
          )?.id;
        announce(
          {
            start: "Thread started.",
            reply: "Reply posted.",
            resolve: "Thread resolved.",
            reopen: "Thread reopened.",
          }[action],
        );
        update(result);
        root.querySelector(".dc-thread h3")?.focus({ preventScroll: true });
      } catch (error) {
        fail(error);
      } finally {
        writing = false;
        root.setAttribute("aria-busy", "false");
        for (const control of controls) control.disabled = false;
        refresh.disabled = false;
      }
    }
    function composer(thread) {
      const form = node("form", "dc-form");
      const draftId = thread?.id || "new";
      if (!thread) {
        const select = node("select", "rv-select");
        select.setAttribute("aria-label", "Discussion topic");
        for (const [id, label] of Object.entries(topics)) select.add(new Option(label, id));
        select.value = topic;
        select.addEventListener("change", () => {
          topic = select.value;
        });
        form.append(
          node("div", "dc-compose-heading", node("h3", "", "Start a discussion"), select),
        );
      }
      const label = thread ? "Reply" : "Discussion message";
      const input = node("textarea", "rv-input");
      input.setAttribute("aria-label", label);
      input.placeholder = thread ? "Add a reply…" : "Ask a question or share an observation…";
      input.maxLength = 2000;
      input.rows = thread ? 3 : 5;
      input.required = true;
      input.value = drafts.get(draftId) || "";
      const counter = node("small", "dc-counter");
      function edited() {
        drafts.set(draftId, input.value);
        counter.textContent = input.value.length + " / 2,000";
        input.setCustomValidity(input.value.trim() ? "" : "Enter a message.");
      }
      edited();
      input.addEventListener("input", edited);
      input.addEventListener("keydown", (event) => {
        if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
          event.preventDefault();
          form.requestSubmit();
        }
      });
      const send = node("button", "button primary", thread ? "Post reply" : "Start thread");
      send.type = "submit";
      const row = node("div", "dc-actions", counter);
      if (!thread && state.threads.length)
        row.append(
          button("Cancel", () => {
            drafts.delete("new");
            pending.delete("new");
            composing = false;
            topic = "general";
            draw();
            start.focus();
          }),
        );
      row.append(send);
      form.append(input, row);
      form.addEventListener("submit", (event) => {
        event.preventDefault();
        if (input.value.trim()) submit(thread ? "reply" : "start", thread, input.value.trim());
      });
      return form;
    }
    function threadView(thread) {
      const name = node("h3", "", topics[thread.topic]);
      name.tabIndex = -1;
      const status = node(
        "span",
        "rv-pill " + (thread.resolved ? "green" : ""),
        thread.resolved ? "Resolved" : "Open",
      );
      const top = node("header", "dc-thread-head", name, status);
      if (!state.read_only) {
        const action = thread.resolved ? "reopen" : "resolve";
        top.append(button(thread.resolved ? "Reopen" : "Resolve", () => submit(action, thread)));
      }
      const timeline = node("ol", "dc-timeline");
      for (const item of thread.events) {
        const person = node("b", "dc-name", item.actor);
        const meta = node(
          "div",
          "dc-meta",
          person,
          node("span", "", verbs[item.action]),
          stamp(item.created),
        );
        const copy = node("div", "dc-entry", meta);
        if (item.message) copy.append(node("p", "dc-message", item.message));
        timeline.append(node("li", "", avatar(item.actor), copy));
      }
      const card = node("article", "dc-thread", top, timeline);
      if (!state.read_only && !thread.resolved) card.append(composer(thread));
      else if (thread.resolved && !state.read_only)
        card.append(node("p", "dc-closed", "Reopen this thread to add a reply."));
      return card;
    }
    function selectThread(id, focus = false) {
      selected = id;
      draw();
      if (focus) root.querySelector(".dc-thread h3, .dc-form textarea")?.focus();
    }
    function draw() {
      if (!state) return;
      content.replaceChildren();
      if (!state.threads.length) {
        if (!state.read_only) {
          composing = true;
          content.append(composer(null));
        } else
          content.append(
            node(
              "div",
              "dc-empty",
              node("h3", "", "No discussion yet"),
              node("p", "", "Questions and replies for this review will appear here."),
            ),
          );
        return;
      }
      const search = node("input", "rv-input");
      search.type = "search";
      search.placeholder = "Find a message or author";
      search.setAttribute("aria-label", "Search discussion");
      search.value = query;
      const filters = node("div", "dc-filters");
      filters.setAttribute("role", "group");
      filters.setAttribute("aria-label", "Filter discussion");
      for (const [id, label] of [
        ["all", "All"],
        ["open", "Open"],
        ["resolved", "Resolved"],
      ]) {
        const option = button(
          label,
          () => {
            filter = id;
            composing = false;
            draw();
            root.querySelector(".dc-filters [aria-pressed=true]")?.focus();
          },
          "dc-filter",
        );
        option.setAttribute("aria-pressed", String(id === filter));
        filters.append(option);
      }
      const list = node("div", "dc-list");
      const side = node("aside", "dc-index", search, filters, list);
      side.setAttribute("aria-label", "Discussion threads");
      const detail = node("div", "dc-detail");
      function results() {
        const needle = query.trim().toLocaleLowerCase();
        const visible = state.threads.filter(
          (t) =>
            (filter === "all" || (t.resolved ? "resolved" : "open") === filter) &&
            [topics[t.topic], ...t.events.flatMap((e) => [e.actor, e.message])]
              .join(" ")
              .toLocaleLowerCase()
              .includes(needle),
        );
        const thread = visible.find((t) => t.id === selected) || visible[0];
        selected = composing ? null : thread?.id;
        list.replaceChildren();
        for (const t of visible) {
          const first = t.events[0];
          const replies = t.events.filter((e) => e.action === "reply").length;
          const b = button(
            node(
              "span",
              "dc-summary",
              node(
                "span",
                "dc-summary-row",
                node("strong", "", topics[t.topic]),
                node("span", t.resolved ? "dc-done" : "dc-open", t.resolved ? "Resolved" : "Open"),
              ),
              node("span", "dc-snippet", first.message),
              node(
                "small",
                "",
                first.actor + " · " + replies + (replies === 1 ? " reply" : " replies"),
              ),
            ),
            () => {
              composing = false;
              selectThread(t.id, true);
            },
            "dc-select",
          );
          if (t.id === selected) b.setAttribute("aria-current", "true");
          list.append(b);
        }
        if (!visible.length) list.append(node("p", "dc-none", "No matching threads."));
        detail.replaceChildren(
          composing
            ? composer(null)
            : thread
              ? threadView(thread)
              : node("div", "dc-empty", node("p", "", "Try another search or filter.")),
        );
      }
      search.addEventListener("input", () => {
        query = search.value;
        results();
      });
      content.append(node("div", "dc-grid", side, detail));
      results();
    }
    load();
    return root;
  }
  window.Discussion = { render, lock };
})();
