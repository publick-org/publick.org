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
