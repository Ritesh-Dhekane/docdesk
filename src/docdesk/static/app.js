"use strict";
// All document text is put on the page with textContent, never as HTML.

const TRUST = 0.75;
const FIELDS = [
  ["supplier", "Supplier"], ["number", "Number"], ["issue_date", "Issue date"], ["due_date", "Due date"],
  ["currency", "Currency"], ["subtotal", "Subtotal"], ["tax", "Tax"], ["total", "Total"],
];
const TYPES = ["invoice", "receipt", "bill", "letter"];
const STATUS = { needs_review: "needs review", ok: "read, no doubts", approved: "approved" };

let docs = [];
let current = null;
let filter = "all";

function h(tag, props, ...kids) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (k === "class") node.className = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v);
  }
  for (const kid of kids) if (kid !== null && kid !== undefined) node.append(kid);
  return node;
}

async function api(method, path, body, headers) {
  const init = { method, headers: { ...(headers || {}) } };
  if (body !== undefined) {
    if (body instanceof Blob) init.body = body;
    else { init.body = JSON.stringify(body); init.headers["Content-Type"] = "application/json"; }
  }
  const res = await fetch(path, init);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || "Something went wrong.");
  return data;
}

function money(cur, value) { return (cur ? cur + " " : "") + Number(value).toLocaleString("en-GB", { minimumFractionDigits: 2 }); }

// ---- list -------------------------------------------------------------------------------------------------------
async function loadList() {
  docs = await api("GET", "/api/documents");
  const list = document.getElementById("list");
  list.replaceChildren();
  const shown = docs.filter((d) => filter === "all" || d.status === filter);
  if (!shown.length) list.append(h("li", { class: "muted" }, docs.length ? "Nothing needs review." : "No documents yet."));
  for (const d of shown) {
    const meta = [d.type, d.supplier, d.issue_date, d.total ? money(d.currency, d.total) : null].filter(Boolean).join(" · ");
    const b = h("button", { type: "button", "aria-current": String(current === d.id) },
      h("span", { class: "name" }, d.name), h("span", { class: "meta" }, meta),
      h("span", { class: "chip " + d.status }, STATUS[d.status] + (d.status === "needs_review" ? ` (${d.problems})` : "")));
    b.addEventListener("click", () => select(d.id));
    list.append(h("li", {}, b));
  }
  document.getElementById("empty").hidden = docs.length > 0 || current !== null;
}

// ---- one document -----------------------------------------------------------------------------------------------
async function select(id, place) {
  current = id;
  const doc = await api("GET", "/api/documents/" + id);
  renderDoc(doc);
  if (place) highlight(place);
  loadList();
}

function confidence(value) {
  const low = value < TRUST;
  const fill = h("b", {});
  fill.style.width = Math.round(value * 100) + "%"; // set through the CSSOM: the page policy forbids style attributes
  return h("span", { class: "conf" + (low ? " low" : "") }, h("i", {}, fill), `${value.toFixed(2)}${low ? " check" : ""}`);
}

function placeText(p) { return p ? `page ${p.page}, line ${p.line}` : "no place"; }

function renderDoc(doc) {
  const work = document.getElementById("work");
  const ex = doc.extraction;
  work.replaceChildren();
  const message = h("p", { class: "message", role: "status" });
  const inputs = {};

  const fields = h("div", { class: "fields" });
  const typeSelect = h("select", { id: "f-doc_type" }, ...TYPES.map((t) => h("option", { value: t }, t)));
  typeSelect.value = ex.doc_type.value;
  inputs.doc_type = typeSelect;
  fields.append(h("div", { class: "field" }, h("label", { for: "f-doc_type" }, "Type"),
    typeSelect, h("div", { class: "row" }, confidence(ex.doc_type.confidence))));
  for (const [name, label] of FIELDS) {
    const f = ex.fields[name];
    const input = h("input", { type: "text", id: "f-" + name, value: f ? f.value : "", maxlength: "200" });
    inputs[name] = input;
    const row = h("div", { class: "row" });
    if (f) {
      row.append(confidence(f.confidence), h("span", {}, f.source === "rule" ? "" : f.source));
      if (f.place) row.append(h("button", { type: "button", class: "where", onclick: () => highlight(f.place) }, "Show " + placeText(f.place)));
      if (f.note) row.append(h("span", {}, f.note));
    } else {
      row.append(h("span", {}, "not found"));
    }
    fields.append(h("div", { class: "field" }, h("label", { for: "f-" + name }, label), input, row));
  }

  const save = h("button", { type: "button", onclick: async () => {
    const changes = {};
    for (const [name, input] of Object.entries(inputs)) {
      const old = name === "doc_type" ? ex.doc_type.value : (ex.fields[name] ? ex.fields[name].value : "");
      if (input.value.trim() !== old) changes[name] = input.value;
    }
    if (!Object.keys(changes).length) { message.className = "message"; message.textContent = "Nothing changed."; return; }
    try { renderDoc(await api("PUT", "/api/documents/" + doc.id, { changes })); loadList(); }
    catch (e) { message.className = "message bad"; message.textContent = e.message; }
  } }, "Save corrections");
  const approve = h("button", { type: "button", class: "quiet", onclick: async () => {
    await api("POST", `/api/documents/${doc.id}/approve`, {});
    select(doc.id);
  } }, doc.status === "approved" ? "Approved" : "Approve");
  approve.disabled = doc.status === "approved";
  const remove = h("button", { type: "button", class: "danger", onclick: async () => {
    if (!confirm("Remove this document from docdesk? The original file is not touched.")) return;
    await api("DELETE", "/api/documents/" + doc.id);
    current = null; work.replaceChildren(); loadList();
  } }, "Remove");

  const problems = ex.problems.length
    ? h("ul", { class: "problems" }, ...ex.problems.map((p) => h("li", {}, p))) : null;

  const items = ex.items.length ? h("div", { class: "tablewrap" }, h("table", { class: "items" },
    h("thead", {}, h("tr", {}, ...["Description", "Qty", "Unit price", "Amount", "Sure", "Where"].map((t, i) =>
      h("th", { class: i > 0 && i < 4 ? "num" : "" }, t)))),
    h("tbody", {}, ...ex.items.map((i) => h("tr", {},
      h("td", {}, i.description), h("td", { class: "num" }, i.quantity || ""), h("td", { class: "num" }, i.unit_price || ""),
      h("td", { class: "num" }, i.amount), h("td", {}, confidence(i.confidence)),
      h("td", {}, i.place ? h("button", { type: "button", class: "where", onclick: () => highlight(i.place) }, placeText(i.place)) : ""))))
  )) : null;

  const pages = h("div", { class: "pages", id: "pages", tabindex: "0", "aria-label": "Page text" });
  doc.pages.forEach((lines, p) => {
    const page = h("div", { class: "page" }, h("h3", {}, `Page ${p + 1}`));
    const pre = h("pre", {});
    lines.forEach((text, n) => pre.append(h("div", { class: "ln", id: `ln-${p + 1}-${n + 1}` }, h("span", {}, String(n + 1)), h("span", { class: "tx" }, text))));
    page.append(pre);
    pages.append(page);
  });

  work.append(
    h("div", { class: "card" },
      h("div", { class: "bar" }, h("h2", {}, doc.name), h("span", { class: "chip " + doc.status }, STATUS[doc.status])),
      problems, h("div", { class: "docgrid" },
        h("div", {}, h("h2", {}, "Fields"), fields,
          h("div", { class: "actions gap" }, save, approve, remove), message),
        h("div", {}, h("h2", {}, "Page text"), pages))),
    items ? h("div", { class: "card" }, h("h2", {}, "Line items"), items) : null);
}

function highlight(place) {
  for (const el of document.querySelectorAll(".ln.hit")) {
    el.classList.remove("hit");
    const tx = el.querySelector(".tx");
    tx.textContent = tx.textContent;
  }
  const line = document.getElementById(`ln-${place.page}-${place.line}`);
  if (!line) return;
  line.classList.add("hit");
  const tx = line.querySelector(".tx");
  const text = tx.textContent;
  tx.replaceChildren(text.slice(0, place.start), h("mark", {}, text.slice(place.start, place.end)), text.slice(place.end));
  line.scrollIntoView({ block: "center", behavior: "smooth" });
}

// ---- adding files -----------------------------------------------------------------------------------------------
async function upload(files) {
  const out = document.getElementById("uploads");
  for (const file of files) {
    const li = h("li", {}, `${file.name}: reading...`);
    out.prepend(li);
    try {
      const doc = await api("POST", "/api/documents", file, { "X-Filename": encodeURIComponent(file.name) });
      li.textContent = `${file.name}: ${doc.state}` + (doc.status === "needs_review" ? `, needs review (${doc.problems})` : "");
      await loadList();
      if (files.length === 1) select(doc.id);
    } catch (e) {
      li.className = "bad";
      li.textContent = e.message.startsWith(file.name) ? e.message : `${file.name}: ${e.message}`;
    }
  }
}

const drop = document.getElementById("drop");
const picker = document.getElementById("file");
drop.addEventListener("click", () => picker.click());
drop.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); picker.click(); } });
picker.addEventListener("change", () => { upload([...picker.files]); picker.value = ""; });
for (const type of ["dragenter", "dragover"]) drop.addEventListener(type, (e) => { e.preventDefault(); drop.classList.add("over"); });
for (const type of ["dragleave", "drop"]) drop.addEventListener(type, (e) => { e.preventDefault(); drop.classList.remove("over"); });
drop.addEventListener("drop", (e) => upload([...e.dataTransfer.files]));

for (const b of document.querySelectorAll("[data-filter]")) {
  b.addEventListener("click", () => {
    filter = b.dataset.filter;
    for (const o of document.querySelectorAll("[data-filter]")) o.setAttribute("aria-pressed", String(o === b));
    loadList();
  });
}

// ---- asking -----------------------------------------------------------------------------------------------------
document.getElementById("ask").addEventListener("submit", async (e) => {
  e.preventDefault();
  const box = document.getElementById("answer");
  const question = document.getElementById("question").value.trim();
  if (!question) return;
  box.hidden = false;
  box.replaceChildren(h("p", { class: "muted" }, "Looking..."));
  try {
    const a = await api("POST", "/api/ask", { question });
    box.replaceChildren();
    if (a.kind === "totals") {
      const t = a.totals;
      box.append(h("h2", {}, a.text));
      if (t.documents.length) box.append(h("ul", {}, ...t.documents.map((d) =>
        h("li", {}, h("button", { type: "button", class: "where", onclick: () => select(d.id) }, d.name),
          ` ${d.issued} ${d.type} ${money(d.currency, d.total)}`))));
    } else if (a.kind === "passages") {
      for (const hit of a.hits) {
        const quote = h("blockquote", {});
        hit.sentences.forEach((s) => quote.append(s.hit ? h("mark", {}, s.text) : s.text, " "));
        box.append(h("p", {}, h("button", { type: "button", class: "where", onclick: () => select(hit.doc_id) }, hit.name), ` page ${hit.page}`), quote);
      }
    } else {
      box.append(h("p", {}, a.text));
    }
  } catch (err) {
    box.replaceChildren(h("p", { class: "message bad" }, err.message));
  }
});

loadList();
