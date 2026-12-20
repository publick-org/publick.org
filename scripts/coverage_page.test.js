// Tests of home/coverage/coverage.js's pure functions: node --test scripts/coverage_page.test.js
const test = require("node:test");
const assert = require("node:assert");
const c = require("../home/coverage/coverage.js");

test("percentCovered rounds, shows a small share as 1%, and survives no population", () => {
  assert.equal(c.percentCovered({ population: 200, population_held: 124 }), 62);
  assert.equal(c.percentCovered({ population: 100000, population_held: 10 }), 1);
  assert.equal(c.percentCovered({ population: 100, population_held: 0 }), 0);
  assert.equal(c.percentCovered({ population: 0, population_held: 0 }), 0);
});

test("stateLine gives the share of residents and each count", () => {
  const line = c.stateLine({ population: 100, population_held: 62, held: 3, held_scanned: 1, blocked: 0, not_online: 2, not_in_archive: 9 });
  assert.equal(line, "Covers 62% of residents. 0 with a Publick site, 3 held, 1 held but mostly scans, 0 blocked, 2 not online, 9 not in the archive.");
});

test("searchTowns puts word starts first and limits the list", () => {
  const towns = ["New Gloucester", "Gloucester", "Glocester", "Rockport"].map((name) => ({ name }));
  assert.deepEqual(c.searchTowns(towns, "glouc", 8).map((t) => t.name), ["Gloucester", "New Gloucester"]);
  assert.deepEqual(c.searchTowns(towns, "ock", 8).map((t) => t.name), ["Rockport"]);
  assert.deepEqual(c.searchTowns(towns, "  ", 8), []);
  assert.equal(c.searchTowns(towns, "o", 2).length, 2);
});

test("describeSource names the vendor of a blocked source and nothing the file doesn't carry", () => {
  const blocked = c.describeSource({ scope: "town", kind: "agendas", status: "blocked", vendor: "Acme", reason: "browser_check", blocked_since: "2026-12-01", platform: "X" });
  assert.match(blocked.text, /Vendor: Acme/);
  assert.match(blocked.text, /blocked since Dec 1, 2026/);
  assert.doesNotMatch(blocked.text, /browser_check|X/);
  const unknown = c.describeSource({ scope: "school", kind: "minutes", status: "blocked", vendor: null });
  assert.match(unknown.text, /Vendor not known/);
});

test("describeSource counts a held source's own kind", () => {
  const d = c.describeSource({ scope: "state-portal", kind: "minutes", status: "held", documents: { agenda: 0, minutes: 467 },
    scanned: 6, first_document: "2025-01-16", last_document: "2026-12-15", platform: "state portal" });
  assert.equal(d.title, "State portal minutes");
  assert.match(d.text, /467 documents, 6 scanned/);
  assert.match(d.text, /Jan 16, 2025 to Dec 15, 2026/);
});

test("decodeTopology turns arcs into one closed path a town, and flips y", () => {
  const topology = { type: "Topology", transform: { scale: [1, 1], translate: [0, 0] }, bbox: [0, 0, 10, 10],
    arcs: [[[0, 0], [10, 0], [0, 10]], [[10, 10], [-10, 0], [0, -10]]],
    objects: { x: { type: "GeometryCollection", geometries: [{ type: "Polygon", id: "2500001", arcs: [[0, 1]] }] } } };
  assert.deepEqual(c.decodeTopology(topology), { "2500001": "M0 0L10 0L10 -10L0 -10L0 0Z" });
  assert.deepEqual(c.drawingBox(topology), [0, -10, 10, 0]);
});

test("a reversed arc is read backwards", () => {
  const topology = { type: "Topology", arcs: [[[0, 0], [5, 0], [5, 5]]],
    objects: { x: { type: "GeometryCollection", geometries: [{ type: "Polygon", id: "a", arcs: [[~0]] }] } } };
  assert.equal(c.decodeTopology(topology).a, "M5 -5L5 0L0 0Z");
});

test("mergeBoxes spans every box", () => {
  assert.deepEqual(c.mergeBoxes([[0, 0, 1, 1], [-2, 0, 0, 5]]), [-2, 0, 1, 5]);
  assert.equal(c.mergeBoxes([]), null);
});

test("applySite: a town with an https site shows as site and counts once, whatever its file status", () => {
  const coverage = { counts: { held: 2, held_scanned: 1, blocked: 1, not_in_archive: 1 }, towns: [
    { name: "A", status: "held", site: "https://a.publick.org" },
    { name: "B", status: "held_scanned", site: "https://b.publick.org" },
    { name: "C", status: "held", site: null },
    { name: "D", status: "blocked", site: "https://d.publick.org" },
    { name: "E", status: "not_in_archive", site: "javascript:alert(1)" } ] };
  c.applySite(coverage);
  assert.deepEqual(coverage.towns.map((t) => t.status), ["site", "site", "held", "site", "not_in_archive"]);
  assert.equal(coverage.towns[0].file_status, "held");
  assert.deepEqual(coverage.counts, { site: 3, held: 1, held_scanned: 0, blocked: 0, not_in_archive: 1 });
  c.applySite(coverage); // twice changes nothing
  assert.equal(coverage.counts.site, 3);
  assert.equal(c.STATUS.site.label, "Publick site");
  assert.equal(c.STATUS_ORDER[0], "site");
});

test("an unknown status reads as not in the archive for a town and gets a neutral note for a source", () => {
  assert.equal(c.knownStatus("held"), "held");
  assert.equal(c.knownStatus("brand_new"), "not_in_archive");
  assert.equal(c.knownStatus("toString"), "not_in_archive"); // not an inherited property
  const coverage = { counts: { held: 1 }, towns: [{ name: "A", status: "brand_new", site: null }] };
  c.applySite(coverage);
  assert.equal(coverage.towns[0].status, "not_in_archive");
  const d = c.describeSource({ scope: "town", kind: "agendas", status: "brand_new" });
  assert.equal(d.status, "unknown");
  assert.equal(d.label, "Status not shown");
  assert.match(d.text, /doesn't show this source's status/);
  assert.doesNotThrow(() => c.describeSource({ scope: "town", kind: "agendas", status: "constructor" }));
});

/* ---- the page, on a small stand-in for the document */

class Node_ {
  constructor(tag) { this.tag = tag; this.attrs = {}; this.children = []; this.parent = null; this.style = {}; this.hidden = false; this.disabled = false; this._text = ""; this.listeners = {};
    const self = this;
    this.classList = { add: (n) => { const l = self.cls(); if (!l.includes(n)) l.push(n); self.attrs.class = l.join(" "); },
      remove: (n) => { self.attrs.class = self.cls().filter((x) => x !== n).join(" "); } }; }
  cls() { return (this.attrs.class || "").split(/\s+/).filter(Boolean); }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  appendChild(n) { if (n.isFragment) { n.children.slice().forEach((k) => this.appendChild(k)); n.children = []; return n; }
    if (n.parent) n.parent.children = n.parent.children.filter((x) => x !== n); n.parent = this; this.children.push(n); return n; }
  replaceChildren() { this.children = []; }
  replaceWith(n) { const p = this.parent; p.children[p.children.indexOf(this)] = n; n.parent = p; }
  get textContent() { return this._text + this.children.map((k) => k.textContent).join(""); }
  set textContent(v) { this._text = String(v); this.children = []; }
  addEventListener(t, f) { this.listeners[t] = f; }
  getBoundingClientRect() { return { width: 600 }; }
  focus() {} scrollIntoView() {} closest() { return null; }
  matches(sel) { // one simple selector: tag, .class, #id, [attr="v"], in any combination
    const parts = sel.match(/^([a-z]*)((?:[.#][\w-]+|\[[\w-]+(?:="[^"]*")?\])*)$/i); if (!parts) return false;
    if (parts[1] && parts[1] !== this.tag) return false;
    const rest = parts[2].match(/[.#][\w-]+|\[[^\]]+\]/g) || [];
    return rest.every((r) => { if (r[0] === ".") return this.cls().includes(r.slice(1)); if (r[0] === "#") return this.attrs.id === r.slice(1);
      const m = /^\[([\w-]+)(?:="([^"]*)")?\]$/.exec(r); return m[2] === undefined ? m[1] in this.attrs : this.attrs[m[1]] === m[2]; });
  }
  all() { return this.children.flatMap((k) => [k, ...k.all()]); }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  querySelectorAll(sel) { const last = sel.trim().split(/\s+/).pop(); return this.all().filter((n) => n.matches(last)); }
}

function page(codes) {
  const body = new Node_("body"); const byId = {};
  const add = (tag, id, attrs) => { const n = new Node_(tag); n.attrs.id = id; Object.assign(n.attrs, attrs); body.appendChild(n); byId[id] = n; return n; };
  add("div", "map-app", { "data-files": "https://files.test/coverage/", "data-states": codes.join(" ") });
  ["state-lines", "map", "shapes", "town-results", "town-card", "csv-links", "updated", "map-message", "search-status"].forEach((id) => add(id === "map" ? "svg" : "ul", id));
  add("input", "town-search");
  ["hatch", "dots"].forEach((id) => { const p = add("pattern", id); [["rect", "bg"], ["rect", "stripe"], ["circle", ""]].forEach(([t, k]) => { const n = new Node_(t); n.attrs.class = k; p.appendChild(n); }); });
  byId["csv-links"].appendChild(Object.assign(new Node_("li"), { attrs: { "data-csv": codes[0] } })).appendChild(Object.assign(new Node_("a"), { _text: codes[0].toUpperCase() }));
  const doc = { getElementById: (id) => (id === "map-app" ? byId[id] : body.all().find((n) => n.attrs.id === id) || null),
    createElement: (t) => new Node_(t), createElementNS: (_, t) => new Node_(t), createTextNode: (t) => Object.assign(new Node_("#text"), { _text: t }),
    createDocumentFragment: () => Object.assign(new Node_("#frag"), { isFragment: true }), querySelectorAll: (s) => body.querySelectorAll(s) };
  return { doc, byId, body };
}

const topology = { type: "Topology", transform: { scale: [1, 1], translate: [0, 0] }, bbox: [0, 0, 10, 10], arcs: [[[0, 0], [10, 0], [0, 10]]],
  objects: { x: { type: "GeometryCollection", geometries: [{ type: "Polygon", id: "2500001", arcs: [[0]] }] } } };
const coverageFile = { generated: "2026-12-15", counts: { municipalities: 1, population: 10, population_held: 10, held: 1, held_scanned: 0, blocked: 0, not_online: 0, not_in_archive: 0 },
  towns: [{ geoid: "2500001", name: "Gloucester", status: "held", site: null, population: 10, sources: [] }] };

function fakeFetch(fail) {
  const calls = [];
  const f = (url, options) => { calls.push({ url, options });
    if (fail.has(url)) return Promise.resolve({ ok: false, status: 503 });
    return Promise.resolve({ ok: true, json: () => Promise.resolve(url.includes("geometry/") ? topology : coverageFile) }); };
  f.calls = calls; return f;
}
const env = (fetch) => ({ fetch, addEventListener() {}, matchMedia: () => ({ matches: true }) });

test("more states than REGION_MAX: there is no All-states line, and a state still renders", async () => {
  const codes = ["ct", "de", "fl", "ga", "hi", "id", "il", "ma", "ri"];
  const { doc, byId } = page(codes);
  const app = c.mount(doc, env(fakeFetch(new Set())));
  await app.ready;
  assert.equal(doc.getElementById("all-text"), null);
  assert.deepEqual(app.failed, {});
  assert.match(doc.getElementById("text-ct").textContent, /^1 town\. Covers 100% of residents/);
  assert.equal(byId["map-message"].hidden, true);
  assert.equal(byId["csv-links"].querySelector("a").textContent, "Connecticut"); // the page's own link gets the name
  assert.equal(byId["csv-links"].querySelectorAll("li").length, 1); // no duplicate
});

test("a failed load says so in the state's line, and a successful retry clears it", async () => {
  const fail = new Set(["https://files.test/coverage/ri.json"]);
  const fetch = fakeFetch(fail);
  const { doc, byId } = page(["ri", "ct"]);
  const app = c.mount(doc, env(fetch));
  await app.ready;
  assert.equal(app.failed.ri, true);
  assert.equal(byId["map-message"].hidden, false);
  assert.match(byId["map-message"].textContent, /Rhode Island couldn't be loaded \(503\)/);
  assert.equal(doc.getElementById("text-ri").textContent, "The counts couldn't be loaded.");
  assert.ok(fetch.calls.every((k) => k.options && (!k.options.signal || typeof k.options.signal === "object")));
  assert.ok(fetch.calls.every((k) => k.options.signal === undefined || typeof k.options.signal === "object")); // a timeout signal where the runtime has one
  assert.ok(fetch.calls.some((k) => k.options.signal), "a timeout signal is sent");
  fail.delete("https://files.test/coverage/ri.json"); // the file is back
  await app.setFocus("ri");
  assert.deepEqual(app.failed, {});
  assert.equal(byId["map-message"].hidden, true);
  assert.match(doc.getElementById("text-ri").textContent, /^1 town\. Covers 100% of residents/);
});
