/* The coverage map (publick.org/coverage/).

   The states come from the page (data-states, filled by scripts/build_home.py from the geometry files under
   geometry/). Each state's coverage file (files.publick.org/coverage/<st>.json, written by the nightly coverage job)
   and its shapes (geometry/<st>.json, from the Census Bureau, scripts/build_coverage_geometry.py) are fetched when
   the page needs them; a town's boards (coverage/<st>/<geoid>.json) only when its card is opened.
   The functions at the top are pure and tested (scripts/coverage_page.test.js); the rest draws the page. */

"use strict";

var STATE_NAMES = {
  al: "Alabama", ak: "Alaska", az: "Arizona", ar: "Arkansas", ca: "California", co: "Colorado", ct: "Connecticut",
  de: "Delaware", dc: "District of Columbia", fl: "Florida", ga: "Georgia", hi: "Hawaii", id: "Idaho", il: "Illinois",
  "in": "Indiana", ia: "Iowa", ks: "Kansas", ky: "Kentucky", la: "Louisiana", me: "Maine", md: "Maryland",
  ma: "Massachusetts", mi: "Michigan", mn: "Minnesota", ms: "Mississippi", mo: "Missouri", mt: "Montana",
  ne: "Nebraska", nv: "Nevada", nh: "New Hampshire", nj: "New Jersey", nm: "New Mexico", ny: "New York",
  nc: "North Carolina", nd: "North Dakota", oh: "Ohio", ok: "Oklahoma", or: "Oregon", pa: "Pennsylvania",
  ri: "Rhode Island", sc: "South Carolina", sd: "South Dakota", tn: "Tennessee", tx: "Texas", ut: "Utah",
  vt: "Vermont", va: "Virginia", wa: "Washington", wv: "West Virginia", wi: "Wisconsin", wy: "Wyoming"
};

var STATUS = {
  site: { label: "Publick site", note: "Has its own Publick site, with plain-language summaries, and its agendas and minutes are in the archive." },
  held: { label: "Held", note: "Agendas and minutes are in the archive." },
  held_scanned: { label: "Held, mostly scans", note: "In the archive; over half the documents are scans, read by machine, so their text can have mistakes." },
  blocked: { label: "Blocked", note: "The source doesn't let Publick's reader in." },
  not_online: { label: "Not online", note: "The town posts no agendas or minutes online." },
  not_in_archive: { label: "Not in the archive", note: "Not in the archive." }
};
/* What shows for a source whose status the page doesn't know (a new one from the nightly job). */
var UNKNOWN_SOURCE = { label: "Status not shown", note: "This page doesn't show this source's status yet." };
var STATUS_ORDER = ["site", "held", "held_scanned", "blocked", "not_online", "not_in_archive"];

/* What the public says about a reason code, once the wording is chosen: { code: "text" }. A code with no entry
   shows only "Blocked" and the vendor. */
var REASON_TEXT = {};

var MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
var SCOPES = { town: "Town", school: "School", "state-portal": "State portal" };
var REGION_MAX = 8; /* up to this many states are drawn together; beyond it, one state at a time */

/* A status the page knows, or "not_in_archive" for one it doesn't (a new status written by the nightly job must not
   take the state down). */
function knownStatus(status) { return Object.prototype.hasOwnProperty.call(STATUS, status) ? status : "not_in_archive"; }

function stateName(code) { return STATE_NAMES[String(code).toLowerCase()] || String(code).toUpperCase(); }

function formatDate(iso) {
  var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso || "");
  return m ? MONTHS[Number(m[2]) - 1] + " " + Number(m[3]) + ", " + m[1] : "";
}

function plural(n, one, many) { return n.toLocaleString("en-US") + " " + (n === 1 ? one : (many || one + "s")); }

/* Share of a state's residents in towns the archive holds, as a whole percent; a share under 1% still shows as 1%. */
function percentCovered(counts) {
  if (!counts || !counts.population) return 0;
  var share = 100 * counts.population_held / counts.population;
  return share > 0 && share < 1 ? 1 : Math.round(share);
}

/* A town with a Publick site (an https `site`) shows as "site", whatever else the archive says of it, and counts once,
   under "site": its file status is kept as `file_status`, and the counts lose it from held or held_scanned
   (population_held already includes it). Safe to call twice. */
function applySite(coverage) {
  if (coverage.siteApplied) return coverage;
  var counts = coverage.counts;
  counts.site = 0;
  coverage.towns.forEach(function (town) {
    town.status = knownStatus(town.status);
    if (!(town.site && /^https:\/\//.test(town.site))) return;
    town.file_status = town.status;
    if (typeof counts[town.status] === "number" && counts[town.status] > 0) counts[town.status] -= 1;
    town.status = "site";
    counts.site += 1;
  });
  coverage.siteApplied = true;
  return coverage;
}

/* The one line of counts for a state. */
function stateLine(counts) {
  var parts = [];
  parts.push((counts.site || 0).toLocaleString("en-US") + " with a Publick site");
  parts.push(counts.held.toLocaleString("en-US") + " held");
  parts.push(counts.held_scanned.toLocaleString("en-US") + " held but mostly scans");
  parts.push(counts.blocked.toLocaleString("en-US") + " blocked");
  parts.push(counts.not_online.toLocaleString("en-US") + " not online");
  parts.push(counts.not_in_archive.toLocaleString("en-US") + " not in the archive");
  return "Covers " + percentCovered(counts) + "% of residents. " + parts.join(", ") + ".";
}

/* Towns whose name has the query as a word start, then those that contain it; at most `limit`. */
function searchTowns(towns, query, limit) {
  var q = String(query || "").trim().toLowerCase();
  if (!q) return [];
  var starts = [], contains = [];
  for (var i = 0; i < towns.length; i++) {
    var name = towns[i].name.toLowerCase();
    var at = name.indexOf(q);
    if (at < 0) continue;
    (at === 0 || name.charAt(at - 1) === " " ? starts : contains).push(towns[i]);
  }
  function byName(a, b) { return a.name < b.name ? -1 : a.name > b.name ? 1 : 0; }
  return starts.sort(byName).concat(contains.sort(byName)).slice(0, limit || 8);
}

/* A source, in words a reader needs: { title, status, text }. */
function describeSource(source) {
  var scope = SCOPES[source.scope] || source.scope;
  var title = scope + " " + source.kind;
  var count = source.documents ? (source.kind === "agendas" ? source.documents.agenda : source.documents.minutes) : null;
  var known = Object.prototype.hasOwnProperty.call(STATUS, source.status);
  var bits = [];
  if (source.status === "held" || source.status === "held_scanned") {
    if (count !== null) {
      var held = plural(count, "document");
      if (source.scanned) held += ", " + source.scanned.toLocaleString("en-US") + " scanned";
      bits.push(held);
    }
    if (source.first_document && source.last_document) {
      bits.push(formatDate(source.first_document) + " to " + formatDate(source.last_document));
    }
  } else if (source.status === "blocked") {
    bits.push(source.vendor ? "Vendor: " + source.vendor : "Vendor not known");
    if (REASON_TEXT[source.reason]) bits.push(REASON_TEXT[source.reason]);
    if (source.blocked_since) bits.push("blocked since " + formatDate(source.blocked_since));
  } else {
    bits.push(known ? STATUS[source.status].note : UNKNOWN_SOURCE.note);
  }
  if (source.platform && (source.status === "held" || source.status === "held_scanned")) bits.push(source.platform);
  return { title: title, status: known ? source.status : "unknown", label: known ? STATUS[source.status].label : UNKNOWN_SOURCE.label, text: bits.join(". ").replace(/\.\./g, ".") };
}

/* TopoJSON to { geoid: svg path }, with y turned over (projected y runs up) and coordinates rounded. */
function decodeTopology(topology) {
  var tf = topology.transform;
  var arcs = topology.arcs.map(function (arc) {
    var x = 0, y = 0;
    return arc.map(function (p) {
      if (tf) { x += p[0]; y += p[1]; return [x * tf.scale[0] + tf.translate[0], y * tf.scale[1] + tf.translate[1]]; }
      return [p[0], p[1]];
    });
  });
  function ring(indexes) {
    var points = [];
    indexes.forEach(function (i) {
      var arc = i < 0 ? arcs[~i].slice().reverse() : arcs[i];
      points = points.concat(points.length ? arc.slice(1) : arc);
    });
    return "M" + points.map(function (p) { return Math.round(p[0]) + " " + Math.round(-p[1]); }).join("L") + "Z";
  }
  var name = Object.keys(topology.objects)[0];
  var out = {};
  topology.objects[name].geometries.forEach(function (g) {
    var polygons = g.type === "Polygon" ? [g.arcs] : g.type === "MultiPolygon" ? g.arcs : [];
    out[g.id] = polygons.map(function (rings) { return rings.map(ring).join(""); }).join("");
  });
  return out;
}

/* [minX, minY, maxX, maxY] of a topology's bbox in the flipped drawing coordinates. */
function drawingBox(topology) {
  var b = topology.bbox;
  return [b[0], -b[3], b[2], -b[1]];
}

function mergeBoxes(boxes) {
  return boxes.reduce(function (a, b) {
    return a ? [Math.min(a[0], b[0]), Math.min(a[1], b[1]), Math.max(a[2], b[2]), Math.max(a[3], b[3])] : b;
  }, null);
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = { applySite: applySite, knownStatus: knownStatus, mount: mount, stateName: stateName, formatDate: formatDate, percentCovered: percentCovered, stateLine: stateLine,
    searchTowns: searchTowns, describeSource: describeSource, decodeTopology: decodeTopology, drawingBox: drawingBox,
    mergeBoxes: mergeBoxes, STATUS: STATUS, STATUS_ORDER: STATUS_ORDER, REGION_MAX: REGION_MAX };
}

/* ---------------------------------------------------------------- the page */

/* env: { fetch, addEventListener, matchMedia }, so a test can mount the page on a stand-in document. */
function mount(document, env) {
  var main = document.getElementById("map-app");
  if (!main) return null;
  var FILES = main.getAttribute("data-files").replace(/\/?$/, "/");
  var codes = main.getAttribute("data-states").split(/\s+/).filter(Boolean);
  var SVGNS = "http://www.w3.org/2000/svg";

  var els = {
    states: document.getElementById("state-lines"), svg: document.getElementById("map"), shapes: document.getElementById("shapes"),
    search: document.getElementById("town-search"), results: document.getElementById("town-results"),
    card: document.getElementById("town-card"), csv: document.getElementById("csv-links"), updated: document.getElementById("updated"),
    message: document.getElementById("map-message"), hatch: document.getElementById("hatch"), dots: document.getElementById("dots")
  };
  var loaded = {};   /* code -> { coverage, boxes } */
  var pending = {};  /* code -> promise */
  var paths = {};    /* geoid -> svg path */
  var townIndex = {}; /* geoid -> { town, state } */
  var focus = "all";
  var failed = {}; /* states whose files couldn't be loaded, so their message stays up */
  var selected = null;

  /* The documents host sends Access-Control-Allow-Origin only to a request that carries an Origin, and no
     Vary: Origin, so a copy cached from opening a file directly would fail here. "no-cache" revalidates (a 304
     on its ETag when unchanged), and the fresh response carries the header. */
  function get(url) {
    var options = url.indexOf(FILES) === 0 ? { cache: "no-cache" } : {};
    if (typeof AbortSignal !== "undefined" && AbortSignal.timeout) options.signal = AbortSignal.timeout(15000);
    return env.fetch(url, options).then(function (r) { if (!r.ok) throw new Error(String(r.status)); return r.json(); });
  }
  function el(tag, attrs, text) {
    var e = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) { e.setAttribute(k, attrs[k]); });
    if (text !== undefined) e.textContent = text;
    return e;
  }

  function loadState(code) {
    if (pending[code]) return pending[code];
    var p = Promise.all([get(FILES + code + ".json"), get("geometry/" + code + ".json")]).then(function (both) {
      var coverage = both[0], topology = both[1];
      var shapes = decodeTopology(topology);
      var ground = document.createDocumentFragment();
      Object.keys(shapes).forEach(function (geoid) {
        var path = document.createElementNS(SVGNS, "path");
        path.setAttribute("d", shapes[geoid]);
        path.setAttribute("class", "town none");
        path.setAttribute("data-geoid", geoid);
        paths[geoid] = path;
        ground.appendChild(path);
      });
      applySite(coverage);
      delete failed[code];
      coverage.towns.forEach(function (town) {
        townIndex[town.geoid] = { town: town, state: code };
        var path = paths[town.geoid];
        if (!path) return;
        path.setAttribute("class", "town " + town.status);
        var title = document.createElementNS(SVGNS, "title");
        title.textContent = town.name + ", " + code.toUpperCase() + ": " + STATUS[town.status].label;
        path.appendChild(title);
      });
      els.shapes.appendChild(ground);
      loaded[code] = { coverage: coverage, box: drawingBox(topology) };
      renderState(code);
      renderUpdated();
      if (focus === "all" || focus === code) fit();
    }).catch(function (err) {
      delete pending[code];
      failed[code] = true;
      var why = err && err.name === "TimeoutError" ? "it took too long" : (err && err.message) || "error";
      els.message.hidden = false;
      els.message.textContent = "The map for " + stateName(code) + " couldn't be loaded (" + why + "). Select its state to try again.";
      var line = document.getElementById("text-" + code);
      if (line) line.textContent = "The counts couldn't be loaded.";
      throw err;
    });
    pending[code] = p;
    return p;
  }

  /* One line a state, a button that brings the map to that state. */
  function buildStateLines() {
    var all = el("li");
    var allBtn = el("button", { type: "button", "data-state": "all", "aria-pressed": "true" });
    allBtn.appendChild(el("span", { "class": "state-name" }, "All states"));
    allBtn.appendChild(el("span", { "class": "state-text", id: "all-text" }, "Loading the counts."));
    all.appendChild(allBtn);
    if (codes.length <= REGION_MAX) els.states.appendChild(all); /* beyond it the states are drawn one at a time */
    codes.forEach(function (code) {
      var li = el("li");
      var b = el("button", { type: "button", "data-state": code, "aria-pressed": "false" });
      b.appendChild(el("span", { "class": "state-name" }, stateName(code)));
      b.appendChild(el("span", { "class": "state-text", id: "text-" + code }, "Loading the counts."));
      b.appendChild(el("span", { "class": "meter", "aria-hidden": "true" }, "")).appendChild(el("span", { id: "meter-" + code }));
      li.appendChild(b);
      els.states.appendChild(li);
    });
    els.states.addEventListener("click", function (e) {
      var b = e.target.closest("button[data-state]");
      if (b) setFocus(b.getAttribute("data-state"));
    });
  }

  function renderState(code) {
    var c = loaded[code].coverage.counts;
    document.getElementById("text-" + code).textContent = plural(c.municipalities, "town") + ". " + stateLine(c);
    document.getElementById("meter-" + code).style.width = percentCovered(c) + "%";
    var sum = { municipalities: 0, population: 0, population_held: 0, site: 0, held: 0, held_scanned: 0, blocked: 0, not_online: 0, not_in_archive: 0 };
    Object.keys(loaded).forEach(function (k) {
      Object.keys(sum).forEach(function (f) { sum[f] += loaded[k].coverage.counts[f] || 0; });
    });
    var all = document.getElementById("all-text"); /* absent when there are too many states to draw together */
    if (all) {
      var some = Object.keys(loaded).length < codes.length;
      all.textContent = plural(sum.municipalities, "town") + (some ? " so far" : "") + ". " + stateLine(sum);
    }
    /* The page already carries each state's CSV link (scripts/build_home.py), so it works without this script;
       here the link gets the state's name. */
    var existing = els.csv.querySelector('[data-csv="' + code + '"]');
    if (existing) {
      var a = existing.querySelector("a");
      if (a) a.textContent = stateName(code);
    } else {
      var li = el("li", { "data-csv": code });
      li.appendChild(el("a", { href: FILES + code + ".csv" }, stateName(code)));
      els.csv.appendChild(li);
    }
    if (!Object.keys(failed).length) els.message.hidden = true;
    var n = 0;
    Object.keys(loaded).forEach(function (k) { n += loaded[k].coverage.towns.length; });
    els.search.disabled = false;
    els.search.placeholder = "Town name";
    els.svg.setAttribute("aria-label", "Map of " + (focus === "all" ? "New England" : stateName(focus)) + " towns by what the archive holds, drawn from " + plural(n, "town") + ". The counts for each state are listed beside it, and the town search gives each town's sources.");
  }

  function renderUpdated() {
    var newest = "";
    Object.keys(loaded).forEach(function (k) { if (loaded[k].coverage.generated > newest) newest = loaded[k].coverage.generated; });
    els.updated.textContent = newest ? "Counts as of " + formatDate(newest) + "." : "";
  }

  function fit() {
    var boxes = [];
    Object.keys(loaded).forEach(function (k) { if (focus === "all" || focus === k) boxes.push(loaded[k].box); });
    var b = mergeBoxes(boxes);
    if (!b) return;
    var pad = Math.max(b[2] - b[0], b[3] - b[1]) * 0.02;
    var w = b[2] - b[0] + 2 * pad, h = b[3] - b[1] + 2 * pad;
    els.svg.setAttribute("viewBox", [b[0] - pad, b[1] - pad, w, h].join(" "));
    els.svg.style.aspectRatio = w + " / " + h;
    patternSizes(w);
  }

  /* The hatch and dots keep one size on screen, whatever the zoom: sized in map units from the drawn width. */
  function patternSizes(mapWidth) {
    var px = els.svg.getBoundingClientRect().width || 600;
    var unit = mapWidth / px; /* map units a screen pixel covers */
    [[els.hatch, 5], [els.dots, 5]].forEach(function (p) {
      p[0].setAttribute("width", p[1] * unit);
      p[0].setAttribute("height", p[1] * unit);
    });
    Array.prototype.forEach.call(document.querySelectorAll("#hatch .bg, #dots .bg"), function (r) {
      r.setAttribute("width", 5 * unit); r.setAttribute("height", 5 * unit);
    });
    var stripe = els.hatch.querySelector(".stripe");
    stripe.setAttribute("width", 2 * unit); stripe.setAttribute("height", 5 * unit);
    var dot = els.dots.querySelector("circle");
    dot.setAttribute("cx", 2.5 * unit); dot.setAttribute("cy", 2.5 * unit); dot.setAttribute("r", 1 * unit);
  }

  function setFocus(code) {
    focus = code;
    Array.prototype.forEach.call(els.states.querySelectorAll("button"), function (b) {
      b.setAttribute("aria-pressed", String(b.getAttribute("data-state") === code));
    });
    var needed = code === "all" ? (codes.length <= REGION_MAX ? codes : []) : [code];
    return Promise.all(needed.map(loadState).map(function (p) { return p.catch(function () {}); })).then(function () {
      fit();
      Array.prototype.forEach.call(els.shapes.querySelectorAll(".dim"), function (p) { p.classList.remove("dim"); });
      if (code !== "all") {
        Object.keys(paths).forEach(function (g) {
          if (!townIndex[g] || townIndex[g].state !== code) paths[g].classList.add("dim");
        });
      }
    });
  }

  function openCard(geoid) {
    var entry = townIndex[geoid];
    if (!entry) return;
    if (selected && paths[selected]) paths[selected].classList.remove("selected");
    selected = geoid;
    if (paths[geoid]) { paths[geoid].classList.add("selected"); els.shapes.appendChild(paths[geoid]); }
    var town = entry.town, status = STATUS[knownStatus(town.status)];
    var card = els.card;
    card.hidden = false;
    card.replaceChildren();
    card.appendChild(el("h2", { tabindex: "-1" }, town.name + ", " + entry.state.toUpperCase()));
    var badge = el("p", { "class": "card-status" });
    badge.appendChild(el("span", { "class": "swatch " + town.status, "aria-hidden": "true" }));
    badge.appendChild(el("strong", {}, status.label));
    badge.appendChild(document.createTextNode(". " + status.note + " " + plural(town.population || 0, "resident") + "."));
    card.appendChild(badge);
    if (town.site && /^https:\/\//.test(town.site)) {
      var p = el("p");
      p.appendChild(el("a", { href: town.site }, "Its Publick site"));
      card.appendChild(p);
    }
    if (town.sources.length) {
      var list = el("ul", { "class": "sources" });
      town.sources.forEach(function (s) {
        var d = describeSource(s);
        var li = el("li");
        li.appendChild(el("span", { "class": "swatch " + d.status, "aria-hidden": "true" }));
        var body = el("span");
        body.appendChild(el("strong", {}, d.title + ": "));
        body.appendChild(document.createTextNode(d.label + ". " + d.text));
        li.appendChild(body);
        list.appendChild(li);
      });
      card.appendChild(list);
    }
    if (town.status === "site" || town.status === "held" || town.status === "held_scanned") loadBoards(entry.state, town, card);
    var heading = card.querySelector("h2");
    heading.focus({ preventScroll: true });
    card.scrollIntoView({ block: "nearest", behavior: env.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
  }

  /* The town's boards: fetched when its card opens, never before. */
  function loadBoards(code, town, card) {
    var box = el("details", { "class": "boards" });
    var summary = el("summary", {}, "Boards");
    box.appendChild(summary);
    var status = el("p", { "class": "small" }, "Loading the boards.");
    box.appendChild(status);
    card.appendChild(box);
    get(FILES + code + "/" + encodeURIComponent(town.geoid) + ".json").then(function (detail) {
      if (selected !== town.geoid) return;
      summary.textContent = "Boards (" + detail.boards.length.toLocaleString("en-US") + ")";
      var ul = el("ul");
      detail.boards.forEach(function (b) {
        var li = el("li");
        li.appendChild(el("strong", {}, b.name));
        var bits = [plural(b.agendas, "agenda"), plural(b.minutes, "set of minutes", "sets of minutes")];
        if (b.last) bits.push("latest " + formatDate(b.last));
        li.appendChild(el("span", {}, " " + bits.join(", ")));
        ul.appendChild(li);
      });
      status.replaceWith(ul);
    }).catch(function () { status.textContent = "The boards couldn't be loaded."; });
  }

  function onSearch() {
    var towns = [];
    Object.keys(loaded).forEach(function (k) {
      loaded[k].coverage.towns.forEach(function (t) { towns.push({ name: t.name, geoid: t.geoid, status: t.status, state: k }); });
    });
    var found = searchTowns(towns, els.search.value, 8);
    els.results.replaceChildren();
    found.forEach(function (t) {
      var li = el("li");
      var b = el("button", { type: "button", "data-geoid": t.geoid });
      b.appendChild(el("span", { "class": "swatch " + t.status, "aria-hidden": "true" }));
      b.appendChild(document.createTextNode(t.name + ", " + t.state.toUpperCase() + " (" + STATUS[t.status].label + ")"));
      li.appendChild(b);
      els.results.appendChild(li);
    });
    document.getElementById("search-status").textContent = els.search.value.trim()
      ? (found.length ? plural(found.length, "town") + " found." : "No town by that name.") : "";
  }

  els.search.addEventListener("input", onSearch);
  els.results.addEventListener("click", function (e) {
    var b = e.target.closest("button[data-geoid]");
    if (b) openCard(b.getAttribute("data-geoid"));
  });
  els.svg.addEventListener("click", function (e) {
    var p = e.target.closest("path.town");
    if (p && townIndex[p.getAttribute("data-geoid")]) openCard(p.getAttribute("data-geoid"));
  });
  env.addEventListener("resize", function () { fit(); });

  buildStateLines();
  els.search.disabled = true;
  var first = codes.length <= REGION_MAX ? codes : codes.slice(0, 1);
  var started = codes.length > REGION_MAX ? setFocus(codes[0]) : null;
  var loads = first.map(function (c) { return loadState(c).catch(function () {}); });
  return { setFocus: setFocus, loadState: loadState, openCard: openCard, ready: Promise.all(loads.concat(started ? [started] : [])), loaded: loaded, failed: failed };
}

if (typeof document !== "undefined") mount(document, {
  fetch: function () { return fetch.apply(window, arguments); },
  addEventListener: function () { return window.addEventListener.apply(window, arguments); },
  matchMedia: function (q) { return matchMedia(q); }
});
