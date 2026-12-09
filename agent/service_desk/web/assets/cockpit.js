/* Munshi advisor desk. Plain DOM, no framework, no build step.
   Chat text is untrusted (some messages try to give orders to the system), so every piece of text is
   set with textContent, never parsed as HTML. */
"use strict";

const API = "/cockpit";
const ADVISOR_KEY = "munshi.advisor";
const CODE_KEY = "munshi.code"; // sessionStorage: the code spends the AI key, so it is forgotten when the tab closes
const TABS = {
  open: "status=open",
  urgent: "status=open&how_soon=high",
  with_manager: "status=with_manager",
  done: "status=done",
};
const EMPTY = {
  open: "No open chats. New WhatsApp messages show up here.",
  urgent: "No urgent chats right now.",
  with_manager: "Nothing is with the manager.",
  done: "Nothing is marked done yet.",
};
const STATUS_TOAST = { taken: "You took this chat", with_manager: "Marked with manager", done: "Marked done",
                       to_review: "Opened again" };
const WINDOWS = [["morning", "Morning"], ["afternoon", "Afternoon"], ["evening", "Evening"]];

const state = { tab: "open", q: "", selected: null, detail: null, options: null, access: {}, suggestion: null };
const $ = (sel) => document.querySelector(sel);

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else if (k === "value" || k === "checked" || k === "disabled") node[k] = v;
    else node.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) {
    if (c !== null && c !== undefined && c !== false) node.append(c instanceof Node ? c : String(c));
  }
  return node;
}

const timeFormat = new Intl.DateTimeFormat("en-IN", { weekday: "short", day: "numeric", month: "short",
  hour: "numeric", minute: "2-digit", timeZone: "Asia/Kolkata" });
function when(iso) {
  const t = new Date(iso);
  return Number.isNaN(t.getTime()) ? "" : timeFormat.format(t);
}

function toast(text, error = false) {
  const t = $("#toast");
  t.textContent = text;
  t.classList.toggle("error", error);
  t.classList.add("show");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => t.classList.remove("show"), error ? 7000 : 3500);
}

// ---- server ----

async function api(path, { method = "GET", body } = {}) {
  const headers = {};
  const code = sessionStorage.getItem(CODE_KEY);
  if (code) headers.Authorization = `Bearer ${code}`;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  let res;
  try {
    res = await fetch(API + path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  } catch {
    throw new Error("No connection to the server. Check the internet and try again.");
  }
  const data = await res.json().catch(() => ({}));
  if (res.ok) return data;
  if (res.status === 404) throw new Error("This chat was not found. The server may have restarted; reload the page.");
  if (typeof data.error === "string") throw new Error(data.error);
  if (res.status === 422) throw new Error("Something in the form is missing or too long.");
  throw new Error(`The server could not do that (error ${res.status}). Try again.`);
}

function advisor() {
  return localStorage.getItem(ADVISOR_KEY) || "";
}

function askName() {
  const dialog = $("#who-dialog");
  $("#who-input").value = advisor();
  dialog.returnValue = "";
  dialog.showModal();
  return new Promise((resolve) => dialog.addEventListener("close", () => {
    const name = $("#who-input").value.trim();
    if (dialog.returnValue === "save" && name) {
      localStorage.setItem(ADVISOR_KEY, name);
      showName();
      resolve(name);
    } else resolve(null);
  }, { once: true }));
}

function showName() {
  $("#who-name").textContent = advisor() || "not set";
}

/** Every change carries the advisor's name; ask for it the first time. Returns the updated chat or null. */
async function write(path, body, method = "POST") {
  const name = advisor() || await askName();
  if (!name) {
    toast("Add your name first. It goes on every note and change.", true);
    return null;
  }
  try {
    return await api(path, { method, body: { advisor: name, ...body } });
  } catch (e) {
    toast(e.message, true);
    return null;
  }
}

async function withBusy(button, label, fn) {
  const old = button.textContent;
  button.disabled = true;
  button.textContent = label;
  try {
    return await fn();
  } finally {
    if (button.isConnected) {
      button.disabled = false;
      button.textContent = old;
    }
  }
}

// ---- the list ----

function spaced(reg) { // KA04NW8576 -> KA 04 NW 8576, the way it is painted on the plate
  const m = /^([A-Z]{2})(\d{1,2})([A-Z]{0,3})(\d{1,4})$/.exec(reg);
  return m ? m.slice(1).filter(Boolean).join(" ") : reg;
}

function phone(p) { // +917136943986 -> +91 71369 43986
  const m = /^\+91(\d{5})(\d{5})$/.exec(p || "");
  return m ? `+91 ${m[1]} ${m[2]}` : p;
}

function plate(reg) {
  if (!reg) return el("span", { class: "noplate", text: "Car number not known" });
  return el("span", { class: "plate" }, el("span", { text: spaced(reg) }));
}

function badges(item) {
  return [
    item.review.status === "taken" && `Taken by ${item.review.taken_by}`,
    item.has_reply && "Reply saved",
    item.changed_by_advisor && "Changed",
    item.origin === "live" && "New",
  ].filter(Boolean).join(", ");
}

function row(item) {
  const level = item.attention.level;
  return el("li", {}, el("button", {
    type: "button", class: `row level-${level}`, "data-id": item.id,
    "aria-current": item.id === state.selected ? "true" : null, onclick: () => { location.hash = String(item.id); },
  },
  item.attention.label && el("span", { class: "row-alert", text: item.attention.label }),
  el("span", { class: "row-who" }, plate(item.plate), el("span", { text: item.car_model || "Car not known" })),
  el("span", { class: "row-what" }, el("span", { text: item.topic }),
    el("span", { class: `soon soon-${item.how_soon.level}`, text: item.how_soon.label })),
  item.last_customer_message && el("span", { class: "row-last", text: item.last_customer_message }),
  el("span", { class: "row-foot" }, el("span", { class: "row-next", text: item.next_step }),
    el("span", { class: "badge", text: badges(item) }))));
}

function hint(count) {
  if (state.q) return count ? `${count} found for “${state.q}”.` : "";
  return {
    open: count ? `${count} open chats. The ones that need you first are at the top.` : "",
    urgent: count ? `${count} urgent chats.` : "",
    with_manager: count ? `${count} chats are with the manager.` : "",
    done: count ? `${count} chats done.` : "",
  }[state.tab];
}

async function loadQueue() {
  const q = state.q ? `&q=${encodeURIComponent(state.q)}` : "";
  let data;
  try {
    data = await api(`/tickets?${TABS[state.tab]}${q}&limit=500`);
  } catch (e) {
    $("#queue").replaceChildren(el("li", { class: "queue-error", text: e.message }));
    return null;
  }
  for (const [key, n] of Object.entries(data.counts)) {
    const b = document.querySelector(`[data-count="${key}"]`);
    if (b) b.textContent = n;
  }
  $("#queue-hint").textContent = hint(data.count);
  const empty = state.q ? `No chat matches “${state.q}”. Try the car number or the phone number.` : EMPTY[state.tab];
  $("#queue").replaceChildren(...(data.items.length ? data.items.map(row) : [el("li", { class: "queue-empty", text: empty })]));
  return data;
}

function markSelected() {
  for (const b of document.querySelectorAll(".row")) {
    if (b.dataset.id === String(state.selected)) b.setAttribute("aria-current", "true");
    else b.removeAttribute("aria-current");
  }
}

// ---- one chat ----

async function openChat(id) {
  if (!id) {
    state.selected = null;
    $("#desk").classList.remove("show-detail");
    markSelected();
    return;
  }
  state.selected = id;
  state.suggestion = null;
  markSelected();
  $("#desk").classList.add("show-detail");
  try {
    state.detail = await api(`/tickets/${id}`);
    render(true);
  } catch (e) {
    $("#detail").replaceChildren(el("p", { class: "detail-empty", text: e.message }));
  }
}

/** Show the chat the server sent back after a change, refresh the list, confirm in a toast. */
function applyDetail(detail, message) {
  if (!detail) return;
  state.detail = detail;
  render(false);
  loadQueue();
  if (message) toast(message);
}

function render(fromTop) {
  const d = state.detail;
  const detail = $("#detail");
  detail.replaceChildren(
    head(d),
    el("div", { class: "ticket-body" },
      el("div", { class: "main-col" }, chat(d), replyBox(d)),
      el("div", { class: "side" }, jobCard(d), decided(d), notes(d), techDetails(d))),
  );
  if (fromTop) {
    detail.scrollTop = 0;
    detail.querySelector("h1").focus({ preventScroll: true });
  }
}

function fact(label, value) {
  return el("div", {}, el("dt", { text: label }), el("dd", { text: value }));
}

function head(d) {
  const level = d.attention.level;
  const review = d.review.status === "taken" ? `Taken by ${d.review.taken_by}` : d.review.label;
  return el("header", { class: "ticket-head" },
    el("button", { type: "button", class: "btn quiet back", onclick: () => { location.hash = ""; } }, "Back to list"),
    level !== "none" && el("p", { class: `stamp ${level}`, text: d.attention.label }),
    el("div", { class: "who-line" }, plate(d.plate), el("h1", { tabindex: "-1", text: d.car_model || "Car not known" }),
      el("span", { class: "car-model", text: [d.customer, phone(d.phone)].filter(Boolean).join(", ") })),
    el("dl", { class: "facts" }, fact("Topic", d.topic), fact("How soon", d.how_soon.label),
      fact("Day asked for", d.time_asked || "Not asked"), fact("Booking", d.booking.label),
      d.sales_chance && fact("Sales chance", d.sales_chance), fact("From", d.origin_label)),
    d.suspicious_message && el("p", { class: "msg-flag", text: "A message tried to give orders to the system. Munshi ignored it." }),
    el("div", { class: "actions" }, nextButton(d), ...statusButtons(d),
      el("p", { class: "review-state", text: `Status: ${review}` })),
    el("div", { id: "action-panel" }),
  );
}

// The one big button: it does the next step the server names for this chat.
const NEXT = {
  "Inform manager": ["danger", (d) => handoverPanel(d)],
  "Call customer now": ["danger", (d) => callPanel(d)],
  "Call customer": ["primary", (d) => callPanel(d)],
  "Check the details": ["primary", () => focusJobCard()],
  "Ask customer for a time": ["primary", (d, b) => focusReply(d, b)],
  "Review reply": ["primary", (d, b) => focusReply(d, b)],
  "Waiting for manager": ["primary", (d) => setStatus(d, "done"), "Manager handled it – mark done"],
  "Nothing to do": ["quiet", (d) => setStatus(d, "to_review"), "Open again"],
};

function nextButton(d) {
  const [kind, run, text] = NEXT[d.next_step];
  const button = el("button", { type: "button", class: `btn ${kind}`, text: text || d.next_step });
  button.addEventListener("click", () => run(d, button));
  return button;
}

function statusButtons(d) {
  const s = d.review.status;
  return [
    s === "to_review" && el("button", { type: "button", class: "btn quiet", onclick: () => setStatus(d, "taken") }, "Take this chat"),
    s !== "with_manager" && s !== "done" && d.next_step !== "Inform manager"
      && el("button", { type: "button", class: "btn quiet", onclick: () => handoverPanel(d) }, "Inform manager"),
    s !== "done" && d.next_step !== "Waiting for manager"
      && el("button", { type: "button", class: "btn quiet", onclick: () => setStatus(d, "done") }, "Mark done"),
  ];
}

async function setStatus(d, status, note = null) {
  applyDetail(await write(`/tickets/${d.id}/status`, { status, note }), STATUS_TOAST[status]);
}

function showPanel(node) {
  $("#action-panel").replaceChildren(node);
  node.querySelector("textarea, a, input")?.focus();
}

function handoverPanel(d) {
  const note = el("textarea", { rows: 2, maxlength: 2000 });
  showPanel(el("form", {
    class: "handover",
    onsubmit: (e) => { e.preventDefault(); setStatus(d, "with_manager", note.value.trim() || null); },
  },
  el("label", {}, "Tell your manager about this chat. What should they know? (optional)", note),
  el("button", { type: "submit", class: "btn danger" }, "Mark with manager"),
  el("button", { type: "button", class: "btn quiet", onclick: () => $("#action-panel").replaceChildren() }, "Cancel")));
}

function callPanel(d) {
  const note = el("textarea", { rows: 2, maxlength: 2000, "aria-label": "What did the customer say?",
                                placeholder: "What did the customer say?" });
  showPanel(el("form", {
    class: "callbox",
    onsubmit: async (e) => {
      e.preventDefault();
      if (note.value.trim()) applyDetail(await write(`/tickets/${d.id}/notes`, { text: note.value.trim() }), "Note added");
    },
  },
  d.phone ? el("a", { href: `tel:${d.phone}`, text: phone(d.phone) }) : el("span", { text: "No phone number in this chat" }),
  el("label", { class: "grow" }, note),
  el("button", { type: "submit", class: "btn" }, "Add note")));
}

function focusJobCard() {
  const card = $("#jobcard");
  card.scrollIntoView({ behavior: "smooth", block: "start" });
  card.focus({ preventScroll: true });
}

async function focusReply(d, button) {
  if (!d.reply) await suggest(d, false, button);
  const box = $("#reply");
  box.scrollIntoView({ behavior: "smooth", block: "start" });
  ($("#reply-text") || box).focus({ preventScroll: true });
}

// ---- the chat with highlights ----

/** Highlight offsets come from Python and count characters, so slice by characters, not UTF-16 units. */
function marked(text, highlights) {
  const chars = Array.from(text);
  const out = [];
  let at = 0;
  for (const h of [...highlights].sort((a, b) => a.start - b.start || b.end - a.end)) {
    if (h.start < at) continue; // overlapping marks: keep the first
    out.push(chars.slice(at, h.start).join(""),
      el("mark", { class: `hl hl-${h.kind}`, title: h.label, text: chars.slice(h.start, h.end).join("") }));
    at = h.end;
  }
  out.push(chars.slice(at).join(""));
  return out;
}

function message(m) {
  const spans = m.highlights.filter((h) => h.start !== null);
  return el("li", { class: `msg from-${m.from.toLowerCase()}` },
    el("p", { class: "msg-meta", text: `${m.from}, ${m.kind.toLowerCase()} on ${m.channel}, ${when(m.time)}` }),
    m.highlights.filter((h) => h.start === null).map((h) => el("span", { class: "msg-flag", text: h.label })),
    el("p", { class: "msg-text" }, marked(m.text, spans)));
}

function chat(d) {
  const kinds = new Map();
  for (const m of d.conversation) for (const h of m.highlights) if (h.start !== null) kinds.set(h.kind, h.label);
  return el("section", { "aria-labelledby": "chat-title" },
    el("h2", { id: "chat-title", text: "Chat" }),
    kinds.size > 0 && el("ul", { class: "legend", "aria-label": "Marked in the chat" },
      [...kinds].map(([kind, label]) => el("li", {}, el("mark", { class: `hl key-${kind}`, text: label })))),
    el("ol", { class: "chat" }, d.conversation.map(message)));
}

// ---- reply: review, then copy. Never sent from here. ----

async function suggest(d, replace, button) {
  const run = async () => {
    const res = await write(`/tickets/${d.id}/reply/suggestion`, { replace });
    if (!res) return;
    state.suggestion = res.suggestion;
    const made = res.suggestion.made_by === "AI suggestion" ? "AI suggestion" : "Simple reply";
    applyDetail(res.detail, res.saved ? `${made} ready. Read it before you copy it.`
      : "You already have a saved reply, so it was kept.");
  };
  return button ? withBusy(button, "Writing a reply…", run) : run();
}

async function saveReply(d, text, status, message) {
  if (!text.trim()) {
    toast("The reply is empty. Write something first.", true);
    return null;
  }
  const res = await write(`/tickets/${d.id}/reply`, { text, status }, "PUT");
  applyDetail(res, message);
  return res;
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const box = $("#reply-text");
    box.select();
    try { return document.execCommand("copy"); } catch { return false; }
  }
}

function replyBox(d) {
  const r = d.reply;
  const box = el("section", { class: "reply", id: "reply", tabindex: "-1", "aria-labelledby": "reply-title" },
    el("h2", { id: "reply-title", text: "Reply to customer" }),
    el("p", { class: "reply-rule", text: "Munshi never sends messages. Read the reply, change it if needed, then copy it and send it from WhatsApp yourself." }));
  if (!r) {
    const get = el("button", { type: "button", class: "btn primary" }, "Get a suggested reply");
    get.addEventListener("click", () => suggest(d, false, get));
    box.append(get, el("p", { class: "hint", text: state.access.ai_suggestions
      ? "Munshi writes it with AI from this chat and the job card."
      : "AI replies are off, so you get a simple reply made from the job card." }));
    return box;
  }
  const text = el("textarea", { id: "reply-text", "aria-label": "Reply text", maxlength: 2000, value: r.text });
  const checked = el("input", { type: "checkbox", checked: r.status !== "draft" });
  const copy = el("button", { type: "button", class: "btn primary", disabled: r.status === "draft" }, "Copy reply");
  text.addEventListener("input", () => { checked.checked = false; copy.disabled = true; });
  checked.addEventListener("change", async () => {
    copy.disabled = true;
    if (checked.checked && !await saveReply(d, text.value, "reviewed", "Reply marked as read")) checked.checked = false;
  });
  copy.addEventListener("click", async () => {
    if (!await copyText(text.value)) {
      toast("Could not copy. Select the text and press Ctrl+C.", true);
      return;
    }
    await saveReply(d, text.value, "copied", "Reply copied. Paste it in WhatsApp and send it yourself.");
  });
  const again = el("button", { type: "button", class: "btn quiet" }, "Get a new suggestion");
  again.addEventListener("click", () => {
    if (window.confirm("Replace your reply with a new suggestion?")) suggest(d, true, again);
  });
  const why = state.suggestion?.why_simple;
  box.append(
    el("p", { class: "reply-meta" }, el("span", { class: `reply-status st-${r.status}`, text: r.status_label }),
      ` Started from: ${r.started_from}. Last saved by ${r.updated_by}, ${when(r.updated_at)}.`),
    why && el("p", { class: "reply-why", text: `Simple reply because ${why}.` }),
    text,
    el("label", { class: "reply-check" }, checked, "I have read this reply and it is correct"),
    el("div", { class: "reply-buttons" }, copy,
      el("button", { type: "button", class: "btn quiet", onclick: () => saveReply(d, text.value, "draft", "Draft saved") }, "Save draft"),
      again),
    el("p", { class: "hint", text: "Copy reply puts the text on your clipboard. Nothing is sent." }));
  return box;
}

// ---- job card: what the system wrote, with the advisor's changes beside it ----

function fieldValue(d, field) {
  const t = d.current_ticket;
  if (field === "escalation_reason") return t.escalation.reason;
  if (field === "sales_interest") return t.sales_lead.interest;
  return t[field];
}

function changeForm(d, field, label) {
  const reason = el("input", { maxlength: 500, "aria-label": "Why? (optional)", placeholder: "Why? (optional)" });
  let read;
  let inputs;
  if (field === "requested_slot") {
    const slot = d.current_ticket.requested_slot;
    const day = el("input", { type: "date", "aria-label": "Day", value: slot?.date || "" });
    const part = el("select", { "aria-label": "Time of day" }, el("option", { value: "", text: "Time of day" }),
      WINDOWS.map(([v, text]) => el("option", { value: v, text, selected: slot?.window === v })));
    inputs = el("div", { class: "row2" }, day, part);
    read = () => {
      if (!day.value && !part.value) return null;
      if (!day.value || !part.value) throw new Error("Pick both a day and a time of day, or leave both empty.");
      return { date: day.value, window: part.value };
    };
  } else {
    const now = fieldValue(d, field);
    const pick = el("select", { "aria-label": label },
      state.options.changes[field].choices.map((c) => el("option", { value: c.value, text: c.label, selected: c.value === now })));
    inputs = pick;
    read = () => pick.value;
  }
  return el("form", {
    class: "change-form",
    onsubmit: async (e) => {
      e.preventDefault();
      let value;
      try { value = read(); } catch (err) { toast(err.message, true); return; }
      if (JSON.stringify(value) === JSON.stringify(fieldValue(d, field))) {
        toast("That is already the value.");
        return;
      }
      applyDetail(await write(`/tickets/${d.id}/changes`, { field, value, reason: reason.value.trim() || null }),
        `${label} changed`);
    },
  }, inputs, reason, el("div", { class: "form-actions" },
    el("button", { type: "submit", class: "btn primary" }, "Save change"),
    el("button", { type: "button", class: "btn quiet", onclick: (e) => e.target.closest("form").remove() }, "Cancel")));
}

function jobCard(d) {
  const x = d.details;
  const last = {};
  for (const c of d.advisor_changes) last[c.field] = c;
  const rows = [
    ["intent", x.topic], ["issue_category", x.problem_area], ["urgency", x.how_soon],
    ["requested_slot", x.time_asked || "Not asked"], [null, x.booking, "Booking"], ["mood", x.customer_mood],
    ["escalation_reason", x.needs_manager], ["sales_interest", x.sales_chance],
  ];
  const card = el("section", { class: "jobcard", id: "jobcard", tabindex: "-1", "aria-labelledby": "jobcard-title" },
    el("div", { class: "jobcard-head" }, el("h2", { id: "jobcard-title", text: "Job card" }),
      x.ticket_number && el("span", { class: "jobcard-no", text: `Ticket ${x.ticket_number}` })));
  const list = el("dl", { class: "fields" });
  for (const [field, value, fixedLabel] of rows) {
    const label = fixedLabel || state.options?.changes[field]?.label || field;
    const change = field && last[field];
    const line = el("div", { class: "field" },
      el("dt", { text: label }),
      el("dd", {}, value,
        change && el("span", { class: "changed", text: `System said: ${change.system_said}. Changed by ${change.advisor}.` }),
        field === "sales_interest" && x.sales_words.length > 0
          && el("ul", { class: "quotes", "aria-label": "Customer's words" }, x.sales_words.map((q) => el("li", { text: `“${q}”` })))));
    if (field && state.options) {
      line.append(el("button", {
        type: "button", class: "link", "aria-label": `Change ${label.toLowerCase()}`,
        onclick: () => {
          const open = line.querySelector(".change-form");
          if (open) open.remove();
          else line.append(changeForm(d, field, label));
        },
      }, "Change"));
    }
    list.append(line);
  }
  card.append(list, el("p", { class: "hint", text: "Bookings can't be changed here. Add a note instead." }));
  return card;
}

function decided(d) {
  const h = d.how_we_decided;
  return el("section", { class: "decided", "aria-labelledby": "decided-title" },
    el("h2", { id: "decided-title", text: "How we decided" }),
    h.recorded ? el("ul", {}, h.steps.map((s) => el("li", { text: s })))
      : el("p", { class: "decided-note", text: h.note }));
}

function notes(d) {
  const text = el("textarea", { rows: 2, maxlength: 2000, "aria-label": "New note",
                                placeholder: "Example: Called the customer, coming Saturday at 11" });
  return el("section", { class: "notes", "aria-labelledby": "notes-title" },
    el("h2", { id: "notes-title", text: "Notes and history" }),
    el("form", {
      onsubmit: async (e) => {
        e.preventDefault();
        const value = text.value.trim();
        if (!value) { toast("Write the note first.", true); return; }
        applyDetail(await write(`/tickets/${d.id}/notes`, { text: value }), "Note added");
      },
    }, text, el("button", { type: "submit", class: "btn" }, "Add note")),
    d.history.length ? el("ol", { class: "history" }, [...d.history].reverse().map((h) =>
      el("li", {}, el("b", { text: h.advisor }), ` ${h.what}`, el("time", { datetime: h.at, text: when(h.at) }))))
      : el("p", { class: "hint", text: "No notes yet." }));
}

function techDetails(d) {
  const m = d.more_details;
  const json = (v) => el("pre", { text: JSON.stringify(v, null, 2) });
  return el("details", { class: "tech" }, el("summary", { text: "For the tech team" }),
    el("dl", {}, el("dt", { text: "Chat id" }), el("dd", { text: d.thread_id }),
      el("dt", { text: "Stored as" }), el("dd", { text: d.origin_label }),
      el("dt", { text: "AI calls" }), el("dd", { text: `${m.usage.llm_calls} (${m.usage.prompt_tokens + m.usage.completion_tokens} tokens)` })),
    el("p", { text: "Ticket as the agent returned it" }), json(d.agent_ticket),
    d.advisor_changes.length > 0 && [el("p", { text: "Ticket with advisor changes" }), json(d.current_ticket)],
    el("p", { text: "Where it came from" }), json(m.provenance),
    m.decision_record && [el("p", { text: "Decision record" }), json(m.decision_record)]);
}

// ---- top bar ----

async function refreshAccess() {
  try {
    state.access = await api("/access");
  } catch {
    state.access = {};
  }
  $("#access-state").textContent = state.access.ai_suggestions ? "on" : "off";
}

function setup() {
  showName();
  for (const tab of document.querySelectorAll("[data-tab]")) {
    tab.addEventListener("click", () => {
      state.tab = tab.dataset.tab;
      for (const t of document.querySelectorAll("[data-tab]")) t.setAttribute("aria-pressed", String(t === tab));
      loadQueue();
    });
  }
  let typing;
  $("#search").addEventListener("input", (e) => {
    clearTimeout(typing);
    typing = setTimeout(() => { state.q = e.target.value.trim(); loadQueue(); }, 250);
  });
  $("#who-btn").addEventListener("click", askName);
  const accessDialog = $("#access-dialog");
  $("#access-btn").addEventListener("click", () => {
    $("#access-input").value = "";
    accessDialog.returnValue = "";
    accessDialog.showModal();
  });
  accessDialog.addEventListener("close", async () => {
    const choice = accessDialog.returnValue;
    if (choice === "remove") {
      sessionStorage.removeItem(CODE_KEY);
      await refreshAccess();
      toast("AI replies are off.");
    } else if (choice === "save" && $("#access-input").value.trim()) {
      sessionStorage.setItem(CODE_KEY, $("#access-input").value.trim());
      await refreshAccess();
      if (state.access.ai_suggestions) toast("AI replies are on.");
      else {
        sessionStorage.removeItem(CODE_KEY);
        toast("That access code did not work. Ask your manager for the right one.", true);
      }
    }
    if (state.detail) render(false);
  });
  window.addEventListener("hashchange", () => openChat(Number(location.hash.slice(1)) || null));
  setInterval(() => { if (!document.hidden) loadQueue(); }, 60000); // other advisors' changes show up within a minute
}

async function start() {
  setup();
  const [, data] = await Promise.all([
    api("/options").then((o) => { state.options = o; }).catch(() => {}),
    loadQueue(),
    refreshAccess(),
  ]);
  const fromLink = Number(location.hash.slice(1));
  if (fromLink) openChat(fromLink);
  else if (data?.items.length && window.matchMedia("(min-width: 861px)").matches) {
    history.replaceState(null, "", `#${data.items[0].id}`); // wide screen: open the most urgent chat straight away
    openChat(data.items[0].id);
  }
}

start();
