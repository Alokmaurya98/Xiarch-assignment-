"use strict";

const runForm = document.getElementById("run-form");
const goalInput = document.getElementById("goal-input");
const modelInput = document.getElementById("model-input");
const runBtn = document.getElementById("run-btn");
const currentRunEl = document.getElementById("current-run-id");
const statusBadgeEl = document.getElementById("run-status-badge");
const historyListEl = document.getElementById("history-list");
const planStepsEl = document.getElementById("plan-steps");
const planTabsEl = document.getElementById("plan-tabs");
const assumptionsEl = document.getElementById("plan-assumptions");
const timelineEl = document.getElementById("timeline");
const eventCountEl = document.getElementById("event-count");
const reportContentEl = document.getElementById("report-content");
const reportLinksEl = document.getElementById("report-links");

let activeSource = null;
let eventCount = 0;
let stepStates = new Map();
let planRevisions = [];
let activeRevIdx = 0;
let currentRunId = null;

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function setStatusBadge(status) {
  statusBadgeEl.textContent = status;
  statusBadgeEl.className = "badge";
  if (status === "running") statusBadgeEl.classList.add("chip-running");
  else if (status === "completed") statusBadgeEl.classList.add("chip-done");
  else if (status === "partial") statusBadgeEl.classList.add("chip-warning");
  else if (status === "failed") statusBadgeEl.classList.add("chip-failed");
}

function renderPlanView() {
  planStepsEl.textContent = "";
  planTabsEl.textContent = "";
  assumptionsEl.textContent = "";
  assumptionsEl.classList.add("hidden");

  if (planRevisions.length === 0) {
    for (const [sid, st] of stepStates.entries()) {
      const row = el("div", "plan-step");
      const top = el("div", "step-top");
      top.appendChild(el("span", "step-id", sid + " · " + (st.title || "")));
      const chip = el("span", "badge", st.status || "pending");
      if (st.status === "running") chip.classList.add("chip-running");
      if (st.status === "done") chip.classList.add("chip-done");
      if (st.status === "failed") chip.classList.add("chip-failed");
      top.appendChild(chip);
      row.appendChild(top);
      if (st.tool) {
        row.appendChild(el("div", "step-meta", "tool: " + st.tool));
      }
      planStepsEl.appendChild(row);
    }
    return;
  }

  planRevisions.forEach((rev, idx) => {
    const btn = el("button", "tab-btn" + (idx === activeRevIdx ? " active" : ""), "Rev " + rev.revision);
    btn.type = "button";
    btn.addEventListener("click", () => {
      activeRevIdx = idx;
      renderPlanView();
    });
    planTabsEl.appendChild(btn);
  });

  const plan = planRevisions[activeRevIdx];
  const prevIds = new Set(
    activeRevIdx > 0 ? planRevisions[activeRevIdx - 1].steps.map((s) => s.id + ":" + s.title) : []
  );

  if (plan.assumptions && plan.assumptions.length > 0) {
    assumptionsEl.classList.remove("hidden");
    assumptionsEl.appendChild(el("strong", null, "Assumptions: "));
    assumptionsEl.appendChild(document.createTextNode(plan.assumptions.join(" · ")));
  }

  for (const step of plan.steps) {
    const live = stepStates.get(step.id);
    const status = live ? live.status : step.status;
    const changed = activeRevIdx > 0 && !prevIds.has(step.id + ":" + step.title);
    const row = el("div", "plan-step" + (changed ? " changed" : ""));
    const top = el("div", "step-top");
    top.appendChild(el("span", "step-id", step.id + " · " + step.title));
    const chip = el("span", "badge", status);
    if (status === "running") chip.classList.add("chip-running");
    if (status === "done") chip.classList.add("chip-done");
    if (status === "failed") chip.classList.add("chip-failed");
    top.appendChild(chip);
    row.appendChild(top);

    const meta = el("div", "step-meta");
    meta.appendChild(el("span", null, step.kind));
    if (step.tool) meta.appendChild(el("span", null, "• " + step.tool));
    if (live && live.attempts) meta.appendChild(el("span", null, "• attempts: " + live.attempts));
    row.appendChild(meta);
    planStepsEl.appendChild(row);
  }
}

async function fetchAndRenderReport(runId) {
  const resp = await fetch("/api/runs/" + encodeURIComponent(runId) + "/report");
  if (!resp.ok) return;
  const rep = await resp.json();

  if (planRevisions.length === 0 && rep.initial_plan) {
    planRevisions = [rep.initial_plan];
    if (rep.final_plan && rep.final_plan.revision !== rep.initial_plan.revision) {
      planRevisions.push(rep.final_plan);
      activeRevIdx = 1;
    }
    renderPlanView();
  }

  reportLinksEl.textContent = "";
  const mdLink = el("a", null, "report.md");
  mdLink.href = "/runs/" + encodeURIComponent(runId) + "/report.md";
  mdLink.target = "_blank";
  const htmlLink = el("a", null, "report.html");
  htmlLink.href = "/runs/" + encodeURIComponent(runId) + "/report.html";
  htmlLink.target = "_blank";
  reportLinksEl.appendChild(mdLink);
  reportLinksEl.appendChild(htmlLink);

  reportContentEl.textContent = "";

  const dsBox = el("div", "report-block");
  dsBox.appendChild(el("h3", null, "Dataset"));
  if (rep.dataset && rep.dataset.title) {
    dsBox.appendChild(el("div", null, rep.dataset.title));
    dsBox.appendChild(
      el(
        "div",
        "step-meta",
        (rep.dataset.source || "-") +
          " • " +
          (rep.dataset.rows || "?") +
          " rows x " +
          (rep.dataset.columns || "?") +
          " cols"
      )
    );
  } else {
    dsBox.appendChild(el("div", "mute", "No dataset profiled."));
  }
  reportContentEl.appendChild(dsBox);

  const insBox = el("div", "report-block");
  insBox.appendChild(el("h3", null, "Insights (" + rep.insights.length + ")"));
  for (const ins of rep.insights) {
    const item = el("div", "plan-step");
    const head = el("div", "step-top");
    const valStr = ins.value + (ins.unit ? " " + ins.unit : "");
    head.appendChild(el("strong", null, ins.id + ": " + valStr));
    const badge = el(
      "span",
      "badge " + (ins.grounded ? "chip-done" : "chip-failed"),
      ins.grounded ? "grounded ✓ (" + ins.evidence_id + ")" : "ungrounded"
    );
    head.appendChild(badge);
    item.appendChild(head);
    item.appendChild(el("div", "ev-body", ins.claim));
    if (ins.chart) {
      const img = document.createElement("img");
      img.className = "chart-img";
      img.src = "/runs/" + encodeURIComponent(runId) + "/" + ins.chart;
      img.alt = ins.claim;
      item.appendChild(img);
    }
    insBox.appendChild(item);
  }
  reportContentEl.appendChild(insBox);

  if (rep.recoveries && rep.recoveries.length > 0) {
    const recBox = el("div", "report-block");
    recBox.appendChild(el("h3", null, "Failures & Recoveries"));
    const tbl = el("table", "rec-table");
    const thead = document.createElement("thead");
    const hr = document.createElement("tr");
    ["Step", "Error", "Strategy", "Ok"].forEach((h) => hr.appendChild(el("th", null, h)));
    thead.appendChild(hr);
    tbl.appendChild(thead);
    const tbody = document.createElement("tbody");
    for (const r of rep.recoveries) {
      const tr = document.createElement("tr");
      tr.appendChild(el("td", null, r.step_id || "-"));
      tr.appendChild(el("td", null, r.error_kind));
      tr.appendChild(el("td", null, r.strategy));
      tr.appendChild(el("td", null, r.succeeded ? "✓" : "✗"));
      tbody.appendChild(tr);
    }
    tbl.appendChild(tbody);
    recBox.appendChild(tbl);
    reportContentEl.appendChild(recBox);
  }

  const usageBox = el("div", "report-block");
  usageBox.appendChild(el("h3", null, "Execution Summary"));
  usageBox.appendChild(
    el(
      "div",
      "step-meta",
      "Duration: " +
        rep.duration_s +
        "s • LLM calls: " +
        rep.usage.llm_calls +
        " • Retries: " +
        rep.usage.retries +
        " • Cost: $" +
        rep.usage.estimated_cost_usd.toFixed(4)
    )
  );
  if (rep.limitations && rep.limitations.length > 0) {
    for (const lim of rep.limitations) {
      usageBox.appendChild(el("div", "ev-body mute", "• " + lim));
    }
  }
  reportContentEl.appendChild(usageBox);
}

function appendTimelineEvent(ev) {
  if (eventCount === 0) timelineEl.textContent = "";
  eventCount += 1;
  eventCountEl.textContent = eventCount + " events";

  if (ev.type === "PLAN_CREATED" && ev.data.plan) {
    planRevisions = [ev.data.plan];
    activeRevIdx = 0;
    renderPlanView();
  } else if (ev.type === "PLAN_REVISED" && ev.data.plan) {
    planRevisions.push(ev.data.plan);
    activeRevIdx = planRevisions.length - 1;
    renderPlanView();
  } else if (ev.type === "STEP_STARTED" && ev.step_id) {
    const prev = stepStates.get(ev.step_id) || { attempts: 0 };
    stepStates.set(ev.step_id, {
      title: ev.data.title || prev.title,
      tool: ev.data.tool || prev.tool,
      status: "running",
      attempts: (prev.attempts || 0) + 1,
    });
    renderPlanView();
  } else if (ev.type === "STEP_FINISHED" && ev.step_id) {
    const prev = stepStates.get(ev.step_id) || {};
    stepStates.set(ev.step_id, {
      ...prev,
      status: ev.data.status || "done",
    });
    renderPlanView();
  } else if (ev.type === "REPORT_READY" && currentRunId) {
    fetchAndRenderReport(currentRunId);
  } else if (ev.type === "RUN_FINISHED") {
    setStatusBadge(ev.data.status || "completed");
    if (currentRunId) fetchAndRenderReport(currentRunId);
  }

  let cardClass = "ev-card";
  if (ev.type === "ERROR_DETECTED") cardClass += " ev-error";
  else if (ev.type === "CHAOS_INJECTED" || ev.type === "BUDGET_WARNING") cardClass += " ev-chaos";
  else if (ev.type === "RECOVERY_STARTED" || ev.type === "RECOVERY_RESULT") cardClass += " ev-recovery";

  const card = el("div", cardClass);
  const head = el("div", "ev-head");
  const title = "#" + ev.seq + " " + ev.type + (ev.step_id ? " [" + ev.step_id + "]" : "");
  head.appendChild(el("strong", null, title));
  if (ev.type === "CHAOS_INJECTED") {
    head.appendChild(el("span", "badge chip-warning", "injected failure"));
  } else {
    head.appendChild(el("span", "mute", new Date(ev.ts).toLocaleTimeString()));
  }
  card.appendChild(head);

  if (ev.type === "TOOL_CALLED" || ev.type === "TOOL_RESULT") {
    const details = document.createElement("details");
    const summaryText =
      ev.type === "TOOL_CALLED"
        ? ev.data.tool + " (attempt " + ev.data.attempt + ")"
        : ev.data.tool + " -> " + (ev.data.ok ? "ok" : ev.data.error_kind) + " (" + ev.data.duration_ms + "ms)";
    details.appendChild(el("summary", null, summaryText));
    details.appendChild(el("pre", null, JSON.stringify(ev.data, null, 2)));
    card.appendChild(details);
  } else {
    const summary =
      ev.data.message || ev.data.detail || ev.data.summary || ev.data.title || ev.data.goal || "";
    if (summary) {
      card.appendChild(el("div", "ev-body", summary));
    }
  }

  timelineEl.appendChild(card);
  timelineEl.scrollTop = timelineEl.scrollHeight;
}

function attachStream(runId) {
  if (activeSource) {
    activeSource.close();
    activeSource = null;
  }
  currentRunId = runId;
  currentRunEl.textContent = runId;
  setStatusBadge("running");
  eventCount = 0;
  eventCountEl.textContent = "0 events";
  stepStates = new Map();
  planRevisions = [];
  activeRevIdx = 0;
  planStepsEl.textContent = "";
  planTabsEl.textContent = "";
  timelineEl.textContent = "";
  reportContentEl.textContent = "";
  reportLinksEl.textContent = "";
  renderPlanView();

  const src = new EventSource("/api/runs/" + encodeURIComponent(runId) + "/events");
  activeSource = src;

  src.addEventListener("trace", (msg) => {
    const ev = JSON.parse(msg.data);
    appendTimelineEvent(ev);
  });

  src.addEventListener("done", () => {
    src.close();
    activeSource = null;
    runBtn.disabled = false;
    loadHistory();
  });

  src.onerror = () => {
    src.close();
    activeSource = null;
    runBtn.disabled = false;
  };
}

async function loadHistory() {
  const resp = await fetch("/api/runs");
  if (!resp.ok) return;
  const runs = await resp.json();
  historyListEl.textContent = "";
  for (const r of runs.slice(0, 12)) {
    const btn = el(
      "button",
      "history-item",
      r.run_id + " · " + r.status + " · " + r.goal.slice(0, 36)
    );
    btn.type = "button";
    btn.addEventListener("click", () => attachStream(r.run_id));
    historyListEl.appendChild(btn);
  }
}

runForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  const goal = goalInput.value.trim();
  if (!goal) return;
  const chaos = Array.from(document.querySelectorAll("#chaos-group input:checked")).map(
    (cb) => cb.value
  );
  const model = modelInput.value.trim() || null;

  runBtn.disabled = true;
  const resp = await fetch("/api/runs", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ goal, chaos, model }),
  });
  if (!resp.ok) {
    runBtn.disabled = false;
    const err = await resp.json().catch(() => ({ detail: "Request failed" }));
    alert(err.detail || "Failed to start run");
    return;
  }
  const data = await resp.json();
  attachStream(data.run_id);
});

loadHistory();
