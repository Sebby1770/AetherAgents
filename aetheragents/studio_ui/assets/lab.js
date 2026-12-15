/* Read-only release simulations. The server owns the snapshot, policy and verdict. */
(() => {
  "use strict";
  const fmt = new Intl.NumberFormat();
  const labels = {
    HOLD: "Hold",
    ELIGIBLE: "Eligible for review",
    INSUFFICIENT: "Insufficient evidence",
  };
  function pp(n, limit) {
    if (n == null) return "No rate";
    // Make it clear when display rounding alone would put the sample at the limit.
    if (limit != null && n !== limit && n.toFixed(2) === limit.toFixed(2)) {
      return (n < limit ? "< " : "> ") + pp(limit);
    }
    return (n > 0 ? "+" : "") + n.toFixed(2) + " pp";
  }
  let current = null;

  function el(name, className, ...children) {
    const element = document.createElement(name);
    element.className = className;
    element.append(...children);
    return element;
  }
  function button(label, callback, className = "small-button") {
    const control = el("button", className, label);
    control.type = "button";
    control.addEventListener("click", callback);
    return control;
  }

  function chart(baseline, candidate, limit) {
    const values = [baseline.metrics.delta_pp, candidate.metrics.delta_pp];
    const low = Math.min(0, ...values);
    const high = Math.max(0.01, limit, ...values);
    const left = (n) => ((n - low) / (high - low)) * 95 + 2.5;
    const root = el("div", "lab-chart");
    for (const [i, name] of ["Original", "What if"].entries()) {
      const delta = values[i];
      const track = el("div", "lab-track");
      track.setAttribute("aria-hidden", "true");
      if (delta != null) {
        const bar = el("i", "lab-bar");
        bar.style.left = left(Math.min(0, delta)) + "%";
        bar.style.width = Math.abs(left(delta) - left(0)) + "%";
        track.append(bar);
      }
      for (const [value, kind] of [
        [0, "zero"],
        [limit, "limit"],
      ]) {
        const marker = el("i", "lab-" + kind);
        marker.style.left = left(value) + "%";
        track.append(marker);
      }
      root.append(
        el("div", "lab-row", el("span", "", name), track, el("strong", "", pp(delta, limit))),
      );
    }
    root.append(el("div", "lab-legend", "Hold at " + pp(limit) + " or more"));
    return root;
  }

  function lock() {
    current?.close();
  }

  function open({ review, request }) {
    lock();
    const evidence = review.evidence;
    const modal = el("dialog", "lab");
    let controller,
      timeout,
      revision = 0;
    const local = {
      close() {
        if (current !== local) return;
        current = null;
        clearTimeout(timeout);
        controller?.abort();
        modal.close();
        modal.remove();
      },
    };
    current = local;
    modal.setAttribute("aria-labelledby", "lab-heading");
    modal.setAttribute("aria-describedby", "lab-intro");
    modal.addEventListener("close", local.close, { once: true });
    const heading = el("h2", "", "What if the signals change?");
    heading.id = "lab-heading";
    const subtitle = el(
      "p",
      "",
      evidence.release + " · " + evidence.cohort + " · Policy " + review.policy.version,
    );
    subtitle.id = "lab-intro";
    const close = button("×", local.close, "icon-button lab-close");
    close.setAttribute("aria-label", "Close simulation");
    const head = el(
      "header",
      "lab-header",
      el("div", "", el("span", "lab-tag", "Simulation"), heading, subtitle),
      close,
    );

    const inputs = {};
    function number(key, label, optional = false) {
      const input = el("input", "");
      Object.assign(input, {
        type: "number",
        min: 0,
        max: Number.MAX_SAFE_INTEGER,
        step: 1,
        required: !optional,
      });
      input.inputMode = "numeric";
      input.setAttribute("aria-label", label);
      inputs[key] = input;
      return input;
    }
    const rates = { canary: el("small", ""), control: el("small", "") };
    const counter = (key, label) =>
      el(
        "div",
        "lab-count-row",
        el("strong", "", label, rates[key]),
        number(key + "Errors", label + " errors", true),
        number(key + "Requests", label + " requests", true),
      );
    const counts = el(
      "div",
      "lab-counts",
      el(
        "div",
        "lab-count-row lab-caption",
        el("span", "", "Cohort"),
        el("span", "", "Errors"),
        el("span", "", "Requests"),
      ),
      counter("canary", "Canary"),
      counter("control", "Control"),
    );
    const slider = el("input", "lab-slider");
    Object.assign(slider, { type: "range", min: 0, step: 1 });
    slider.setAttribute("aria-label", "Adjust canary errors");
    const sliderEnd = el("span", "", "");
    let boundary;
    const belowButton = button("Just below", () => setCanary(boundary?.max_below_errors));
    const limitButton = button("At limit", () => setCanary(boundary?.first_hold_errors));
    const staleButton = button("Stale window", () => {
      age.value = review.policy.max_age_minutes + 1;
      queue(true);
    });
    const quick = el("div", "lab-quick", belowButton, limitButton, staleButton);
    const age = number("age", "Age at capture in minutes");
    Object.assign(age, { step: "any", max: 5256000, inputMode: "decimal" });
    const checks = el("select", "");
    for (const [id, label] of [
      ["passed", "Passed"],
      ["failed", "Failed"],
      ["unknown", "Unverified"],
      ["mismatch", "Wrong commit"],
    ]) {
      checks.add(new Option(label, id));
    }
    function toggle(key, label) {
      const control = el("input", "");
      control.type = "checkbox";
      inputs[key] = control;
      return el("label", "lab-toggle", control, label);
    }

    const controls = el(
      "section",
      "lab-controls",
      el("h3", "", "Traffic sample"),
      counts,
      el("div", "lab-range", slider, el("div", "lab-scale", el("span", "", "0 errors"), sliderEnd)),
      quick,
      el(
        "div",
        "lab-gates",
        el("label", "", "Required checks", checks),
        el("label", "", "Age at capture (min)", age),
      ),
      el(
        "div",
        "lab-flags",
        toggle("matched", "Cohorts matched"),
        toggle("complete", "Window complete"),
      ),
    );
    const verdict = el("div", "lab-verdict");
    verdict.setAttribute("role", "status");
    verdict.setAttribute("aria-atomic", "true");
    const result = el("div", "lab-result");
    const output = el("section", "lab-output", verdict, result);
    const error = el("div", "lab-error");
    error.setAttribute("role", "alert");
    error.hidden = true;
    const mobileStatus = el("strong", "lab-mobile", "Evaluating…");
    mobileStatus.setAttribute("aria-hidden", "true");
    const foot = el(
      "footer",
      "lab-footer",
      el("span", "", "Simulation only. The review and its approvals stay unchanged."),
      mobileStatus,
      button("Reset", reset, "button secondary"),
      button("Done", local.close, "button primary"),
    );
    modal.append(head, el("div", "lab-grid", controls, output), error, foot);

    function reset() {
      for (const key of ["control", "canary"]) {
        inputs[key + "Errors"].value = evidence[key]?.errors ?? "";
        inputs[key + "Requests"].value = evidence[key]?.requests ?? "";
      }
      inputs.matched.checked = evidence.matched;
      inputs.complete.checked = evidence.complete;
      age.value = review.metrics.age_minutes;
      checks.value =
        evidence.ci_sha !== evidence.sha && evidence.ci !== "unknown" ? "mismatch" : evidence.ci;
      queue(true);
    }

    function readCounts(key) {
      const requests = inputs[key + "Requests"];
      const errors = inputs[key + "Errors"];
      if (!requests.value && !errors.value && !evidence[key]) return null;
      if (!requests.value || !errors.value)
        throw new Error("Enter both requests and errors for each cohort.");
      if (errors.valueAsNumber > requests.valueAsNumber)
        throw new Error("Errors cannot exceed the number of requests.");
      return { requests: requests.valueAsNumber, errors: errors.valueAsNumber };
    }

    function payload() {
      if (Object.values(inputs).some((input) => !input.validity.valid)) {
        throw new Error("Use whole, nonnegative counts and a valid age in minutes.");
      }
      const changes = {
        review_id: review.id || null,
        control: readCounts("control"),
        canary: readCounts("canary"),
        complete: inputs.complete.checked,
        matched: inputs.matched.checked,
      };
      if (age.valueAsNumber !== review.metrics.age_minutes) changes.age_minutes = age.valueAsNumber;
      const original =
        evidence.ci_sha !== evidence.sha && evidence.ci !== "unknown" ? "mismatch" : evidence.ci;
      if (checks.value !== original) changes.checks = checks.value;
      return changes;
    }

    function setCanary(n) {
      if (n == null) return;
      inputs.canaryErrors.value = n;
      queue(true);
    }
    function render({ baseline, candidate, policy, boundary: updated }, body) {
      boundary = updated;
      for (const [key, rate] of Object.entries(rates)) {
        const value = candidate.metrics[key + "_pct"];
        rate.textContent = value == null ? "No rate" : value.toFixed(2) + "%";
      }
      mobileStatus.textContent = labels[candidate.verdict];
      const { max_below_errors: below, first_hold_errors: hold } = boundary ?? {};
      const heading = el("h3", "", candidate.title);
      output.dataset.outcome = candidate.verdict;
      verdict.replaceChildren(
        el("div", "lab-kicker", "Simulated outcome"),
        heading,
        el("p", "", candidate.reason),
      );
      const difference = el(
        "div",
        "lab-comparison",
        el("h4", "", "Error rate · Canary minus control"),
        chart(baseline, candidate, policy.max_delta_pp),
      );
      const original = el(
        "div",
        "lab-origin",
        "Original outcome",
        el("strong", "", labels[baseline.verdict]),
      );
      const note = el("div", "lab-note");
      if (!boundary) {
        note.append("Enter nonzero request counts to calculate the error boundary.");
      } else if (hold == null) {
        note.append("The error threshold exceeds 100% for this control. Other checks still apply.");
      } else if (below == null) {
        note.append("A zero-error canary still meets this hold threshold.");
      } else {
        const change = body.canary.errors - below;
        note.append(
          el(
            "strong",
            "",
            fmt.format(below) + (below === 1 ? " error or fewer" : " errors or fewer"),
          ),
          el(
            "p",
            "",
            "The threshold is " +
              fmt.format(hold) +
              (hold === 1 ? " error in " : " errors in ") +
              fmt.format(body.canary.requests) +
              " canary requests. " +
              (change > 0
                ? "Reduce errors by " + fmt.format(change) + " to fall below it."
                : "The simulated count is below it."),
          ),
        );
      }
      result.replaceChildren(difference, note, original);
      belowButton.disabled = below == null;
      limitButton.disabled = hold == null;
      quick.removeAttribute("aria-busy");
      output.setAttribute("aria-busy", "false");
    }
    function failure(message, retry) {
      output.setAttribute("aria-busy", "false");
      delete output.dataset.outcome;
      verdict.replaceChildren(el("h3", "", "Simulation unavailable"));
      result.replaceChildren();
      mobileStatus.textContent = "Check input";
      boundary = null;
      belowButton.disabled = true;
      limitButton.disabled = true;
      quick.removeAttribute("aria-busy");
      error.hidden = false;
      error.replaceChildren(message);
      if (retry) error.append(button("Retry", () => queue(true)));
    }

    function queue(immediate = false, dragging = false) {
      const seq = ++revision;
      clearTimeout(timeout);
      controller?.abort();
      error.hidden = true;
      rates.canary.textContent = rates.control.textContent = "…";
      let body;
      try {
        body = payload();
      } catch (err) {
        slider.disabled = true;
        failure(err.message, false);
        return;
      }
      slider.disabled = !body.canary?.requests;
      const count = body.canary?.errors ?? 0;
      const initial = evidence.canary?.errors ?? 0;
      const span = Math.min(
        body.canary?.requests ?? 0,
        Math.max(initial * 2, 100, count, dragging ? Number(slider.max) : 0),
      );
      slider.max = span || 1;
      slider.value = count;
      sliderEnd.textContent = fmt.format(span) + " errors";
      output.setAttribute("aria-busy", "true");
      mobileStatus.textContent = "Evaluating…";
      boundary = null;
      quick.setAttribute("aria-busy", "true");
      timeout = setTimeout(
        async () => {
          controller = new AbortController();
          try {
            const response = await request("simulate", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify(body),
              signal: controller.signal,
            });
            if (current === local && seq === revision) render(response, body);
          } catch (err) {
            if (current === local && seq === revision && err.name !== "AbortError") {
              failure(
                err instanceof TypeError ? "Unable to reach the runtime." : err.message,
                true,
              );
            }
          }
        },
        immediate ? 0 : 145,
      );
    }
    slider.addEventListener("input", () => {
      inputs.canaryErrors.value = slider.value;
    });
    controls.addEventListener("input", (event) => queue(false, event.target === slider));
    document.body.append(modal);
    verdict.append(el("h3", "", "Evaluating…"));
    modal.showModal();
    reset();
  }
  window.ScenarioLab = Object.freeze({ open, lock });
})();
