# How PapaMap works, in detail

The long version of the README. Each section explains one part of the site and the
reasoning behind it. The pipeline↔frontend contract is in [`../CONTRACT.md`](../CONTRACT.md),
the deploy runbook in [`DEPLOY.md`](DEPLOY.md), the public classification rule in
[`../web/methods.html`](../web/methods.html).

## Build the dataset
```bash
python -m pipeline.run   # OSM + taginfo -> web/data/*.json + web/wickeltische/*.html
```
The data comes from Postpass, Geofabrik's SQL endpoint over OSM, in two queries for the whole
planet; which area an object is in is worked out here against saved boundaries
(`pipeline/postpass.py`). Overpass is the backup, and what the per-area chunks, rotas and
timings below were made for (`PAPAMAP_POSTPASS_URL=` builds from it alone).

A fresh checkout sweeps all 16 Bundesländer plus Denmark and merges the
results (an all-Germany area query dies at a ~60 s network idle cutoff, so
Germany stays chunked per Land; Denmark is small enough to answer whole in one
`admin_level=2` query, ~15 s). ~5 min in total. papamap.de sweeps more than
that — see the first bullet. Germany is no longer the only chunked country:
France is swept as its 13 metropolitan régions for exactly the same reason,
measured on 19 Aug 2026 as an empty reply at 60.14 s for the country whole.

- `PAPAMAP_COUNTRIES` picks the countries. **The code default is `de,dk`** — a
  fresh checkout and the test suite build Germany + Denmark, and that stays
  that way on purpose, so neither depends on a 49-country sweep.
  **The deployment sets the variable instead:** `docker-compose.yml` carries
  the full `PAPAMAP_COUNTRIES` list, so papamap.de sweeps 49 countries:
  every European sovereign from Iceland to Cyprus except
  Vatican City (too small to survive the zero-objects check) and the
  transcontinental states, plus Australia, New Zealand, the United States,
  Canada and Japan — the five outside Europe, picked by a per-country count
  of the whole planet (CONTRACT v19 has the rule and the ranking, v21 and
  v22 the second and third waves).
  Codes are ISO 3166-1 alpha-2, so the UK is **`gb`**, not `uk`, and Kosovo
  is the user-assigned **`xk`**. All but five of them
  are one `admin_level=2` area each, the way Denmark is. `fr` is 13 areas, one
  per metropolitan région, `de` the 16 Bundesländer, `us` the 50 states plus
  the District of Columbia, `ca` the 10 provinces and 3 territories and `jp`
  the 47 prefectures — the five chunked countries, each because the country
  whole dies at the ~60 s cutoff or (Japan) counts its toilets in 49.7 s. The
  US, Canadian and Japanese areas are selected by `ISO3166-2` code, not name:
  a level-4 "Florida" is also a department of Uruguay
  (`config.AREA_SELECTORS`). So `PAPAMAP_COUNTRIES=dk` builds Denmark alone and
  `de,dk,at,ch` adds the German-speaking neighbours; an unknown code aborts
  rather than silently sweeping less. (The map has had no `maxBounds` since
  Australia and New Zealand joined on 2026-09-04; until then every expansion
  had to widen a Europe-only box first, and `web/app.js` keeps the history.)
- Every country since the 2026-08-18 ring is matched on `name:en`, because a country's own `name`
  can be several languages at once — Belgium is "België / Belgique / Belgien",
  Switzerland "Schweiz/Suisse/Svizzera/Svizra" — and a `name=` miss resolves to
  zero objects, which the build can only read as a failed sweep. Their region
  labels, on the leaderboard and in `history.json`, are therefore the English
  names. Germany and Denmark keep `name=`: `Deutschland` and `Danmark` are
  existing history keys. The United Kingdom keeps it too — its `name` and
  `name:en` are the same string. **France's régions must use `name=`**, where
  `name:en` would actively break: it is `Bourgogne – Franche-Comté` with an en
  dash, `Ile-de-France` with the accent dropped, and translated for four of the
  thirteen. The 13 are an allowlist, not a subdivision — the five overseas
  régions are `admin_level=4` too, and sweeping them would put ~170 pins in
  the Caribbean, the Indian Ocean and South America, thousands of kilometres
  from the France its page and leaderboard row are about.
- A build of three or more countries names itself by count rather than by name:
  `stats.json`'s `area_key` becomes `countries_<n>` (`countries_49` for all
  49), since the joined labels overflow the stats strip. One and two
  countries keep `de` / `dk` / `de_dk`.
- `PAPAMAP_AREA_NAME` + `PAPAMAP_AREA_ADMIN_LEVEL` select a single area instead
  (e.g. `Hamburg` / `4`), and `PAPAMAP_DISPLAY_AREA` names the dataset in the
  stats strip.
- From Overpass, each area costs one query a night, not two (Postpass recounts everything
  every night). The object sweep runs
  nightly; the `amenity=toilets` count (`toilets_total`, shown on the public
  ops page and named in the country pages' toilets note, no longer in the
  stats strip) is recounted on a weekly rota — every area on its own night,
  a seventh of them each night — and kept in `web/data/toilets_counts.json`
  between builds
  (state, like `history.json`; deleting it costs one night of counts). The
  count is the slower query in the big areas and the number that moves least,
  so this is where the wall clock for the next countries comes from.
  `PAPAMAP_TOILETS_COUNTS_PERIOD_DAYS=1` recounts every area every night. An
  area whose sweep comes back empty is always recounted, whatever the rota:
  the stale-mirror check needs a number fetched tonight, not a cached one —
  and from the same host that answered the sweep, since a count from another
  mirror cannot vouch for an area database this one never had. The other
  direction is forgiving: next to a sweep with objects, a recount that fails
  (or answers one number, nothing, or two zeros) keeps the cached count, up to
  the cache's limit (a year; 28 days in an Overpass-only build), because failing the whole build
  over a statistic is out of proportion. Those fallbacks are counted apart
  from the rota's reuse in the log and shown on the ops page, so a count that
  keeps failing is noticed before the cache drops it and the area fails the
  build again.

The pipeline no longer emits `mapcomplete_url` (dropped in CONTRACT v119; it was
deprecated in v80): the deep link into MapComplete is nothing but the theme URL,
`z=18`, the coordinates and `#<type>/<id>`, a quarter of the dataset's gzip, so
the frontend builds it from `osm_url` and the coordinates (`mapCompleteObjectUrl`
in `web/datasource.js`).

## Area pages

The same run writes one static page per swept area into `web/wickeltische/`
(git-ignored — they are build output). The map is a single URL for every
country it sweeps, so a search for "Wickeltisch Bayern" — or "puslebord
Danmark", or "table à langer Bretagne" — had nothing to match: the place names
live inside a multi-megabyte GeoJSON that crawlers read as a download. These
pages put each area's counts and its named places into HTML, and link back
into the map at that area's extent via `?bbox=`.

Each page is written in the language its readers search in, which is the whole
point of their existing: German for the 16 Bundesländer (plus their index at
`web/wickeltische/index.html`) and for Austria and Switzerland, Danish for
`danmark.html`, English for `united-kingdom.html`, French for `france.html` —
a hub over 13 per-région pages — English again for `united-states.html` and
`canada.html`, hubs over 51 state and 13 province pages, Japanese for
`nihon.html`, a hub over 47 prefecture pages in JIS code order (kanji have no
alphabet to sort by), and so on. The routing (including the
inflected name forms prose needs: "in der Schweiz", "w Polsce") lives in
`config.COUNTRY_PAGES` and `pipeline/pages_l10n.py`; slugs are the local
names (`belgie.html`, `cesko.html`, `oesterreich.html`). Every page carries
a country list linking the others.

**Every country page not written in English has an English twin** at
`<slug>-en.html` (since 2026-09-17; Germany's is `deutschland-en.html`, a
hub over the Land pages). The twin's canonical is the majority-language page
and it is not in the sitemap: it exists for readers, not for search. Why it
exists: **the map's footer link follows the map view, not the UI language.**
It names the area page for what is on screen — "Wickeltische in Hamburg"
when zoomed into Hamburg, "Wickeltische in Deutschland" at country zoom,
"Pusleborde i Danmark" after a pan north — in the reader's UI language where
that page exists and in English otherwise, so a reader with an English phone
in Hamburg gets Germany in English rather than the United Kingdom (which is
what the old language routing sent them to). "On screen" means what the
reader can actually see, not the map canvas: the canvas extends underneath
the (translucent) top bar, roughly the top third of a phone screen, so since
2026-09-18 the centre and view fed to the vote below are of the canvas minus
that covered strip (`visibleMapView` in `web/datasource.js`, fed from
`web/app.js`'s `updateRegionsLink`) — before that fix a reader with northern
Germany filling their visible map could be told Denmark, because the canvas
centre sat a third of a screen further north than anything on screen. Which
area is on screen is asked of the pins, not of a bounding box: every feature
carries the sweep `area` that found it (CONTRACT.md v32), and the seven pins
nearest the visible centre vote, weighted by nearness — exact at the
borders, where boxes are not (Strasbourg lies inside Germany's box, Salzburg
inside Bavaria's). The pipeline also writes
`data/areas.json`, one row per area page with its box; `pickArea` in
`web/datasource.js` shows the Land, région, state or prefecture when its box
covers at least a quarter of the view and the country otherwise, and the
language-routed `regionsHref` in `web/i18n.js` remains the fallback when no
pin is within 250 km of the centre (open sea, an unswept country) or a file
is missing.

Which area an object belongs to is recorded during the sweep — it is free,
since the sweep is already chunked per area, and the GeoJSON carries no region
field. German pages only appear on a build that sweeps all 16 Länder
(`PAPAMAP_COUNTRIES=dk` must not publish an index claiming Germany has one
Bundesland); every other country's page appears whenever that country's sweep
is complete.

The URLs are fixed (the names are constants in `pipeline/config.py`), so they
are listed by hand in `web/sitemap.xml`; `tests/test_pages.py` asserts that
list matches the slugs the generator writes. `PAPAMAP_PAGES_DIR` moves the
output elsewhere.

## Reading the map as a father or as a mother

The pipeline emits three statuses and the frontend renders them two ways. A
`Papa` / `Mama` switch sits at the head of the chip bar; the choice is stored in
`localStorage` under `papamap-mode` and a `?mode=` parameter overrides it for a
shared link, exactly as `?lang=` does.

It is a **view, not a second classification.** `VIEW` in `web/datasource.js`
maps each status to a bucket per reading, and everything downstream — pin
colour, chip dot, chip label, popup sentence, the local stats sentence, the
headline, and what "usable" means to the nearest-table button — is read out of
that one table:

| status        | Papa                     | Mama                     |
| ------------- | ------------------------ | ------------------------ |
| `accessible`  | good — green             | good — green             |
| `female_only` | bad — red                | good — green             |
| `unknown`     | ask — grey               | maybe — amber            |
| `accessible` + `men_only` | good — green | bad — red                |

Nothing is re-derived from the raw tags in JavaScript. The last row is the one
place the pipeline had to help (CONTRACT v50): a table recorded in the men's
room alone is `accessible` — a dad reaches it — but not a mum's, so the
pipeline puts a `men_only` flag on it and the mother's reading paints it red,
leaves it out of her count and skips it when looking for her nearest table.
The flag is a modifier, not a fourth status, so nothing the pipeline counts
moved. The mother's chips follow her colours (v51): she gets a fourth, red
"men's room only" chip, and her green chip is smaller by exactly those tables.
Her women's-room chip stays separate, so she can still ask for those alone. The default stays `papa`:
it is the rendering every screenshot and every og: description describes, so a
mother's map is a deliberate opt-in rather than a silent redefinition for
everyone. Switching mode is one `setPaintProperty` on a layer whose source data
never changes, so 26k pins recolour without a re-fetch.

Until v50 that last row was a disclosed simplification: those tables were
green in both readings. A store app built before v50 still paints them green,
since its JavaScript is bundled; the methods pages say so.

### The selected-place marker

A tap lands on the nearest pin within 20 px, not only on the drawn circle (a pin is
14-26 px wide, a fingertip about 40); clustering was considered and rejected.

The ~26k pins stay WebGL circles at every zoom — a pictogram needs about
30 px to read, which would double a pin's footprint and collide with the
play halo and the key glyph drawn on top of them. Instead, exactly one pin
gets one extra marker: the logo's own door-sign shape, while its popup is
open, drawn by `web/sign-pin.js` (pure string builders, `node --test`) and
shown by a single reusable `maplibregl.Marker` in `web/app.js`
(`updateSignMarker`). Pictogram by status, colour by bucket — the same
`VIEW`/`BUCKET_COLOR` table above, never a second one: `accessible` is the
dad, `female_only` the woman, `unknown` a question mark that follows the
reading (grey `ask` for papa; the woman plus a small "?", dark ink, for
mama — CONTRACT.md v44). A prospect (no status recorded at all) never gets
one. The marker tracks the same popup rather than being torn down and
rebuilt with it: a background refresh that lands a new status, or the
Papa/Mama toggle itself, repaints it in place, and it disappears the moment
the popup closes by any route.

The marker stands 45 px above its pin, so a card that opens below a pin close
under the topbar would leave it behind the topbar. `popupPan`
(`web/datasource.js`), which already pans the map to keep the card readable
and closable, slides the marker out too — with the room left under the card
and no more. On a 375 × 667 phone a `female_only` or `unknown` card fills the
free band on its own; there the marker stays covered, and so does the map it
would point into.

## Search: this map's places, and the world

A rounded field floats over the top of the map canvas — 44 px tall, a magnifier,
a clear button once there is text, and a dropdown under it. It is deliberately
not a row in the header: the app's header had just been cut from 218 to 96 px
because the first TestFlight testers said there was too much on the screen, and
a search row up there would have given all of it back. `positionZoomCtrl` seats
the field in the same band as the zoom/locate column and to the left of it, so
the two never overlap at any width down to 360 px.

The dropdown has two sources, and the line between them is the privacy
boundary.

- **Places on this map**, from two characters. A substring match against the
  names in `allFeatures` and `allPlaces`, case- and diacritic-insensitive (so
  "muhlen" finds "Mühlenkamp" and "namesti" finds "Náměstí", which is what a
  phone keyboard actually gives you), nearest to the map centre first, at most
  three rows, each with the pin's own bucket-coloured dot. Nothing is sent for
  it: the GeoJSON is already in memory, so this half of the field works in the
  same basement café the rest of the map does. Choosing a row does exactly what
  the nearest button does with its answer — switch back on any filter that was
  hiding the pin, open the popup, fly to zoom 16, fit the card to the view it
  lands in.
- **Places in the world**, from three characters, from
  [Geoapify](https://www.geoapify.com/) (free plan), with
  [Photon](https://photon.komoot.io) — komoot's public demo server — as the
  backup; both run on OpenStreetMap data. Nominatim was rejected rather than overlooked:
  its usage policy forbids autocomplete outright, and a field that queries as
  you type is exactly that. Photon's own feature list says
  "search-as-you-type". Choosing a row fits the result's `extent` where it has
  one (capped at zoom 17, or an address whose extent is a few metres across
  would land at the closest zoom there is) and otherwise flies to a zoom chosen
  by the result's level — a house or a street 17, a city 12, a country 5. No
  marker is left behind and no popup opens: the reader asked to look
  somewhere, not to select something. Either way the camera takes the time
  the flight's length earns it, or jumps if it is very long (see the nearest
  button).

Geoapify is asked first, but not by the browser: the field calls the site's own
`GET /geocode` (`pipeline/geocode.py`, the store app with the full address),
which holds the key and passes on the text, the rounded centre and the language,
nothing of the visitor's request. It is there so the free plan can never cost
money: Geoapify's 3,000 requests a day are a soft limit with overage charges in
the terms, so the proxy stops at 2,500 per UTC day (counted before each call, in
`geocode-data/count.json`, refusing if that file is unusable) and 4 a second.

On a network error, a non-2xx status, an unreadable body or no answer within
2.5 s the same query goes to Photon, and that page load stays on Photon for five
minutes, or 30 after a 503 (the day's quota or no key; `geoapifyFirst`, `web/search.js`). An empty
answer is an answer, and a request aborted because the reader typed on is not a
failure. A Geoapify answer is turned into Photon's feature shape
(`geoapifyFeatures`), so one function makes the rows. The footer shows "Powered
by Geoapify", as the free plan requires.

This is the first feature on the site that sends something a reader typed to a
party that is not OpenStreetMap, so it is deliberately frugal about it. Three
characters before the first request, a 300 ms debounce, the previous request
aborted so exactly one is ever in flight, `limit=5`. Geoapify gets the site's
language; Photon a `lang` parameter only for the three languages its dumps
actually carry (German, English, French) — for the other twenty-nine it gets
none and the local name comes back, which is what the street sign says anyway.
The location bias is the **map centre rounded to one decimal**, about 10 km
(Photon also gets the zoom).

**The GPS fix is never sent**: `lastFix` is not in scope in that code path. That
is a narrower promise than "the reader's position is never involved", and it is
narrower on purpose. After the locate button, or when the map opens at the
reader's position because permission was already granted, the map centre *is*
roughly where the reader is standing, and they never steered there. So the
rounding is the protection, not the choice of variable: one decimal turns a
street corner into "somewhere around Hamburg" before anything leaves the
browser, and the geocoder learns a region rather than a position. It happens in
exactly one function, `biasDegrees`, with a test that pins `53.5511, 9.9937` to
`53.6, 10.0` and pins that `web/app.js` hands the centre over unrounded — two
roundings would be two rules that can drift apart. The Datenschutz pages say
this in the same words rather than the stronger one.

`PHOTON_ENDPOINT` in `web/search.js` is
the only place the host appears, so moving to a same-origin proxy — which is
what an "extensive usage" mail from komoot would make us do — is one line, and a
test pins that it appears exactly once.

Photon's terms promise nothing: "Extensive usage will be throttled or completely
banned. We do not give guarantees for availability." So a failure there is not
an error state. Offline, throttled or down, the world half contributes one quiet
line in the dropdown and the map's own matches above it keep working. Never a
toast — a toast would fire on every keystroke.

Photon is slower: 2.5–4 s is normal, and sometimes no answer comes at all. So
the world group's label appears as soon as a geocoder is asked, with a spinner and
two placeholder rows, and a request is given up after 8 s
(`PHOTON_TIMEOUT_MS`) with the same quiet line. An answer with rows is kept in
memory for the session, so deleting a letter and typing it again costs neither
a wait nor a request. Photon throttles bursts with a 503, so a failed request is
tried once more 1.5 s later before the line appears. A query typed while the map
is still loading its data gets the map's own matches as soon as the data lands.

The field is an ARIA combobox over a listbox: arrow keys move the active row,
Enter takes it (or the first row, when nothing has been arrowed to), Escape
closes the list and a second Escape clears the field. Rows are 44 px targets,
the input is 16 px so iOS does not zoom the page in on focus, and
`enterkeyhint="search"` labels the phone's return key. Tapping the map closes
the list and blurs the field, which is what takes the keyboard away again.

An open popup, and the sign-pin above it, are kept clear of the field:
`popupPan` gained a `headroom` argument for the part of the marker standing
above the card, which also fixed the older nit where a pin within ~45 px of the
top bar had its pictogram half-hidden behind it.

## Nearest usable table

A labelled pill at the foot of the map, "Nächster Wickeltisch", answers "where
can I change him?" in one tap. Until 2026-09-21 it was an unlabelled icon in the
column under the zoom controls, and its icon was the diagonal arrow — the glyph
iOS itself draws for "my location". The first external testers of the app tapped
it to see where they were. So the map's main action now has its name on it, and
the arrow went to the locate button on iPhones and iPads (`.ios`, set from
`platform()` in the app and `isAppleTouch` in a browser); everywhere else locate
keeps the crosshair Android and desktop maps use. The pill hides while a popup
is open: the popup is its answer, and the two would share the foot of a phone.

A popup is kept clear of the control column as well as of the topbar and the
attribution (`popupPan`, `web/datasource.js`). The same testers reported that the
app "froze" after that tap: the card's × had come to rest under the zoom-out
button, so closing it zoomed the map instead, and the card covered most of the
canvas.

A popup is also never taller than that free band (v68). A pub with a long
wheelchair note made a card taller than a phone's band, so a pan could keep
its status line clear of the search field or its buttons clear of the
attribution, never both. `fitPopup()` (`web/app.js`) sets the card's maximum
height from the same band the pan uses (`popupMaxHeight`, never under 160 px
for a landscape phone), and a longer card scrolls inside itself, its foot
fading while there is more below (v94); the map's
gestures listen on the canvas, which the card is not inside, so a swipe or
wheel over the card scrolls the card and never the map. The wheelchair note
clamps to three lines with a "more …" link where the clamp cut something. The
text stays rather than going: the methods page promises it in the popup, and
a mapper's note on the step or the toilet is often the most useful line there
is for a wheelchair user.

The button asks the browser for a position, finds the nearest table the
**current reading** calls usable, flies there and opens the popup. How long
the flight takes — this one's, the locate button's, a search result's, a saved
place's — depends on how far the camera travels, pan and zoom together, in
the measure MapLibre's own `flyTo` uses (`flightLength` in
`web/datasource.js` replicates its path length): 480 ms per unit, never under
300 ms and never over 4 s, so a hop across town takes under a second and
Berlin–Munich from street zoom on a phone the full 4 s. A flight that would
need more than 5.5 s at that rate — from a phone's street zoom, beyond
~1100 km at z16 and ~4400 km at z14 — jumps instead; there is nothing legible
in it, only tiles rushing past. MapLibre's
own scaling gave the Berlin–Munich hop 7 s; a flat 1.2 s, tried for a day in
October 2026, was fast but dizzying from 500 km. `fitBounds` flies the same
way, so the search result's fit goes through the same rule.

Without a position — permission refused, no fix in 10 s, or no geolocation at
all — the button does not stop at an error (feedback, Nov 2026: a reader who
had just searched "Hamburg Hauptbahnhof" got only "couldn't get your location").
It measures from the place last chosen in the search box instead, or from the
middle of the map when the box holds no chosen row, opens that table the same
way and says so in the toast ("No location, so from Hamburg Hauptbahnhof — …",
`toastNearestFrom`, `nearestMapCentre`). Typing in the box or clearing it
forgets the chosen place, and it counts only while it is still on screen: a
reader who has since panned to Munich gets Munich's centre, not Hamburg. No dot is drawn and no fix is noted, because there
is none.

On the locate button, a refused permission gets its own toast (`geoFailKey`, `web/datasource.js`). A
browser remembers a dismissed prompt and never asks again, and a page cannot
re-prompt, so the words are the fix: on the page the toast says to allow the
location in the browser's or the phone's settings (a code-1 refusal also comes
when the OS blocks the browser itself), in the store app to turn it on
in the phone's settings (7 s instead of 4). In the store app, location services
switched off for the whole phone get a third wording, "Location is off on this
phone" (`toastGeoOffApp`, also 7 s): the Geolocation plugin rejects with
`OS-PLUG-GLOC-0007` on iOS and Android, and pointing that reader at PapaMap's
own permission would send them to a switch that is already on. Any other
failure keeps the generic "couldn't get your location".

Three things it deliberately does not do:

- **It does not send the position anywhere.** The whole GeoJSON is already in
  memory, so the search is a haversine loop in the tab and no request leaves the
  browser. That also makes it a true global nearest over every pin in every
  swept country, not the nearest thing in the current viewport.
- **It chooses a maps app only where the device will not.** On Android the
  popup's `Route` button is a `geo:` URI, so the phone opens Organic Maps or
  whatever the reader already uses. Nothing else answers `geo:` — not a
  desktop browser, not any browser on an iPhone — and until app35 the button
  was a dead link there (found in Firefox on a Mac, 19 Sep 2026). So the
  website picks by device (`webRouteHref`). On a desktop it is
  openstreetmap.org's own directions in a new tab, with the destination filled
  in and the start left to the reader. On an iPhone or iPad a web page cannot
  ask iOS for the reader's default navigation app — only the app can, below —
  so the site asks the reader: the same "Route öffnen in …" dialog the app
  has, listing Google Maps, Apple Maps and Waze (`webRouteChoices`). All three
  are https universal links, which open the app where it is installed and the
  same route in the browser where it is not; an app scheme from a web page is
  a dead link on a phone without the app. They are real `<a>` elements,
  because iOS hands a universal link to its app only for a tapped anchor. In
  every case only the *destination's* coordinates travel in the link, and no
  third party learns where the reader is standing.

  iOS has no `geo:` handler at all, so there the app has to make the choice —
  and it makes it in the reader's favour, in this order (`routePlan` in
  `web/native.js`, a pure function with its own tests):

  1. **`geo-navigation:`** — the navigation app the reader *chose* in Settings →
     Apps → Default Apps → Navigation (iOS 18.4 in the EU, 26.2 in Japan). Apple
     documents this scheme for the app that wants to *be* the default; that a
     caller reaches the chosen app by opening
     `geo-navigation:///directions?destination=<lat>,<lon>` is read off MapKit,
     which builds exactly that URL for default navigation, and off the apps
     already calling it that way. If nothing claims the scheme, `canOpenUrl`
     says no and the cascade moves on.
  2. **`maps:`** — Apple Maps, the URL every build up to 19 sent and the only
     one it sent. That was the bug: `maps:` is Apple Maps' *own* scheme, so an
     iPhone whose owner deleted Apple Maps answered the Route button with
     iOS's "No Navigation App Installed" alert, and setting Google Maps as the
     default navigation app did not change that.
  3. **Whatever is installed**, by each app's own documented scheme — Google
     Maps, Waze, Organic Maps, declared in `LSApplicationQueriesSchemes` because
     iOS answers `canOpenURL` for nothing else. Exactly one: it opens. Several:
     a small dialog asks, once, and *nothing is remembered* — acquiring an
     opinion about the reader's maps app is the thing this feature is against.
  4. **Nothing at all:** `google.com/maps/dir/?api=1&destination=…`, handed to
     the OS rather than to the in-app browser, so a universal link can still be
     caught by an app and only otherwise opens a browser. And if any step's URL
     is one the OS declines to open — a scheme it claimed to know and then
     refused — that same web URL opens in the in-app browser instead, so the
     cascade has no branch that ends in nothing happening.

  No step names a travel mode. A reader pushing a pram and a reader driving to
  the next town get the same link, and the maps app asks them. The website and
  the Android app are untouched: there `geo:` still does all of this by itself.
- **It does not claim to know how far you will walk.** The distance is
  straight-line and the toast says so — "1,2 km Luftlinie" — because routing
  needs a server this project does not have.

Distances round to the nearest 10 m: a good phone fix is accurate to a handful
of metres and a poor one to fifty, so "437 m" would claim precision the sensor
cannot deliver. The search ignores the chip filters, since a chip left switched
off should not change which table is *nearest* — but a filter that would hide
the winner is switched back on, visibly, so the map never flies to an empty
spot.

### The room card

Standing next to a table nobody has recorded a room for is the one moment this
site most wants to reach a reader, and asking permission for that cold — a
location prompt with no button pressed — is not this feature's to spend. So it
never asks the phone anything on its own: it only ever looks at a fix the
reader already produced by tapping locate or nearest, the only two places the
page ever calls for one. The rule: the nearest `changing_tables.geojson` pin
whose room is unrecorded (`status === "unknown"`, no `location_raw`) within
75 m of that fix — over the whole loaded dataset, not what the chips currently
show, because the question is about the place, not the view.

Locate never opens anything, so its fix gets the card's turn at once. Nearest
almost always opens a popup of its own first, so the card waits — a fix stays
usable for it for five minutes, popups and all — and gets its turn once that
popup **closes**: a click on the map, a tap on its own ×, or the page
replacing it with a new popup (opening a different pin, or reopening the same
one after a login round trip). Closing *without* answering brings the card
back, naming the same pin, because nothing about the object has changed;
answering it does not close the popup at all — it stays open, showing the
room OSM now holds — but the card would not return for that object anyway,
because the room it just learned (`location_raw`, set in memory the moment
OSM confirms it) is exactly what the rule excludes. A card left standing
survives a mode or language switch's own popup teardown without popping back
up a moment later — that close is not the reader's doing — and re-reads
itself in the new language rather than going stale.

When it rises, a small card above the attribution line shows the place's name,
the popup's own room question repeated rather than reworded, one button that
opens that pin's popup (making the "unknown" chip visible again first, if it
had been switched off — the same courtesy the nearest button already pays its
own popup) and a close ×. It is a card, not a dialog: no backdrop, the map
still pans under it.

Closing it remembers the pin (`localStorage`, `papamap-card-dismissed`, a
capped list) so it does not ask about that table again on that device. At most
one card at a time, and it steps aside for anything that outranks it — any
popup opening, or the reader panning more than 300 m from the fix that raised
it.

### Open where the reader left the map

The map remembers its last view, centre and zoom, on the device
(`papamap-view`, CONTRACT v101) and opens there instead of on the German home
view. An Android tester, 16 Oct 2026: "reopening brings me to the overview of
Germany again". The home view stays for a first visit, for a `?bbox=` link, and
for the logo button (on the website its reload clears the key first; in the
app the logo flies to the location dot when there is one, as before). A view the
map centred on the reader's own position is never stored, because the
Datenschutz pages promise the position is not stored. Everything below still moves the map from there: a shared
pin, a deep link, and the location fix where location is already granted.

### Open at location

TestFlight feedback: a reader who has already granted location expects the
map to open where they are, the way Google Maps does, not on the German home
view. Like the room card above, this never asks the phone anything on its
own — it only ever reads a permission state that is already known
(`navigator.permissions.query` on the website, the Geolocation plugin's own
`checkPermissions()` in the app, both read-only) — so a first-time visitor or
a reader who picked "Allow once" keeps today's home view exactly as before.
`shouldOpenAtLocation` (`web/datasource.js`) is the single, pure, tested rule:
permission has to read `"granted"`, and the URL must not already ask for a
view of its own — a Bundesland page's `?bbox=` link, a shared place's `?osm=`,
the return leg of OSM's OAuth consent screen (`?code=`+`?state=`: a reader
coming back from signing in should land where they were, not be relocated),
or the app's own `papamap://table` deep link (the widget, the Siri shortcut
and the Control Center button all resolve to that one link, `app/README.md`)
— any of which wins outright.

Where it is allowed to act at all, the fix itself
(`openAtLocationFix`/`locateCoarse`, `web/app.js`) is deliberately not a reuse
of the locate button's own `locate()` — a boot nobody asked anything of gets
the cheapest fix available, never the accuracy a reader actively waiting for
`locate()` gets. On Android and on the web that means `getCurrentPosition`
with `enableHighAccuracy: false` and a `maximumAge` of a few minutes, a short
timeout, and the locate button's own options untouched.

**iOS does not read `maximumAge` at all.** Checked against
`@capacitor/geolocation` 8.2.2's own iOS source
(`node_modules/@capacitor/geolocation/ios/Sources/GeolocationPlugin/GeolocationPlugin.swift`):
`getCurrentPosition` there reads only `enableHighAccuracy` off the call and
hands it to `requestSingleLocation`, which — in the `ion-ios-geolocation`
dependency the plugin pulls in (`IONGLOCManagerWrapper.swift`) — maps
straight to Core Location's `CLLocationManager.requestLocation()`: one fresh
fix, no cache, `maximumAge` nowhere in the call. That is exactly
`locateNative`'s own longstanding comment about why the locate button
itself avoids `getCurrentPosition` on iOS — several seconds regardless of
what this asks for. `watchPosition`, though, maps to `startMonitoringLocation`
→ `CLLocationManager.startUpdatingLocation()`, whose delegate callback fires
with whatever Core Location already has cached the moment monitoring
starts. So `locateNativeCoarse` (`web/native.js`) takes a different path on
iOS: start a watch, take the *first* callback (never the "best fix seen"
tuning `locateNative` does for the button), clear the watch at once — on
that first position, on a timeout, and on an error alike, so no watch is
ever left running. Same permission gate as everywhere else,
`checkPermissions()` only.

It is kicked off as early as boot() can manage so its own "second or three"
overlaps the dataset load rather than adding to it.

**`boot()` never waits for it.** A fix can take the whole of its own timeout —
indoors, with nothing cached — and boot() does not let that hold up the
`?osm=`/deep-link pin open, `completeLogin`'s own OAuth return, `shareSettings`,
`watchRefresh` or `armEditCheck`; the fix is applied from a `.then()`
registered right after `fitHome()`, not awaited (a stray throw from a bad fix
is caught there too, so it never surfaces as an unhandled rejection). Because
it can now land after boot has already moved the camera somewhere else,
applying it checks three guards, all first-tester complaints about "too much
happens when the app opens": `touchedBeforeFix` — the reader has touched the
map at all before the fix lands, a drag, a zoom, a keypress, a tap that
opened a popup, a press on any button; whether a popup is open (which is what
catches a reader's OAuth return too, once `completeLogin` reopens the pin
they were answering); and `pinOpenedBeforeFix` — boot itself opened a pin in
the meantime, the `?osm=` link resolved just below it or a `papamap://table`
deep link that arrived late (set by `openPin`, never by a reader's own tap,
which the first guard already covers).

Any of the three leaves the camera alone, but **the you-are-here dot is
always drawn** (the same `showYou` the locate and nearest buttons use) —
drawing the dot is never wrong, only moving the camera can be, and
`openAtLocationFix` deliberately never re-checks `shouldOpenAtLocation` once
the fix has landed, so a late-arriving deep link can veto the camera move
via those three guards without discarding the dot along with it.

How the camera move is applied depends on how long the fix took past
`fitHome()`: within `LATE_FIX_MS` (700 ms) it is a `jumpTo` — the map simply
opened there, no motion for the reader to notice. Slower than that, a
`flyTo` over `LATE_FIX_FLY_MS` (1.2 s): the reader has had time to actually
look at the home view by then, and snapping away from it would read as the
view glitching rather than something the map meant to do.

And the fix never calls `noteFix`, so it can never raise the room card above,
or a popup, not even indirectly through some later, unrelated popup close.

## Offline

`web/sw.js` is a service worker that makes the map work with no signal, which is
where a parent actually needs it. One rule governs the whole file:

**It must never cache map tiles.** The OSMF tile policy states outright that
"Offline use is not permitted on tile.openstreetmap.org", defines bulk
downloading as *any* pre-emptive fetching beyond what the user is actively
viewing, and warns that prefetch and offline patterns "will be blocked without
notice". papamap.de carries a Ko-fi link, which also puts it inside that
policy's explicit warning to services that seek donations. So the fetch handler
returns early for every cross-origin request and never calls `respondWith()` on
one: tiles go to the network exactly as if no worker were installed. Offline,
you therefore get the pins without a basemap. Fixing *that* means moving to
OpenFreeMap — a different source under a different licence — and it belongs in
its own commit, not in a widened condition here.

`web/sw.test.js` loads the worker into a `vm` context with a faked service
worker scope and drives the fetch handler, so the tile rule is a failing test
rather than a comment. It also pins that an origin check cannot be loosened to
a prefix match, since `papamap.de.evil.example` would pass one.

Two strategies. The **dataset** (`data/`) is network-first: a reader who is
online sees tonight's build, which is what the edit confirmation promises, and
the stored copy answers only when the network fails or cannot deliver it within
eight seconds. A stored answer carries an `X-PapaMap-Source: cache` header, and
that header — not `navigator.onLine`, which says "online" on a Wi-Fi with no
internet — is what makes the page say it is showing stored data. The **shell**
is stale-while-revalidate: answered from the cache immediately and refreshed in
the background, so a visitor is at most one visit behind on a deploy of the page
itself; the `?v=` pins make that safe, and a test holds `sw.js`'s precache list
to the same pin as `index.html`. Only the shell is precached — the GeoJSON is
not, because the page fetches it anyway on the first visit and the runtime
handler stores *that* response, so offline costs the visitor no extra bytes
rather than a surprise 1.3 MB on mobile data. `ops.html` and `private/` are
never stored: they exist to say what is true right now, and a stale status page
is worse than none.

To test offline, kill the dev server. DevTools' "Offline" throttling applies to
the page's own requests and not to the worker's, so the worker keeps fetching
from the network and the fallback never runs.

## Answering on the map: OSM login and the two-tap room answer

A grey pin's popup asks *which room is the changing table in?* and offers the
rooms as buttons. The first tap on a room sends the reader to openstreetmap.org
once, to log in and consent; they come back with the answer still in hand and it
is saved without asking again. From then on it is two taps: the pin, the room.

`web/osm.js` is the whole of it. The login is OAuth 2 with PKCE — a static site
is a *public* client, so there is no secret anywhere in this repo and the token
exchange runs in the browser, the way iD does it. The answer is one changeset
under the **reader's own OSM account** (StreetComplete's model: PapaMap is the
tool in `created_by`, the reader is the author), and it writes exactly one tag,
`changing_table:location`, with values from the theme's vocabulary — the same
words MapComplete would write for the same tap, and the words `classify.py`
reads. `changing_table` itself is never touched, so `limited` is not promoted
to `yes` by someone who was only asked about the door. In the mother's reading
the buttons are the rooms she can vouch for — women's, unisex, the accessible
toilet, a separate room — and the men's room is left to a father to answer.
Three rarer rooms (a hallway, the shop floor, outdoors) sit behind a *more* link
in either reading.

What OSM holds afterwards is shown in the popup in the reader's own language —
`roomLabelKeys` (`web/osm.js`) reuses the answer buttons' own labels, token by
token, and a token the vocabulary does not know is shown verbatim rather than
swallowed. The pin takes its new colour the moment OSM confirms the write, from
`stats.json`'s `answer_status` — a table the pipeline computed, looked up rather
than re-derived, because classification lives in the pipeline and nowhere else
(`CONTRACT.md` v26, v48). A pin that already carries a room in words the classifier
does not read is not asked — that is somebody's tag, and MapComplete shows it
before letting anyone write over it. "Changing table: yes" is never printed on
this line: every pin here has one, and the word would say nothing beyond the
room that already says so. The play-place card's own table row drops the same
"yes" only where a room stands in for it — through the site's own two taps a
room is always written alongside it, so in practice the card never shows it
either, but the rule is "no room to stand in for it", not "never", and a place
that only ever gets a bare `changing_table=yes` would see it (`CONTRACT.md`
v37). `limited` always prints, on both cards, since it is real information.

The popup asks one more thing, on one line: *play area for children?* —
*indoors*, *outdoors only*, *none*. It is the second question a father standing
in a café can answer without looking anything up, and it is asked on every pin,
green and red included (v34: at first only under the room question, until the
first play corner noticed in a café whose room was long on record had nowhere
to go but MapComplete). Alone on such a pin it carries the login line itself.
It is asked only where OSM is silent: a recorded play corner shows its blue ring
instead, a recorded answer of any kind is never asked again, and a
`leisure=playground` is not asked at all, because the object itself is the
answer, nor is a public toilet (`amenity=toilets`, v108), which has no play
corner of its own. *Indoors* writes `kids_area:indoor=yes` together with `kids_area=yes`,
*outdoors only* writes `kids_area=yes` together with `kids_area:indoor=no`,
*none* writes `kids_area=no`: the three mappings the site's own MapComplete
theme uses for the same question, and values `classify.py` already reads. The
ring appears the moment OSM confirms the write, from `stats.json`'s
`answer_play`, the pipeline's own reading of each answer's tags (v100), and
the delta follower (v48) carries it for everyone else a few minutes later. The third answer is what
makes the first two honest — `kids_area=no` is OSM's "nowhere for children to
play", and a two-button *indoor play area? yes/no* wrote it under bakeries with
a garden playground (issue #119, v31). The two questions are independent taps
and independent changesets — answering the room leaves the play line standing,
and answering the play line leaves the room question where it was.

A blue play place asks the other question, *is there a changing table? then tap
its room*, and the one tap writes both `changing_table=yes` and the room —
the table is news to OSM there, and the yes without the room would only make
a grey pin tonight. One more button on a row of its own, *no changing table*,
writes `changing_table=no` alone; everything else stays with the MapComplete
link under it. A café OSM knows with no table on record at all has no pin to tap; the add dialog asks it the same question (below).

Any host that is not `papamap.de` talks to the **sandbox** API
(`master.apis.dev.openstreetmap.org`), whose database is separate and wiped
periodically. Its client is registered for `http://127.0.0.1:8000/` and
`:8899/` — open the dev server at `127.0.0.1`, not `localhost`, or the redirect
is refused. The token is kept in `localStorage` (`papamap-osm-token`,
`papamap-osm-user`, `papamap-osm-user-id`) and named in the Datenschutz; "Abmelden" in the popup
forgets it here and revokes it at OSM.

### Add a place: the café OSM already has

"+ Add a place" lists the places around the map centre that OSM already knows and
records no changing table for — the café a parent is sitting in — and asks the
play-place question about the one picked: *is there a changing table? then tap
its room*, or *no changing table*. Below it, unfolded, the pin card's play-area
question and, at eating and family places (`isHighchairVenue`, read from the
Photon row's `amenity`), its high-chair question (v112): a café with a high
chair or a play corner and no table could not be added before, because "no
changing table" was the only answer and it draws nothing. Each answer goes
through the same `writeTags`, under the same login, with the same changing-table,
play and high-chair changeset comments as the pin cards' (CONTRACT.md v62), on
its own: it takes down only its own question. "Taken" is per question too —
`writeTags` guards only the patch's own keys — so a place whose `changing_table`
OSM already holds still takes a play or high-chair answer. A play ring is
listed too (only table pins are left out), so the step skips the play question
for one, and the high chair where one is on record (`venueQuestions`); and a play
answer is refused beside any play area the pipeline counts, `kids_area:outdoor`,
`leisure=indoor_play` or a playground included (`takenFor`), so a "none" never
lands next to a ring's own tag. A login round trip keeps the choice and the
place's amenity in its intent and resumes that answer. Places OSM does not have at all, and public toilets, stay with
the two MapComplete links under the list: creating an object is a different job
from tagging one. Since 21 Oct 2026 the venue link can create one too: the
theme's `dad_venue` layer offers a café, a restaurant and a baby shop as new
points, and since 29 Oct 2026 a generic "a different shop" (`shop=yes`), and asks a new place its name after the table questions (so the table
lands in the point's first upload, see `theme/README.md`). A baby-shop owner whose shop OSM
did not have wrote in because no path in PapaMap could add it; a hearing-aid shop owner
then wrote in because none of the three fit, hence the generic shop (untagged `shop=yes`
places now also show in the nearby list and as orange pins).

The list is Photon's `/reverse`, 300 m around the map centre, filtered to the
`dad_venue` layer's own tag list (`web/venues.js`; a test fails if the two
drift) plus one extra, indoor playgrounds (`NEARBY_PLAY_TAGS`), which belong
to `dad_play_place` and which `dad_venue` excludes. Bakeries and patisseries
are in both the list and the theme layer since 31 Oct 2026. The dialog's own
search box is wider: a typed name matches any shop,
amenity, tourism or leisure object, because someone who types a name knows
the place, and a children's clothes shop or a bakery is no stranger to them
(`isSearchVenue`, since 7 Oct 2026). Toilets stay out, and so does what shares
a shop's name without being a place to change a nappy — "Edeka" would
otherwise list the supermarket and its car park as two identical rows
(`VENUE_SEARCH_EXCLUDE`). Photon cannot filter on
`changing_table`, so the rows drop whatever the
map already has a table pin for, and `writeTags` re-reads the object before
writing anything — somebody else's answer since is reported, never overwritten.
Chosen over Overpass and the OSM API by measurement (Eimsbüttel, 2 Oct 2026,
midday): Photon answered 10 of 10 tries in 2–3.5 s and listed 47 of the 49
untagged venues Overpass found; Overpass answered 4 of 10 (504 "too busy");
the OSM API's `/map` for a 600 m box is 2.6 MB, too heavy for a phone.

Photon is asked when the dialog opens (not below zoom 14, where the map centre
is a district and the list would be strangers), once per ~100 m of centre per
session, and while the reader types in the dialog's own search box (a box about
a kilometre around the centre, same three-character and debounce rules as the
map's search). The centre leaves the browser rounded to three decimals — street
level, which the Datenschutz says, unlike the search field's 10 km. Photon
failing or throttling leaves one line and the MapComplete links. A "yes" — a
room, a play area indoors or out, a high chair — is then watched for in the
delta by its own `osm_url` (`selectAddedPlace`, which looks in `tables`,
`places` and `highchair_places`), and the map opens the new pin's or ring's
popup and flies to it when it lands, the card
fitted once the flight is over, the same way the nearest button does with its
answer (until 5 Oct 2026 the flight came first and the popup's own pan stopped
it: no zoom-in, and a reader who had wandered off since was left there with the
card off-screen); there is no optimistic pin.

### Popup links

Answering and going somewhere look different. The answer pills (room, play,
high chair, wheelchair) are outlined; under a thin divider sits one row with
Route (text link, small directions icon and arrow) and the round icon-only
Share button at the row's right end. The MapComplete link ("Add or correct
details", with its arrow) is the last line inside the fold (v105); the
OpenStreetMap link is gone. The only green filled button is MapComplete on a pin
that cannot ask the room itself (the recorded value is unreadable) and has
nothing else to ask, because green means "a dad can reach it"; that pin has no
fold.

### Share a pin

Both popups carry a share button, icon only, at the end of the text-link row — a labelled one does not fit that row in German on a 12
mini. It builds a plain `https://papamap.de/?osm=<osm_url>` link from the
pipeline's own `osm_url`, the identifier the app's own deep link
(`papamap://table?osm=…`, the widget and the Siri shortcut) already carries,
so `openPin` is the one place that reads either back — on this page's own load
and from the app; once it has (found the pin, found the play place, or found
neither), the `?osm=` param strips itself from the address bar, the way
`?lang=`/`?mode=` already do, so a shared link saved to the home screen does
not reopen the same pin on every future launch. "Found neither" waits for the
first delta poll (21 Oct 2026): a place added since the nightly build is only in
the delta, which arrives after boot's own `openQueuedPin`, and the freshly added
place is exactly the one people share. The link opens for anyone, the
app installed or not, in the receiver's own language (a share carries no
`?lang=`: it is not the sharer's choice to make). `navigator.share` where the
browser offers it, otherwise a clipboard copy with a toast to confirm it — no
new Capacitor dependency, since both reach across the app's WebView on their
own. The share text names the object truthfully: a table pin says so; a play
place says so only once the reader has answered "yes" to it this session —
otherwise OSM records no table there at all, and the text says "a play area"
instead, the same word the play-corner card itself uses.

## Play corners

Every feature carries a tri-state `play`: true when the object also records an
place for the kid to play, indoors or the venue's own outdoor one
(`kids_area:indoor`, `kids_area` = `yes|indoor|designated|outdoor`,
`kids_area:outdoor` = `yes|designated`, `leisure=indoor_play`, or
`leisure=playground` + `indoor=yes`), false when somebody has answered on one
of the `kids_area` keys and the answer does not pass — or when the object is an
outdoor `leisure=playground`, which answers the question by being one (v31) —
null when nobody has answered at all. `no` and `limited` are excluded, and
outdoor-only evidence never counts on a public playground (v97; a playground
with a bare `kids_area=yes` still does). `kids_area:indoor=no` no longer
overrules a bare `kids_area=yes`. False and null draw the same — nothing — and
differ only in whether the popup asks the question (CONTRACT v30). The map draws it as a
blue halo under the pin and the chip bar gains a filter that narrows to those
places.

It is a badge, not a fourth status. A missing `kids_area` is silent across all
~13k pins and means nothing, so — unlike a grey `changing_table:location` pin —
there is no "unknown" state to render and no call to action attached to it. The
chip therefore starts **off** and subtracts, while the three status chips start
on. Every chip wears the same look (v57): dashed border = not applied, solid border
and a tint of its colour = applied. In the app the count line leaves the chip
row for the header and shows only when the dataset is empty; the chips' badges
carry the numbers. Costs no extra Overpass query: the sweep already returns every tag on these
objects. Measured on the DE+DK build of 17 Aug 2026: 828 objects pass the rule
and 111 of them are already pins (48 accessible / 13 female_only / 50 unknown).
Those are DE+DK figures and the full multi-country sweep is larger, so the served
numbers come from `stats.json` (`local.play_tables`, `local.play_places`) —
the methods pages read them from there rather than repeating a number that
moves every night.

## Places to play

The other 701 of those DE+DK objects pass the same rule and carry no
`changing_table` tag at all, so they are not pins and never could be — nobody
has answered the first question about them. They get their own file,
`web/data/play_places.geojson`, their own hollow-blue-ring layer and their own
chip, on by default. Since v27 the file also holds the `changing_table=no`
places with a play corner — somebody did answer, and a café with a ball pit is
worth the visit anyway — drawn as a dashed ring, never as a pin: no table is no
colour, and red would promise a mother one.

They are the best-targeted open questions on the map. A father with a toddler
is going to an indoor playground or a café with a ball pit anyway, and while he
is there he knows the answer. So the popup leads with the MapComplete link, the
theme has a `dad_play_place` layer so that link lands on a selectable object,
and the layer's first question is "does this place have a baby changing table?"

The sweep pays nothing for them: one union Overpass query per area returns both
halves, and `osm.split_sweep()` sorts them apart by tag.

### High-chair-only rings

Since v110 objects that record a high chair (`highchair` = yes or a count, the
MapComplete layer's own regex) and no play area, and no changing-table answer,
are rings too, from a file of their own, `highchair_places.geojson`, with a
`highchair_places` key in the delta. Not in the play-places file: the 1.3.x
store apps bundle a shell that reads that file alone and would call every café
with a high chair a play area. Public toilets are left out, as the MapComplete
layer leaves them out. The frontend asks for the file only once the pins are
drawn (in the app it is not gated with the other four, so it can never hold
them back), joins the two lists and marks the high-chair ones
(`withHighchairPlaces`); the rings have two chips at the end of
the strip, "Play area only" and "High chair only" (both on by default, not
remembered, `splitPlaces` in `web/datasource.js`); a place with both is a play
place. The popup headline, share text, count line and the thank-you toast say
"high chair" instead of "play area" for the second kind, and the
`dad_play_place` MapComplete layer selects them too, so the answer button works
on their rings (and `dad_venue` leaves them to it, so none is drawn twice).

Since v111 they look like themselves: Okabe-Ito reddish purple (`#cc79a7`)
instead of the play rings' blue, solid, dashed and under the exclamation mark
alike, with the high-chair glyph inside in the same colour from zoom 13, and
the same ring and glyph on the "High chair only" chip (and the colour on its
dot in the search and saved lists). Purple is the one
palette entry left near 3:1 on the ring's fill (3.06:1 on pure white; the fill
is 90 % white, so a little under 3:1 over the tiles) that still parts from the
blue rings and the pins under protanopia and deuteranopia; it is also
the mama toggle's colour, which never appears on the map. The glyph gives way
to the wheelchair chip's exclamation mark, the way the key outranks it on a
pin. A play ring whose card leads with a table answer (a café recorded
`changing_table=no`) still says "play area — worth staying", so no ring card
leaves the reader guessing why the place is on the map. An open high-chair
ring's headline is purple too, darkened to 5.5:1 on the white card.

They come from a small query of their own per area (`config.highchair_ql`),
kept out of the sweep for the UK's sake, and on the toilet counts' weekly rota
(on Overpass; Postpass answers for every area every night):
every Overpass query costs a ~40 s slot however short it runs. The area's saved
answer covers the other nights and any failure, so a high-chair place can lag
OSM by up to a week, minus what the delta catches. Tonight's sweep still wins:
an object it found as a table, an answered-no place or a play place is never
an open high-chair ring as well.

## Wheelchair access

Every feature carries the place's wheelchair tags as recorded, and nothing
derived from them: `wheelchair` (`yes|limited|no|null`), `toilets_wheelchair`
(the same three, from `toilets:wheelchair`), `wheelchair_description` (the
mapper's free text) and `key` — the central-key system that locks the door
(`eurokey`, `nks`, …) or null. On a shop or a café `wheelchair=*` describes the
entrance, on a toilet block the toilet itself. The popup shows all of it; the
chip bar gains a chip right after the three status chips (last in the strip until v66) that narrows to `wheelchair=yes` and
`wheelchair=limited`. `limited` is one step of up to 7 cm or help needed (the
wiki's definition, and what Wheelmap paints orange), so it is marked rather
than left out: under the chip a `limited` pin carries a white exclamation mark
inside it and a `limited` ring an ink one, both from zoom 13, and only while
the chip is on. A keyed `limited` table shows the key alone, the harder
condition, and the popup states both. The mark is never a colour, the pin keeps
its status colour. `toilets:wheelchair=yes` alone would admit a place with a
step at the door, so it stays in the popup and out of the filter. Until v53 the
chip took `yes` alone; the father who asked for the chip in the first place
asked for `limited` too, and can judge the step himself. Like play it is a badge, never a status: an untagged place is
unrecorded, not inaccessible, so the chip starts off and subtracts. Switched on,
it stays on for that device (`localStorage`, `papamap-wheelchair`). The play
places carry the same three tags since v28, and the chip narrows their rings
by the same rule.

What the chip changes on the map is the Euro-key tables. Since v5 an object
whose door needs a central key is not a pin, because the key is issued only
against proof of disability and a typical father cannot get one. The people
this chip is for are exactly the people who hold that key, so under it — and
only under it — those tables come back, with a white key drawn inside the pin
from zoom 13 and a line in the popup. They ride in the GeoJSON with `key` set,
the frontend hides them by default, and `pipeline/run.py` hands only the
`key: null` features to the area pages and the leaderboard, so no count
anywhere grows by them; `stats.local.centralkey_locked` still counts them as
locked. Costs no extra Overpass query. Measured on Germany, 13 Sep 2026:
6,190 `changing_table=yes` objects, 4,419 of them `wheelchair=yes`, 534
`limited`, 495 `no`, 742 untagged; 390 tables in a wheelchair toilet, 7 of
them behind a Euro key.

### Two questions, and the fold (v102)

A father in a wheelchair who had mapped a table through the theme found no way
to say anything about accessibility, and from his first outings reported that
step-free is not yet usable: tables level with the floor but high, with no room
for the knees underneath. Height is impractical to collect, so (his call, 18 Oct
2026) three levels are enough, which is what OSM already has. Where OSM is
silent the popup now asks two things, each with yes / limited / no pills: "Can
you get in with a wheelchair?" writes `wheelchair=*` on the place, what the chip
reads, and "Is the changing table usable from a wheelchair?" writes
`changing_table:wheelchair=*`, carried as `table_wheelchair` and shown as a row
of its own. The table pins ask both, the play-place rings the place question
alone, and the MapComplete theme asks the same two on every layer.
Since 20 Oct 2026 the place question carries the OSM definition of `limited` in
parentheses (one small step of up to 7 cm, help needed or not every room
reachable): readers
answer from memory as often as on the spot, and the middle pill meant nothing
without it. The table question had its definition from the start.

Two more lines did not fit: most pins already asked two or three questions.
So the room question stays on top and everything else — play corner, high
chair and the two wheelchair questions — folds behind one native `<details>`
line, "More about this place (n)", closed by default. Since v105 the fold is
one remembered state for every card (`papamap-more-open`), not one per card:
open by default for a logged-in reader until they close one, closed for
everyone else until they open one. It always renders on a pin (the count only
shows above zero) because the MapComplete link lives at its end, and the
place-wheelchair question is the exception to the folding: right after this
reader's own room answer it stands unfolded where the room question was, until
answered. The fold will cost some
play and high-chair answers; every in-app answer carries a per-question
changeset comment, so the before and after can be counted. A reader's own
wheelchair answer is remembered the way the others are (v78) and may count for
the chip at once.

## Where exactly the table is

A reader reported a place with several accessible WCs and a table in only one
of them; the room vocabulary cannot say which. OSM's free-text
`changing_table:description` can ("the accessible WC on the 2nd floor, not the
one by the entrance"), so since v115 every table pin carries it verbatim as
`changing_table_description` (string or null; play places have no table and do
not), and the popup shows it as a labelled row under the room ("Where exactly:
…"). Where it is null the fold asks for it: a text field (255 characters, OSM's
limit for a tag value) and a Save pill, written in a changeset of its own like
every other answer. It is fill-only, as every in-app answer is: trimmed, a blank
field writes nothing, a description somebody has added since the snapshot is
reported as a conflict rather than overwritten, and so is an object whose live
tags no longer have a `changing_table` (or say `no`). Changing or clearing an
existing description is MapComplete's job, where the reader sees the text
first. Not asked on a grey pin whose room is in unreadable words, where
MapComplete stays the card's one action.

## High chairs

Every table feature and every play place carries `highchair` (v65): true when
OSM records `highchair=yes` or a count above zero (`highchair=2` is two chairs),
false for `no` or `0`, null when the key is absent, and the string `"unreadable"` when it holds
a value the pipeline cannot read (`limited`, `ja`, `1+`, blank): shown as
nothing, never asked, not a chip hit, because the write would be refused as
taken. Costs no extra Overpass query: the sweep already returns
every tag on these objects. `stats.local.highchair_tables` counts the pins with
true; places are not counted.

The chip bar gains a "High chair" chip, in ink, last in the strip after the blue
chips (between them and the wheelchair chip until v66). It starts off, is not remembered on the device (unlike the
wheelchair chip, so there is no new device key), and subtracts: switched on it
narrows the table pins to those with a recorded high chair, and the play-place
rings the same way, on top of every other chip. Its badge counts the pins in
the current universe (the wheelchair chip's, when that is on). The popup says
"High chair available" or "No high chair" when OSM has an answer, and nothing
when it is silent.

Where it is silent and the venue is an eating place or a place built for families (`HIGHCHAIR_VENUES` in
`web/osm.js`: cafe, restaurant, fast_food, food_court, ice_cream, pub,
biergarten, canteen, kindergarten, childcare, community_centre,
social_facility, library; a Kita's parents' café and a family centre have a
high chair too; the add dialog's venue step also asks at shop=bakery, shop=pastry and
leisure=indoor_play, `asksHighchair` in `web/venues.js`), a table pin's popup asks "Is there a high chair?" with
two pills that write `highchair=yes` or `highchair=no` under the reader's own
OSM login, through the same `writeTags` path and 409 re-read as the other
answers. It sits outside the room question's block, like the play question,
so answering the room leaves it standing, and it carries the login line only
when neither question above it does. It is never asked on a play place (that
popup already leads with the table question) or on `amenity=toilets`. The
answer shows in the popup at once; the chip's count moves with the delta
follower or the next build. The MapComplete theme asks the same question with
the same two tags on its three venue layers (not on toilets), so both paths
write the same thing.

Taginfo, 2 Oct 2026: 9,311 objects carry `highchair` worldwide (yes 6,575,
no 2,377, numbers about 400, junk a few dozen), 2,622 of them also
`changing_table` — about 3 % of the pins. Germany: 1,543 and 472. With so few
answered, a glyph on the pin would mark almost nothing and add a fourth
overlay to the halo, the key and the exclamation mark; the high chair is a
badge in the chip and a line in the popup, nothing drawn on the pin.

## Open now

Wherever a popup already prints the raw `opening_hours` tag, it gets a same-line
badge — "Open now" (green) or "Closed now" (grey) — whenever `web/opening-hours.js`
is confident enough to say one. Evaluated client-side, at popup-render time,
on the *place's own clock* (CONTRACT v80): a reader in Berlin looking at a
Tokyo café at 14:00 sees the 21:00 answer Tokyo would give, not Berlin's. The
pipeline exports `opening_hours` unchanged.

The zone comes from the build, not from OSM, which carries none.
`pipeline/timezones.py` names one default IANA zone per country, and one per US
state and Canadian province; stats.json lists the default of every swept area
as `area_tz`. Coordinate rules refine the areas that span several zones —
Australia's west, centre and Queensland, the Canaries, the Azores, the Chatham
Islands, the Dutch Caribbean, the Faroes and Greenland, and the US states and
Canadian provinces a zone line runs through — and only a feature whose zone
differs from its area's default carries a `tz` of its own, so the tens of
thousands in single-zone areas cost nothing. The lines are approximate on
purpose (a border town may be an hour off). `zoneForFeature` in
`web/datasource.js` picks `tz`, else the area's default, else null; with null,
or a zone the browser does not know, the badge falls back to the device's clock
as before. Weekday, date (for `Dec 25 off`), "yesterday" (for a span past
midnight) and the sun events are all read in that zone.

The parser understands `24/7`; day ranges and lists (`Mo-Fr`, `Mo,We`, with or
without a space after the comma), including wrap-around ranges (`Fr-Mo`);
several `,`-separated time spans in one rule (a lunch break); spans that
cross midnight (`22:00-02:00`); the `open`, `off` and `closed` modifiers;
and `unknown` (`Mo-Fr 09:00-16:00 unknown "mostly when someone is in"`),
whose minutes answer `"unknown"` — no badge — instead of open. An `unknown`
rule replaces, adds and is overridden exactly as an open rule would, and
whichever rule names a minute last decides its state, so
`Mo-Fr 09:00-16:00 unknown, Mo 09:00-12:30 open` is open Monday morning,
unknown the rest of the weekday daytime, and closed otherwise. `PH` and
`SH` (public/school holiday) rules are recognised and skipped outright —
there is no calendar to check them against, so "PH off" neither opens nor
closes anything here, rather than guessing at a holiday. Listed alongside
weekdays (`PH,Su 10:00-17:00`), `PH`/`SH` are dropped from the selector and
the weekdays kept, on the same not-a-holiday reading.

Several `;`-separated rule groups combine, each one built from one or more
`,`-separated rules. Whether a group *replaces* the day's schedule so far,
or only *adds* to it (or *subtracts*, for `off`), is decided once per group
by its own first rule (the one before any comma): a non-`off` first rule
that carries its own weekday or date selector replaces the whole day's
schedule for the days it applies to, not just the minutes its own spans
mention (`Mo-Su 08:00-20:00; Tu off` closes all of Tuesday, not just the
hours `Tu off` happens to list — Tuesday has none). A first rule with
neither a weekday nor a date selector (a bare time span, meant the same on
every day) only replaces when it's the sole member of its group and this
day hasn't already been explicitly named by an earlier rule — otherwise it
just adds its spans to every day (`Mo-Fr 08:00-18:00; 10:00-12:00` adds
those two hours everywhere, it doesn't wipe Monday-Friday down to just
10-12). A first rule that's itself `off` never replaces either — it only
subtracts its own hours from what's already there
(`Mo-Fr 08:00-18:00; We 12:00-14:00 off` carves the lunch break out of
Wednesday, rather than clearing the day and rebuilding it from just that).

`,` works as OSM's *additional*-rule separator between two whole rules
(`Mo-Fr 08:00-12:00, Sa 08:00-12:00`), distinct from `;`. The parser tells
this apart from a day-list, time-span-list, or date-list comma by what
follows it — a new rule starts with a day, `PH`/`SH`, or a month selector,
only once what precedes the comma is already a complete rule (a time, or a
trailing `off`/`closed`). A rule after a comma never replaces on its own
account, no matter what selector it carries, and doesn't inherit the
selector of the rule before it — it only adds (or, for `off`, subtracts)
in order onto whatever the group has built so far
(`Mo-Sa 09:00-19:00, Sa 13:00-19:00 off` — Saturday is open 09:00-13:00
only), and two comma-joined rules that land on the same weekday simply
union their hours, whether or not their own spans overlap
(`Mo-Sa 10:00-20:00, Fr-Sa 20:00-22:00` — Friday and Saturday get both time
spans). Order within a group matters: a rule after an `off` can re-add
hours it took away (`We off, Mo-Fr 08:00-18:00` — Wednesday ends up open).
An `off` with more than one comma-joined time span of its own
(`Mo-Fr 08:00-18:00, 12:00-13:00 off`) can't be told apart from a genuine new
rule that's missing its day selector, so it's `"unknown"` rather than a
guess at which spans it was meant to close.

Month and date selectors are understood ahead of, or instead of, a weekday
selector: month ranges (`Apr-Oct`), wrapping ranges that cross the new year
(`Nov-Apr`), a single month or a list (`Feb,Nov`), an optional trailing `:`,
day-precise ranges within or across months (`Nov 01-Mar 15`, `Apr 1-Oct 31`),
and single dates or lists of them (`Dec 25 off`, `Dec 25-26,Jan 01 closed`).
A day-only continuation names a day in the *same* month, so `Dec 20-05`
isn't read as a year-wrapping range (there's no month to wrap into) — it's
`"unknown"`. So is a range that mixes a bare month with a month-and-day end
(`Nov-Mar 24`): which day the bare month means is a guess. A date selector obeys the same replace/add rules as a weekday
selector above, and a rule whose date doesn't match today simply doesn't
apply that day; hours that spill past midnight from a date-restricted rule
are checked against *yesterday's* date, not today's.

"Open end" times are supported: `11:00+` opens from 11:00 to midnight
(closed before 11:00), `00:00+` is open all day, and `a-b+` is read as the
guaranteed `a-b` span (the `+`'s "maybe later" isn't modelled). Times past
24:00 spell out the small hours of the next day on the *end* of a span —
`Fr,Sa 08:00-25:00` = until 01:00 Saturday night into Sunday,
`Mo-Su 08:00-33:00` = until 09:00 the day after — an end past 24:00 is
*always* a wrap into the next day, even where the folded time of day would
otherwise read as later than the start (`00:00-24:59` is not the single
span `[00:00, 00:59)`). `00:00-00:00` means open all day; a *start* past
24:00 (`Fr 24:00-26:00`) isn't a real clock hour relative to Friday and
makes the value `"unknown"`. Whitespace around `-` is tolerated in day and
time ranges (`Mo - Sa 08:00 - 19:00`), same as it already was around `,`.

`sunrise`, `sunset`, civil `dawn`/`dusk` (-6°), and offsets from them
(`(dusk-00:30)`, `(sunset+01:00)`) work as time-span endpoints, computed for
the place's own coordinates via a compact solar-position calculation (no
external service) — and read as a time of day on the place's own clock, like
the rest of the evaluation since v80 (the device's clock when the data names
no zone). Without the place's coordinates, or on a date
where the event doesn't occur at that latitude (polar day/night), a value
that needs one is `"unknown"`.

A `||` fallback chain tries its alternatives in order, purely on whether
each one is open *right now*: the first alternative that resolves to open
decides the answer outright, and so does one whose `unknown` rule covers the
instant (`Mo,Fr 09:00-12:30 || Mo-Fr 09:00-16:00 unknown` is unknown on a
Monday at 14:00 and closed at 19:00). One that resolves to closed (it parses and
evaluates fine, it just isn't open at this instant) doesn't end the search —
the next alternative is tried
(`Mo-Fr 08:00-12:00 || 24/7` is open outside Mo-Fr's hours too, via the
`24/7` fallback). One that carries no evaluable rule at all (e.g. it's only
`PH off`) is silently skipped. But one that simply *can't be evaluated* — it
doesn't parse, or it needs a sun event this call can't resolve (no
coordinates, or polar day/night) — makes the whole value `"unknown"` right
there rather than silently falling through to an easier later alternative
that might have answered differently
(`"call first" || Mo-Fr 10:00-18:00` is unknown at any time, even though the
second alternative alone would resolve fine). If every alternative that
could be evaluated came back closed, the result is `"closed"`; `"unknown"`
is reserved for when none could be evaluated at all — a plain value with no
`||` at all keeps its old behaviour (a day the rules never mention is
`"closed"`, not `"unknown"`). A trailing quoted comment is stripped and the
rule evaluated normally when it follows an explicit state keyword
(`07:00-23:00 open "Restaurant"`), but a comment with no state keyword
(`24/7 "depends on the park"`) makes that alternative unparseable — there's
no way to know what the comment is qualifying.

Anything else — week numbers, easter, year ranges, nth-weekday selectors
(`Sa[2]`), "+N day" offsets, or any other construct the parser doesn't
recognise — makes the whole value `"unknown"`, and the popup shows the raw
hours with no badge at all: a missing badge beats a wrong one.
Tests: `web/opening-hours.test.js` (`node --test web/*.test.js`).

Differential check: `tools/opening-hours-diff/diff.mjs` runs every `opening_hours` value in the
live data through both this parser and the reference
[`opening_hours`](https://github.com/opening-hours/opening_hours.js) library at 1,008 timestamps
(three sample weeks, 30-minute steps, holidays skipped) and lists every value where ours answers
and the reference answers differently. Run it before merging a parser change:
`cd tools/opening-hours-diff && npm ci && node diff.mjs`. It exits 1 on any disagreement.
Two categories are counted but don't fail the run: timestamps where the reference itself says
unknown (mostly open ends, `11:00+`), and the one deliberate difference: the after-midnight part
of a span belongs to the day it started, so a next-day `;` rule or whole-day `off` doesn't cancel
it (`Mo-Th 08:00-01:00; Fr 08:00-02:00` is open at 00:30 on Friday, where the reference says
closed). The same holds the other way round: when a later rule replaces the day a span started on,
its spill goes with it (`Mo-Su 06:30-02:00; Fr-Sa 06:30-01:00` closes at 01:00 on Saturday night,
where the reference says 02:00). A partial `off` naming those hours (`Sa 01:00-02:00 off`) does close them.

## Leaderboard

A full build also appends one entry per day to `web/data/history.json` —
`[accessible, female_only, unknown]` counts per region (the 16 Bundesländer,
plus every swept country outside Germany under its own label) and per big
city (the curated `CITY_AREAS` list, membership via one ids-only Overpass query
per city) — and renders one leaderboard page per site language from it (32:
`rangliste.html` for German, `leaderboard.html` for English, `leaderboard-<lang>.html`
for the rest, the copy in `pipeline/leaderboard_strings.py`). The tables rank the **change** of the
answered share in percentage points against a snapshot at least a week back,
never the absolute counts: levels measure mapping thoroughness, movement
measures people answering the room question, and only the latter is an honest
race. A same-date re-run replaces its history entry, unless it swept fewer
regions or cities than the entry it would replace (then history is left alone). A build
without all 16 Länder writes no history; one with them files only the cities of
the countries it swept, so a `PAPAMAP_COUNTRIES=de` run on a day with no nightly
entry still writes a 16-region day.

`python -m pipeline.backfill 2026-07-17 2026-07-24 ...` seeds past days from
Overpass attic (`[date:...]`) queries so the page can show a real week-over-week
delta from day one. It never overwrites a day that already exists. Attic queries
over a whole Land run for minutes, so give it `PAPAMAP_OVERPASS_QL_TIMEOUT=300`
and a host without a 60 s connection cutoff (see `DEPLOY.md`).

Every Overpass answer is checked for freshness (`osm3s.timestamp_osm_base`,
`PAPAMAP_OVERPASS_MAX_DATA_AGE_H`, default 24 h): a mirror serving a frozen
database is skipped, because a region quietly computed from months-old data is
a data bug on the map and a fake mover on the leaderboard. A host caught stale
is also rested through the circuit breaker for a fixed span
(`PAPAMAP_OVERPASS_STALE_REST_S`, default 30 min) so later queries that night
skip it outright instead of paying the full query cost to rediscover the same
frozen database — the gap overpass-api.de's load-balanced backends opened on
2026-09-24, when one of its two backends had been frozen for two days. Since
that night the other backend, `gall.openstreetmap.de`, is the second host in
the list (same operators, same per-IP slots, so it is a slot-status host like
the balancer): a night on which the balancer hands out the frozen backend
costs one query per 30 min, not the build.

## Mein PapaMap: your own numbers, and places worth going back to

A button under locate — `#me` in `web/zoom-ctrl`, the same look
as the offline-cities dialog — opens "Mein PapaMap": a headline sentence,
the reader's own answer count, and a list of starred places. All three read
data that already exists somewhere; none of it is a new thing PapaMap keeps
about anyone.

The headline is a game: "Wickeltische in Hamburg: 133, bei 44 ist der Raum
erfasst (33 %). Graue Pins im Umkreis von 1 km: 12." — and the area is
whichever one the footer link already shows: the same `pickArea` pick the
"Wickeltische in Hamburg" link makes from the pins nearest the map centre
(CONTRACT.md v32). `web/app.js` keeps that exact pick (`currentArea`)
rather than choosing a second time with different inputs, so the two can
never name different places, and panning from Hamburg to Berlin before
opening the dialog gets Berlin. **The label and the count are decided
together, by one function** — `areaForLabel(currentArea, lang, areaIndex)`
in `web/datasource.js` (CONTRACT.md v40) — because they do not always agree
with `currentArea` alone: a chunk (a Land, a région, a prefecture) with no
page of its own in the reader's language shows the *parent country's* label
(`areaLink`'s own rule, CONTRACT.md v32) — an English reader over Hamburg
sees "Changing tables in Germany" — and the count then has to run over that
whole country too, not just the one chunk `currentArea` still is, or the
label would be naming an area the number never actually counted. The
percentage itself is counted live over every table the pipeline put in
whichever area that turns out to be — every loaded feature, never the
chip-filtered subset a reader happens to be looking at — never a second
dataset of its own. Key-locked tables are left out, as they are left off the
area pages (v116): until Nov 2026 they were counted, and Germany read 6,645
tables in the dialog against 6,500 on its own page. Only when `pickArea` finds nothing at all (open sea,
zoomed out past any area's reach) does the sentence fall back to the site's
own whole-sweep numbers, the same ones the stats strip renders
(`siteNumbers`, `web/app.js`: every loaded unlocked table, the nightly base
plus the live delta, which is also what the count line counts; until Nov 2026
the strip read `stats.json`'s nightly totals and fell four tables behind the
count line within a day. `stats.json`'s `local` block is still the reading
until the tables have loaded). Opened before the dataset
has landed — tapped right after a reload — the sentence says the tables are
still loading and fills in once they arrive; until Nov 2026 it said the stats
file was missing, and stayed that way. "Stats unavailable" is kept for a load
that has actually failed, and no longer names the file. The sentence reads the
same in both readings since CONTRACT v60: the share with a recorded room is
the same task whoever is looking, and the Mama reading's old "wahrscheinlich
… für dich nutzbar" had put that very percentage under a claim it never
measured. Its second clause names how many grey pins (amber, reading as a
mother) sit within a kilometre of wherever the reader last used *locate* or
*nearest* — **never a fresh location prompt of its own** — and tapping it
closes the dialog and frames the map on that circle instead. Read
`sentenceParts` in `web/me.js` for exactly which clause is chosen when.

Under it, a line of the reader's own: "Deine Antworten: 4 in diesem Gebiet, 7
insgesamt" — how many of their OSM changesets land in that same area (each
attributed by the nearest loaded feature within the changeset's own search
radius, below), and how many everywhere. Both are changeset counts, never
places — one table answered twice is two — which is why the line relates
answers to answers and never claims a share of the area's recorded rooms,
and why it says "in diesem Gebiet" rather than naming the area: the label is
"Wickeltische in Hamburg", and half the languages decline a name they put in
a sentence (`yoursParts`, `web/me.js`). An invitation rather than a zero when
there are none yet. Every counted fragment in the dialog puts its number
last, so none of them is wrong at one — "1 davon sind von dir" was.

A "Feedback" line closes the dialog: the Impressum's address as a `mailto:`
link whose visible text is the address itself, because a device with no
mail app does nothing on such a link and the reader can still copy it. The
mail's body names the shell pin and the platform, nothing about the reader.
It is the app's own way to reach the person behind it (App Store Review
Guideline 1.5), and the practical payoff is a mail instead of a one-star
review.

"Your stats" reads the reader's own **public** OSM changesets live, on the
device: `GET {api}/changesets.json?user=<id>` (the account's numeric id, which survives a rename; `display_name=<name>` until the id is known), no login-privileged
data, nothing a stranger with the same username could not also see. A
changeset counts as PapaMap's if its tags say so — `created_by: "PapaMap"`
for this site's own writes, or, for the MapComplete hand-off, a `theme` tag
that is this theme's raw URL (what MapComplete writes for a theme loaded by
`userlayout=`; the bare id `papamap` is accepted too) — and never by
downloading what it actually changed. Until app35 only the bare id was
compared, so no MapComplete session was ever counted. **A PapaMap
changeset edits exactly one object, so its bounding box is a point — a
MapComplete changeset is not.** MapComplete reuses one changeset across a
whole theme session, so one changeset can hold several answers (the room
question and the play question on the same table, or several tables in one
sitting), spread over its own wider bbox. MapComplete's own
`answer` tag — how many questions the session answered — is kept as each
cached answer's `n` (the API's `changes_count` where the tag is missing; it
counts object versions and is the smaller number: 18 against 42 answers on
14 real sessions), and all of a changeset's `n` answers are attributed together to the
single nearest loaded feature within `max(50 m, half the bbox's own
diagonal)`, capped at 5 km. The count can include the theme's other
questions too, not only the room this project asks about — the total is
still called "Antworten" (answers) in German, honestly, since every one of
those changes is an answer to one of the theme's own questions, even where
it isn't this one. Cached on the device (`papamap-my-answers`, tied to the
logged-in name so a second account on a shared computer never inherits the
first one's numbers, cleared outright on logout, along with the throttle
clock that used to leave a fresh login showing "0 Antworten" for five
minutes), shown at once and topped up in the background — bounded to a
handful of requests per open, split between what's new since the last visit
and continuing a backfill cursor into the reader's older history a first
open's budget could not reach, with a quiet note while that backfill is
still incomplete so the total is never shown as final before it is. An
answer just given is added the moment OSM confirms the write, from that
write's own reply, so the count moves on the same tap rather than on the
next time the list happens to be paged. Attributing many answers against a
dataset of tens of thousands of features runs through a coarse grid index
built once per loaded dataset, not a fresh full scan per answer. No
ranking, no other reader's name, anywhere: the owner ruled that out early,
and the API call itself never asks about anyone but the one person logged
in.

Saved places are a star, next to a pin's or a play place's name rather than
in the Route row, kept only on the device (`papamap-saved`, up to 200) —
enough to show and fly back to a place even if tonight's build no longer
carries it, because the star keeps its own `lon`/`lat`, not just an id. A row
opens the place's popup and flies there, the card fitted once the flight lands,
as the nearest button does (until 5 Oct 2026 the rows flew first and opened
second: a saved table was reopened through the share link's own `openPin`,
whose jump stopped the flight dead, and a saved play place's popup pan stopped
the flight where it stood, from a country view with the card open over it); a
place no longer carried gets the flight alone. The dialog lists them newest
first, with tonight's pin colour when the place is
still on the map and a plain dot when it is not, and the distance from
wherever the reader last stood.

### The first-launch intro and what's new

A new reader is not told what the colours mean, that a grey pin can be
answered or that a city can be saved offline. The first answer was no
onboarding: it stands between a parent and the map on the first launch. **On 2026-09-28 the owner reversed that** after two
testers asked for an intro independently, one of whom also could not find the
language switch.

- **The intro, store app only** (`maybeShowIntro`, `web/app.js`; the pure part
  in `web/me.js`): one dialog on the first launch, once. One sentence on what
  the app is, then the features nobody guesses (nearest table, Papa/Mama,
  answering a grey pin, offline cities, Mein PapaMap; `INTRO_FEATURES`), and a
  language picker that drives the header's own. It
  waits for the boot's location fix to settle, so the camera has landed and nothing
  moves under it, and it never opens over another dialog or a pin a widget tap opened (it then
  shows at the next launch). The website shows none of it.
- **The key** (`papamap-intro`) holds the shell pin the reader last saw the
  screen for, and is written when the dialog is *shown*, not closed: a hint that
  returns until it is obeyed is an advert. It replaces the one-time toast
  (`toastTip`, `papamap-tip-seen`), which is gone.
- **The way back** (CONTRACT v84): "Einführung noch einmal zeigen" under the
  links in Mein PapaMap closes that dialog and opens the intro again, without
  touching the key. A Czech tester tapped the intro away by reflex before
  reading it and asked where to find it (2026-10-09); there was no answer short
  of clearing the app's data.
- **What's new**: after an update the same dialog lists the release's notes,
  but only when `WHATS_NEW` (`web/me.js`) has an entry whose `since` is newer
  than the acknowledged pin. A release with something to say adds one entry
  and translates its keys in all 32 languages; a release without one shows
  nothing, and the key is caught up silently so the next release's notes are
  measured from here. A downgrade or a seeded key shows nothing.
- **The phone's own tips are gone** (CONTRACT v85): the widget, Control Center,
  Siri and launcher-shortcut lines closed the intro until 2026-10-10. A Czech
  tester said they did not belong there, and testers had already found the
  first screens too wordy. The phone's own widget and control galleries list
  PapaMap, and the store listings name them. They left "Mein PapaMap" earlier
  (CONTRACT v60, "Mehr aus der App"), so the app no longer explains them anywhere.
- **The store screenshots carry the rest**: one feature per picture.

## The store app

`app/` is the same map in a native shell (Capacitor) for the App Store and Google Play — the
very same `web/` tree, with `web/native.js` as the only seam; on the website every export of
it is inert. It exists for the four things a web page cannot do (`app/README.md` has the
layout, the build and the signing):

- **A first screen that is a map.** The website's header is a website's: four links, a
  language picker, a tagline that is the page's `<h1>`, a stats strip — 218 of a 667px phone
  before the notch, and "too much on the screen" was the first thing the first testers said
  (2026-09-21). `bootNative` moves the links and the picker into the foot of "Mein PapaMap"
  (`#me-about`; the same nodes, so every listener and the area link's relabelling come along)
  and `.native` hides the tagline and the stats strip. The strip rode into the dialog too until
  CONTRACT v60: it is the site's copy — the sweep, the worldwide one-sidedness, the data date —
  not the reader's, and the area pages, the leaderboard and the methods page behind those links
  carry every one of its numbers in more depth. What is left is the brand, "+ Ort hinzufügen"
  and the chip row: 96px. The website is unchanged.
- **A city offline.** The website may not keep a basemap (see *Offline* above: the OSMF tile
  policy), so the app brings its own: a PMTiles extract of the Protomaps daily build per
  leaderboard city, cut weekly by `pipeline/tiles.py` and listed in `tiles/index.json`
  (CONTRACT.md v33). A saved city is drawn as vector layers under the pins, with or without a
  network. A mounted city is its whole file in memory, which is why only the cities the view is
  on are mounted, two at most (`citiesToMount`) — six saved cities read at launch would have
  iOS kill the app, and deleting a city needs the app.
- **"Nearest changing table" from Siri and Spotlight**, and
- **a home-screen widget** with the nearest table the reader can reach, its distance and its
  pin's colour. Both run in Swift over a compact copy of the tables the app writes into its App
  Group container — already narrowed by the wheelchair chip and read with the reader's
  Papa/Mama setting, so the widget, the shortcut and the app's own button name the same table.
  `status` is read there, never derived. Under the chip a `wheelchair=limited` table is named
  as such in words on the widget and in Siri's sentence ("limited wheelchair access", the
  map's exclamation mark), never as a colour. Neither trusts an old position: the widget
  reads the phone's last fix and, like Android's, treats one older than half an hour as none
  — with permission granted, that is an ordinary state, so it says "Tap and PapaMap finds it"
  and the tap runs the map's own "nearest" button (`papamap://nearest`), as on Android; only a
  widget without the permission says "No location". Siri, which asks for a fresh fix, falls back
  to the last one only when it is under half an hour old, rather than naming a table near where
  the phone was this morning. Their distances round like the map's, to 10 m first, so 999.6 m
  reads "1.0 km" on the widget and in Siri ("1 km" on the map), never "1000 m".
- **A button in Control Center** (iOS 18), which is also a Lock Screen button and the Action
  button: one tap on the nearest reachable table, no app to find first. It asks the same
  question as the shortcut — one lookup, `NearestLookup`, so the two cannot drift apart — from
  an intent that runs in the app, because only a foreground app may ask for the position. It
  shows no distance: Control Center is drawn from a process with no fresh fix, and a number
  quietly hours old is worse than none.

- **A request for a store rating, at a calm moment, at most every 30 days.** A device becomes eligible after the
  reader's third successful answer or the third separate day on which they opened a pin,
  whichever comes first (`papamap-review`, on this device only; counted from this build on). The
  ask fires at the next pin close, a second later, and only if no pin, dialog, room card or search
  is up by then: never on launch, and never while the reader is busy swapping one pin for another.
  After an ask the device waits 30 days before the next pin close may ask again (CONTRACT.md v98):
  a single ask was lost for good whenever the store swallowed it, as TestFlight always does.
  Whether the sheet appears is Apple's or Google's call (both rate-limit it) and nothing comes back
  to the page. The website neither counts nor asks (CONTRACT.md v52).

- **Every language of the map, on the store page too.** The shell speaks all 32 languages the
  website does, chosen from the phone's language list and switchable in the intro — but the
  iOS bundle declared only `en` and `de` in `CFBundleLocalizations`, so the App Store's
  "Languages" row and Settings → PapaMap → Language said two, and both store listings existed
  in those two alone. The plist now declares all 32 (Apple's own codes where they differ:
  `nb`, `pt-PT`, Cyrillic `sr`), and `app/listings/<lang>.json` holds the listing per map
  language, pushed to both stores by the `listings-push` task (`app/README.md`): 22 of the 32
  exist as App Store locales, 30 on Google Play, and a language a store lacks is skipped by
  name rather than mapped to a neighbour. What stays English and German: the location
  prompts, the Siri phrases and the Android widget-picker strings — native resources, one file
  per language each, not worth 30 files for a sentence apiece.

**On Android** there is a home-screen widget and a launcher shortcut, and no Siri or Control
Center. The widget is the iOS one's twin in Java (`NearestWidget`, over the same compact rows,
written by a `PapaMapShare` plugin of the same name and methods, and the same rule in `Tables`,
which a JUnit test holds to the map's), with one honest difference: it has no fix of its own to
ask for. It reads the phone's last known position and drops it; on Android 10 and later an app
that is not on screen may be handed none without the background location permission, which
PapaMap does not ask for, and a fix older than half an hour counts as none. So "no position" is an
ordinary state there: the widget says "tap and PapaMap finds it", and the tap opens
`papamap://nearest`, which runs the map's own "nearest" button — the same fix, the same permission
question, the same answer. The launcher shortcut (long-press the icon, or drag it onto the home
screen) is that same link and nothing else. The app redraws the widget whenever it gets a fix
of its own (at launch, and on the locate and nearest buttons), since that is when the phone's
last known position has just been renewed; the widget still only ever reads that position, so on
a phone whose location service does not share the app's fix it can stay without a distance until
its next half-hourly update.

All of them end at the same deep link, `papamap://table?osm=…`, and only the widget's tap takes it
through the OS. Siri's cannot: `OpenURLIntent` is the universal-link API, and handed the app's
own scheme iOS brings the app to the front and drops the URL — `application(_:open:)` never
fires, so the page is never told which table was found. Build 20 did exactly that: Siri said the
name and the distance, the tap opened the map on wherever it had been, and the same link from
the widget opened the pin. So the tap runs an intent of the app's own instead (`OpenTableIntent`,
`openAppWhenRun`, which is what makes `perform()` run inside the app), and that leaves the link
in a one-value slot the app's plugin empties into Capacitor's own opened-URL path. The slot is
read once and removed whatever its age, and ignored when it is older than two minutes: a tap
that never arrived must not open a table on some later morning. The Control Center button goes
down that same path for a reason of its own (`OpenNearestTableIntent`): its intent must run in
the app to be allowed a position at all, so it looks the table up there and leaves the link in
the same slot — and when it finds none, it leaves nothing and the app simply opens on the map,
because a control that does nothing at all reads as broken.

The promises of the page hold unchanged: the position is used on the phone and never sent,
the dataset comes from papamap.de, and an answer goes to OpenStreetMap under the reader's own
account — with `host=https://papamap.de/` on the changeset, the OAuth return by
`papamap://auth` being the only difference. Location in the app comes from a short position
watch rather than one "current position" request: iOS holds the latter back for seconds until
it likes the accuracy; the first fix good to 100 m wins, after three seconds the best seen.

The app keeps the dataset the way it keeps a city: the native downloader puts the file on the
phone, beside the last good copy, and it replaces that copy only once it has parsed. (Build 18
handed the 18 MB across the bridge as one string and came up in airplane mode with the city and
no pins.)

**The website and the app no longer share one rule.** `sw.js` still runs the trade the site has
always run: the network gets eight seconds, and a stored copy answers after that (see *Offline*
above). The app draws from its stored copy **first, always, on every single launch** — no clock in
front of the pins, no question asked of the network at all — and refreshes it behind that draw.
The two used to be one rule, explained once; they no longer can be, because the question the old
app rule turned on — "is there a network right now?" — has no trustworthy answer on iOS.

`navigator.onLine` was the first thing tried and is simply wrong there: build 20 came up in
airplane mode reporting **online=true** inside the app's WKWebView, so a shortcut keyed on it never
fired. `@capacitor/network` (`SCNetworkReachability`) was tried next, asked once a launch before
the four loads — and TestFlight build 21, on the owner's own iPhone, still spent the full eight
seconds in airplane mode: the loader's own diagnostic note read `online=true (native)`. The cause
was an auto-connect VPN profile — iOS reports the network reachable through
`SCNetworkReachability`'s on-demand flags even with no route out at all when such a profile is
active, and the plugin read those flags as connected. Turning the VPN off made the wait vanish.
Since no answer to "is there a network" that iOS can give is trustworthy — not on that phone, and
not on anyone else's with the same kind of VPN setup — the loader stopped asking it anything. The
only question worth asking is "is there a copy", and reading either answers that or it doesn't,
with nothing put to the network at all.

So `loadJSONNative` (`web/native.js`) reads the stored copy — `path`, or `.new` when that is the
only copy there is (the launch after one too slow to finish downloading) — and returns it before
the download that will refresh it is even started. That ordering is deliberate, not incidental: an
earlier version of this change started the download first and had it race the read, and when the
only copy on the phone was `.new`, the download's own write could land on top of the very file the
read was still working through. The refresh runs on regardless, and when it lands it is compared —
as raw text, not parsed objects, since these files run to several megabytes and the dataset is
rebuilt once a night, so most launches find no difference at all — against what was drawn. A file
that reads differently is promoted and handed back for the page to redraw with; one that reads the
same is quietly dropped; one that does not parse is dropped and reported as a failure, the same
"never trust a `.new` that has not proved itself" rule the old loader always kept. None of this
blocks the pins from drawing, because none of it runs before they do.

**Letting go is not cancelling**, and that much survives verbatim from before — it now describes
the refresh rather than a clock-abandoned first download, and it *also* still describes the one
case where there genuinely is no copy to fall back to (a first launch): the download the page stops
waiting for keeps running, and when it lands it is parsed and promoted anyway. Without it, a link
merely *slow* rather than dead would abandon its download on every single launch and never
actually finish one. The service worker's eight seconds make the same call — its timed-out request
still stores the response it eventually gets, but only when its validators differ from the stored copy (an unchanged dataset is not rewritten). A file that does not parse is deleted instead, never
promoted, because `.new` is itself a file the loader reads. A first launch too slow for the twenty
seconds it is given (`NET_MS`; the page's own fetch shares what is left of that same budget) draws
an empty map once; the launch after it has the data. Those twenty seconds are not blank, since 1.3.2: `bootNative` renders the chips at zero before the load starts and, a second later if the data is still out, puts "Loading changing tables…" in the header, so a waiting first launch looks like an app loading rather than an app with nothing in it — on a phone whose network hangs rather than fails (Airplane Mode behind an auto-connect VPN profile), the only sign of life for the whole wait.

The known rough edge this removes: a reader on a slow-but-working link used to be told "Offline —
the map is showing stored data" on every visit that happened to read the copy, which was not wrong
but was unkind and, under the new rule, would have become permanent — `fromStore` is true on
*every* app launch now, copy-first. The toast is rebuilt on a fact that is actually rare rather
than universal: it shows only once the background refresh for every one of the four files has
settled and **not one of them** found anything fresh at all — a refresh still in flight, or one
that landed and matched what was already drawn, says nothing. What used to be one boolean
(`fromStore`) is now a small wait for four promises to settle and a check that none of them
brought anything back.

**The fourth file is the canary for the other three.** `data/stats.json` is about a kilobyte,
against 18.5 MB raw for `changing_tables.geojson` and 3.3 MB for `play_places.geojson`, and the
same nightly build writes all four in the same second — so a launch that already has every file
on the phone used to redownload the two big ones (and `areas.json`) every single time, just to
learn nothing had changed. Now a launch with a stored copy of `stats.json` refreshes *that* file
first, and downloads the other three only when its raw text turns out to differ from what was
stored. A launch with nothing new costs one small request instead of four; one with a real
nightly build still refreshes every file, exactly as before.

`loadDatasetNative` (`web/native.js`) owns this ordering — `web/app.js`'s `loadJSON` stays the
website's own plain fetch, and a new `loadDataset` picks between it and `loadDatasetNative` on
`isNative()`, still the only branch, handing `boot()` and `watchRefresh` back exactly `loadJSON`'s
`{ json, refreshed }` shape per file either way. `loadJSONNative` itself gains two options a plain
load never sets: `gate`, a promise the stored-copy branch awaits *after* its own drawn-from-`.new`
self-heal but *before* starting a download — `"changed"` proceeds exactly as an ungated file
would, `"unchanged"` and `"failed"` each settle without ever calling the downloader at all — and
`hold`, which downloads and compares as usual but leaves a changed answer sitting at `.new`
rather than promoting it, because stats.json is not allowed to promote itself until the three
files it gates have had their own say.

The invariant this keeps, and nowhere else has to: **the stored stats.json is never newer than
any stored copy of the other three.** Each of the three still promotes itself the moment its own
download differs, independently of the other two, same as it always has — only stats.json's own
promotion waits until all three have settled ok, changed or unchanged either counting, and is
thrown away instead if any one of them failed, so the next launch reads last night's stats.json
again, finds it still differs from tonight's, and tries the whole thing over. Without that wait, a
single failed big download on an otherwise ordinary night would leave the phone a day behind with
nothing to notice: every later launch would read the already-promoted stats.json, find it
unchanged, and never ask for the big files again. A file with no stored copy of its own always
takes the long path regardless of what the canary says, and a launch with no stored stats.json at
all to compare against gates nothing — every file, stats.json included, loads exactly as it did
before this existed. The one edge accepted rather than closed: a phone that happens to refresh in
the exact second the nightly build is still being written can draw a new stats.json against
still-old big files; it is indistinguishable from an ordinary missed refresh and catches up the
same way, the following night. A second, rarer way to the same edge: the app killed while
stats.json's own `.new` is held (downloaded, but not yet promoted — the three gated files hadn't
all settled ok yet) *and* its `path` copy has since gone unreadable. The next launch self-heals
`path` straight out of that `.new` before its own download even runs, so the download it then
does compares against a stats.json that already reads as last night's build, finds no difference,
and never asks the three at all. Same consequence as the edge above: at most one night behind, and
it self-heals the following night, once a genuinely new build makes the comparison differ again.

Nothing about any of this is sent anywhere or written down; the state that decides it lives in
memory for the length of one launch.

TestFlight builds 20 and 21 printed, at the foot of the offline dialog, which of the loader's
paths had answered for each file and what the OS had said about the network. That block settled
the airplane-mode bug and was then removed; the loader still fills in a note of which of its own
paths answered, which is what its tests read.

One thing the app never shows is the Ko-fi link: Apple wants a tip for the developer to go
through in-app purchase, and the developer account is declared a non-trader because the app has
no purchase and no donate button. On the app's own page the link is not there at all —
`app/shell.mjs` cuts every `donate` element (the footer span, the header coffee, the add-a-place dialog's thank-you line) out of the bundled `index.html`,
separator included, and the build fails if it cannot find it or leaves a Ko-fi URL behind. But
the app also opens the website's pages — a country page, the leaderboard, the methods, and the
map itself when a reader taps "back to the map" — and those are the website's, link and all,
inside an in-app browser that is still the app (issue #124). So `openExternal` marks every URL
it opens on our own origin, and only those, with `?app=1`; `web/in-app.js`, loaded blocking from
the head of each of those pages, reads the flag, remembers it in `sessionStorage` for the rest
of that in-app browsing session and puts `.in-app` on `<html>` before the first paint, under
which the CSS hides the donate span; once the session remembers, the script takes the flag out
of the address again, so a link shared out of the in-app browser does not hide the line for
whoever opens it. The header nav (moved up from the footer, Nov 2026) carries a Kontakt link (`mailto:` the site's own address, the
word in the page's language: `contact` in `web/i18n.js` on the map, `CONTACT_WORD` in
`pipeline/pages.py` for generated pages, plain text on the static pages), so readers write
there and not to the owner's personal address; the app cuts it (`app/shell.mjs`) because the me dialog already has the feedback link.
Every generated footer gets that span at render time
(`wrap_donate` in `pipeline/pages.py`, one rule over ~50 hand-written footers, raising rather
than shipping the link). A reader on the open web sees exactly what they saw before, and with
JavaScript off nothing happens at all.

