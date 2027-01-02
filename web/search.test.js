import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { normalise, matchLocal, photonUrl, photonLang, photonRow, photonTarget,
         photonResults, PHOTON_ENDPOINT, PHOTON_LANGS, PHOTON_LIMIT,
         LOCAL_MIN_CHARS, PHOTON_MIN_CHARS, LOCAL_LIMIT, PHOTON_TIMEOUT_MS,
         retryOnce, geocodeUrl, geoapifyFeatures, geoapifyFirst, GEOCODE_PATH,
         GEOAPIFY_TIMEOUT_MS, GEOAPIFY_REST_MS, GEOAPIFY_QUOTA_REST_MS } from "./search.js";
import { LANGS, STRINGS, DEFAULT_LANG } from "./i18n.js";

const table = (name, lat, lon, extra = {}) => ({ name, lat, lon, status: "accessible", ...extra });

// Hamburg Rathaus and its surroundings; the centre is the Rathausmarkt.
const CENTRE = { lat: 53.55, lon: 9.993 };

test("normalise folds case and diacritics, both sides of the comparison", () => {
  assert.equal(normalise("Mühlenkamp"), "muhlenkamp");
  assert.equal(normalise("NÁMĚSTÍ"), "namesti");
  assert.equal(normalise("Åre"), "are");
  assert.equal(normalise(null), "");
  // Greek and Cyrillic have no Latin fold to make; they only lower-case.
  assert.equal(normalise("Αθήνα"), "αθηνα");
});

test("normalise folds letters NFD leaves alone, and full-width Latin", () => {
  // No mark to strip on these: each is its own letter, typed on a phone
  // keyboard as the ASCII spelling.
  assert.equal(normalise("Großmann"), "grossmann");
  assert.equal(normalise("Łódź"), "lodz");
  assert.equal(normalise("København"), "kobenhavn");
  assert.equal(normalise("ｒｅｗｅ"), "rewe");
  const near = { lat: 52, lon: 13 };
  const pins = [
    { name: "Łódź Kaliska", lat: 51.76, lon: 19.43, status: "unknown" },
    { name: "København H", lat: 55.67, lon: 12.56, status: "unknown" },
    { name: "Bäckerei Großmann", lat: 52.5, lon: 13.4, status: "unknown" },
    { name: "Rewe", lat: 52.4, lon: 13.3, status: "unknown" },
  ];
  const names = (q) => matchLocal(pins, [], q, near).map((h) => h.obj.name);
  assert.deepEqual(names("lodz"), ["Łódź Kaliska"]);
  assert.deepEqual(names("kobenhavn"), ["København H"]);
  assert.deepEqual(names("gross"), ["Bäckerei Großmann"]);
  assert.deepEqual(names("ｒｅｗｅ"), ["Rewe"]);
});

test("matchLocal: substring, diacritic-blind, nearest to the map centre first", () => {
  const tables = [
    table("Rewe City", 53.60, 9.993),      // ~5.6 km north
    table("Mühlenkamp Rewe", 53.56, 9.993),  // ~1.1 km north
    table("Edeka", 53.551, 9.993),
  ];
  const hits = matchLocal(tables, [], "rewe", CENTRE);
  assert.deepEqual(hits.map((h) => h.obj.name), ["Mühlenkamp Rewe", "Rewe City"]);
  assert.deepEqual(hits.map((h) => h.kind), ["table", "table"]);
  // Typed without the umlaut, which is what a phone keyboard gives you.
  assert.deepEqual(matchLocal(tables, [], "muhlen", CENTRE).map((h) => h.obj.name),
    ["Mühlenkamp Rewe"]);
});

test("matchLocal: the play-place prospects are searched too, and say which they are", () => {
  const places = [{ name: "Rewe Spielecke", lat: 53.552, lon: 9.993 }];
  const hits = matchLocal([table("Rewe City", 53.60, 9.993)], places, "rewe", CENTRE);
  assert.deepEqual(hits.map((h) => h.kind), ["place", "table"]);
});

test("matchLocal: nothing under two characters, at most three rows, no nameless pin", () => {
  const many = Array.from({ length: 10 }, (_, i) => table(`Rewe ${i}`, 53.55 + i / 100, 9.993));
  assert.deepEqual(matchLocal(many, [], "r", CENTRE), []);
  assert.equal(matchLocal(many, [], "re", CENTRE).length, LOCAL_LIMIT);
  // A pin with no name, or no coordinates, can never be a row.
  assert.deepEqual(matchLocal([table(null, 53.55, 9.993), table("Rewe", NaN, 9.993)],
    [], "rewe", CENTRE), []);
  // A missing list is not a crash: the dataset may not have loaded yet.
  assert.deepEqual(matchLocal(null, undefined, "rewe", CENTRE), []);
});

test("photonUrl: the bias is the map centre rounded to about 10 km, never a GPS fix", () => {
  const url = new URL(photonUrl("rathaus", { lang: "de", lat: 53.55123, lon: 9.99321, zoom: 14.7 }));
  assert.equal(url.origin + url.pathname, PHOTON_ENDPOINT);
  assert.equal(url.searchParams.get("q"), "rathaus");
  assert.equal(url.searchParams.get("limit"), String(PHOTON_LIMIT));
  assert.equal(url.searchParams.get("lang"), "de");
  // One decimal: 53.55123 must never leave as anything a house could be found at.
  assert.equal(url.searchParams.get("lat"), "53.6");
  assert.equal(url.searchParams.get("lon"), "10.0");
  assert.equal(url.searchParams.get("zoom"), "15");
  // No centre yet (a map that has not painted): no bias at all, not a 0/0 one
  // off the coast of Africa.
  const bare = new URL(photonUrl("rathaus", {}));
  assert.equal(bare.searchParams.get("lat"), null);
  assert.equal(bare.searchParams.get("lon"), null);
  assert.equal(bare.searchParams.get("zoom"), null);
});

test("photonUrl: lang goes only where Photon has translations", () => {
  assert.deepEqual(PHOTON_LANGS, ["de", "en", "fr"]);
  for (const l of PHOTON_LANGS) assert.equal(photonLang(l), l);
  // Every other UI language falls back to the local name rather than telling
  // komoot which of the 32 the reader picked.
  for (const l of LANGS.filter((x) => !PHOTON_LANGS.includes(x))) {
    assert.equal(photonLang(l), null, l);
    assert.equal(new URL(photonUrl("x", { lang: l })).searchParams.get("lang"), null, l);
  }
});

test("photonUrl is the one place the bias is rounded, and one decimal is all that leaves", () => {
  // The centre is not always somewhere the reader chose: after the locate
  // button, or on a map that opened at their position, it is roughly where
  // they are standing. The rounding is therefore the whole protection, so it
  // is pinned to a literal pair rather than to "it calls toFixed somewhere".
  const u = new URL(photonUrl("x", { lat: 53.5511, lon: 9.9937 })).searchParams;
  assert.equal(u.get("lat"), "53.6");
  assert.equal(u.get("lon"), "10.0");
  // Southern and western hemispheres, a pair that rounds across zero, and one
  // that rounds up to a whole degree: never more than one decimal, ever.
  for (const [lat, lon] of [[-53.5511, -9.9937], [0.04, -0.06], [47.999, 179.96]]) {
    const p = new URL(photonUrl("x", { lat, lon })).searchParams;
    for (const k of ["lat", "lon"])
      assert.match(p.get(k), /^-?\d+\.\d$/, `${k}=${p.get(k)} carries more than one decimal`);
  }
  // ...and web/app.js hands the centre over untouched. Rounding in two places
  // is two rules that can drift apart, and the one that drifts is the one
  // nobody wrote a test for.
  const call = /photonUrl\([^)]*\)/.exec(
    readFileSync(new URL("./app.js", import.meta.url), "utf8"))?.[0] ?? "";
  assert.match(call, /lat: c\.lat, lon: c\.lng/);
  assert.equal(/toFixed|Math\.round/.test(call), false, "the centre must reach photonUrl unrounded");
});

test("the pages promise what the code does: the fix is not sent, the centre is rounded", () => {
  // Both pages used to say the reader's location was "never part of it", which
  // stops being true the moment the map is centred on them — after the locate
  // button, or on a map opened at their position. The narrower claim is the
  // true one, and the ~10 km the rounding buys has to be named with it.
  for (const f of ["./datenschutz.html", "./datenschutz-en.html"]) {
    const html = readFileSync(new URL(f, import.meta.url), "utf8");
    assert.equal(/Standort ist daran niemals beteiligt|location is never part of it/.test(html),
      false, `${f} still claims the reader's position is never involved`);
    assert.match(html, /nie gesendet|never sent/, f);
    assert.match(html, /10 km/, f);
  }
});

test("photonUrl: the endpoint is one constant a proxy can replace", () => {
  const src = readFileSync(new URL("./search.js", import.meta.url), "utf8")
    + readFileSync(new URL("./app.js", import.meta.url), "utf8");
  const hosts = [...src.matchAll(/photon\.komoot\.io/g)];
  assert.equal(hosts.length, 1, "photon.komoot.io must appear once, in PHOTON_ENDPOINT");
  assert.equal(photonUrl("x", { endpoint: "/geocode" }).startsWith("/geocode?"), true);
});

test("every Photon request goes through photonJson, the one place with a time limit", () => {
  // fetch() waits for minutes on a server that took the request and says
  // nothing, and the field then looked dead (Dec 2026).
  assert.ok(PHOTON_TIMEOUT_MS >= 5000 && PHOTON_TIMEOUT_MS <= 10000);
  const app = readFileSync(new URL("./app.js", import.meta.url), "utf8");
  const helper = /async function photonJson\([\s\S]*?\n\}/.exec(app)?.[0] ?? "";
  assert.match(helper, /setTimeout\(\(\) => ctrl\.abort\(\), PHOTON_TIMEOUT_MS\)/);
  assert.equal([...app.matchAll(/`photon \$\{res\.status\}`/g)].length, 1);
  assert.equal([...app.matchAll(/await photonJson\(/g)].length, 2, "the search field and the add dialog");
});

// The live shape, copied from photon.komoot.io on 21 Sep 2026
// (?q=hamburg rathaus&limit=3&lang=de&lat=53.55&lon=9.99&zoom=12). The town
// hall really does come back twice — once as amenity=townhall, once as
// office=government — which is why photonResults deduplicates.
const LIVE = {
  type: "FeatureCollection",
  features: [
    { type: "Feature", properties: { osm_type: "W", osm_id: 142944431, osm_key: "amenity", osm_value: "townhall", type: "house", housenumber: "1", name: "Rathaus", street: "Rathausmarkt", district: "Altstadt", city: "Hamburg", country: "Deutschland", postcode: "20095", countrycode: "DE", extent: [9.9915642, 53.5509132, 9.9931776, 53.5499029] }, geometry: { type: "Point", coordinates: [9.9925658, 53.5503287] } },
    { type: "Feature", properties: { osm_type: "W", osm_id: 142944431, osm_key: "office", osm_value: "government", type: "house", housenumber: "1", name: "Rathaus", street: "Rathausmarkt", district: "Altstadt", city: "Hamburg", country: "Deutschland", postcode: "20095", countrycode: "DE", extent: [9.9915642, 53.5509132, 9.9931776, 53.5499029] }, geometry: { type: "Point", coordinates: [9.9925658, 53.5503287] } },
    { type: "Feature", properties: { osm_type: "N", osm_id: 6284717662, osm_key: "railway", osm_value: "station", type: "house", name: "Rathaus", street: "Rathausmarkt", district: "Altstadt", city: "Hamburg", country: "Deutschland", postcode: "20095", countrycode: "DE" }, geometry: { type: "Point", coordinates: [9.9940526, 53.550371] } },
  ],
};

test("photonRow: the name, then the next two levels that are not already in it", () => {
  assert.deepEqual(photonRow(LIVE.features[0]),
    { name: "Rathaus", context: "Rathausmarkt 1, Hamburg" });
  // A city names itself: its own state repeats the name and is dropped.
  assert.deepEqual(
    photonRow({ properties: { name: "Hamburg", state: "Hamburg", country: "Deutschland", type: "city" } }),
    { name: "Hamburg", context: "Deutschland" });
  // A country has nothing above it.
  assert.deepEqual(
    photonRow({ properties: { name: "Portugal", country: "Portugal", type: "country" } }),
    { name: "Portugal", context: "" });
  // An address with no name of its own is its street.
  assert.deepEqual(
    photonRow({ properties: { street: "Rathausmarkt", housenumber: "1", city: "Hamburg", type: "house" } }),
    { name: "Rathausmarkt 1", context: "Hamburg" });
  assert.deepEqual(photonRow(null), { name: "", context: "" });
});

// A bounds [[w, s], [e, n]] holds a [lon, lat].
const holds = ([[w, s], [e, n]], [lon, lat]) => w <= lon && lon <= e && s <= lat && lat <= n;

test("photonTarget: an extent sizes the view around the point", () => {
  // Photon's extent is [west, north, east, south]; a bounds is [[w,s],[e,n]].
  const hall = photonTarget(LIVE.features[0]);
  assert.deepEqual(hall.center, [9.9925658, 53.5503287]);
  const outline = [[9.9915642, 53.5499029], [9.9931776, 53.5509132]];
  assert.ok(holds(hall.bounds, hall.center), "the box holds the point");
  assert.ok(holds(outline, hall.bounds[0]) && holds(outline, hall.bounds[1]), "and stays inside the extent");
  // Hamburg as photon.komoot.io returned it on 4 Nov 2026 (?q=Hamburg): the
  // extent reaches Neuwerk at 8.10°E, so its middle is 9.21°E, ~50 km west of
  // the city. The view takes in the whole city, Rissen to Wohldorf-Ohlstedt,
  // and leaves the island out.
  const hamburg = photonTarget({ properties: { type: "city", extent: [8.1044993, 54.02765, 10.3252805, 53.3951118] },
    geometry: { type: "Point", coordinates: [10.0013165, 53.5501721] } });
  assert.deepEqual(hamburg.center, [10.0013165, 53.5501721]);
  assert.ok(holds(hamburg.bounds, [9.7301155, 53.5847]), "Rissen is in");
  assert.ok(holds(hamburg.bounds, [10.1306, 53.7394378]), "Wohldorf-Ohlstedt is in");
  assert.ok(!holds(hamburg.bounds, [8.5181118, 53.9124807]), "Neuwerk is out");
  // The Netherlands (?q=Netherlands, 4 Nov 2026): the extent reaches Aruba at
  // 70°W and the point sits 1.6° from the east edge, but Zeeland lies 2.3° west.
  const nl = photonTarget({ properties: { type: "country", extent: [-70.2695876, 53.748815, 7.2274985, 11.777] },
    geometry: { type: "Point", coordinates: [5.6343227, 52.2434979] } });
  assert.ok(holds(nl.bounds, [3.3707939, 51.3685463]), "Cadzand is in");
  assert.ok(!holds(nl.bounds, [-68.27, 12.15]), "Bonaire is out");
  // A point on or outside its own extent says nothing about size: the zoom by level.
  assert.deepEqual(photonTarget({ properties: { type: "city", extent: [0, 1, 1, 0] },
    geometry: { type: "Point", coordinates: [1, 0.5] } }), { center: [1, 0.5], zoom: 12 });
  // An extent with no point still fits.
  assert.deepEqual(photonTarget({ properties: { extent: [0, 1, 1, 0] } }), { bounds: [[0, 0], [1, 1]] });
});

test("photonTarget: an extent spanning the globe flies to the zoom by level", () => {
  // France (?q=France and ?q=Frankreich, 4 Nov 2026) reaches Wallis and Futuna
  // and New Caledonia, either side of the antimeridian; any box around the
  // point is the whole world.
  assert.deepEqual(photonTarget({ properties: { type: "country", extent: [-178.3873749, 51.3055721, 172.3057152, -50.2187169] },
    geometry: { type: "Point", coordinates: [1.8883335, 46.603354] } }), { center: [1.8883335, 46.603354], zoom: 5 });
  assert.deepEqual(photonTarget({ properties: { type: "country", extent: [-180, 71.5889534, 180, -14.7608358] },
    geometry: { type: "Point", coordinates: [-100.445882, 39.7837304] } }), { center: [-100.445882, 39.7837304], zoom: 5 });
});

test("photonTarget: everything without an extent flies to a zoom by level", () => {
  assert.deepEqual(photonTarget(LIVE.features[2]),
    { center: [9.9940526, 53.550371], zoom: 17 });
  const at = (type) => photonTarget({ properties: { type }, geometry: { type: "Point", coordinates: [0, 0] } }).zoom;
  assert.equal(at("city"), 12);
  assert.equal(at("country"), 5);
  assert.equal(at("something-new"), 12);
  // No geometry and no extent is not a row at all.
  assert.equal(photonTarget({ properties: { type: "city" } }), null);
});

test("photonResults: the live answer parses, and the doubled town hall is one row", () => {
  const rows = photonResults(LIVE);
  assert.equal(rows.length, 2);
  assert.equal(rows[0].name, "Rathaus");
  assert.equal(rows[0].context, "Rathausmarkt 1, Hamburg");
  assert.deepEqual(rows[0].target, photonTarget(LIVE.features[0]));
  assert.equal(rows[1].target.zoom, 17);
});

test("photonResults: anything that is not a FeatureCollection is no results, not a crash", () => {
  // A throttled Photon can answer 200 with a body that is not what we asked
  // for; the field has to read that as "nothing found" and keep the map's own
  // matches on screen.
  for (const bad of [null, undefined, {}, { features: "no" }, { features: [null, 7] },
                     { features: [{ properties: { type: "city" } }] }])
    assert.deepEqual(photonResults(bad), []);
  assert.equal(photonResults({ features: Array(20).fill(LIVE.features[2]) }).length, 1);
});

test("the search strings exist in every language, and none of them is a template", () => {
  const keys = ["searchPlaceholder", "ariaSearchClear", "searchOnMap",
                "searchWorld", "searchNone", "searchFailed"];
  for (const key of keys) {
    assert.ok(STRINGS[DEFAULT_LANG][key], `${key} missing from the default language`);
    for (const lang of LANGS) {
      const s = STRINGS[lang][key];
      assert.ok(s && s.trim(), `${lang}.${key} is empty`);
      assert.equal(/\{/.test(s), false, `${lang}.${key} carries a token nothing fills`);
    }
  }
});

test("the field does not ask a third party before the third character", () => {
  // Two characters search this map's own places, which costs nothing and
  // sends nothing; the geocoder waits for three. The Datenschutz says so in
  // those words, so the constants and the page have to agree.
  assert.equal(LOCAL_MIN_CHARS, 2);
  assert.equal(PHOTON_MIN_CHARS, 3);
  const dse = readFileSync(new URL("./datenschutz.html", import.meta.url), "utf8");
  assert.match(dse, /ab dem dritten Zeichen/);
  assert.match(dse, /komoot GmbH/);
  assert.match(dse, /https:\/\/www\.komoot\.com\/privacy/);
});

test("matchLocal: the cached folded name follows a rename, so results never go stale", () => {
  const pin = { name: "Rewe Markt", lat: 53.55, lon: 9.99, status: "accessible" };
  assert.equal(matchLocal([pin], [], "rewe", CENTRE).length, 1);
  assert.equal(matchLocal([pin], [], "rewe", CENTRE).length, 1);   // served from the cache
  pin.name = "Café Müller";
  assert.equal(matchLocal([pin], [], "rewe", CENTRE).length, 0);
  assert.equal(matchLocal([pin], [], "muller", CENTRE).length, 1);
});

test("a failed Photon request is tried once more, an aborted one is not", async () => {
  const run = async (failures, signal = new AbortController().signal) => {
    let calls = 0;
    const out = await retryOnce(async () => {
      if (++calls <= failures) throw new Error("photon 503");
      return "rows";
    }, signal, 0).catch(() => "failed");
    return [out, calls];
  };
  assert.deepEqual(await run(0), ["rows", 1]);
  assert.deepEqual(await run(1), ["rows", 2]);
  assert.deepEqual(await run(2), ["failed", 2]);
  assert.deepEqual(await run(1, AbortSignal.abort()), ["failed", 1]);
});

// The 8 s limit aborts: the wait before the second try must not outlast it.
test("an abort ends the retry wait at once", async () => {
  const ctrl = new AbortController(), started = Date.now();
  setTimeout(() => ctrl.abort(), 10);
  await retryOnce(async () => { throw new Error("photon 503"); }, ctrl.signal, 2000).catch(() => {});
  assert.ok(Date.now() - started < 1000);
});

// ---- Geoapify ----

test("geocodeUrl: our own path, the centre rounded like Photon's, the site language", () => {
  const url = geocodeUrl("Rathaus & Co", { lang: "no", lat: 53.5511, lon: 9.9937 });
  assert.equal(url, "geocode?text=Rathaus+%26+Co&lang=no&lat=53.6&lon=10.0");
  assert.equal(GEOCODE_PATH, "geocode");
  // The proxy takes two letters, and every language of the site is such a code.
  for (const l of LANGS) assert.match(l, /^[a-z]{2}$/);
  const app = readFileSync(new URL("./app.js", import.meta.url), "utf8");
  // The store app has its own origin, so it asks the site.
  assert.match(app, /resolveDataUrl\(geocodeUrl\(q, \{ lang, lat: c\.lat, lon: c\.lng \}\), isNative\(\), SITE\)/);
  // The browser never talks to Geoapify, and holds no key.
  const src = app + readFileSync(new URL("./search.js", import.meta.url), "utf8");
  assert.equal(/api\.geoapify\.com|apiKey/.test(src), false);
  const html = readFileSync(new URL("./index.html", import.meta.url), "utf8");
  assert.match(html, /id="search-input" maxlength="200"/);   // the proxy refuses longer
});

const answer = (...results) => photonResults(geoapifyFeatures({ results }));

test("a Geoapify city fits its bbox, a house without one zooms by level", () => {
  const [city, house] = answer(
    { place_id: "a", result_type: "city", name: "Musterstadt", city: "Musterstadt", state: "Musterland",
      country: "Deutschland", lon: 10, lat: 53.5, bbox: { lon1: 9.8, lat1: 53.4, lon2: 10.2, lat2: 53.6 } },
    { place_id: "b", result_type: "building", street: "Musterweg", housenumber: "7", city: "Musterstadt",
      country: "Deutschland", lon: 10.01, lat: 53.51 });
  assert.equal(city.name, "Musterstadt");
  assert.equal(city.context, "Musterland, Deutschland");
  assert.deepEqual(city.target.center, [10, 53.5]);
  const [[w, s], [e, n]] = city.target.bounds;
  assert.ok(w < 10 && e > 10 && s < 53.5 && n > 53.5);
  assert.equal(house.name, "Musterweg 7");
  assert.equal(house.context, "Musterstadt, Deutschland");
  assert.deepEqual(house.target, { center: [10.01, 53.51], zoom: 17 });
  // lon1/lat1 is south-west, Photon's extent is [west, north, east, south].
  const { extent } = geoapifyFeatures({ results: [{ bbox: { lon1: 1, lat1: 2, lon2: 3, lat2: 4 } }] })
    .features[0].properties;
  assert.deepEqual(extent, [1, 4, 3, 2]);
});

test("a Geoapify answer with missing fields, duplicates or junk", () => {
  const district = { place_id: "d", result_type: "suburb", suburb: "Nordviertel", city: "Musterstadt", lon: 1, lat: 2 };
  const rows = answer(district, district,
    { place_id: "e", result_type: "city", city: "Ohne Punkt" },      // nowhere to go
    { place_id: "f", result_type: "unknown", lon: 1, lat: 2 },        // nothing to call it
    null, "x",
    { lon: 3, lat: 4, name: "Nur Name" });
  assert.deepEqual(rows.map((r) => r.name), ["Nordviertel", "Nur Name"]);
  assert.deepEqual(rows[0].target, { center: [1, 2], zoom: 14 });
  assert.deepEqual(answer(), []);
  for (const junk of [null, "<html>", {}, { results: "no" }, { statusCode: 401 }])
    assert.throws(() => geoapifyFeatures(junk), /unreadable/);
});

// A fetch that never answers, ended only by its signal.
const silent = (signal) => new Promise((_, reject) =>
  signal.addEventListener("abort", () => reject(new Error("aborted"))));
const backup = async () => "photon";
const ask = (geoapify, state = { restUntil: 0 }, signal = new AbortController().signal, opts = {}) =>
  geoapifyFirst(geoapify, backup, signal, state, { timeoutMs: 20, now: () => 1000, ...opts });

test("Geoapify first: success, empty answer, error, silence", async () => {
  const state = { restUntil: 0 };
  assert.equal(await ask(async () => "geo", state), "geo");
  assert.deepEqual(await ask(async () => [], state), []);   // an answer, no fallback
  assert.equal(state.restUntil, 0);
  for (const failing of [async () => { throw new Error("geoapify 429"); }, silent]) {
    const s = { restUntil: 0 };
    assert.equal(await ask(failing, s), "photon");
    assert.equal(s.restUntil, 1000 + GEOAPIFY_REST_MS);
  }
  assert.equal(GEOAPIFY_TIMEOUT_MS, 2500);
  assert.equal(GEOAPIFY_REST_MS, 5 * 60 * 1000);
});

test("typing on is not a failure, and asks Photon nothing", async () => {
  const ctrl = new AbortController(), state = { restUntil: 0 };
  let asked = 0;
  setTimeout(() => ctrl.abort(), 5);
  await assert.rejects(geoapifyFirst(silent, async () => asked++, ctrl.signal, state, { timeoutMs: 1000 }));
  assert.deepEqual([asked, state.restUntil], [0, 0]);
});

test("after a failure Photon alone, then Geoapify again", async () => {
  const state = { restUntil: 0 };
  let calls = 0, clock = 0;
  const flaky = async () => { if (!calls++) throw new Error("down"); return "geo"; };
  const at = (t) => { clock = t; return ask(flaky, state, undefined, { now: () => clock }); };
  assert.equal(await at(0), "photon");
  assert.equal(await at(GEOAPIFY_REST_MS - 1), "photon");
  assert.equal(calls, 1);
  assert.equal(await at(GEOAPIFY_REST_MS), "geo");
});

test("a used-up quota or a missing key rests Geoapify for half an hour", async () => {
  assert.equal(GEOAPIFY_QUOTA_REST_MS, 30 * 60 * 1000);
  for (const status of [429, 503, 502, 404]) {
    const state = { restUntil: 0 };
    assert.equal(await ask(async () => { throw Object.assign(new Error("x"), { status }); }, state), "photon");
    assert.equal(state.restUntil,
      1000 + (status === 429 || status === 503 ? GEOAPIFY_QUOTA_REST_MS : GEOAPIFY_REST_MS), String(status));
  }
});

test("Geoapify's credit is in both pages", () => {
  for (const f of ["./index.html", "./index-en.html"])
    assert.match(readFileSync(new URL(f, import.meta.url), "utf8"),
      / · Powered by <a href="https:\/\/www\.geoapify\.com\/">Geoapify<\/a>/);
});

test("both privacy pages name both geocoders", () => {
  for (const f of ["./datenschutz.html", "./datenschutz-en.html"]) {
    const html = readFileSync(new URL(f, import.meta.url), "utf8");
    for (const what of ["KEPTAGO LTD", "https://www.geoapify.com/privacy-policy/", "Geoapify", "komoot GmbH"])
      assert.ok(html.includes(what), `${f}: ${what}`);
  }
});
