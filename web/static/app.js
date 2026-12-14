"use strict";

// ---------------------------------------------------------------------------
// State + API helper
// ---------------------------------------------------------------------------
const TOKEN_KEY = "lender_token";
const state = { user: null, apps: [], pollTimer: null, options: null };

const $ = (sel) => document.querySelector(sel);

async function api(path, { method = "GET", body } = {}) {
  const headers = { "Content-Type": "application/json" };
  const token = localStorage.getItem(TOKEN_KEY);
  if (token) headers.Authorization = `Bearer ${token}`;
  const res = await fetch(path, { method, headers, body: body ? JSON.stringify(body) : undefined });
  if (res.status === 401 && token) { logout(); throw new Error("Your session has expired. Please sign in again."); }
  const data = res.status === 204 ? null : await res.json().catch(() => null);
  if (!res.ok) throw new Error(errorMessage(data) || `Request failed (${res.status})`);
  return data;
}

function errorMessage(data) {
  if (!data) return "";
  if (typeof data.detail === "string") return data.detail;
  if (Array.isArray(data.detail)) {   // FastAPI validation errors
    return data.detail.map((e) => {
      const field = (e.loc || []).slice(1).join(".").replace(/_/g, " ");
      return `${field ? field + ": " : ""}${e.msg.replace(/^Value error, /, "")}`;
    }).join("\n");
  }
  return "";
}

// ---------------------------------------------------------------------------
// Formatting
// ---------------------------------------------------------------------------
const money = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 });
const money2 = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
const dateFmt = new Intl.DateTimeFormat("en-US", { dateStyle: "medium", timeStyle: "short" });
const dayFmt = new Intl.DateTimeFormat("en-US", { dateStyle: "medium" });
const timeFmt = new Intl.DateTimeFormat("en-US", { timeStyle: "short" });

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") node.className = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v);
  }
  for (const c of children.flat()) if (c != null) node.append(c instanceof Node ? c : document.createTextNode(String(c)));
  return node;
}

// Applicants only see Approved/Denied once an admin has made the decision.
const STATUS = {
  SUBMITTED:       { label: "Submitted",     cls: "badge-blue",  busy: true },
  PROCESSING:      { label: "In review",     cls: "badge-blue",  busy: true, adminLabel: "AI underwriting" },
  AWAITING_REVIEW: { label: "In review",     cls: "badge-amber", adminLabel: "Awaiting review", needsReview: true },
  MANUAL_REVIEW:   { label: "Manual review", cls: "badge-amber", needsReview: true },
  ERROR:           { label: "Delayed",       cls: "badge-red",   adminLabel: "Error" },
  APPROVED:        { label: "Approved",      cls: "badge-green", final: true },
  DENIED:          { label: "Denied",        cls: "badge-red",   final: true },
};

function statusBadge(status, isAdmin) {
  const s = STATUS[status] || { label: status, cls: "" };
  return el("span", { class: `badge ${s.cls}` }, s.busy ? el("span", { class: "spinner" }) : null,
            (isAdmin && s.adminLabel) || s.label);
}

function decisionBadge(decision, emptyText = "—") {
  if (decision === "APPROVED") return el("span", { class: "badge badge-green" }, "APPROVED");
  if (decision === "DENIED") return el("span", { class: "badge badge-red" }, "DENIED");
  return el("span", { class: "muted" }, emptyText);
}

function reasonsCell(a) {
  if (!a.reasons.length) {
    return el("td", { class: "reasons muted" }, STATUS[a.status]?.final ? "—" : "Shown once a decision is made");
  }
  const [first, ...rest] = a.reasons;
  return el("td", { class: "reasons" }, first,
    rest.length ? el("details", {}, el("summary", {}, `${rest.length} more`), el("ul", {}, rest.map((r) => el("li", {}, r)))) : null);
}

function toast(msg) {
  const t = $("#toast");
  t.textContent = msg; t.hidden = false;
  clearTimeout(toast._t); toast._t = setTimeout(() => (t.hidden = true), 3500);
}

// ---------------------------------------------------------------------------
// Auth views
// ---------------------------------------------------------------------------
function showAuth() {
  stopPolling();
  $("#app-view").hidden = true;
  $("#auth-view").hidden = false;
}

function switchTab(name) {
  document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === name));
  $("#login-form").hidden = name !== "login";
  $("#register-form").hidden = name !== "register";
}

async function handleAuthSubmit(e, path) {
  e.preventDefault();
  const form = e.currentTarget, errBox = form.querySelector(".form-error"), btn = form.querySelector("button[type=submit]");
  errBox.textContent = "";
  btn.disabled = true;
  try {
    const { access_token, user } = await api(path, { method: "POST", body: Object.fromEntries(new FormData(form)) });
    localStorage.setItem(TOKEN_KEY, access_token);
    form.reset();
    await enterApp(user);
  } catch (err) {
    errBox.textContent = err.message;
  } finally {
    btn.disabled = false;
  }
}

function logout() {
  localStorage.removeItem(TOKEN_KEY);
  state.user = null; state.apps = [];
  showAuth();
}

// ---------------------------------------------------------------------------
// Dashboard
// ---------------------------------------------------------------------------
async function enterApp(user) {
  state.user = user;
  const isAdmin = user.role === "admin";
  $("#auth-view").hidden = true;
  $("#app-view").hidden = false;
  $("#nav-name").textContent = user.full_name;
  const role = $("#nav-role");
  role.textContent = isAdmin ? "Admin" : "Applicant";
  role.className = `badge ${isAdmin ? "badge-admin" : ""}`;
  $("#nav-title").textContent = isAdmin ? "Underwriting dashboard" : "My dashboard";
  $("#page-title").textContent = isAdmin ? "All applications" : "My applications";
  $("#page-sub").textContent = isAdmin
    ? "Every application across all applicants, with the underwriting decision."
    : "Track your loan applications. We'll update the status as underwriting progresses.";
  $("#new-app-btn").hidden = isAdmin;
  $("#admin-filters").hidden = !isAdmin;
  await refresh();
}

async function refresh() {
  try {
    state.apps = await api(state.user.role === "admin" ? "/api/admin/applications" : "/api/applications");
  } catch (err) {
    toast(err.message);
    return;
  }
  render();
  // Keep polling while any application is still being underwritten.
  stopPolling();
  if (state.apps.some((a) => STATUS[a.status]?.busy)) state.pollTimer = setTimeout(refresh, 4000);
}

function stopPolling() { clearTimeout(state.pollTimer); state.pollTimer = null; }

function render() {
  const isAdmin = state.user.role === "admin";
  renderStats(isAdmin);
  renderTable(isAdmin);
}

function stat(label, value) {
  return el("div", { class: "stat" }, el("div", { class: "stat-label" }, label), el("div", { class: "stat-value" }, value));
}

function renderStats(isAdmin) {
  const a = state.apps;
  const count = (fn) => a.filter(fn).length;
  const tiles = isAdmin
    ? [
        stat("Total applications", a.length),
        stat("Needs review", count((x) => STATUS[x.status]?.needsReview)),
        stat("Approved", count((x) => x.decision === "APPROVED")),
        stat("Denied", count((x) => x.decision === "DENIED")),
        stat("Total requested", money.format(a.reduce((s, x) => s + x.loan_amount, 0))),
      ]
    : [
        stat("Applications", a.length),
        stat("In progress", count((x) => !STATUS[x.status]?.final)),
        stat("Approved", count((x) => x.status === "APPROVED")),
        stat("Denied", count((x) => x.status === "DENIED")),
        stat("Total requested", money.format(a.reduce((s, x) => s + x.loan_amount, 0))),
      ];
  $("#stats").replaceChildren(...tiles);
}

function filteredApps() {
  const q = $("#search").value.trim().toLowerCase();
  const d = $("#decision-filter").value;
  return state.apps.filter((a) => {
    if (q && ![a.full_name, a.email, a.id].some((v) => v.toLowerCase().includes(q))) return false;
    if (d === "NONE") return !!STATUS[a.status]?.needsReview;
    if (d) return a.decision === d;
    return true;
  });
}

function renderTable(isAdmin) {
  const cols = [
    ...(isAdmin ? [["Applicant"]] : []),
    ["Application"], ["SSN"], ["Credit score", "num"], ["Amount requested", "num"],
    ["Submitted"], ["Status"],
    ...(isAdmin ? [["AI recommendation"], ["Decision"], [""]] : [["Reasons"]]),
  ];
  $("#table-head").replaceChildren(el("tr", {}, cols.map(([c, cls]) => el("th", cls ? { class: cls } : {}, c))));

  const rows = isAdmin ? filteredApps() : state.apps;
  $("#table-body").replaceChildren(...rows.map((a) => el("tr", isAdmin ? {
      class: "clickable", tabindex: "0", title: "Open case file",
      onclick: (e) => { if (!e.target.closest("button")) openReview(a.id); },
      onkeydown: (e) => { if (e.key === "Enter" && e.target === e.currentTarget) openReview(a.id); },
    } : {},
    isAdmin ? el("td", {}, a.full_name, el("span", { class: "sub" }, a.email)) : null,
    el("td", { class: "mono" }, a.id, el("span", { class: "sub" }, `${a.term_months} mo · ${a.purpose}`)),
    el("td", { class: "mono" }, `•••-••-${a.ssn_last4}`),
    el("td", { class: "num" }, a.credit_score ?? el("span", { class: "muted", title: "Available once the credit check completes" }, "—")),
    el("td", { class: "num" }, money.format(a.loan_amount)),
    el("td", {}, dayFmt.format(new Date(a.submitted_at)), el("span", { class: "sub" }, timeFmt.format(new Date(a.submitted_at)))),
    el("td", {}, statusBadge(a.status, isAdmin),
       isAdmin && a.status === "ERROR"
         ? [" ", el("button", { class: "btn btn-ghost btn-sm", title: a.error || "", onclick: () => retry(a.id) }, "Retry")]
         : null),
    ...(isAdmin
      ? [el("td", {}, decisionBadge(a.ai_decision, a.status === "MANUAL_REVIEW" ? "Flagged" : "—")),
         el("td", {}, decisionBadge(a.decision, STATUS[a.status]?.needsReview ? "Pending" : "—")),
         el("td", {}, el("button", { class: "btn btn-ghost btn-sm", onclick: () => openReview(a.id) },
                         STATUS[a.status]?.needsReview ? "Review" : "Open"))]
      : [reasonsCell(a)]),
  )));

  const empty = $("#empty");
  empty.hidden = rows.length > 0;
  empty.textContent = state.apps.length === 0
    ? (isAdmin ? "No applications have been submitted yet." : "You haven't applied for a loan yet. Click “+ New application” to start.")
    : "No applications match your filters.";
}

async function retry(id) {
  try {
    await api(`/api/admin/applications/${encodeURIComponent(id)}/retry`, { method: "POST" });
    toast(`Underwriting restarted for ${id}`);
    await refresh();
  } catch (err) { toast(err.message); }
}

// ---------------------------------------------------------------------------
// Admin: case file review + decision
// ---------------------------------------------------------------------------
const pct = (x) => (x == null ? "—" : `${(x * 100).toFixed(1)}%`);
const fmtMoney = (x) => (x == null ? "—" : money.format(x));
const humanize = (k) => k.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase());

function kv(pairs) {
  return el("dl", { class: "kv" }, pairs.map(([k, v]) =>
    el("div", {}, el("dt", {}, k), el("dd", {}, v == null || v === "" ? "—" : v))));
}

function section(title, ...children) {
  return el("section", { class: "review-section" }, el("h3", {}, title), ...children);
}

function list(items) {
  return items?.length ? el("ul", {}, items.map((i) => el("li", {}, i))) : el("p", { class: "muted" }, "None");
}

function renderReport(value) {
  if (value == null || typeof value !== "object") return el("p", {}, String(value ?? "—"));
  const simple = Object.entries(value).filter(([, v]) => v == null || typeof v !== "object");
  const nested = Object.entries(value).filter(([, v]) => v != null && typeof v === "object");
  return el("div", {},
    simple.length ? kv(simple.map(([k, v]) => [humanize(k), typeof v === "number" && v < 1 && /ratio|dti|utilization|apr/i.test(k) ? pct(v) : String(v)])) : null,
    nested.map(([k, v]) => Array.isArray(v) && v.every((x) => typeof x === "string")
      ? el("div", {}, el("p", {}, el("strong", {}, humanize(k))), list(v))
      : el("div", {}, el("p", {}, el("strong", {}, humanize(k))), el("pre", { class: "json" }, JSON.stringify(v, null, 2)))));
}

const review = { file: null, touched: false };

async function openReview(id) {
  let file;
  try { file = await api(`/api/admin/applications/${encodeURIComponent(id)}`); }
  catch (err) { return toast(err.message); }
  review.file = file;
  const a = file.application, app = file.applicant, person = app.applicant, c = file.case;
  const rec = c?.decision;

  $("#review-title").textContent = `Case file ${a.id}`;
  $("#review-sub").replaceChildren(`${a.full_name} · ${a.email} · `, statusBadge(a.status, true));

  const body = [
    section("Loan request", kv([
      ["Amount requested", money.format(a.loan_amount)], ["Term", `${a.term_months} months`],
      ["Purpose", a.purpose], ["Submitted", dateFmt.format(new Date(a.submitted_at))],
      ["Credit score", a.credit_score ?? "Not shown (identity not verified)"],
    ])),
    section("Applicant", kv([
      ["Name", `${person.first_name} ${person.last_name}`], ["Date of birth", person.date_of_birth],
      ["SSN", person.ssn], ["Address", person.address],
      ["Employer", app.employment?.employer], ["Years employed", app.employment?.years_employed],
      ["Gross monthly income", fmtMoney(app.gross_monthly_income)],
      ["Declared monthly debts", fmtMoney(app.other_monthly_debt_payments_declared)],
    ])),
  ];

  if (a.status === "ERROR") {
    body.push(el("div", { class: "callout callout-red" }, `Underwriting failed: ${a.error || "unknown error"}. Use Retry in the table to run it again.`));
  }
  if (c?.manual_review_ticket) {
    const t = c.manual_review_ticket, fraud = c.agent_reports?.fraud;
    body.push(section("Flagged for manual review",
      el("div", { class: "callout callout-amber" },
        `Ticket ${t.ticket_id} · priority ${t.priority} · ${t.reason}`),
      fraud ? kv([["Fraud risk score", fraud.fraud_risk_score], ["Fraud suspected", fraud.fraud_suspected ? "Yes" : "No"]]) : null,
      fraud ? el("div", {}, el("p", {}, el("strong", {}, "Signals")), list(fraud.signals)) : null,
      fraud?.explanation ? el("p", {}, fraud.explanation) : null));
  }
  if (rec) {
    body.push(section("AI recommendation",
      el("p", {}, decisionBadge(rec.decision)),
      kv([["Approved amount", fmtMoney(rec.approved_amount)], ["Term", rec.term_months ? `${rec.term_months} months` : "—"],
          ["APR", pct(rec.apr)], ["Monthly payment", rec.monthly_payment == null ? "—" : money2.format(rec.monthly_payment)]]),
      el("p", {}, rec.underwriter_summary),
      el("p", {}, el("strong", {}, rec.decision === "DENIED" ? "Reasons for denial" : "Key strengths")), list(rec.principal_reasons),
      rec.conditions?.length ? [el("p", {}, el("strong", {}, "Conditions")), list(rec.conditions)] : null));
  }
  if (c?.agent_reports && Object.keys(c.agent_reports).length) {
    body.push(section("Agent reports", Object.entries(c.agent_reports).map(([k, v]) =>
      el("details", { class: "report" }, el("summary", {}, `${humanize(k)} agent`), renderReport(v)))));
  }
  if (c?.audit_log?.length) {
    body.push(section("Audit log", el("details", { class: "report" }, el("summary", {}, `${c.audit_log.length} events`),
      el("table", { class: "audit" }, el("tbody", {}, c.audit_log.map((e) =>
        el("tr", {}, el("td", { class: "mono" }, e.ts), el("td", {}, e.actor), el("td", {}, e.event))))))));
  }
  if (!c && a.status !== "ERROR") body.push(el("p", { class: "muted" }, "The AI pipeline hasn't produced a case file yet."));
  $("#review-body").replaceChildren(...body);

  // Decision form
  const form = $("#decision-form");
  const busy = STATUS[a.status]?.busy;
  form.querySelector(".form-error").textContent = "";
  form.querySelectorAll("input, textarea, button[type=submit]").forEach((x) => (x.disabled = busy));
  $("#decision-meta").textContent = busy ? "Available once AI underwriting finishes."
    : a.decision ? `Decided ${a.decision.toLowerCase()} by ${a.reviewed_by || "an admin"} on ${dateFmt.format(new Date(a.reviewed_at))}. You can change it; the applicant will see the update.`
    : "Not decided yet. The applicant will see the decision and your reasons.";
  form.elements.decision.value = a.decision || rec?.decision || "";
  review.touched = false;
  form.elements.reasons.oninput = () => (review.touched = true);
  if (a.decision) form.elements.reasons.value = a.reasons.join("\n");
  else prefillReasons();
  form.querySelector("button[type=submit]").textContent = a.decision ? "Update decision" : "Save decision";

  $("#review-dialog").showModal();
  $("#review-dialog").scrollTop = 0;
}

// Suggest reasons from the AI's analysis until the admin starts typing their own.
function prefillReasons() {
  const form = $("#decision-form"), a = review.file.application, rec = review.file.case?.decision;
  if (review.touched) return;
  const choice = form.elements.decision.value;
  if (a.decision === choice) form.elements.reasons.value = a.reasons.join("\n");
  else if (rec && rec.decision === choice) form.elements.reasons.value = rec.principal_reasons.join("\n");
  else if (choice === "DENIED" && a.status === "MANUAL_REVIEW") form.elements.reasons.value = "We could not verify your identity against your credit bureau file.";
  else form.elements.reasons.value = "";
}

async function submitDecision(e) {
  e.preventDefault();
  const form = e.currentTarget, errBox = form.querySelector(".form-error"), btn = form.querySelector("button[type=submit]");
  const decision = form.elements.decision.value;
  const reasons = form.elements.reasons.value.split("\n").map((r) => r.trim()).filter(Boolean);
  errBox.textContent = "";
  if (!decision) return (errBox.textContent = "Choose Approve or Deny.");
  if (!reasons.length) return (errBox.textContent = "Give at least one reason. The applicant will see it.");
  const a = review.file.application, rec = review.file.case?.decision;
  if (rec && rec.decision !== decision && !confirm(`The AI recommended ${rec.decision}. Save ${decision} anyway?`)) return;
  btn.disabled = true;
  try {
    await api(`/api/admin/applications/${encodeURIComponent(a.id)}/decision`, { method: "PUT", body: { decision, reasons } });
    $("#review-dialog").close();
    toast(`${a.id} ${decision === "APPROVED" ? "approved" : "denied"}. The applicant can now see the decision.`);
    await refresh();
  } catch (err) {
    errBox.textContent = err.message;
  } finally {
    btn.disabled = false;
  }
}

// ---------------------------------------------------------------------------
// New application
// ---------------------------------------------------------------------------
async function openApplicationDialog() {
  if (!state.options) state.options = await api("/api/loan-options");
  const form = $("#app-form");
  const amount = form.elements.loan_amount, term = form.elements.term_months;
  amount.min = state.options.min_amount; amount.max = state.options.max_amount;
  amount.placeholder = `${money.format(state.options.min_amount)} – ${money.format(state.options.max_amount)}`;
  if (!term.options.length) {
    term.replaceChildren(...state.options.terms_months.map((m) => el("option", { value: m }, `${m} months`)));
    term.value = state.options.terms_months.includes(36) ? 36 : state.options.terms_months[0];
  }
  form.querySelector(".form-error").textContent = "";
  $("#app-dialog").showModal();
}

async function submitApplication(e) {
  e.preventDefault();
  const form = e.currentTarget, errBox = form.querySelector(".form-error"), btn = form.querySelector("button[type=submit]");
  errBox.textContent = "";
  const body = Object.fromEntries(new FormData(form));
  for (const k of ["loan_amount", "years_employed", "gross_monthly_income", "other_monthly_debt_payments"]) body[k] = Number(body[k]);
  body.term_months = Number(body.term_months);
  btn.disabled = true;
  try {
    const created = await api("/api/applications", { method: "POST", body });
    form.reset();
    $("#app-dialog").close();
    toast(`Application ${created.id} submitted. Underwriting has started.`);
    await refresh();
  } catch (err) {
    errBox.textContent = err.message;
  } finally {
    btn.disabled = false;
  }
}

// ---------------------------------------------------------------------------
// Wire up
// ---------------------------------------------------------------------------
document.querySelectorAll(".tab").forEach((t) => t.addEventListener("click", () => switchTab(t.dataset.tab)));
$("#login-form").addEventListener("submit", (e) => handleAuthSubmit(e, "/api/auth/login"));
$("#register-form").addEventListener("submit", (e) => handleAuthSubmit(e, "/api/auth/register"));
$("#logout").addEventListener("click", logout);
$("#new-app-btn").addEventListener("click", () => openApplicationDialog().catch((err) => toast(err.message)));
$("#app-form").addEventListener("submit", submitApplication);
document.querySelectorAll("[data-close]").forEach((b) => b.addEventListener("click", () => b.closest("dialog").close()));
$("#decision-form").addEventListener("submit", submitDecision);
$("#decision-form").addEventListener("change", (e) => { if (e.target.name === "decision") prefillReasons(); });
$("#search").addEventListener("input", () => renderTable(true));
$("#decision-filter").addEventListener("change", () => renderTable(true));

(async function init() {
  if (!localStorage.getItem(TOKEN_KEY)) return showAuth();
  try {
    await enterApp(await api("/api/auth/me"));
  } catch {
    logout();
  }
})();
