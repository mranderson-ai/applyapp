"use strict";

const STATUS_LABEL = {
  pending: "Pending",
  processing: "Running",
  ready_for_review: "Ready",
  error: "Error",
  applied: "Applied",
};

const state = {
  jobs: [],
  section: "queue",
  selected: null,
  detailToken: 0,
  detailStamp: "",
  detailRow: null,
  queueError: "",
  sample: false,
  account: null,
  filters: { query: "", errorsOnly: false, interview: "all" },
  bulkNote: "",
  checked: new Set(),
  missing: [],
  seenRevision: 0,
  refreshing: false,
};

const ACTIVITY_MS = 2000;

document.getElementById("add-form").addEventListener("submit", onAdd);
document.getElementById("run-form").addEventListener("submit", onRun);
document.getElementById("refresh-button").addEventListener("click", () => refresh());
document.getElementById("menu-queue").addEventListener("click", () => showSection("queue"));
document.getElementById("menu-completed").addEventListener("click", () => showSection("completed"));
document.getElementById("menu-applied").addEventListener("click", () => showSection("applied"));
document.getElementById("menu-account").addEventListener("click", () => showSection("account"));
document.getElementById("rail-toggle").addEventListener("click", () => {
  setRailCollapsed(!document.documentElement.classList.contains("rail-collapsed"));
});
setRailCollapsed(document.documentElement.classList.contains("rail-collapsed"));
window.addEventListener("hashchange", applyHash);
window.addEventListener("keydown", (event) => {
  if (event.key !== "Escape" || state.checked.size === 0 || state.selected !== null) return;
  const tag = (document.activeElement && document.activeElement.tagName) || "";
  if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
  state.checked.clear();
  paintRows();
});

refresh();

function readHash() {
  if (location.hash === "#account") return { section: "account", row: null };
  const match = /^#(?:(queue|completed|applied)(?:\/(\d+))?|(\d+))$/.exec(location.hash);
  if (!match) return { section: null, row: null };
  if (match[3]) return { section: null, row: Number(match[3]) };
  return { section: match[1], row: match[2] ? Number(match[2]) : null };
}

function writeHash() {
  const next = state.section === "account"
    ? "#account"
    : (state.selected ? `#${state.section}/${state.selected}` : `#${state.section}`);
  if (location.hash !== next) location.hash = next;
}

function setRailCollapsed(collapsed) {
  document.documentElement.classList.toggle("rail-collapsed", collapsed);
  const toggle = document.getElementById("rail-toggle");
  toggle.setAttribute("aria-expanded", collapsed ? "false" : "true");
  toggle.title = collapsed ? "Expand menu" : "Collapse menu";
  const label = toggle.querySelector(".rail-toggle-label");
  if (label) label.textContent = collapsed ? "Expand" : "Collapse";
  try {
    localStorage.setItem("applyapp-rail", collapsed ? "collapsed" : "open");
  } catch (err) {}
}

function showSection(section) {
  state.section = section;
  state.selected = null;
  state.detailStamp = "";
  state.detailReady = false;
  state.detailRow = null;
  state.checked.clear();
  state.filters.errorsOnly = false;
  state.filters.interview = "all";
  state.bulkNote = "";
  writeHash();
  renderMenu();
  renderMain();
}

function applyHash() {
  const hashed = readHash();
  if (hashed.section) state.section = hashed.section;
  if (hashed.section === "account") {
    state.selected = null;
    renderMenu();
    renderAccount();
    return;
  }
  if (hashed.row) {
    const job = state.jobs.find((item) => item.sheet_row === hashed.row);
    if (job) state.section = job.section;
    if (hashed.row !== state.selected) selectRow(hashed.row);
    return;
  }
  if (state.selected) {
    state.selected = null;
    state.detailStamp = "";
    state.detailReady = false;
    state.detailRow = null;
  }
  renderMenu();
  renderMain();
}

async function onAdd(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const error = document.getElementById("add-error");
  error.textContent = "";
  const button = form.querySelector("button[type=submit]");
  button.disabled = true;
  try {
    const job = await api("/api/jobs", {
      method: "POST",
      body: JSON.stringify({
        job_url: form.job_url.value.trim(),
        company: form.company.value.trim(),
        role: form.role.value.trim(),
        posting_text: form.posting_text.value.trim(),
      }),
    });
    form.reset();
    await refresh();
    selectRow(job.sheet_row);
  } catch (err) {
    error.textContent = err.message;
  } finally {
    button.disabled = false;
  }
}

async function onRun(event) {
  event.preventDefault();
  const error = document.getElementById("run-error");
  error.textContent = "";
  const raw = document.getElementById("limit").value.trim();
  const payload = {};
  if (raw) {
    const limit = Number(raw);
    if (!Number.isInteger(limit) || limit < 1) {
      error.textContent = "Limit has to be a whole number, or left blank for every pending row.";
      return;
    }
    payload.limit = limit;
  }
  try {
    await api("/api/run", { method: "POST", body: JSON.stringify(payload) });
    await refresh();
  } catch (err) {
    const missing = err.payload && err.payload.missing;
    error.textContent = missing && missing.length ? `${err.message} ${missing.join(", ")}` : err.message;
  }
}

let watchTimer = 0;
let watchGeneration = 0;

async function refresh() {
  if (state.refreshing) return;
  state.refreshing = true;
  const button = document.getElementById("refresh-button");
  button.disabled = true;
  try {
    const baseline = await api("/api/activity?since=0");
    let data = await api("/api/queue");
    const during = await api(`/api/activity?since=${baseline.revision || 0}`);
    if ((during.changes || []).length) {
      data = await api("/api/queue");
      const tail = await api("/api/activity?since=0");
      state.seenRevision = tail.revision || during.revision || 0;
    } else {
      state.seenRevision = during.revision || baseline.revision || 0;
    }
    state.jobs = data.jobs || [];
    state.account = await api("/api/account").catch(() => state.account);
    const hashed = readHash();
    let open = null;
    if (hashed.section === "account") {
      state.section = "account";
      state.selected = null;
    } else {
      open = state.jobs.find((job) => job.sheet_row === state.selected);
      if (open && open.section) {
        state.section = open.section;
      } else if (!state.selected) {
        if (hashed.section) state.section = hashed.section;
        if (hashed.row) {
          const hashedJob = state.jobs.find((job) => job.sheet_row === hashed.row);
          if (hashedJob) state.section = hashedJob.section;
        }
      }
    }
    renderChrome(data);
    renderMenu();
    if (state.section !== "account" && open && open.section) writeHash();
    if (state.section !== "account" && !state.selected && hashed.row && state.jobs.some((job) => job.sheet_row === hashed.row)) {
      selectRow(hashed.row);
    }
    const selected = state.jobs.find((job) => job.sheet_row === state.selected);
    if (state.section === "account") {
      renderAccount();
    } else if (state.selected && !selected) {
      state.selected = null;
      state.detailStamp = "";
      renderList();
    } else if (selected && stamp(selected) !== state.detailStamp) {
      loadDetail(selected.sheet_row);
    } else if (!state.selected) {
      renderList();
    }
    if (data.running) beginWatch();
    else stopWatch();
  } catch (err) {
    document.getElementById("run-status").textContent = err.message;
  } finally {
    state.refreshing = false;
    button.disabled = false;
  }
}

function beginWatch() {
  clearTimeout(watchTimer);
  const generation = ++watchGeneration;
  watchTimer = setTimeout(() => pollActivity(generation), ACTIVITY_MS);
}

function stopWatch() {
  watchGeneration += 1;
  clearTimeout(watchTimer);
  watchTimer = 0;
}

async function pollActivity(generation) {
  if (generation !== watchGeneration) return;
  try {
    const data = await api(`/api/activity?since=${state.seenRevision}`);
    if (generation !== watchGeneration) return;
    state.seenRevision = data.revision || state.seenRevision;
    const changes = data.changes || [];
    const finished = changes.some((item) => item.status === "ready_for_review" || item.status === "error");
    if (finished) {
      await refresh();
      if (generation === watchGeneration) {
        watchTimer = setTimeout(() => pollActivity(generation), ACTIVITY_MS);
      }
      return;
    }
    applyProcessing(changes);
    renderRunState(data);
    if (data.running) {
      watchTimer = setTimeout(() => pollActivity(generation), ACTIVITY_MS);
    } else {
      stopWatch();
    }
  } catch (err) {
    if (generation !== watchGeneration) return;
    document.getElementById("run-status").textContent = err.message;
    watchTimer = setTimeout(() => pollActivity(generation), ACTIVITY_MS);
  }
}

function applyProcessing(changes) {
  let painted = false;
  changes.forEach((change) => {
    if (change.status !== "processing") return;
    const job = state.jobs.find((item) => item.sheet_row === change.sheet_row);
    if (!job || job.status === "processing") return;
    job.status = "processing";
    job.section = "queue";
    painted = true;
    if (state.selected === job.sheet_row) {
      const pill = document.querySelector("#detail .detail-head .status");
      if (pill) {
        pill.className = "status processing";
        pill.textContent = STATUS_LABEL.processing;
      }
    }
  });
  if (!painted) return;
  renderMenu();
  const main = document.getElementById("detail");
  if (main.dataset.view === "list") paintRows();
}

function stamp(job) {
  return [job.status, job.applied, interviewMark(job), job.section, job.processed_at, job.date_added, job.date_completed, job.date_applied, job.error, job.has_record, job.resume_doc_url, job.cover_letter_doc_url, job.score, job.critique_passed].join("|");
}

function renderMenu() {
  const counts = { queue: 0, completed: 0, applied: 0 };
  state.jobs.forEach((job) => {
    if (counts[job.section] !== undefined) counts[job.section] += 1;
  });
  ["queue", "completed", "applied"].forEach((section) => {
    const button = document.getElementById(`menu-${section}`);
    document.getElementById(`count-${section}`).textContent = String(counts[section]);
    markMenu(button, state.section === section);
  });
  const attention = state.account && state.account.attention ? String(state.account.attention) : "";
  const accountCount = document.getElementById("count-account");
  accountCount.textContent = attention;
  accountCount.classList.toggle("attention", Boolean(attention));
  markMenu(document.getElementById("menu-account"), state.section === "account");
  document.querySelector("header h1").textContent = state.section === "account" ? "Account" : "Review";
  document.getElementById("run-form").hidden = state.section !== "queue";
}

function markMenu(button, selected) {
  button.classList.toggle("is-selected", selected);
  if (selected) button.setAttribute("aria-current", "page");
  else button.removeAttribute("aria-current");
}

function renderMain() {
  if (state.section === "account") renderAccount();
  else renderList();
}

const STATUS_WORD = {
  ok: "Ready",
  error: "Error",
  needs_update: "Needs update",
  unused: "Not used",
};

function statusTone(status) {
  if (status === "ok") return "ready_for_review";
  if (status === "needs_update") return "pending";
  if (status === "unused") return "applied";
  return "error";
}

function renderAccount() {
  const main = document.getElementById("detail");
  main.dataset.view = "account";
  const account = state.account;
  if (!account) {
    main.replaceChildren(el("p", { class: "empty" }, ["The account page could not be loaded."]));
    return;
  }
  const page = el("div", { class: "account" });
  page.append(el("p", { class: "note" }, [
    account.sample
      ? "This is the sample queue. Sign-ins and model changes open with your own queue."
      : "Sign-ins used by a run, the model on each step, and the model for job chat. A key is never shown back on this page.",
  ]));
  const signIn = account.google_sign_in || {};
  if (signIn.running || signIn.error || signIn.message) {
    page.append(el("p", { id: "google-sign-in-status", class: signIn.error ? "banner error" : "note", role: "status" }, [
      signIn.error || signIn.message || "Waiting for Google sign-in.",
    ]));
  }
  page.append(el("h2", { class: "account-heading" }, ["Sign-ins"]));
  (account.auths || []).forEach((auth) => page.append(authCard(auth, account.updates_enabled)));
  page.append(el("h2", { class: "account-heading" }, ["Workflow models"]));
  (account.steps || []).forEach((step) => page.append(stepCard(step, account.updates_enabled)));
  page.append(el("h2", { class: "account-heading" }, ["Job chat"]));
  page.append(el("p", { class: "note" }, [
    "The model for the chat on a completed job. It sees that posting, the resume, the cover letter, and your seed materials. The 7:00 run does not use it.",
  ]));
  if (account.chat) page.append(stepCard(account.chat, account.updates_enabled));
  main.replaceChildren(page);
  if (signIn.running) window.setTimeout(pollGoogleSignIn, 1500);
}

function authCard(auth, enabled) {
  const card = el("section", { class: "card account-card" });
  const head = el("div", { class: "title-row" });
  head.append(el("h2", {}, [auth.name]));
  head.append(el("p", { class: `status ${statusTone(auth.status)}` }, [
    STATUS_WORD[auth.status] || auth.status,
  ]));
  card.append(head);
  card.append(el("p", {}, [auth.detail || ""]));
  if ((auth.steps || []).length) card.append(el("p", { class: "meta" }, [`Used by ${auth.steps.join(", ")}`]));
  (auth.workflow_errors || []).forEach((message) => {
    card.append(el("p", { class: "banner error" }, [message]));
  });
  if (enabled && auth.can_update && auth.kind === "google") {
    const button = el("button", { type: "button", class: "text-button" }, [auth.update_label || "Update Google sign-in"]);
    button.addEventListener("click", () => updateGoogle(button));
    card.append(button);
  }
  if (enabled && auth.can_update && auth.kind === "api_key") {
    card.append(keyForm(auth));
  }
  return card;
}

function keyForm(auth) {
  const form = el("form", { class: "account-form" });
  const label = el("label", {}, ["New key"]);
  const input = el("input", { type: "password", name: "api_key", autocomplete: "new-password" });
  label.append(input);
  const button = el("button", { type: "submit", class: "text-button" }, [auth.update_label || "Replace key"]);
  const error = el("p", { class: "form-error account-error", role: "alert" });
  form.append(label, button, error);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    error.textContent = "";
    button.disabled = true;
    try {
      state.account = await api("/api/account/key", {
        method: "POST",
        body: JSON.stringify({ id: auth.id, api_key: input.value }),
      });
      input.value = "";
      renderAccount();
    } catch (err) {
      error.textContent = err.message;
    } finally {
      button.disabled = false;
    }
  });
  return form;
}

function stepCard(step, enabled) {
  const card = el("section", { class: "card account-card" });
  const head = el("div", { class: "title-row" });
  head.append(el("h2", {}, [step.label]));
  head.append(el("p", { class: `status ${statusTone(step.status)}` }, [
    STATUS_WORD[step.status] || step.status,
  ]));
  card.append(head);
  card.append(el("p", { class: "meta" }, [step.label_line || ""]));
  if (step.detail) card.append(el("p", { class: "banner error" }, [step.detail]));
  if (enabled) card.append(stepForm(step));
  return card;
}

function stepForm(step) {
  const form = el("form", { class: "account-form" });
  const provider = el("select", { name: "provider" });
  ["anthropic", "openai"].forEach((name) => {
    const option = el("option", { value: name }, [name]);
    if (name === step.provider) option.selected = true;
    provider.append(option);
  });
  const providerLabel = el("label", {}, ["Provider"]);
  providerLabel.append(provider);
  const model = el("input", { name: "model", value: step.model || "", autocomplete: "off" });
  const modelLabel = el("label", {}, ["Model"]);
  modelLabel.append(model);
  const base = el("input", { name: "base_url", value: step.base_url || "", placeholder: "Blank for the official API", autocomplete: "off" });
  const baseLabel = el("label", {}, ["Base URL"]);
  baseLabel.append(base);
  const key = el("input", { type: "password", name: "api_key", autocomplete: "new-password", placeholder: "Leave blank to keep the current key" });
  const keyLabel = el("label", {}, ["API key"]);
  keyLabel.append(key);
  const button = el("button", { type: "submit", class: "text-button" }, ["Save model"]);
  const error = el("p", { class: "form-error account-error", role: "alert" });
  form.append(providerLabel, modelLabel, baseLabel, keyLabel, button, error);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    error.textContent = "";
    button.disabled = true;
    try {
      state.account = await api("/api/account/step", {
        method: "POST",
        body: JSON.stringify({
          step: step.step,
          provider: provider.value,
          model: model.value.trim(),
          base_url: base.value.trim(),
          api_key: key.value,
        }),
      });
      renderAccount();
    } catch (err) {
      error.textContent = err.message;
    } finally {
      button.disabled = false;
    }
  });
  return form;
}

async function updateGoogle(button) {
  button.disabled = true;
  try {
    await api("/api/account/google", { method: "POST", body: "{}" });
    await pollGoogleSignIn();
  } catch (err) {
    const line = document.getElementById("google-sign-in-status");
    if (line) line.textContent = err.message;
    else {
      state.account = state.account || {};
      state.account.google_sign_in = { running: false, error: err.message, message: "" };
      renderAccount();
    }
    button.disabled = false;
  }
}

async function pollGoogleSignIn() {
  if (state.section !== "account") return;
  try {
    state.account = await api("/api/account");
  } catch (err) {
    return;
  }
  const signIn = state.account.google_sign_in || {};
  const line = document.getElementById("google-sign-in-status");
  if (line) line.textContent = signIn.error || signIn.message || "";
  if (signIn.running) window.setTimeout(pollGoogleSignIn, 1500);
  else renderAccount();
}

function renderChrome(data) {
  state.queueError = data.error || "";
  state.sample = Boolean(data.sample);
  state.missing = data.missing || [];
  document.getElementById("context").textContent = `${data.queue_label}  ·  ${data.store_label}`;
  renderRunState(data);
  const missing = document.getElementById("missing");
  missing.replaceChildren();
  if (state.missing.length) {
    missing.append(el("p", {}, ["Run is waiting on:"]));
    const list = el("ul");
    state.missing.forEach((item) => list.append(el("li", {}, [item])));
    missing.append(list);
  }
}

function renderRunState(data) {
  const status = document.getElementById("run-status");
  if (data.running) {
    status.textContent = "Running pending rows. The list reloads when a row finishes.";
  } else if (state.sample) {
    status.textContent = "Sample jobs. Your queue is not open. Nothing is submitted from this page.";
  } else if (data.last_run && data.last_run.message) {
    status.textContent = data.last_run.message;
  } else {
    status.textContent = "Nothing is submitted from this page.";
  }
  const button = document.getElementById("run-button");
  button.disabled = Boolean(data.running) || state.sample || state.missing.length > 0;
  button.textContent = data.running ? "Running" : "Run pending";
}

function renderList() {
  const main = document.getElementById("detail");
  if (main.dataset.view !== "list" || !document.getElementById("job-rows")) {
    main.dataset.view = "list";
    main.replaceChildren(listShell());
    bindList();
  }
  paintRows();
}

function showList() {
  state.selected = null;
  state.detailStamp = "";
  state.detailReady = false;
  state.detailRow = null;
  writeHash();
  renderMenu();
  renderList();
}

const COLUMNS = [
  { key: "check", id: "check-col", min: 44 },
  { key: "posting", label: "Posting", min: 160, share: 22 },
  { key: "company", label: "Company", min: 140, share: 18 },
  { key: "role", label: "Role", min: 140, share: 20 },
  { key: "date", label: "Date added", id: "step-date-col", min: 128, share: 16 },
  { key: "keywords", label: "Keywords", min: 110, share: 14 },
  { key: "fit", label: "Fit", min: 110, share: 10 },
  { key: "score", label: "Score", id: "score-col", min: 72, share: 8 },
  { key: "interview", label: "Success (first interview)", id: "interview-col", min: 148, share: 16 },
];
const COLUMN_WIDTHS_KEY = "applyapp-columns";

function columnHead(column) {
  const attrs = {};
  if (column.key === "check") attrs.class = "check-col";
  if (column.id) attrs.id = column.id;
  const th = el("th", attrs);
  if (column.key === "check") {
    th.append(el("input", { id: "select-all", type: "checkbox", "aria-label": "Select all visible jobs" }));
    return th;
  }
  th.append(el("span", { class: "th-label", title: column.label }, [column.label]));
  if (column.key !== "interview") {
    th.append(el("span", {
      class: "col-resize",
      role: "separator",
      tabindex: "0",
      "aria-orientation": "vertical",
      "aria-label": `Resize ${column.label}`,
      "data-col": column.key,
    }));
  }
  return th;
}

function flexibleKeys() {
  return COLUMNS.filter((column) => column.share && (column.key !== "interview" || state.section === "applied") && (column.key !== "score" || state.section !== "queue")).map((column) => column.key);
}

function columnMin(key) {
  const column = COLUMNS.find((item) => item.key === key);
  return column && column.min ? column.min : 80;
}

function readColumnShares() {
  try {
    const parsed = JSON.parse(localStorage.getItem(COLUMN_WIDTHS_KEY) || "null");
    if (!parsed || typeof parsed !== "object") return null;
    return parsed;
  } catch (err) {
    return null;
  }
}

function columnShares(keys) {
  const stored = readColumnShares();
  const weights = keys.map((key) => {
    const saved = stored && Number(stored[key]);
    if (saved > 0) return saved;
    return COLUMNS.find((column) => column.key === key).share;
  });
  const total = weights.reduce((sum, weight) => sum + weight, 0) || 1;
  return Object.fromEntries(keys.map((key, index) => [key, weights[index] / total]));
}

function applyColumnWidths() {
  const table = document.querySelector(".job-table");
  if (!table) return;
  const keys = flexibleKeys();
  const shares = columnShares(keys);
  const checkShare = state.section === "queue" ? 0 : 0.045;
  table.querySelectorAll("col").forEach((col) => {
    const key = col.dataset.col;
    if (key === "check") {
      col.hidden = checkShare === 0;
      col.style.width = checkShare ? `${checkShare * 100}%` : "";
    } else if (!keys.includes(key)) {
      col.hidden = true;
      col.style.width = "";
    } else {
      col.hidden = false;
      col.style.width = `${(shares[key] * (1 - checkShare) * 100).toFixed(3)}%`;
    }
  });
  const last = keys[keys.length - 1];
  table.querySelectorAll(".col-resize").forEach((handle) => {
    handle.hidden = handle.dataset.col === last;
  });
}

function saveColumnShares() {
  const table = document.querySelector(".job-table");
  if (!table) return;
  const stored = readColumnShares() || {};
  flexibleKeys().forEach((key) => {
    const col = table.querySelector(`col[data-col="${key}"]`);
    const width = col ? col.getBoundingClientRect().width : 0;
    if (width > 0) stored[key] = Math.round(width);
  });
  try {
    localStorage.setItem(COLUMN_WIDTHS_KEY, JSON.stringify(stored));
  } catch (err) {
    /* The list still resizes for this visit when storage is blocked. */
  }
}

function resizePair(leftKey, delta) {
  const keys = flexibleKeys();
  const rightKey = keys[keys.indexOf(leftKey) + 1];
  const table = document.querySelector(".job-table");
  if (!rightKey || !table) return;
  const width = table.getBoundingClientRect().width || 1;
  const leftCol = table.querySelector(`col[data-col="${leftKey}"]`);
  const rightCol = table.querySelector(`col[data-col="${rightKey}"]`);
  const leftPx = leftCol.getBoundingClientRect().width;
  const rightPx = rightCol.getBoundingClientRect().width;
  let nextLeft = leftPx + delta;
  nextLeft = Math.max(columnMin(leftKey), Math.min(leftPx + rightPx - columnMin(rightKey), nextLeft));
  const nextRight = leftPx + rightPx - nextLeft;
  leftCol.style.width = `${(nextLeft / width) * 100}%`;
  rightCol.style.width = `${(nextRight / width) * 100}%`;
}

function bindColumnResize(handle) {
  handle.addEventListener("pointerdown", (event) => {
    if (event.button !== 0 || handle.hidden) return;
    const leftKey = handle.dataset.col;
    if (!flexibleKeys().includes(leftKey) || flexibleKeys().indexOf(leftKey) === flexibleKeys().length - 1) return;
    event.preventDefault();
    event.stopPropagation();
    const table = handle.closest("table");
    const startX = event.clientX;
    let lastX = startX;
    table.classList.add("col-resizing");
    handle.setPointerCapture(event.pointerId);
    function finish(ev) {
      if (ev.type === "pointermove") {
        resizePair(leftKey, ev.clientX - lastX);
        lastX = ev.clientX;
        return;
      }
      table.classList.remove("col-resizing");
      handle.removeEventListener("pointermove", finish);
      handle.removeEventListener("pointerup", finish);
      handle.removeEventListener("pointercancel", finish);
      saveColumnShares();
    }
    handle.addEventListener("pointermove", finish);
    handle.addEventListener("pointerup", finish);
    handle.addEventListener("pointercancel", finish);
  });
  handle.addEventListener("dblclick", (event) => {
    event.preventDefault();
    event.stopPropagation();
    try {
      localStorage.removeItem(COLUMN_WIDTHS_KEY);
    } catch (err) {
      /* Reset still applies the default shares below. */
    }
    applyColumnWidths();
  });
  handle.addEventListener("keydown", (event) => {
    const step = event.key === "ArrowRight" ? 24 : event.key === "ArrowLeft" ? -24 : 0;
    if (!step || handle.hidden) return;
    event.preventDefault();
    resizePair(handle.dataset.col, step);
    saveColumnShares();
  });
}

function listShell() {
  const wrap = el("div", { class: "job-list" });
  const kpis = el("div", { id: "interview-kpis", class: "kpis" });
  kpis.hidden = true;
  kpis.append(kpiCard("kpi-applied", "Number of Jobs Applied", "0"));
  kpis.append(kpiCard("kpi-count", "Number of First Interviews", "0"));
  kpis.append(kpiCard("kpi-rate", "First Interview Conversion Rate", "—"));
  const head = el("div", { class: "list-head" });
  const titleRow = el("div", { class: "list-title-row" });
  titleRow.append(el("h2", { id: "list-title" }, ["Queue"]));
  head.append(titleRow);

  const error = el("p", { id: "list-error", class: "banner error", role: "alert" });
  error.hidden = true;

  const bulkBanner = el("div", { id: "bulk-banner", class: "bulk-banner", role: "status", "aria-live": "polite" });
  bulkBanner.hidden = true;
  bulkBanner.append(
    el("p", { id: "bulk-note", class: "muted" }, [""]),
    el("button", { type: "button", id: "bulk-note-clear", class: "quiet bulk-dismiss", "aria-label": "Dismiss notice" }, ["Dismiss"]),
  );

  const tableCard = el("div", { id: "table-card", class: "table-card" });
  const toolbar = el("div", { id: "table-toolbar", class: "table-toolbar" });

  const filterBar = el("div", { id: "toolbar-filters", class: "toolbar-group" });
  const searchInput = el("input", {
    id: "filter-query",
    type: "search",
    class: "toolbar-search",
    placeholder: "Filter company, role, or link...",
    "aria-label": "Filter company, role, or link",
    value: state.filters.query || "",
  });
  const errorsButton = el("button", {
    type: "button",
    id: "filter-errors",
    class: "quiet toolbar-chip",
    "aria-pressed": state.filters.errorsOnly ? "true" : "false",
  }, ["Errors only"]);
  const interviewGroup = el("div", {
    id: "filter-interview-group",
    class: "toolbar-pills",
    role: "group",
    "aria-label": "Filter by first interview",
  });
  [["all", "All"], ["tbd", "TBD"], ["yes", "Yes"], ["no", "No"]].forEach(([value, label]) => {
    interviewGroup.append(el("button", {
      type: "button",
      class: "quiet toolbar-pill",
      "data-interview-filter": value,
      "aria-pressed": state.filters.interview === value ? "true" : "false",
    }, [label]));
  });
  const clearFilters = el("button", { type: "button", id: "filter-clear", class: "quiet toolbar-clear" }, ["Clear"]);
  clearFilters.hidden = true;
  const countLabel = el("span", { id: "toolbar-count", class: "toolbar-count" }, [""]);
  filterBar.append(searchInput, errorsButton, interviewGroup, clearFilters, countLabel);

  const selectionBar = el("div", { id: "toolbar-selection", class: "toolbar-group toolbar-selection" });
  selectionBar.hidden = true;
  const interviewSelect = el("select", {
    id: "bulk-interview-select",
    class: "toolbar-select",
    "aria-label": "Set first interview for selected jobs",
  });
  [
    ["", "Set interview..."],
    ["interview", "Interview: Yes"],
    ["interview_no", "Interview: No"],
    ["interview_clear", "Interview: TBD"],
  ].forEach(([value, label]) => {
    const option = el("option", { value }, [label]);
    if (!value) option.disabled = true;
    if (!value) option.selected = true;
    interviewSelect.append(option);
  });
  selectionBar.append(
    el("span", { id: "selection-count", class: "selection-count" }, ["0 selected"]),
    el("button", { type: "button", id: "selection-clear", class: "quiet toolbar-clear" }, ["Clear"]),
    el("span", { class: "toolbar-divider", "aria-hidden": "true" }),
    el("button", { type: "button", id: "bulk-applied", class: "text-button" }, ["Mark applied"]),
    interviewSelect,
    el("button", { type: "button", id: "bulk-unapplied", class: "quiet" }, ["Unmark applied"]),
    el("button", { type: "button", id: "bulk-requeue", class: "danger toolbar-danger" }, ["Return to queue"]),
  );

  toolbar.append(filterBar, selectionBar);

  const tableWrap = el("div", { id: "table-wrap", class: "table-wrap" });
  const table = el("table", { class: "job-table" });
  const cols = el("colgroup");
  COLUMNS.forEach((column) => cols.append(el("col", { "data-col": column.key })));
  const headRow = el("tr");
  COLUMNS.forEach((column) => headRow.append(columnHead(column)));
  table.append(cols, el("thead", {}, [headRow]), el("tbody", { id: "job-rows" }));
  tableWrap.append(table);

  const empty = el("p", { id: "list-empty", class: "empty" });
  empty.hidden = true;
  tableCard.append(toolbar, tableWrap, empty);

  wrap.append(kpis, head, error, bulkBanner, tableCard);
  return wrap;
}

function kpiCard(id, label, value) {
  const card = el("section", { class: "kpi" });
  card.append(el("p", { class: "kpi-label" }, [label]));
  card.append(el("p", { id, class: "kpi-value" }, [value]));
  return card;
}

function hasActiveFilters() {
  if (state.filters.query.trim()) return true;
  if (state.section === "completed" && state.filters.errorsOnly) return true;
  if (state.section === "applied" && state.filters.interview !== "all") return true;
  return false;
}

function setBulkNote(message) {
  state.bulkNote = message || "";
  const banner = document.getElementById("bulk-banner");
  const note = document.getElementById("bulk-note");
  if (!banner || !note) return;
  note.textContent = state.bulkNote;
  banner.hidden = !state.bulkNote;
}

function bindList() {
  document.getElementById("filter-query").addEventListener("input", (event) => {
    state.filters.query = event.target.value;
    paintRows();
  });
  document.getElementById("filter-errors").addEventListener("click", () => {
    state.filters.errorsOnly = !state.filters.errorsOnly;
    paintRows();
  });
  document.querySelectorAll("[data-interview-filter]").forEach((button) => {
    button.addEventListener("click", () => {
      state.filters.interview = button.dataset.interviewFilter || "all";
      paintRows();
    });
  });
  document.getElementById("filter-clear").addEventListener("click", () => {
    state.filters.query = "";
    state.filters.errorsOnly = false;
    state.filters.interview = "all";
    document.getElementById("filter-query").value = "";
    paintRows();
  });
  document.getElementById("bulk-note-clear").addEventListener("click", () => setBulkNote(""));
  document.getElementById("selection-clear").addEventListener("click", () => {
    state.checked.clear();
    paintRows();
  });
  document.getElementById("select-all").addEventListener("change", (event) => {
    if (state.section === "queue") return;
    visibleJobs().forEach((job) => {
      if (event.target.checked) state.checked.add(job.sheet_row);
      else state.checked.delete(job.sheet_row);
    });
    if (state.checked.size) setBulkNote("");
    paintRows();
  });
  document.getElementById("bulk-requeue").addEventListener("click", () => bulkAction("requeue"));
  document.getElementById("bulk-applied").addEventListener("click", () => bulkAction("applied"));
  document.getElementById("bulk-unapplied").addEventListener("click", () => bulkAction("unmark"));
  const interviewSelect = document.getElementById("bulk-interview-select");
  interviewSelect.addEventListener("change", () => {
    const action = interviewSelect.value;
    interviewSelect.value = "";
    if (action) bulkAction(action);
  });
  document.querySelectorAll(".col-resize").forEach(bindColumnResize);
}

function sectionJobs() {
  return state.jobs.filter((job) => job.section === state.section);
}

function visibleJobs() {
  const query = state.filters.query.trim().toLowerCase();
  return sectionJobs().filter((job) => {
    if (query) {
      const hay = `${job.company || ""} ${job.role || ""} ${job.job_url || ""}`.toLowerCase();
      if (!hay.includes(query)) return false;
    }
    if (state.section === "completed" && state.filters.errorsOnly && job.status !== "error" && !(job.error || "").trim()) {
      return false;
    }
    if (state.section === "applied" && state.filters.interview !== "all" && interviewMark(job) !== state.filters.interview) {
      return false;
    }
    return true;
  });
}

function sectionCountLabel(shown, total) {
  const noun = { queue: "in queue", completed: "completed", applied: "applied" }[state.section] || "jobs";
  if (shown === total) return `${total} ${noun}`;
  return `${shown} of ${total} ${noun}`;
}

function paintRows() {
  const tbody = document.getElementById("job-rows");
  if (!tbody) return;
  const onQueue = state.section === "queue";
  const onApplied = state.section === "applied";
  const onCompleted = state.section === "completed";
  if (onQueue) state.checked.clear();
  const inSection = sectionJobs();
  const visible = visibleJobs();
  const visibleIds = new Set(visible.map((job) => job.sheet_row));
  state.checked.forEach((row) => {
    if (!visibleIds.has(row)) state.checked.delete(row);
  });
  tbody.replaceChildren();
  const empty = document.getElementById("list-empty");
  const wrap = document.getElementById("table-wrap");
  const toolbar = document.getElementById("table-toolbar");
  const hasJobs = inSection.length > 0;
  toolbar.hidden = !hasJobs;
  if (!visible.length) {
    wrap.hidden = true;
    empty.hidden = false;
    empty.textContent = emptyListMessage(hasJobs);
  } else {
    wrap.hidden = false;
    empty.hidden = true;
    visible.forEach((job) => tbody.append(jobLine(job)));
  }
  const checkHead = document.getElementById("check-col");
  if (checkHead) checkHead.hidden = onQueue;
  const all = document.getElementById("select-all");
  const selected = onQueue ? 0 : visible.filter((job) => state.checked.has(job.sheet_row)).length;
  all.checked = !onQueue && visible.length > 0 && selected === visible.length;
  all.indeterminate = !onQueue && selected > 0 && selected < visible.length;
  all.disabled = onQueue || visible.length === 0;

  const none = selected === 0 || onQueue;
  document.getElementById("toolbar-filters").hidden = !none;
  document.getElementById("toolbar-selection").hidden = none;
  toolbar.classList.toggle("is-selecting", !none);
  document.getElementById("selection-count").textContent = `${selected} selected`;

  const queryInput = document.getElementById("filter-query");
  if (queryInput.value !== state.filters.query) queryInput.value = state.filters.query;

  const errorCount = inSection.filter((job) => job.status === "error" || Boolean((job.error || "").trim())).length;
  const errorsButton = document.getElementById("filter-errors");
  errorsButton.hidden = !onCompleted;
  errorsButton.textContent = errorCount ? `Errors only (${errorCount})` : "Errors only";
  errorsButton.classList.toggle("is-active", state.filters.errorsOnly);
  errorsButton.setAttribute("aria-pressed", state.filters.errorsOnly ? "true" : "false");

  const interviewGroup = document.getElementById("filter-interview-group");
  interviewGroup.hidden = !onApplied;
  interviewGroup.querySelectorAll("[data-interview-filter]").forEach((button) => {
    const active = button.dataset.interviewFilter === state.filters.interview;
    button.classList.toggle("is-active", active);
    button.setAttribute("aria-pressed", active ? "true" : "false");
  });

  document.getElementById("filter-clear").hidden = !hasActiveFilters();
  document.getElementById("toolbar-count").textContent = sectionCountLabel(visible.length, inSection.length);

  document.getElementById("bulk-requeue").disabled = none;
  const appliedButton = document.getElementById("bulk-applied");
  appliedButton.hidden = !onCompleted;
  appliedButton.disabled = none || !onCompleted;
  const unmarkButton = document.getElementById("bulk-unapplied");
  unmarkButton.hidden = !onApplied;
  unmarkButton.disabled = none || !onApplied;
  const interviewSelect = document.getElementById("bulk-interview-select");
  interviewSelect.hidden = !onApplied;
  interviewSelect.disabled = none || !onApplied;

  document.getElementById("interview-col").hidden = !onApplied;
  document.getElementById("score-col").hidden = state.section === "queue";
  const dateLabel = document.querySelector("#step-date-col .th-label");
  dateLabel.textContent = stepDateLabel();
  dateLabel.title = stepDateLabel();
  applyColumnWidths();
  paintInterviewKpis(onApplied);
  document.getElementById("list-title").textContent = { queue: "Queue", completed: "Completed", applied: "Applied" }[state.section] || "Queue";
  setBulkNote(state.bulkNote);
  const banner = document.getElementById("list-error");
  banner.hidden = !state.queueError;
  banner.textContent = state.queueError;
}

function paintInterviewKpis(onApplied) {
  const kpis = document.getElementById("interview-kpis");
  if (!kpis) return;
  kpis.hidden = !onApplied;
  if (!onApplied) return;
  const applied = state.jobs.filter((job) => job.section === "applied");
  const interviews = applied.filter((job) => job.interview).length;
  document.getElementById("kpi-applied").textContent = String(applied.length);
  document.getElementById("kpi-count").textContent = String(interviews);
  document.getElementById("kpi-rate").textContent = applied.length ? formatRate(interviews, applied.length) : "—";
}

function stepDateLabel() {
  if (state.section === "applied") return "Date applied";
  if (state.section === "completed") return "Date completed";
  return "Date added";
}

function stepDateValue(job) {
  if (state.section === "applied") return job.date_applied || "";
  if (state.section === "completed") return job.date_completed || job.processed_at || "";
  return job.date_added || "";
}

function formatRate(interviews, applied) {
  const pct = (interviews / applied) * 100;
  return Number.isInteger(pct) ? `${pct}%` : `${pct.toFixed(1)}%`;
}

function emptyListMessage(hasJobs) {
  if (hasJobs) return "No jobs match these filters.";
  if (state.section === "completed") return "No completed jobs yet. Finished rows show up here.";
  if (state.section === "applied") return "No applied jobs yet. Mark a completed row after you submit it yourself.";
  return "No jobs in the queue. Paste a public posting URL.";
}

function jobLine(job) {
  const row = el("tr");
  const onQueue = state.section === "queue";
  const checkCell = el("td", { class: "check-col" });
  checkCell.hidden = onQueue;
  if (!onQueue) {
    const box = el("input", { type: "checkbox", "aria-label": `Select ${jobTitle(job)}` });
    const isChecked = state.checked.has(job.sheet_row);
    box.checked = isChecked;
    if (isChecked) row.classList.add("is-selected");
    box.addEventListener("click", (event) => event.stopPropagation());
    box.addEventListener("change", () => {
      if (box.checked) {
        state.checked.add(job.sheet_row);
        setBulkNote("");
      } else {
        state.checked.delete(job.sheet_row);
      }
      paintRows();
    });
    checkCell.append(box);
  }
  const [pillClass, pillLabel] = pillFor(job);
  const company = el("td", { class: "company" });
  const companyLine = el("span", { class: "company-line" });
  if (job.company) companyLine.title = job.company;
  companyLine.append(el("span", { class: `pill ${pillClass}` }, [pillLabel]));
  companyLine.append(document.createTextNode(job.company ? ` ${job.company}` : " —"));
  company.append(companyLine);
  if (job.error) company.append(el("span", { class: "cell-sub" }, [job.error]));
  row.append(
    checkCell,
    postingCell(job),
    company,
    clipCell(job.role || "—"),
    clipCell(localDate(stepDateValue(job)) || "—", "step-date"),
    clipCell(keywordLine(job)),
    clipCell(fitLine(job)),
    scoreCell(job),
    interviewCell(job),
  );
  row.addEventListener("click", () => selectRow(job.sheet_row));
  return row;
}

function scoreCell(job) {
  const cell = el("td", { class: "score-col" });
  cell.hidden = state.section === "queue";
  if (state.section === "queue" || typeof job.score !== "number") {
    if (state.section !== "queue") cell.append(document.createTextNode("—"));
    return cell;
  }
  const tone = job.score >= 8 ? "high" : job.score >= 5 ? "mid" : "low";
  cell.append(el("span", { class: `score-pill ${tone}` }, [`${job.score}/10`]));
  return cell;
}

function interviewMark(job) {
  if (job.interview_mark === "yes" || job.interview_mark === "no" || job.interview_mark === "tbd") {
    return job.interview_mark;
  }
  return job.interview ? "yes" : "tbd";
}

function interviewCell(job) {
  const cell = el("td", { class: "interview-col" });
  cell.hidden = state.section !== "applied";
  const mark = interviewMark(job);
  const select = el("select", {
    class: `interview-choice ${mark}`,
    "aria-label": `Success (first interview) for ${jobTitle(job)}`,
  });
  [["tbd", "TBD"], ["yes", "Yes"], ["no", "No"]].forEach(([value, label]) => {
    const option = el("option", { value }, [label]);
    if (value === mark) option.selected = true;
    select.append(option);
  });
  select.addEventListener("mousedown", (event) => event.stopPropagation());
  select.addEventListener("click", (event) => event.stopPropagation());
  select.addEventListener("change", () => {
    const next = select.value;
    select.disabled = true;
    select.className = `interview-choice ${next}`;
    setInterview(job.sheet_row, next).catch((err) => {
      select.disabled = false;
      select.value = mark;
      select.className = `interview-choice ${mark}`;
      setBulkNote(err.message);
    });
  });
  cell.append(select);
  return cell;
}

function interviewPath(mark) {
  if (mark === "yes") return "interview";
  if (mark === "no") return "interview/no";
  return "interview/clear";
}

function setInterview(row, mark) {
  return api(`/api/jobs/${row}/${interviewPath(mark)}`, { method: "POST", body: "{}" }).then(() => refresh());
}

function clipCell(text, className) {
  const value = text == null || text === "" ? "—" : String(text);
  const attrs = { class: className || "clip" };
  if (value !== "—") attrs.title = value;
  return el("td", attrs, [value]);
}

function postingCell(job) {
  const cell = el("td", { class: "posting" });
  const href = safeHttp(job.job_url);
  if (!href) {
    if (job.job_url) cell.title = job.job_url;
    cell.append(document.createTextNode(job.job_url || "—"));
    return cell;
  }
  const link = el("a", {
    href,
    target: "_blank",
    rel: "noopener noreferrer",
    title: job.job_url,
  }, [linkLabel(job.job_url)]);
  link.addEventListener("click", (event) => event.stopPropagation());
  cell.append(link);
  return cell;
}

function keywordLine(job) {
  const keywords = job.keywords;
  if (!keywords || !keywords.total) return "—";
  const sample = (keywords.sample || []).join(", ");
  const score = `${keywords.covered} of ${keywords.total}`;
  return sample ? `${score} · ${sample}` : score;
}

function fitLine(job) {
  const fit = job.fit;
  if (!fit) return "—";
  return `${fit.overlap} overlap · ${fit.gaps} gaps · ${fit.omitted} left out`;
}

async function bulkAction(action) {
  const rows = [...state.checked];
  if (!rows.length) return;
  if (action === "requeue" || action === "unmark") {
    const count = rows.length;
    const noun = count === 1 ? "job" : "jobs";
    const message = action === "unmark"
      ? `Unmark ${count} ${noun} as applied? ${count === 1 ? "It returns" : "They return"} to Completed and Date Applied is cleared.`
      : `Return ${count} ${noun} to the queue? That clears the status, the resume and cover letter links, Applied, Success (first interview), Date Completed, and Date Applied.`;
    if (!window.confirm(message)) return;
  }
  ["bulk-requeue", "bulk-applied", "bulk-unapplied", "bulk-interview-select"].forEach((id) => {
    const control = document.getElementById(id);
    if (control) control.disabled = true;
  });
  try {
    const result = await api("/api/jobs/bulk", {
      method: "POST",
      body: JSON.stringify({ action, sheet_rows: rows }),
    });
    state.checked.clear();
    const errors = result.errors || [];
    if (errors.length) state.bulkNote = errors.map((item) => `Row ${item.sheet_row}: ${item.error}`).join(" ");
    else if (action === "applied") state.bulkNote = "Marked applied. Those rows are now under Applied.";
    else if (action === "unmark") state.bulkNote = "Unmarked. Those rows are back under Completed.";
    else if (action === "interview") state.bulkNote = "Marked interview yes.";
    else if (action === "interview_no") state.bulkNote = "Marked interview no.";
    else if (action === "interview_clear") state.bulkNote = "Marked TBD.";
    else state.bulkNote = "Returned to the queue.";
    await refresh();
    setBulkNote(state.bulkNote);
  } catch (err) {
    setBulkNote(err.message);
    paintRows();
  }
}

function jobTitle(job) {
  if (job.company && job.role) return `${job.company} — ${job.role}`;
  return job.company || job.role || hostOf(job.job_url);
}

function hostOf(url) {
  try {
    return new URL(url).hostname;
  } catch (err) {
    return url;
  }
}

function linkLabel(url) {
  try {
    const parsed = new URL(url);
    const path = parsed.pathname.replace(/\/$/, "");
    return path && path !== "/" ? `${parsed.hostname}${path}` : parsed.hostname;
  } catch (err) {
    return url;
  }
}

function pillFor(job) {
  if (job.applied) return ["applied", "Applied"];
  return [job.status, STATUS_LABEL[job.status] || job.status];
}

function selectRow(sheetRow) {
  const job = state.jobs.find((item) => item.sheet_row === sheetRow);
  if (job) state.section = job.section;
  state.selected = sheetRow;
  writeHash();
  renderMenu();
  loadDetail(sheetRow);
}

function loadDetail(sheetRow) {
  const job = state.jobs.find((item) => item.sheet_row === sheetRow);
  const mark = job ? stamp(job) : "missing";
  if (state.detailRow === sheetRow && state.detailStamp === mark && state.detailReady) return;
  state.detailRow = sheetRow;
  state.detailStamp = mark;
  state.detailReady = false;
  const token = ++state.detailToken;
  const main = document.getElementById("detail");
  main.dataset.view = "detail";
  main.replaceChildren(el("p", { class: "muted" }, ["Loading"]));
  api(`/api/jobs/${sheetRow}`)
    .then((data) => {
      if (token !== state.detailToken) return;
      state.detailReady = true;
      renderDetail(data, token);
    })
    .catch((err) => {
      if (token !== state.detailToken) return;
      state.detailStamp = "";
      main.replaceChildren(el("p", { class: "banner error", role: "alert" }, [err.message]));
    });
}

function renderDetail(data, token) {
  const main = document.getElementById("detail");
  main.dataset.view = "detail";
  main.replaceChildren();
  const back = el("button", { type: "button", class: "quiet back" }, ["Back to list"]);
  back.addEventListener("click", showList);
  main.append(back);
  const job = data.job;
  const company = data.company || job.company;
  const role = data.role || job.role;
  const title = company && role ? `${company} — ${role}` : company || role || hostOf(job.job_url);
  const head = el("header", { class: "detail-head" });
  const [statusClass, statusLabel] = pillFor(job);
  const statusRow = el("div", { class: "status-row" });
  statusRow.append(el("p", { class: `status ${statusClass}` }, [statusLabel]));
  if (interviewMark(job) === "yes") statusRow.append(el("p", { class: "status interview" }, ["First interview"]));
  if (interviewMark(job) === "no") statusRow.append(el("p", { class: "status declined" }, ["No interview"]));
  if (interviewMark(job) === "tbd") statusRow.append(el("p", { class: "status pending" }, ["TBD"]));
  if (typeof data.score === "number") {
    const tone = data.score >= 8 ? "high" : data.score >= 5 ? "mid" : "low";
    statusRow.append(el("p", { class: `status score-pill ${tone}` }, [`Score ${data.score}/10`]));
  }
  head.append(statusRow);
  const titleRow = el("div", { class: "title-row" });
  titleRow.append(el("h2", {}, [title]));
  const retry = retryButton(job);
  if (retry) titleRow.append(retry);
  head.append(titleRow);
  const meta = el("p", { class: "meta" });
  const href = safeHttp(job.job_url);
  if (href) {
    const link = el("a", { href, target: "_blank", rel: "noopener noreferrer" }, [job.job_url]);
    meta.append(link);
  } else {
    meta.append(document.createTextNode(job.job_url));
  }
  if (data.revision_count) meta.append(document.createTextNode(` · Revision rounds: ${data.revision_count}`));
  stepDateParts(job).forEach((part) => meta.append(document.createTextNode(` · ${part}`)));
  head.append(meta);
  if (data.passes) {
    const passes = el("div", { class: "passes" });
    passes.append(passPill(data.passes.resume_pass, "Resume"));
    passes.append(passPill(data.passes.cover_letter_pass, "Cover letter"));
    head.append(passes);
  }
  main.append(head);
  if (data.viewable) main.append(fileBar(job.sheet_row, data.files || {}));
  if (job.section === "completed" || job.section === "applied") main.append(actionBar(job));
  if (data.error) main.append(el("p", { class: "banner error", role: "alert" }, [data.error]));
  if ((data.critique_failures || []).length) {
    const failed = el("div", { class: "banner error", role: "alert" });
    failed.append(el("p", {}, ["Critique failed."]));
    const reasons = el("ul", { class: "fail-reasons" });
    data.critique_failures.forEach((reason) => reasons.append(el("li", {}, [reason])));
    failed.append(reasons);
    main.append(failed);
  } else if (data.banner) {
    main.append(el("p", { class: "banner", role: "status" }, [data.banner]));
  }
  if ((data.practice_notes || []).length) {
    const notes = el("div", { class: "note practice-notes" });
    notes.append(el("p", {}, ["Score notes"]));
    const list = el("ul");
    data.practice_notes.forEach((item) => list.append(el("li", {}, [item])));
    notes.append(list);
    main.append(notes);
  }
  if (data.note) main.append(el("p", { class: "note" }, [data.note]));
  if (!data.viewable) return;
  if (data.pipeline) main.append(pipeline(data.pipeline));
  if (data.fit) main.append(fitCard(data.fit));
  if (data.keywords) {
    const keywords = keywordCard(data.keywords);
    keywords.id = "job-keywords";
    main.append(keywords);
  }
  if (data.preview) {
    const pages = preview(data.preview, data.files || {}, job.sheet_row);
    pages.id = "job-preview";
    main.append(pages);
  }
  if (data.posting_text) {
    const details = el("details", { class: "card posting" });
    details.append(el("summary", {}, ["Posting"]));
    details.append(el("pre", { class: "posting-text" }, [data.posting_text]));
    main.append(details);
  }
  appendChat(main, data, token);
}

function appendChat(main, data, token) {
  const job = data.job || {};
  if (job.section !== "completed" && job.section !== "applied") return;
  const card = el("section", { class: "card chat-card", id: "job-chat" });
  card.append(el("h2", {}, ["Job chat"]));
  const status = el("p", { class: "meta", id: "chat-model" }, ["Loading chat"]);
  const log = el("div", { class: "chat-log", id: "chat-log", role: "log", "aria-live": "polite" });
  const error = el("p", { class: "form-error", id: "chat-error", role: "alert" });
  card.append(status, log, error);
  main.append(card);
  if (!data.preview) {
    status.textContent = "Chat opens once this job has a saved resume and cover letter.";
    return;
  }
  api(`/api/jobs/${job.sheet_row}/chat`)
    .then((chat) => {
      if (token !== state.detailToken) return;
      renderChat(card, job.sheet_row, chat, token);
    })
    .catch((err) => {
      if (token !== state.detailToken) return;
      status.textContent = "";
      error.textContent = err.message;
    });
}

function renderChat(card, row, chat, token) {
  const status = card.querySelector("#chat-model");
  const log = card.querySelector("#chat-log");
  const error = card.querySelector("#chat-error");
  error.textContent = "";
  if (chat.sample) {
    status.textContent = "Job chat is off on the sample queue. It opens on your own completed jobs.";
    log.replaceChildren();
    return;
  }
  status.textContent = chat.configured ? (chat.model || "") : (chat.detail || "Choose a model for Job chat on the Account page.");
  if (!chat.configured) {
    const button = el("button", { type: "button", class: "text-button" }, ["Choose a model"]);
    button.addEventListener("click", () => showSection("account"));
    card.insertBefore(button, log);
  }
  paintChat(log, chat.messages || []);
  if (!chat.configured || card.querySelector(".chat-form")) return;
  const form = el("form", { class: "chat-form" });
  const input = el("textarea", {
    name: "message",
    rows: "3",
    maxlength: "8000",
    placeholder: "Ask for a change to the resume or cover letter, or paste a question from the application",
  });
  const button = el("button", { type: "submit", class: "text-button" }, ["Send"]);
  form.append(input, button);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const message = input.value.trim();
    if (!message) return;
    error.textContent = "";
    button.disabled = true;
    input.disabled = true;
    try {
      const result = await api(`/api/jobs/${row}/chat`, {
        method: "POST",
        body: JSON.stringify({ message }),
      });
      if (token !== state.detailToken) return;
      input.value = "";
      paintChat(log, result.messages || []);
      if ((result.updated || []).length) await refreshChatDocuments(row);
    } catch (err) {
      if (token !== state.detailToken) return;
      error.textContent = err.message;
    } finally {
      if (token !== state.detailToken) return;
      button.disabled = false;
      input.disabled = false;
      input.focus();
    }
  });
  card.append(form);
}

function paintChat(log, messages) {
  log.replaceChildren();
  if (!messages.length) {
    log.append(el("p", { class: "muted" }, [
      "This chat sees the posting, the resume, the cover letter, and your seed materials. Ask it to change a document, or to answer something else on the application.",
    ]));
    return;
  }
  messages.forEach((item) => {
    log.append(el("div", { class: `chat-bubble ${item.role === "user" ? "user" : "assistant"}` }, [item.content || ""]));
    const updated = item.updated || [];
    if (!updated.length) return;
    const names = updated.map((name) => (name === "cover" ? "cover letter" : name));
    log.append(el("p", { class: "chat-updated" }, [`Updated the ${names.join(" and the ")}.`]));
  });
  log.scrollTop = log.scrollHeight;
}

async function refreshChatDocuments(row) {
  const data = await api(`/api/jobs/${row}`);
  const previewNode = document.getElementById("job-preview");
  if (previewNode && data.preview) {
    const next = preview(data.preview, data.files || {}, row);
    next.id = "job-preview";
    previewNode.replaceWith(next);
  }
  const keywords = document.getElementById("job-keywords");
  if (keywords && data.keywords) {
    const next = keywordCard(data.keywords);
    next.id = "job-keywords";
    keywords.replaceWith(next);
  }
}

function retryButton(job) {
  if (job.section !== "completed") return null;
  if (job.status !== "ready_for_review" && job.status !== "error") return null;
  const button = el("button", { type: "button", class: "text-button retry" }, ["Mark pending and run again later"]);
  button.addEventListener("click", () => {
    button.disabled = true;
    api(`/api/jobs/${job.sheet_row}/retry`, { method: "POST", body: "{}" })
      .then((data) => {
        const next = data.job;
        if (next) {
          state.section = next.section || "queue";
          state.selected = next.sheet_row;
        }
        state.detailStamp = "";
        state.detailReady = false;
        writeHash();
        return refresh();
      })
      .catch((err) => {
        button.disabled = false;
        let note = document.getElementById("action-note");
        if (!note) {
          note = el("p", { id: "action-note", class: "banner error", role: "alert" }, [""]);
          button.parentElement.append(note);
        }
        note.textContent = err.message;
      });
  });
  return button;
}

function actionBar(job) {
  const bar = el("div", { class: "actions" });
  const note = el("p", { id: "action-note", class: "muted" }, [
    job.section === "applied"
      ? "Applied is Yes on this row. Unmark applied returns it to Completed and clears Date Applied. Yes records a booked first interview. No records that the employer replied and declined a first interview. TBD means you do not know yet. Returning it to the queue clears Applied, Success (first interview), the status, the resume and cover letter links, Date Completed, and Date Applied."
      : job.section === "completed"
        ? "Mark applied after you submit it yourself. Return to queue clears the status and the resume and cover letter links."
        : "This job is still in the queue. Mark applied is available after it is completed.",
  ]);
  let mark = null;
  let unmark = null;
  const interviewButtons = [];
  const back = el("button", { type: "button", class: "danger" }, ["Return to queue"]);
  if (job.section === "applied") {
    unmark = el("button", { type: "button", class: "quiet" }, ["Unmark applied"]);
    unmark.addEventListener("click", () => {
      const ok = window.confirm("Unmark this job as applied? It returns to Completed and Date Applied is cleared.");
      if (!ok) return;
      runAction(job.sheet_row, "applied/clear", [unmark, mark, ...interviewButtons, back]);
    });
  }
  if (job.section === "completed" && !job.applied) {
    mark = el("button", { type: "button", class: "text-button" }, ["Mark applied"]);
    mark.addEventListener("click", () => runAction(job.sheet_row, "applied", [mark, ...interviewButtons, back]));
  }
  if (job.section === "applied") {
    const current = interviewMark(job);
    [
      ["yes", "Interview yes", "interview"],
      ["no", "Interview no", "interview/no"],
      ["tbd", "TBD", "interview/clear"],
    ].forEach(([value, label, path]) => {
      const selected = value === current;
      const button = el("button", {
        type: "button",
        class: interviewButtonClass(value, selected),
        "aria-pressed": selected ? "true" : "false",
      }, [label]);
      button.addEventListener("click", () => {
        if (button.getAttribute("aria-pressed") === "true") return;
        runAction(job.sheet_row, path, [unmark, mark, ...interviewButtons, back]);
      });
      interviewButtons.push(button);
    });
  }
  back.addEventListener("click", () => {
    const ok = window.confirm("Return this job to the queue? That clears the status, the resume and cover letter links, Applied, Success (first interview), Date Completed, and Date Applied.");
    if (!ok) return;
    runAction(job.sheet_row, "requeue", [unmark, mark, ...interviewButtons, back]);
  });
  if (mark) bar.append(mark);
  if (unmark) bar.append(unmark);
  interviewButtons.forEach((button) => bar.append(button));
  if (mark || interviewButtons.length) bar.append(el("span", { class: "action-split", "aria-hidden": "true" }));
  bar.append(back, note);
  return bar;
}

function interviewButtonClass(value, selected) {
  if (value === "yes") return selected ? "text-button booked" : "text-button";
  if (value === "no") return selected ? "text-button declined" : "quiet declined";
  return "quiet";
}

function runAction(row, name, buttons) {
  const controls = buttons.filter(Boolean);
  controls.forEach((button) => {
    button.disabled = true;
  });
  api(`/api/jobs/${row}/${name}`, { method: "POST", body: "{}" })
    .then((data) => {
      state.section = data.job.section;
      state.selected = row;
      state.detailStamp = "";
      state.detailReady = false;
      writeHash();
      return refresh();
    })
    .catch((err) => {
      const note = document.getElementById("action-note");
      if (note) note.textContent = err.message;
      controls.forEach((button) => {
        button.disabled = false;
      });
    });
}

function passPill(ok, label) {
  return el("span", { class: ok ? "pass" : "fail" }, [ok ? `${label} passed` : `${label} flagged`]);
}

function fileBar(row, files) {
  const wrap = el("div");
  const bar = el("div", { class: "file-bar" });
  if (files.resume) bar.append(openButton(row, "resume", "Open resume"));
  if (files.cover) bar.append(openButton(row, "cover", "Open cover letter"));
  if (files.qa) bar.append(openButton(row, "qa", "Open QA notes"));
  if (files.folder) bar.append(openButton(row, "folder", "Open folder"));
  wrap.append(bar);
  wrap.append(el("p", { id: "open-note", class: "muted" }, [displayPath(files.folder)]));
  return wrap;
}

function openButton(row, which, label) {
  const button = el("button", { type: "button", class: "text-button" }, [label]);
  button.addEventListener("click", () => {
    openWhich(row, which).catch((err) => {
      const note = document.getElementById("open-note");
      if (note) note.textContent = err.message;
    });
  });
  return button;
}

async function openWhich(row, which) {
  const result = await api(`/api/jobs/${row}/open/${which}`, { method: "POST", body: "{}" });
  const note = document.getElementById("open-note");
  if (result.opened) {
    if (note) note.textContent = "Opened on this Mac.";
    return;
  }
  if (result.url) {
    const href = safeHttp(result.url);
    if (href) window.open(href, "_blank", "noopener,noreferrer");
    return;
  }
  if (result.download && result.download.startsWith("/api/jobs/")) {
    window.location.assign(result.download);
    return;
  }
  if (result.path && note) note.textContent = result.path;
}

function pipeline(stages) {
  const list = el("ol", { class: "pipeline" });
  stages.forEach((stage) => list.append(el("li", { class: stage.state }, [stage.label])));
  return list;
}

function fitCard(fit) {
  const card = el("section", { class: "card" });
  card.append(el("h2", {}, ["Fit"]));
  const parts = [
    ["overlap", fit.overlap.length, "Overlap"],
    ["gaps", fit.gaps.length, "Gaps"],
    ["omitted", fit.omitted.length, "Left out"],
  ];
  const total = parts.reduce((sum, part) => sum + part[1], 0);
  if (total) {
    const bar = el("div", {
      class: "meter",
      role: "img",
      "aria-label": parts.map((part) => `${part[2]} ${part[1]}`).join(", "),
    });
    parts.forEach(([kind, count]) => {
      if (!count) return;
      const seg = el("span", { class: `seg ${kind}` });
      seg.style.flex = String(count);
      bar.append(seg);
    });
    card.append(bar);
  }
  const grid = el("div", { class: "fit-grid" });
  grid.append(fitColumn("Must-have", fit.must_have, "must", fit.nice_to_have));
  grid.append(fitColumn("Overlap with seeds", fit.overlap, "overlap"));
  grid.append(fitColumn("Gaps, do not fabricate", fit.gaps, "gaps"));
  grid.append(fitColumn("Left out on purpose", fit.omitted, "omitted"));
  card.append(grid);
  if (fit.summary) card.append(el("p", { class: "summary" }, [fit.summary]));
  return card;
}

function fitColumn(title, items, kind, extra) {
  const column = el("div", { class: `fit-col ${kind}` });
  column.append(el("h3", {}, [title]));
  column.append(el("p", { class: "count" }, [String(items.length)]));
  column.append(itemList(items));
  if (extra && extra.length) {
    column.append(el("h3", {}, ["Nice to have"]));
    column.append(itemList(extra));
  }
  return column;
}

function itemList(items) {
  if (!items.length) return el("p", { class: "muted" }, ["None"]);
  const list = el("ul");
  items.forEach((item) => {
    const text = typeof item === "string" ? item : item.text;
    const li = el("li", {}, [text]);
    if (item && item.source) {
      li.append(el("span", { class: "source" }, [item.source === "cover" ? " Cover letter" : " Resume"]));
    }
    list.append(li);
  });
  return list;
}

function keywordCard(keywords) {
  const card = el("section", { class: "card" });
  card.append(el("h2", {}, ["ATS keywords"]));
  if (!keywords || !keywords.total) {
    card.append(el("p", { class: "muted" }, ["No ATS keywords were saved for this row."]));
    return card;
  }
  card.append(el("p", { class: "keyword-score" }, [`${keywords.covered} of ${keywords.total} appear in the resume`]));
  const bar = el("div", {
    class: "meter",
    role: "img",
    "aria-label": `${keywords.covered} of ${keywords.total} keywords appear in the resume`,
  });
  if (keywords.covered) {
    const hit = el("span", { class: "seg covered" });
    hit.style.flex = String(keywords.covered);
    bar.append(hit);
  }
  const missingCount = keywords.total - keywords.covered;
  if (missingCount) {
    const miss = el("span", { class: "seg missing" });
    miss.style.flex = String(missingCount);
    bar.append(miss);
  }
  card.append(bar);
  const groups = el("div", { class: "keyword-groups" });
  groups.append(keywordGroup("Missing from the resume", keywords.items.filter((item) => !item.covered), "missing"));
  groups.append(keywordGroup("In the resume", keywords.items.filter((item) => item.covered), "covered"));
  card.append(groups);
  return card;
}

function keywordGroup(title, items, kind) {
  const block = el("div");
  block.append(el("h3", {}, [title]));
  if (!items.length) {
    block.append(el("p", { class: "muted" }, ["None"]));
    return block;
  }
  const list = el("ul", { class: `keyword-list ${kind}` });
  items.forEach((item) => list.append(el("li", {}, [item.keyword])));
  block.append(list);
  return block;
}

function preview(data, files, row) {
  const wrap = el("section", { class: "proof" });
  const pages = el("div", { class: "pages" });
  pages.append(pageBlock("Resume", data.resume_blocks, data.resume_text));
  pages.append(pageBlock("Cover letter", data.cover_blocks, data.cover_text));
  const qa = el("aside", { class: "qa-card card" });
  qa.append(el("h2", {}, ["QA notes"]));
  if (files.qa) qa.append(openButton(row, "qa", "Open QA file"));
  qa.append(el("pre", { class: "qa" }, [data.qa_notes || "No QA notes were saved."]));
  wrap.append(pages, qa);
  return wrap;
}

function pageBlock(title, blocks, fallback) {
  const page = el("article", { class: "page" });
  page.append(el("h3", {}, [title]));
  const items = blocks || [];
  if (!items.length) {
    const text = (fallback || "").trim();
    if (!text) {
      page.append(el("p", { class: "muted" }, ["No preview was saved."]));
      return page;
    }
    text.split(/\n{2,}/).forEach((paragraph) => page.append(el("p", { class: "block-paragraph" }, [paragraph])));
    return page;
  }
  items.forEach((block) => {
    if (block.kind === "spacer") {
      page.append(el("div", { class: "block-spacer" }));
      return;
    }
    if (!block.text) return;
    const kind = {
      name: "block-name",
      contact: "block-contact",
      target_title: "block-job",
      section: "block-section",
      job_header: "block-job",
      meta: "block-meta",
      paragraph: "block-paragraph",
      bullet: "block-bullet",
    }[block.kind] || "block-paragraph";
    page.append(el("p", { class: kind }, [block.text]));
  });
  return page;
}

function displayPath(url) {
  if (!url) return "";
  if (url.startsWith("file:")) {
    try {
      return decodeURIComponent(new URL(url).pathname);
    } catch (err) {
      return url;
    }
  }
  return url;
}

function safeHttp(url) {
  try {
    const parsed = new URL(url);
    if (parsed.protocol === "https:" || parsed.protocol === "http:") return parsed.href;
  } catch (err) {
    return "";
  }
  return "";
}

function stepDateParts(job) {
  const parts = [];
  const added = localTime(job.date_added);
  const completed = localTime(job.date_completed || (job.section === "queue" ? "" : job.processed_at));
  const applied = localTime(job.date_applied);
  if (added) parts.push(`Added ${added}`);
  if (completed) parts.push(`Completed ${completed}`);
  if (applied) parts.push(`Applied ${applied}`);
  return parts;
}

function localDate(value) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  try {
    return new Intl.DateTimeFormat(undefined, { dateStyle: "medium" }).format(date);
  } catch (err) {
    return value;
  }
}

function localTime(value) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  try {
    const when = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" }).format(date);
    const zone = new Intl.DateTimeFormat(undefined, { timeZoneName: "short" })
      .formatToParts(date)
      .find((part) => part.type === "timeZoneName");
    return zone && zone.value ? `${when} ${zone.value}` : when;
  } catch (err) {
    return value;
  }
}

async function api(path, options) {
  const opts = options || {};
  opts.headers = Object.assign({ Accept: "application/json" }, opts.headers || {});
  if (opts.body) opts.headers["Content-Type"] = "application/json";
  const response = await fetch(path, opts);
  const type = response.headers.get("content-type") || "";
  const data = type.includes("json") ? await response.json() : null;
  if (!response.ok) {
    const error = new Error((data && data.error) || `Request failed (${response.status})`);
    error.payload = data;
    throw error;
  }
  return data;
}

function el(tag, attrs, children) {
  const node = document.createElement(tag);
  Object.entries(attrs || {}).forEach(([key, value]) => {
    if (key === "class") node.className = value;
    else if (value != null) node.setAttribute(key, String(value));
  });
  (children || []).forEach((child) => {
    node.append(child instanceof Node ? child : document.createTextNode(child == null ? "" : String(child)));
  });
  return node;
}
