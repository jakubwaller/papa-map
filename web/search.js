// Pure logic for the search field — no DOM, no fetch, unit-tested via
// node --test. web/app.js owns the field, the dropdown and the keyboard;
// everything here is a function of its arguments.
//
// Two sources, one dropdown. The first is this map's own places, matched in
// memory against the GeoJSON that is already loaded: no request leaves the
// browser for it, which is what keeps the "nearest table" promise in the
// Datenschutz true for the search field as well. The second is the rest of
// the world, from a geocoder — because a parent planning a trip wants to look
// at Lisbon before they are standing in it, and this map has no street index
// of its own.
import { haversineKm } from "./datasource.js?v=app117";

// ---- The geocoders ----
// Geoapify first, Photon when it fails (geoapifyFirst below). The add dialog's
// nearby list is Photon only.
//
// Photon (komoot), not Nominatim. Nominatim's usage policy forbids
// autocomplete outright ("no heavy uses ... no bulk geocoding ... autocomplete
// search"), and a field that queries on every keystroke is exactly that.
// Photon is built for it — its own feature list says "search-as-you-type" —
// runs on the same OSM data, and its demo server is komoot's. Their terms are
// fair use and nothing more: "You are welcome to use the API for your project
// as long as the number of requests stay in a reasonable limit. Extensive
// usage will be throttled or completely banned. We do not give guarantees for
// availability and reserve the right to implement changes without notice."
// (https://github.com/komoot/photon, read 21 Sep 2026.) So: three characters
// before the first request, a debounce, one request in flight at a time, and
// a dropdown that still works from the map's own places when this answers
// nothing at all.
//
// One constant, on purpose. Swapping the public demo for a same-origin proxy
// on papamap.de — which is what an "extensive usage" mail would make us do —
// is then this line and the Datenschutz paragraph, not a hunt through app.js.
export const PHOTON_ENDPOINT = "https://photon.komoot.io/api/";

// Photon translates a name only into the languages its dumps carry: "The dumps
// contain names in English, German, French and local language"
// (komoot/photon README). Asking for anything else is not an error, it simply
// falls back — but sending `lang=ja` would be a claim about the reader we have
// no reason to send, so the parameter is left off and the local name comes
// back, which is what a sign in that street says anyway.
export const PHOTON_LANGS = ["de", "en", "fr"];

export function photonLang(lang) {
  return PHOTON_LANGS.includes(lang) ? lang : null;
}

// From two characters for the map's own places (free, in memory), from three
// before anything is sent anywhere.
export const LOCAL_MIN_CHARS = 2;
export const PHOTON_MIN_CHARS = 3;
export const LOCAL_LIMIT = 3;
export const PHOTON_LIMIT = 5;
export const PHOTON_DEBOUNCE_MS = 300;
// Photon normally answers in 2.5-4 s (measured 2 Oct 2026) and sometimes not
// at all. Twice the slow end of normal, then the field says it is unavailable.
export const PHOTON_TIMEOUT_MS = 8000;

// Photon throttles bursts with a 503 (seen 2 Jan 2027 after 7 quick requests),
// which someone typing slowly can cause alone. One more try, then "unavailable".
export const PHOTON_RETRY_MS = 1500;

export async function retryOnce(attempt, signal, ms = PHOTON_RETRY_MS) {
  try {
    return await attempt();
  } catch (err) {
    if (signal.aborted) throw err;
    await new Promise((resolve) => {
      setTimeout(resolve, ms);
      signal.addEventListener("abort", resolve, { once: true });
    });
    return attempt();   // aborted while waiting: fetch rejects without asking
  }
}

// Geoapify is asked through our own server (pipeline/geocode.py), which holds
// the key and stops before the free plan's daily limit. A relative path; the
// store app prefixes the site, as for the data files.
export const GEOCODE_PATH = "geocode";
// Geoapify normally answers in 0.3-0.9 s.
export const GEOAPIFY_TIMEOUT_MS = 2500;
export const GEOAPIFY_REST_MS = 5 * 60 * 1000;
// After a 429 or a 503: the quota is used up, or there is no key.
export const GEOAPIFY_QUOTA_REST_MS = 30 * 60 * 1000;

// `geoapify` and `photon` do the asking. A failed or slow `geoapify` hands this
// query to Photon and rests it; `state` is the caller's { restUntil }, in memory
// only. A request aborted by the caller's own signal is the reader typing on,
// not a failure. An error's `status` is the proxy's HTTP status.
export async function geoapifyFirst(geoapify, photon, signal, state,
  { timeoutMs = GEOAPIFY_TIMEOUT_MS, now = Date.now } = {}) {
  if (now() >= state.restUntil) {
    const ctrl = new AbortController(), stop = () => ctrl.abort();
    const timer = setTimeout(stop, timeoutMs);
    signal.addEventListener("abort", stop, { once: true });
    try {
      return await geoapify(ctrl.signal);
    } catch (err) {
      if (signal.aborted) throw err;
      state.restUntil = now()
        + (err?.status === 429 || err?.status === 503 ? GEOAPIFY_QUOTA_REST_MS : GEOAPIFY_REST_MS);
    } finally {
      clearTimeout(timer);
      signal.removeEventListener("abort", stop);
    }
  }
  return photon();
}

// The bias point is the map's centre rounded to one decimal — about 10 km at
// these latitudes, a city rather than a street corner.
//
// The GPS fix itself is never sent: `lastFix` in web/app.js belongs to the
// nearest button and the room card, and is not in scope in the search path at
// all. That is NOT the same as "the reader's position is never involved", and
// the rounding exists precisely because it is not. After the locate button —
// or when the map opens at the reader's position because permission was
// already granted — the map centre is roughly where the reader is standing,
// and they did not steer there. One decimal is what turns that from a street
// corner into "somewhere around Hamburg" before it leaves the browser. The
// Datenschutz page says exactly this, rather than promising more than the
// code delivers.
//
// Rounded in exactly one place, biasDegrees, for both geocoders: two roundings
// are two rules that can drift apart, and the one that drifts is the one nobody
// tested.
export const PHOTON_BIAS_DECIMALS = 1;
const biasDegrees = (n) => n.toFixed(PHOTON_BIAS_DECIMALS);

// Case- and diacritic-insensitive, both sides. NFD splits "ü" into "u" plus a
// combining diaeresis and the range strips the mark, so a German reader typing
// "muhlen" finds "Mühlenkamp" and a Czech one typing "namesti" finds
// "Náměstí" — which is the whole point on a phone keyboard.
//
// NFKD rather than NFD also folds full-width Latin ("ｒｅｗｅ" from a Japanese
// IME) to ASCII. Some letters are their own code point with no mark to strip
// (ß, ø, ł …), so a table spells them the way a phone keyboard would: "lodz"
// finds "Łódź", "kobenhavn" "København", "gross" "Großmann". Lowercase first
// so the table only needs the small letters, and strip marks after it, since
// "İ" lowercases to "i" plus a combining dot.
const FOLD = { ß: "ss", ø: "o", æ: "ae", œ: "oe", ł: "l", đ: "d", ð: "d", þ: "th", ı: "i" };
export function normalise(s) {
  return String(s ?? "").normalize("NFKD").toLowerCase()
    .replace(/[̀-ͯ]/g, "")
    .replace(/[ßøæœłđðþı]/g, (c) => FOLD[c]);
}

// normalise() of 26k names on every keystroke cost ~9 ms on a laptop. Cached
// per object, keyed on the raw name too, so a delta merge or a retry that
// hands in new objects (or renames one) recomputes by itself.
const folded = new WeakMap();
function foldedName(obj) {
  const c = folded.get(obj);
  if (c?.name === obj.name) return c.norm;
  const norm = normalise(obj.name);
  folded.set(obj, { name: obj.name, norm });
  return norm;
}

// The map's own places, nearest to the map centre first. `tables` are the pins
// (they carry a status and get a bucket-coloured dot), `places` the play-area
// prospects (no status — web/app.js draws them in the play blue). Substring,
// not prefix: "rewe" should find "Rewe Markt" and "Kaufland Rewe-Center"
// alike, and there is no tokenizer here to do better.
export function matchLocal(tables, places, query, centre, limit = LOCAL_LIMIT) {
  const q = normalise(query);
  if (q.length < LOCAL_MIN_CHARS) return [];
  const hits = [];
  const scan = (list, kind) => {
    for (const obj of list ?? []) {
      if (!obj?.name || !Number.isFinite(obj.lat) || !Number.isFinite(obj.lon)) continue;
      if (!foldedName(obj).includes(q)) continue;
      hits.push({ kind, obj, km: haversineKm(centre.lat, centre.lon, obj.lat, obj.lon) });
    }
  };
  scan(tables, "table");
  scan(places, "place");
  hits.sort((a, b) => a.km - b.km);
  return hits.slice(0, limit);
}

export function photonUrl(query, {
  lang = null, lat = null, lon = null, zoom = null,
  limit = PHOTON_LIMIT, endpoint = PHOTON_ENDPOINT,
} = {}) {
  const p = new URLSearchParams({ q: String(query), limit: String(limit) });
  const l = photonLang(lang);
  if (l) p.set("lang", l);
  if (Number.isFinite(lat) && Number.isFinite(lon)) {
    p.set("lat", biasDegrees(lat));
    p.set("lon", biasDegrees(lon));
    // Photon weighs the bias by zoom (its default is 12). Sending the map's
    // own zoom is what makes a search from a city view prefer that city and
    // one from a continent view not pretend to.
    if (Number.isFinite(zoom)) p.set("zoom", String(Math.round(zoom)));
  }
  return `${endpoint}?${p}`;
}

// The site's language codes are all ISO 639-1 ("no" included), which is what
// Geoapify takes. The centre is required: every request is biased.
export function geocodeUrl(query, { lang, lat, lon }) {
  const p = new URLSearchParams({
    text: String(query), lang, lat: biasDegrees(lat), lon: biasDegrees(lon),
  });
  return `${GEOCODE_PATH}?${p}`;
}

// Geoapify's result_type in Photon's words, for PHOTON_ZOOM.
const GEOAPIFY_TYPES = {
  building: "house", amenity: "house", street: "street", suburb: "district",
  district: "district", postcode: "district", city: "city", county: "county",
  state: "state", country: "country",
};

// A Geoapify answer in Photon's shape, so photonResults makes the rows of both.
// Throws on a body with no result list: that is a failure, not "nothing found".
export function geoapifyFeatures(json) {
  if (!Array.isArray(json?.results)) throw new Error("geoapify: unreadable answer");
  return { features: json.results.map((r) => {
    const b = r?.bbox;
    return {
      geometry: { coordinates: [r?.lon, r?.lat] },
      properties: {
        // A postcode or a suburb has no `name`, its own field is the name.
        name: r?.name || r?.[r?.result_type],
        street: r?.street, housenumber: r?.housenumber,
        city: r?.city, state: r?.state, country: r?.country,
        type: GEOAPIFY_TYPES[r?.result_type],
        // photonResults wants [west, north, east, south].
        extent: b && [b.lon1, b.lat2, b.lon2, b.lat1],
        // photonResults de-duplicates on these two.
        osm_type: "geoapify", osm_id: r?.place_id,
      },
    };
  }) };
}

// One row's two lines. Photon has no single "label" field — it returns the
// address in parts — so the name is whatever the object is called, falling
// back to its street and then to the administrative names, and the context is
// the next two levels up with anything already in the name left out. "Rathaus
// / Rathausmarkt 1, Hamburg", "Lissabon / Portugal", "Portugal / ".
export function photonRow(feature) {
  const p = feature?.properties ?? {};
  const street = [p.street, p.housenumber].filter(Boolean).join(" ");
  const name = p.name || street || p.city || p.state || p.country || "";
  const parts = [];
  for (const v of [p.name ? street : null, p.city, p.state, p.country])
    if (v && v !== name && !parts.includes(v)) parts.push(v);
  return { name, context: parts.slice(0, 2).join(", ") };
}

// Where the map goes when a row is chosen, for a result with no extent.
// Photon's `type` is the level the object sits at, so it answers "how much of
// the world did they just ask for" better than any radius we could guess.
export const PHOTON_ZOOM = {
  house: 17, street: 17, locality: 15, district: 14,
  city: 12, county: 10, state: 7, country: 5,
};
export const PHOTON_ZOOM_DEFAULT = 12;

export function photonTarget(feature) {
  const p = feature?.properties ?? {};
  const c = feature?.geometry?.coordinates;
  const pt = Array.isArray(c) && Number.isFinite(c[0]) && Number.isFinite(c[1]) ? [c[0], c[1]] : null;
  // Photon's extent is [west, north, east, south] — not GeoJSON's bbox order.
  // Verified against the live API (Hamburg Rathaus, 21 Sep 2026): the second
  // number is the larger latitude.
  const e = p.extent;
  if (Array.isArray(e) && e.length === 4 && e.every((n) => Number.isFinite(n))) {
    if (!pt) return { bounds: [[e[0], e[3]], [e[2], e[1]]] };
    // The extent spans every part of the object, outlying ones included:
    // Hamburg's reaches Neuwerk in the North Sea, so its middle sits ~50 km
    // west of the city (walkthrough, Nov 2026). The point is where the place
    // itself is, so the view is built around it: each side reaches to the
    // extent's edge, but no further than 1.5 times the opposite side does.
    // That keeps Neuwerk out, and Zeeland (1.4 times further west of the
    // Netherlands' point than its east edge is east) in.
    const w = pt[0] - e[0], east = e[2] - pt[0], n = e[1] - pt[1], s = pt[1] - e[3];
    const reach = (a, b) => Math.min(a, 1.5 * b);
    // France's extent spans the globe (Wallis and Futuna to New Caledonia):
    // a box over 90° wide shows a continent, not the place, so zoom by level.
    if (w > 0 && east > 0 && n > 0 && s > 0 && reach(w, east) + reach(east, w) <= 90)
      return { center: pt, bounds: [[pt[0] - reach(w, east), pt[1] - reach(s, n)],
                                    [pt[0] + reach(east, w), pt[1] + reach(n, s)]] };
  }
  if (!pt) return null;
  return { center: pt, zoom: PHOTON_ZOOM[p.type] ?? PHOTON_ZOOM_DEFAULT };
}

// The whole answer, turned into rows the dropdown can render, or [] for
// anything that is not a usable FeatureCollection — a throttled Photon can
// answer with an error body and a 200, and the field must read that as "no
// results", never as a crash.
//
// Deduplicated by OSM identity: Photon indexes one object once per matching
// tag, so the Hamburg town hall comes back twice in a five-result answer
// (amenity=townhall and office=government) and the reader would see the same
// row twice.
export function photonResults(json, limit = PHOTON_LIMIT) {
  const feats = Array.isArray(json?.features) ? json.features : [];
  const out = [], seen = new Set();
  for (const f of feats) {
    const target = photonTarget(f);
    const row = photonRow(f);
    if (!target || !row.name) continue;
    const p = f.properties ?? {};
    const key = p.osm_type && p.osm_id != null
      ? `${p.osm_type}${p.osm_id}`
      : `${row.name}|${row.context}`;
    if (seen.has(key)) continue;
    seen.add(key);
    out.push({ ...row, target });
    if (out.length >= limit) break;
  }
  return out;
}
