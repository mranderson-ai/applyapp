"use strict";

const STATUS_LABEL = {
  pending: "Pending",
  processing: "Running",
  ready_for_review: "Ready",
  error: "Error",
};

const state = {
  jobs: [],
  selected: null,
  detailToken: 0,
  detailStamp: "",
  detailRow: null,
};

document.getElementById("add-form").addEventListener("submit", onAdd);
document.getElementById("run-form").addEventListener("submit", onRun);
window.addEventListener("hashchange", () => {
  const row = rowFromHash();
  if (row && row !== state.selected) selectRow(row);
});

refresh();

function rowFromHash() {
  const match = /^#(\d+)$/.exec(location.hash);
  return match ? Number(match[1]) : null;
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

let timer = 0;

function schedule(ms) {
  clearTimeout(timer);
  timer = setTimeout(refresh, ms);
}

async function refresh() {
  try {
    const data = await api("/api/queue");
    state.jobs = data.jobs || [];
    renderChrome(data);
    renderQueue();
    const hashed = rowFromHash();
    if (!state.selected && hashed && state.jobs.some((job) => job.sheet_row === hashed)) {
      selectRow(hashed);
    }
    const selected = state.jobs.find((job) => job.sheet_row === state.selected);
    if (state.selected && !selected) {
      state.selected = null;
      state.detailStamp = "";
      renderEmpty();
    } else if (selected && stamp(selected) !== state.detailStamp) {
      loadDetail(selected.sheet_row);
    }
    schedule(data.running ? 1500 : 5000);
  } catch (err) {
    document.getElementById("run-status").textContent = err.message;
    schedule(5000);
  }
}

function stamp(job) {
  return [job.status, job.processed_at, job.error, job.has_record, job.resume_doc_url].join("|");
}

function renderChrome(data) {
  document.getElementById("context").textContent = `${data.queue_label}  ·  ${data.store_label}`;
  const status = document.getElementById("run-status");
  if (data.running) {
    status.textContent = "Running pending rows. A row shows its review once it is ready, or if it errors.";
  } else if (data.last_run && data.last_run.message) {
    status.textContent = data.last_run.message;
  } else {
    status.textContent = "Nothing is submitted from this page.";
  }
  const button = document.getElementById("run-button");
  button.disabled = Boolean(data.running) || (data.missing || []).length > 0;
  button.textContent = data.running ? "Running" : "Run pending";
  const missing = document.getElementById("missing");
  missing.replaceChildren();
  if (data.missing && data.missing.length) {
    missing.append(el("p", {}, ["Run is waiting on:"]));
    const list = el("ul");
    data.missing.forEach((item) => list.append(el("li", {}, [item])));
    missing.append(list);
  }
}

function renderQueue() {
  const counts = { pending: 0, processing: 0, ready_for_review: 0, error: 0 };
  state.jobs.forEach((job) => {
    if (counts[job.status] !== undefined) counts[job.status] += 1;
  });
  const box = document.getElementById("counts");
  box.replaceChildren();
  const total = Object.values(counts).reduce((sum, count) => sum + count, 0);
  if (total) {
    const meter = el("div", {
      class: "meter",
      role: "img",
      "aria-label": `${counts.pending} pending, ${counts.processing} running, ${counts.ready_for_review} ready, ${counts.error} error`,
    });
    Object.keys(counts).forEach((key) => {
      if (!counts[key]) return;
      const seg = el("span", { class: `seg ${key}` });
      seg.style.flex = String(counts[key]);
      meter.append(seg);
    });
    const legend = el("ul", { class: "legend" });
    [
      ["pending", "Pending"],
      ["processing", "Running"],
      ["ready_for_review", "Ready"],
      ["error", "Error"],
    ].forEach(([key, label]) => {
      if (!counts[key]) return;
      const item = el("li", {}, [`${counts[key]} ${label}`]);
      const dot = el("i", { class: `seg ${key}` });
      item.prepend(dot);
      legend.append(item);
    });
    box.append(meter, legend);
  }
  const queue = document.getElementById("queue");
  queue.replaceChildren();
  if (!state.jobs.length) {
    queue.append(el("p", { class: "muted" }, ["No jobs yet. Paste a public posting URL."]));
    return;
  }
  state.jobs.forEach((job) => {
    const button = el("button", { type: "button", class: "queue-item", "data-row": String(job.sheet_row) });
    if (job.sheet_row === state.selected) {
      button.classList.add("is-selected");
      button.setAttribute("aria-current", "true");
    }
    button.append(
      el("span", { class: `pill ${job.status}` }, [STATUS_LABEL[job.status] || job.status]),
      el("strong", {}, [jobTitle(job)]),
      el("small", {}, [job.job_url]),
    );
    button.addEventListener("click", () => selectRow(job.sheet_row));
    queue.append(button);
  });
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

function selectRow(sheetRow) {
  state.selected = sheetRow;
  const next = `#${sheetRow}`;
  if (location.hash !== next) location.hash = next;
  renderQueue();
  loadDetail(sheetRow);
}

function renderEmpty() {
  document.getElementById("detail").replaceChildren(
    el("p", { class: "empty" }, [
      "Select a row. The fit map, keyword coverage, and preview appear when it is ready for review or the run has errored.",
    ]),
  );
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
  main.replaceChildren(el("p", { class: "muted" }, ["Loading"]));
  api(`/api/jobs/${sheetRow}`)
    .then((data) => {
      if (token !== state.detailToken) return;
      state.detailReady = true;
      renderDetail(data);
    })
    .catch((err) => {
      if (token !== state.detailToken) return;
      state.detailStamp = "";
      main.replaceChildren(el("p", { class: "banner error", role: "alert" }, [err.message]));
    });
}

function renderDetail(data) {
  const main = document.getElementById("detail");
  main.replaceChildren();
  const job = data.job;
  const company = data.company || job.company;
  const role = data.role || job.role;
  const title = company && role ? `${company} — ${role}` : company || role || hostOf(job.job_url);
  const head = el("header", { class: "detail-head" });
  head.append(el("p", { class: `status ${job.status}` }, [STATUS_LABEL[job.status] || job.status]));
  head.append(el("h2", {}, [title]));
  const meta = el("p", { class: "meta" });
  const href = safeHttp(job.job_url);
  if (href) {
    const link = el("a", { href, target: "_blank", rel: "noopener noreferrer" }, [job.job_url]);
    meta.append(link);
  } else {
    meta.append(document.createTextNode(job.job_url));
  }
  if (data.revision_count) meta.append(document.createTextNode(` · Revision rounds: ${data.revision_count}`));
  const when = localTime(data.processed_at || job.processed_at);
  if (when) meta.append(document.createTextNode(` · ${when}`));
  head.append(meta);
  if (data.passes) {
    const passes = el("div", { class: "passes" });
    passes.append(passPill(data.passes.resume_pass, "Resume"));
    passes.append(passPill(data.passes.cover_letter_pass, "Cover letter"));
    head.append(passes);
  }
  main.append(head);
  if (data.viewable) main.append(fileBar(job.sheet_row, data.files || {}));
  if (data.error) main.append(el("p", { class: "banner error", role: "alert" }, [data.error]));
  if (data.banner) main.append(el("p", { class: "banner", role: "status" }, [data.banner]));
  if (data.note) main.append(el("p", { class: "note" }, [data.note]));
  if (!data.viewable) return;
  if (data.pipeline) main.append(pipeline(data.pipeline));
  if (data.fit) main.append(fitCard(data.fit));
  if (data.keywords) main.append(keywordCard(data.keywords));
  if (data.preview) main.append(preview(data.preview, data.files || {}, job.sheet_row));
  if (data.posting_text) {
    const details = el("details", { class: "card posting" });
    details.append(el("summary", {}, ["Posting"]));
    details.append(el("pre", { class: "posting-text" }, [data.posting_text]));
    main.append(details);
  }
  if (job.status === "ready_for_review" || job.status === "error") {
    const retry = el("button", { type: "button", class: "retry" }, ["Mark pending and run again later"]);
    retry.addEventListener("click", () => {
      api(`/api/jobs/${job.sheet_row}/retry`, { method: "POST", body: "{}" })
        .then(() => refresh())
        .catch((err) => {
          const note = document.getElementById("open-note");
          if (note) note.textContent = err.message;
        });
    });
    main.append(retry);
  }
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
    window.open(result.url, "_blank", "noopener");
    return;
  }
  if (result.download) {
    window.location.href = result.download;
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
      li.append(el("span", { class: "source" }, [item.source === "cover" ? "Cover letter" : "Resume"]));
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

function localTime(value) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short", timeZoneName: "short" });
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
