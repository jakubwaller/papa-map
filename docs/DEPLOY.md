# Deploying papa-map (static)

The site is static: the nightly pipeline writes the dataset files into `web/data/` and the area
and leaderboard pages into `web/wickeltische/`, and any web server serves `web/` as plain files.
No database. The two long-running processes beside the web server are the live updates (`delta`) and the search proxy (`geocode`), and the site works without either.

The live deployment runs the bundled `docker-compose.yml`: a `caddy:2-alpine` container that
bind-mounts `web/`, which is why `git pull` is the whole deploy for a web-only change and no
image rebuild is involved. The exception is `deploy/papamap.Caddyfile`: Caddy reads it once at
container start, so a change there needs `docker compose restart papamap` after the pull —
the restart re-mounts the file and picks up the new content. (Verify with
`curl -s 'https://papamap.de/?lang=en' | grep og:title` — it must card in English.) A change
to `docker-compose.yml` itself (a mount, an `environment` line) needs `docker compose up -d
papamap`, which recreates the container; a restart does not re-read the compose file. Serving the directory with a static web server you already run works
just as well — both paths are below.

Works on any always-on Linux box. Substitute your own paths and domain; `DOMAIN` stands for
wherever you host it.

## One-time

With Docker, which is how the live site runs:

```bash
ssh <your-server>
git clone <repo-url> papa-map && cd papa-map
# mountpoints, owned by you — before `up`, which would otherwise create them root-owned,
# and the tiles and ops services run as 1000:1000 (edit their `user:` if your uid differs)
mkdir -p web-data/wickeltische web-data/private web-data/tiles ops-data && touch pipeline.log
docker compose up -d papamap               # static server on :8012, no host port
docker compose run --build --rm pipeline   # first dataset build
```

Already ran `up` without them? `mkdir -p` on a root-owned directory changes nothing, so hand
the two `up` created over instead, and create the third (only the `ops` service mounts it):
`sudo chown -R 1000:1000 web-data/tiles web-data/private && mkdir -p ops-data`.

The container publishes no host port; point your existing ingress at it. The live setup
reverse-proxies `papamap:8012` from a shared host Caddy over the external `web_proxy` network.

**Without Docker** — a venv plus any static web server:

```bash
ssh <your-server>
git clone <repo-url> papa-map && cd papa-map
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m pipeline.run    # first dataset build
```

That needs Python 3.10 or newer: the pinned `requests` installs on nothing older (the image and
CI use 3.12). macOS's own `/usr/bin/python3` is 3.9 and too old.

(No git remote yet? `rsync -av --exclude .venv --exclude .git ./ <your-server>:~/papa-map/`
from the dev machine works the same; re-run it to update.)

Then serve `web/` with anything that can serve static files. Caddy example:

```
DOMAIN {
	encode gzip
	root * /path/to/papa-map/web
	file_server
}
```

If Caddy runs in a container, bind-mount the site into it first (add
`- /path/to/papa-map/web:/srv/papa-map:ro` to the caddy service's `volumes:` and point
`root` at `/srv/papa-map`), then `caddy reload`.

## Search proxy (`geocode`)

`pipeline/geocode.py` answers `GET /geocode` for the search field: it adds the Geoapify key, stops
at 2,500 requests a UTC day and 4 a second, and logs neither text nor addresses. Without it, or
without a key, search runs on Photon. First deploy, on the server, in this order:

```bash
cd /path/to/papa-map
mkdir -p geocode-data                      # before `up`: Docker would create it root-owned, and then every request is refused
(umask 077; printf 'GEOAPIFY_KEY=%s\n' 'PASTE_KEY_HERE' > geocode.env)   # git-ignored
git pull --ff-only                         # the web files go live here; until the next two commands search uses Photon
docker compose up -d --build geocode
docker compose up -d --force-recreate papamap   # the Caddyfile is a single-file bind mount
docker logs papamap-geocode                # "listening on :8013, key set"
curl -s 'https://papamap.de/geocode?text=Hamburg&lat=53.6&lon=10.0&lang=de' | head -c 200
cat geocode-data/count.json                # the count went up by one
```

Later changes under `pipeline/geocode.py` need `docker compose up -d --build geocode`; a new key needs
`docker compose up -d geocode`. A garbage `count.json` refuses every request. Replace it
with a used-up day (no restart, the file is read on every request; search is on Photon until the next UTC day):

```bash
printf '{"day":"%s","count":2500}\n' "$(date -u +%F)" > geocode-data/count.json
```

Never delete the file on a day with requests: the count would restart at zero, past the free 3,000.

## Weekly city basemaps (store app)

The store app (`app/`) lets a reader keep a whole city's basemap on the phone. The files are
PMTiles extracts of the Protomaps daily build, one per leaderboard city (`pipeline/tiles.py`),
written to `web-data/tiles/` and served at `/tiles/` (the compose file mounts the directory,
the Caddyfile adds the CORS header the app needs). Weekly is plenty for a basemap, and the
Protomaps bucket is meant for extracts rather than for daily hammering:

```cron
0 12 * * 0 cd /path/to/papa-map && docker compose run --build --rm tiles >> tiles.log 2>&1
```

About 3 GB on disk for the 62 cities at zoom 14 (Hamburg is 24 MB), roughly a minute per city
over the network — the whole run is well under two hours. `web-data/tiles` is created in the
One-time block so the host user owns it (the service runs as 1000:1000). One city by hand:
`docker compose run --build --rm tiles python -m pipeline.tiles --out /out/tiles --only hamburg`.
The image carries the `pmtiles` binary (Dockerfile, pinned and checksummed), so the host needs
nothing new. After the first run, `curl -sI https://papamap.de/tiles/index.json | grep -i
access-control` must show `*`; the Caddyfile change needs the container restart described above.

## Live updates (in-page recolour + OSM edits within a few minutes)

`pipeline/delta.py` follows OpenStreetMap's minutely replication diffs and writes
`web-data/delta.json`, which the frontend polls and merges on top of tonight's dataset — a reader's
own answer recolours instantly (`stats.json`'s `answer_status`), and anybody else's edit anywhere
reaches every reader within about 2–4 minutes. It is a long-running loop, not a cron, so it is
started once with the rest of the stack rather than scheduled:

```bash
docker compose up -d delta
```

No cron entry — `restart: unless-stopped` in `docker-compose.yml` keeps it running across reboots
and container restarts the same way the `papamap` service does. It is built from the same Dockerfile
as the pipeline (into an image of its own, see below) and shares its `web-data/` mount (`PAPAMAP_DELTA_PATH`/`PAPAMAP_DELTA_STATE_PATH` point it at
`/out/delta.json`/`/out/private/delta-state.json`), so a code change under `pipeline/` needs
`docker compose up -d --build delta`. Every `build: .` service has an image of its own
(`papa-map-delta` here), so `docker compose build pipeline` rebuilds only the nightly build's
image, and a plain `up -d delta` after it keeps the old container running — which is how the
2026-09-30 deploy left the follower on the previous code. The service does not rebuild itself
on a plain restart either. `docker logs -f papamap-delta` shows one line
per tick (sequence number, tables/places upserted); a network error is logged and the previous
`delta.json` is left exactly as it was, retried the next minute — it never crash-loops. A long
catch-up (after a new nightly base, or downtime) is walked 120 sequences per tick, back to back,
each tick writing `delta.json` and the state, so a fetch that fails part-way logs
`WARN delta: seq N failed` and keeps every sequence walked before it.

A way or relation carries no coordinates in the diff, so one that is not already in the base needs
an OSM API lookup; when that fails it is queued in `delta-state.json` and retried every tick (up to
30 retries, at most 200 queued) instead of waiting for the nightly build. The log names every failed
lookup, every give-up and every eviction, and the per-tick line ends with `N lookup(s) pending`
while the queue is non-empty.

The delta's own country-coverage filter reads `web-data/private/areas-bbox.json`
(`PAPAMAP_AREAS_BBOX_PATH` on both the `pipeline` and `delta` services, since the nightly build
writes it and the delta reads it) — one padded bbox per sweep area, written by every nightly build
next to `toilets_counts.json`. Before the first build under this version has run (a fresh clone, or
mid-upgrade), the delta logs that the file is missing and falls back to a single bbox around the
whole loaded dataset; nothing to do about it beyond letting the next nightly build run.

`delta.json` is served at `/data/delta.json` with its own 60-second `Cache-Control` (the
`deploy/papamap.Caddyfile` rule that overrides the rest of `/data/*`'s 900-second one) — the app's
3-minute poll would otherwise mostly hit a stale edge copy. No new mount, no new host port, and
nothing here writes to OSM.

## Daily data refresh

`crontab -e`, matching the live schedule:
```cron
0 2 * * * cd /path/to/papa-map && flock --verbose -w 21600 /tmp/overpass.lock docker compose run --build --rm pipeline timeout -k 5m 6h python -m pipeline.run >> pipeline.log 2>&1; sleep 900; docker compose run --build --rm ops >> ops.log 2>&1
```
The lock is shared with the other Overpass jobs on this host (Zapfkompass, Dopivatel), so their
sweeps queue behind this one instead of competing for the same mirrors from one IP; each waits
up to 6 h for it, and `timeout` inside the container ends a hung run after 6 h so it cannot
hold the lock, or keep the ops check from running, any longer. The ops check (below) follows on the same line after `;`, outside the lock,
so it reads that night's finished build and still runs, and reports, when the build failed.
The `sleep 900` gives the live-updates follower time to rebase onto the new dataset (about a
minute, measured 2026-10-27) and puts the check past `DELTA_REBASE_GRACE_MIN`, so the page does
not show a fresh build as "behind" and a follower that never rebases is still reported. A night
whose build never started because the lock stayed busy for 6 h leaves only flock's timeout line
in `pipeline.log`; the 48 h stale-dataset alert is the backstop for that.
Outside Docker the equivalent line is
`0 2 * * * cd /path/to/papa-map && ./.venv/bin/python -m pipeline.run >> pipeline.log 2>&1`.

**Where the data comes from (since 27 Dec 2026).** The build asks Postpass, Geofabrik's SQL
endpoint over OSM (`pipeline/postpass.py`): two queries for the whole planet, about 60 MB and
under a minute, plus ten small ones when the area boundaries in `web-data/private/boundaries/`
(30 MB) are missing or 30 days old. Overpass is only the backup, because it caps this
host's computing time per day (it refused everything after about 60 queries on 27 Dec 2026) and an
Overpass-only build needs about 300.
When Postpass gives nothing, a WARN line says so on the ops page and each area is built from its
saved answer; Overpass is asked only for areas whose answer is 3 days old, at most 40 a night,
oldest first, and the leaderboard, toilet counts and high chairs wait. The ops mail says so from
that third day. A server with no saved answers and no `toilets_counts.json` cannot build all 184
areas until Postpass is back. A boundary that was broken in OSM on the day it was fetched is fetched
again after deleting its file. The free service comes without any promise, and its
[terms](https://postpass.geofabrik.de/) allow one query at a time from a client that says who it is
(`PAPAMAP_POSTPASS_CLIENT`, `papamap.de` by default). To go back to Overpass alone, run the build with
`-e PAPAMAP_POSTPASS_URL=`; the timings and rounds described below are that build's.
The build peaks at about 630 MB of memory, 360 MB from Overpass alone (measured on a Mac).

**02:00, and it stays there — do not move it earlier.** The 46-country build measured 80
minutes from 02:00 on 2026-09-05, when it was still 208 queries (73 sweeps, 73 counts, 62
leaderboard cities); the ops mail below runs right after the build, so it reads a finished
one. (02:00 was the move for Europe-complete on 2026-08-22, 03:30 for the UK and
France before that.) What keeps the build from growing with the areas is the toilets-count
rota (2026-09-05): each area's `amenity=toilets` count is refreshed one night a week rather
than every night, so a night costs one query per area plus a seventh of the counts — which
is the room waves 2 and 3 took the same day: the US per state and Canada per province add
64 areas, Japan per prefecture 47 more, for about 270 queries a night (184 areas + 62
cities) — a third above the pre-rota night's 208, so expect ~105 minutes and a finish near
03:45. A night when Overpass is struggling runs longer by design: failed
areas are retried in rounds until 4.5 h after the start (`PAPAMAP_SWEEP_DEADLINE_S`), about
06:30. After that no query starts, even inside a running round, for an area that has a saved
answer from the last 7 days: it is built from that answer (below), so such a night ends near
06:30. An area with no saved answer (the first night after deploy or after a country joins) is
still swept late, and the ops mail waits for it. An area that keeps failing with an error a retry cannot fix (a 400 or a pipeline bug)
goes to its saved answer after six tries while the other areas keep their rounds. An empty answer is not such an error: a mirror whose area database is
broken returns one, so it waits for the deadline like an outage. The ops mail moved from 05:30 to 07:30 on 2026-09-25 so it reads
that night's outcome rather than a build still in progress, and on 2026-10-27 onto the build's
own cron line, which settles that for good. (Until then the rounds were a fixed six, and on
2026-09-25 stale mirrors used them all up in 45 minutes of waiting while the good hosts were
resting.)
**The high-chair query (v110) is on the same weekly rota**, one small query per area on its
own night, with its saved answer in `web-data/private/sweeps/` covering the others. The
first build after the deploy that brings it finds no saved answer anywhere, so it queries
every area once and runs long (an hour or two more). Areas past the deadline get their saved
sweep and no high-chair rings that night, and fill in on later nights; from then on the rota
spreads the areas across the week by a hash of their names. A daytime run right after that
deploy takes the cost off the night. Rebuild the `delta` image in the same deploy: the
follower carries high-chair edits across rebases (`hc_carry` in its state file) and emits
their delta key.

Queries to one host are at least 20 s apart (`PAPAMAP_OVERPASS_MIN_INTERVAL_S`), so about 300
queries take about 100 minutes.

**Earlier than 02:00 is not an option on this host:** the VPS runs Europe/Berlin, and 01:00
CEST is 23:00 UTC of the *previous* day. The rota dates its entries and the leaderboard its
history in UTC, so on the night of the spring clock change two builds would share one UTC
date — the leaderboard's same-date rule would drop a day of history. 02:00 local is 00:00
UTC at the earliest, on the right side of midnight all year.

**The pipeline container is on the host network** (`network_mode: host` in
`docker-compose.yml`), so it has the host's IPv6 address. Overpass banned this host's IPv4
address at the TCP level on 2026-08-23 while still answering it over IPv6, and the bridge
networks are IPv4-only — every container query failed for six hours and the run looked
like an outage. beer-map on the same host also queries Overpass from the same addresses;
its jobs sit at 04:00 and Sunday 05:00, after this one. Keep the two apart: the ban arrived
four minutes after both started in the same minute (02:00 at the time).

The pipeline writes atomically (temp file + rename), so the server never serves a
half-written file; if taginfo or Overpass is down, the previous JSON stays in place.
An area Overpass still has not answered at the 4.5 h sweep deadline, or one stuck on an
error a retry cannot fix, is built from its last
good answer, at most 7 days old, kept in `web-data/private/sweeps/` (a WARN line on the ops
page names it), so one bad area no longer throws away the rest of the night. Only an area
with no such answer still aborts the build.

The same run rewrites `web/wickeltische/` — the per-area pages (16 Bundesländer + index,
one page per other swept country in its own language, and four hubs over chunk pages:
france.html + 13 régions, united-states.html + 50 states and DC, canada.html + 13
provinces and territories, nihon.html + 47 prefectures), the English twin of every country
page not written in English (42 `<slug>-en.html` files, `deutschland-en.html` among them),
plus the 32 leaderboard pages — and `web/data/areas.json`, the area index the map's footer
link reads. They are build output, not repo content, so **a fresh clone serves 404s there
until the first build runs**: the sitemap lists all 221 of those URLs unconditionally (the
twins are deliberately not in it). Run the pipeline once after deploying rather than waiting
for the nightly cron — until it runs, the footer link keeps its language-routed fallback.

A full build also maintains `history.json` next to the other generated JSON (the
per-region daily counts behind `wickeltische/rangliste.html`) — same directory, same
mounts, nothing new to wire up. It is state, not a nightly rebuild: deleting it resets
the leaderboard to day one, so leave it alone when cleaning build output, and seed it
with `pipeline.backfill` when deploying fresh — on the VPS, detached, with a bigger query
budget than the nightly build (attic queries over a whole Land take ~3 minutes):

```bash
docker compose run -d --name papamap-backfill -e PAPAMAP_OVERPASS_QL_TIMEOUT=300 \
  pipeline python -u -m pipeline.backfill 2026-08-07
docker logs -f papamap-backfill      # one line per region; ~1 h per date
```

It writes into the same mounted `history.json` and never overwrites a day that exists,
so it is safe to run next to (or after) the nightly build. Re-render the pages afterwards
with a build, or wait for the next one.

`toilets_counts.json` in the same directory is state too — the per-area
`amenity=toilets` counts with the date each was last counted, which is what lets the
build recount every area one night a week instead of every night. Like `history.json`
it is served, at `/data/toilets_counts.json` (public aggregates, nothing else). Unlike
`history.json`, it is read at the start of a build and written whole at the end, so a manual
`docker compose run` that overlaps the nightly build writes back the snapshot it loaded and
drops the entries the other build committed in between — those areas recount the next night,
a one-night cost and nothing worse, but do not run two builds at once expecting both to keep
their counts. Deleting it costs
exactly one night of counting (every area is recounted, as before the rota) and
nothing else; `PAPAMAP_TOILETS_COUNTS_PERIOD_DAYS=1` on a manual run recounts
everything regardless.

Under Docker the pages need a writable mount like the JSON does. The image sets
`PAPAMAP_PAGES_DIR=/out/wickeltische` and compose mounts `./web-data/wickeltische` back into
the served tree at `/srv/wickeltische`, so the URL stays `DOMAIN/wickeltische/`. **The
`papamap` container has to be recreated (`docker compose up -d papamap`) for that mount to
exist** — a `git pull` alone leaves it serving the old volume set and every Land page 404s.
`mkdir -p web-data/wickeltische` first, or Docker creates it root-owned.

`web/wickeltische/.gitkeep` is tracked for the same reason `web/data/.gitkeep` is: `/srv` is
mounted **read-only**, so Docker cannot create `/srv/wickeltische` to mount onto and the
container fails to start outright — not a 404, the whole site goes down. The mountpoint has
to be in the repo. (Learned the hard way: recreating the container without it took papamap.de
offline until the directory existed.)

About that cron line: **`--build` is not optional.** The `pipeline` service copies `pipeline/` into its
image (the site is bind-mounted, the pipeline code is not), so a plain
`docker compose run` keeps executing whatever code the image was last built with.
Without it a `git pull` looks like a successful deploy, the build runs green, and
it silently produces a dataset from the old code — which is exactly what happened
when Denmark was added.

## Ops mail (optional, recommended)

`python -m pipeline.ops` compares today's dataset against yesterday's snapshot (state in
`ops-data/ops-state.json`, gitignored) and mails only on an anomaly — stale `generated_at` (>48 h),
missing files, a >20% drop **or a >25% jump** in the total or accessible count, a
`delta.json` that is missing, older than 30 minutes (`PAPAMAP_OPS_DELTA_STALE_MIN`) or whose
`base` is behind the dataset's `data_base` — the live-updates follower dead, stuck or not
rebased — plus one all-clear digest every
Monday, so a silent week means the watcher itself died. The digest carries the day's and week's
changes (new features, grey→green transitions = answered room questions) and, per configured
token, zone-level visit totals (Cloudflare) and the count of changesets made through the
site's own MapComplete theme (OSMCha) — the attributable slice of the mission metric.
Everything is aggregate; no visitor or mapper data.

The OSMCha line can read `UNKNOWN — query failed (…). Not zero.` That is the metadata filter
timing out, not a week without edits. Its cost swings unpredictably — the same query took 21.9 s
on 2026-08-13, over 150 s on 2026-08-18 and 0.5 s on 2026-08-19 — so `OSMCHA_TIMEOUT_S` is set
to 300 s, well above any measurement, and overridable with `PAPAMAP_OSMCHA_TIMEOUT_S`. If the
line says UNKNOWN, re-run the check before believing anything about that week. A re-run on the same day updates that day's entry instead of adding a second one.

The OSMCha window is fetched on **every** run, not just digest days: the ops page draws a
per-day chart of theme changesets, and that series only exists in `ops-state.json`
(`edits_days`), built a run at a time the way the visits history is. The mail still quotes
the count on digest days only. The page sums that series into 7-day, 30-day and all-days
tiles; the all-days tile is called "all time" once the series reaches back to the theme's
launch (`THEME_LIVE_SINCE`, 2026-08-13). The daily fetch began on 2026-08-31 and looks a
week back, so on a state older than that fill the gap once — the same OSMCha query with a
wider window, merged into `edits_days` and nothing else touched:

```bash
cd ~/papa-map && docker compose run --build --rm ops python -m pipeline.ops --backfill-edits 31
```

Same one-page limit as the daily fetch: a window beyond ~500 changesets returns its count
but no split, and the command says the history is unchanged. The answers given on the map
itself (`created_by=PapaMap`, kept per day since 2026-10-05) are a second series,
`web_edits_days`, filled by the same run and summed into the page's "Answers on the map
itself" tiles; that history is all time once it reaches 2026-09-13, the day the room
question could first be answered on the map, so the one backfill above covers both. A third,
`web_area_days` (since 2026-10-20), splits those answers by the sweep area of the pin each one
edited — named from `areas-bbox.json` (`PAPAMAP_AREAS_BBOX_PATH`) the way the live updates name
a new pin's area — for the "Answers in the app by area" table; only area names are stored.

**The check runs in Docker, like the build** — the `ops` service in `docker-compose.yml`,
the same image, run as the host user (uid 1000; edit `user:` if yours differs), with the
data directory, the state directory and `pipeline.log` mounted. The host
needs no Python. `ops.env` (gitignored, next to the compose file) holds the tokens and the
mail settings only; every `PAPAMAP_*_PATH` the check reads is set by the service itself
(`environment` beats `env_file`), so a host layout's paths left in the file are harmless.
One-time — the `mv` is the migration from the host-run check, and it must happen before
the first containerized run, which would otherwise start a fresh state and the page would
lose its run history, visits curve and theme-edit series:

```bash
cd ~/papa-map
mkdir -p ops-data web-data/private && touch pipeline.log   # already done in One-time; harmless
[ -f ops-state.json ] && mv ops-state.json ops-data/ops-state.json     # migrate the state
docker compose run --build --rm ops        # first run: writes the state and both pages
```

After that it runs every night straight after the build, on the build's cron line (Daily data
refresh above): `; sleep 900; docker compose run --build --rm ops >> ops.log 2>&1`. Until 2026-10-27 it
had its own line at 07:30.

Outside Docker the equivalent is to append
`; set -a && . ./ops.env && set +a && ./.venv/bin/python -m pipeline.ops >> ops.log 2>&1` to the build line,
with the state at `ops-state.json` in the repo directory (`PAPAMAP_OPS_STATE_PATH`).

To rewrite the page right now — after a deploy, say — without touching the real state or
sending a mail, run against a copy of the state with the SMTP host blanked:

```bash
cd ~/papa-map && cp ops-data/ops-state.json ops-data/preview.json && \
  docker compose run --build --rm -e PAPAMAP_OPS_STATE_PATH=/ops-data/preview.json \
    -e PAPAMAP_SMTP_HOST= ops; rm -f ops-data/preview.json
```

(A preview after the nightly run updates today's entry in the copy the way a re-run does, so the
page shows the day's real changes; the real state is not touched.)

The same run rewrites the **ops page**, `https://papamap.de/ops.html` — public, English-only,
the report as a page in the order the numbers are read (redesigned 2026-10-06): a status
header, a "This week" strip of tiles, then **Edits via PapaMap** (theme changesets and in-app
answers, stacked per day with 7/30/all-time tiles and a cumulative line), **Movement on OSM**
(recolours per night, "answered since launch" — the → accessible transitions added up, a line
that does not jump when a country joins — beside the dataset's accessible total with every
coverage step pinned and named, and tables added/removed per night), **Dataset** (the three
counts as one proportion bar, the Live updates card — the follower's last tick, replication
sequence, base, pins since the base, pending lookups — and the counts behind the counts) and
**Pipeline** (last night's build from `pipeline.log`, regions and cities with a week's delta
from `history.json`, the daily runs — all collapsed unless the night went wrong). The pins on
the two lines come from `COVERAGE_EVENTS` in `pipeline/ops_page.py`: a night whose `new` jumps
is a coverage step, labelled with the nearest entry — **append a row there when a country
joins**, or the pin reads "sweep areas back after a failed night". Everything on it is
aggregate; the one number it deliberately omits is the Cloudflare request total, because
`methods.html` promises "keine Analytics" and a traffic figure on a public page reads as
exactly that.

It is written to `PAPAMAP_OPS_HTML_PATH`, default `ops.html` next to `stats.json` — under the
Docker layout that is `web-data/ops.html`, served at `/data/ops.html` and rewritten to
`/ops.html` by `deploy/papamap.Caddyfile`. That rewrite is new as of this page: after
pulling it, `docker compose restart papamap` (the Caddyfile is a bind mount; a running
container does not re-read it). `PAPAMAP_BUILD_LOG_PATH` (default `pipeline.log`, i.e. the
build cron's log in the repo directory; the ops service mounts it read-only) feeds the build
section; absent, the page says so.
The live-updates check finds `delta.json` and the follower's `private/delta-state.json` next
to `stats.json` by default (`PAPAMAP_OPS_DELTA_PATH`, `PAPAMAP_OPS_DELTA_STATE_PATH`); an
empty `PAPAMAP_OPS_DELTA_PATH=` disables both the check and the section, and an unreadable
state file only makes the pending count unknown.
Set `PAPAMAP_OPS_HTML_PATH=` (empty) to not write the page at all. A page that fails to
render or write is a WARN in `ops.log`, never a failed check.

### The private ops page

The same run also writes a **private copy** — the public page with two sections in front,
**Readers** and **Apps**, and two more tiles in the "This week" strip. Readers are the fleet
collector's count (pi-monitoring/fleet-ops, `out/readers-history.json`: distinct browser
addresses on document paths per complete UTC day, crawlers, link previews and floods taken
out — the number to quote, never Cloudflare's uniques, of which most are bots on an ordinary
day). The check reads the ledger at `PAPAMAP_READERS_LEDGER_PATH` every run (the `ops`
service mounts the collector's `out/` directory read-only from the sibling checkout
`../pi-monitoring`; `PAPAMAP_READERS_ZONE` defaults to `papamap.de`) and copies the zone's
final days into the state under `readers_days` (capped at 400), so the page's series is its
own; the Monday mail gets a `readers (fleet ledger, 7d …)` line. Unset or unreadable before
any day was copied, the section says so and shows Cloudflare's uniques instead; once a series
exists, a ledger that stops answering shows as the dates standing still, with an amber note
naming the gap (and a WARN in `ops.log`). **The sibling checkout must exist before the first
`docker compose run … ops`**: Docker creates a missing bind-mount source as a root-owned
directory, which a later `git clone` of pi-monitoring would then refuse to overwrite. Those —
zone-level requests and
uniques per complete UTC day — stay in the section's collapsed table for reference; they are
fetched on every run (the mail still quotes them on digest days only) and kept in the state
file under `visits`, capped at 400 days.
`PAPAMAP_OPS_PRIVATE_HTML_PATH` (default `private/ops.html` next to `stats.json`, i.e.
`web-data/private/ops.html`; empty disables).

**Each run asks Cloudflare for 30 days, not the week the mail quotes.** Measured 2026-08-23:
the free plan's `httpRequests1dGroups` served every day back to this zone's first
(2026-07-29, 26 rows), so the earlier "it forgets a day after about a week" belief was wrong
and the state was a week deep for no reason. One request feeds both readers — the page's
history and the mail's seven-day total — so nothing costs more. It also means a fresh state
file backfills a month on its first run rather than growing a day at a time.

**The Apps block** (private page only, `pipeline/appstats.py`): App Store downloads per day,
Google Play installs per day and App Store ratings per storefront, each from its own source
and each optional. The store ids are set by the `ops` service itself (`PAPAMAP_APP_STORE_ID`,
`PAPAMAP_ANDROID_PACKAGE`); the ratings need nothing else — the public lookup API, asked for
24 storefronts, because ratings are per storefront. The rest goes into `ops.env`:

- **App Store downloads** — the App Store Connect API key the build runner already uses
  (role Admin or Sales): `ASC_ISSUER_ID` (App Store Connect → Users and Access →
  Integrations), `ASC_KEY_ID` (in the `.p8`'s filename), `ASC_API_KEY_P8_B64`
  (`base64 < AuthKey_<id>.p8 | tr -d '\n'` — the key on one line, since an env file cannot
  hold a multi-line PEM) and `ASC_VENDOR_NUMBER` (App Store Connect → Payments and Financial
  Reports, top left). Apple publishes a day's report around 05:00 Pacific the day after,
  i.e. after the nightly ops run, so each run asks for the last seven days and a day that is "not
  available yet" fills in the next morning. A day with no downloads is a 404 too ("no sales")
  and is read as the zero it is.
- **Google Play installs** — a service account with *View app information and download bulk
  reports (read-only)* on the app (Play Console → Users and permissions; the upload account
  from `app/android/PLAY.md` can be given that permission too): `PLAY_SERVICE_ACCOUNT_JSON_B64`
  (`base64 < key.json | tr -d '\n'`) and `PLAY_STATS_BUCKET` (Play Console → Download reports
  → Statistics → *Copy Cloud Storage URI*, `gs://pubsite_prod_rev_…`; the `gs://` form or the
  bare bucket name both work). The check reads this month's and last month's
  `installs_<package>_<YYYYMM>_overview.csv` whole on every run, because Play restates a
  month's file daily and lags a day or two.

The history lives in the state file under `app_days` (capped at 400 days), the last ratings
snapshot under `app_ratings`; the Monday mail gets one `apps:` line and one `App Store
ratings:` line from them. A source that is unset, failing or not yet published is said in
words on the page, never shown as a zero.

It is served at `https://papamap.de/private/ops.html` **only once you add the auth snippet** —
`deploy/papamap.Caddyfile` answers 404 under `/private/` until `deploy/private/*.caddy`
exists, so a checkout without it never exposes the page. Access is a token in the URL, the
way Bürgerwecker's admin works: bookmark `…/private/ops.html?token=…`; the first visit also
sets a cookie, so the plain URL works afterwards in that browser. Everything under `/private/`,
the 404 included, goes out `Cache-Control: private, no-store` (set in the Caddyfile, not the
snippet): no shared cache may keep the page, and a browser must not remember a cookie-less 404
past the `?token=` visit. One-time setup on the server:

```sh
cd ~/papa-map
mkdir -p web-data/private                      # already done in One-time; harmless
T=$(openssl rand -base64 30 | tr -d '/+=')
sed "s/REPLACE-WITH-THE-TOKEN/$T/g" deploy/private/ops-auth.caddy.example > deploy/private/ops-auth.caddy
chmod 600 deploy/private/ops-auth.caddy
docker compose up -d papamap                   # first time: new mounts, recreate; later: restart
curl -sI https://papamap.de/private/ops.html | head -1                    # HTTP/2 404
curl -sI "https://papamap.de/private/ops.html?token=$T" | head -1         # 200 + Set-Cookie
echo "https://papamap.de/private/ops.html?token=$T"                       # bookmark this
```

(`web/private/.gitkeep` is the mountpoint inside the read-only `/srv` — it is tracked, and
without it the container refuses to start and the whole site answers 502.)

To rotate the token, regenerate the snippet and `docker compose restart papamap` (it is a
bind mount — restart, not reload). Everyone's cookie stops working at the same moment.

`ops.env` (git-ignored, `chmod 600`) holds the same `PAPAMAP_*` path overrides as the build cron
(if any) plus:

```sh
PAPAMAP_SMTP_HOST=smtp.protonmail.ch   # any SMTP submission host works
PAPAMAP_SMTP_PORT=587                  # STARTTLS
PAPAMAP_SMTP_USER=ops@example.com      # Proton: the address paired with the SMTP token
PAPAMAP_SMTP_PASSWORD=...              # Proton: the generated SMTP token
PAPAMAP_OPS_TO=you@example.com         # without SMTP creds + TO, report goes to ops.log only
PAPAMAP_OPS_FROM=ops@example.com       # optional, defaults to PAPAMAP_SMTP_USER
CF_ANALYTICS_TOKEN=...                 # optional: Analytics:Read, this zone only
CF_ZONE_TAG=...                        # the zone id from the Cloudflare dashboard
OSMCHA_TOKEN=...                       # optional: osmcha.org API token (log in once with the
                                       # OSM account, token is under account settings) — adds
                                       # the papamap-theme changeset count to the digest
```

(Proton SMTP tokens exist from the Unlimited plan up and pair with a custom-domain
address — Settings → IMAP/SMTP → SMTP tokens. Any other provider's SMTP relay works
with the same four variables.)

## Update the app

```bash
cd ~/papa-map && git pull        # or re-run the rsync
.venv/bin/pip install -r requirements.txt   # only if requirements changed
.venv/bin/python -m pipeline.run            # optional: rebuild data now instead of waiting for cron
```

No restart — the server picks up changed web files immediately, because they are
bind-mounted. **The pipeline is different if you run it under Docker:** its code
lives in the image, so a `git pull` alone leaves the old build logic in place. Add
`docker compose build pipeline` (or use `run --build`, as in the cron above) after
any change under `pipeline/` — **and `docker compose up -d --build delta` for the live-updates
follower**, which builds the same code into an image of its own and keeps running the old one
otherwise (see Live updates). The ops cron already rebuilds on every run, so an ops change
is live after the next nightly build following the pull; to see it sooner, use the preview run above.

## Store release tags

`.github/workflows/store-tags.yml` runs hourly (and on demand from the Actions tab), asks App
Store Connect and Google Play what is live, and pushes any missing annotated tag: `ios/<version>`
for an App Store version that is on sale (or was, so a missed one is backfilled), `android/<version>`
for a Play production release that is published (one read of the track's release list, no edit opened). The build number and version code are `app-build.yml`'s
`run_number`, so the tag lands on that run's `head_sha`. The release tracker reads the newest of
each; nobody sets them by hand. Tags are only ever created, never moved or deleted, and the "live"
date in the message is the day the workflow first saw the version live. Dry run from a laptop:
`~/bin/asc-env.sh node app/ios/asc.mjs live-tags` (add `--push` to really tag; `play.mjs` needs
`PLAY_SERVICE_ACCOUNT_JSON`).

## Verify

```bash
curl -s -o /dev/null -w "%{http_code}\n" https://DOMAIN/
curl -s https://DOMAIN/data/stats.json | head
curl -sI https://DOMAIN/manifest.webmanifest | grep -i '^content-type'   # application/manifest+json
tail -n 20 /path/to/papa-map/pipeline.log
```

**A browser is one load behind on the shell.** The service worker answers a returning
visitor with the HTML/CSS/JS it stored last time and refreshes them in the background, so the
first load after a web deploy shows the previous page and the second shows the new one. Verify
with curl, which never passes through the worker, or load twice. The data files and the pages
under `/wickeltische/` are network-first and show the new build on the first load. A bumped
`?v=` pin starts a new cache and evicts the old shell on activation. One load holds only because
the worker refreshes a page past the browser's HTTP cache (`no-cache` on navigations, `reload` on
install). Before 2026-09-15 it read that cache, stored the hour-old HTML again, and the app13
home-screen app stayed on app12 for load after load. Chromium sends `no-cache` as a conditional
request (304), but WebKit re-downloaded the page in a test, so it stays on navigations only:
pinned files change URL anyway, and the dataset would cost 1.7 MB a load on an iPhone.

**Cloudflare caches the shell too, whatever the pin.** Caddy sends `max-age=3600` for every
file that no more specific matcher claims (`/data/*` and `/ops.html` get 900). Cloudflare keeps `.js` and `.css` files at the edge, `sw.js` included
(`cf-cache-status: HIT`), and on those responses it rewrites the header to `max-age=14400`. So a
reader's browser may keep a stale file for four hours, and the service worker's background
refresh reads that same browser cache. HTML is not edge-cached (`DYNAMIC`) and keeps Caddy's
hour (measured 2026-09-13). Update 2026-10-07: `sw.js` now goes out `Cache-Control: no-cache`
from Caddy, which Cloudflare should neither edge-cache nor rewrite — confirm after the deploy
with `curl -sI https://papamap.de/sw.js` (`no-cache`, and `cf-cache-status` not `HIT`). Three
rules follow:

- **Any change to a shell file needs a pin bump:** every file in the `SHELL` list in
  `web/sw.js` that carries a `?v=` pin — `style.css` and every pinned `web/*.js` module
  (`app.js`, `i18n.js`, `search.js`, `venues.js` and the rest; the list is the source).
  Without one, the edge keeps serving the old file under the old URL.
  #97's Norwegian wording was live at the origin and invisible to readers for that reason
  (2026-09-13). A bump does not reach every edge-cached file. `impressum.html` and
  `datenschutz.html` load `style.css` with no pin, and `vendor/maplibre-gl.*` has none either.
  Nor does `sw.js` itself. A change to the worker, its rules or a new `SHELL` list, reached a
  returning reader only when their cached copy ran out, up to four hours later. Nothing breaks
  in the meantime, because the old worker fetches new-pin URLs as they come up. Since
  2026-10-07 `sw.js` is `no-cache` (above), so it reaches them on their next update check.
  A change to the other unpinned files waits out the browsers' four hours. A purge only helps
  readers who have not loaded the file yet.
- **Never fetch a new-pin URL before the `git pull` on the server.** The first request caches
  whatever the origin serves at that moment under the new URL: first at the edge, then in every
  browser that loads it. A pre-deploy
  check poisoned `app.js?v=app4` that way, and the pin had to go to `app5`.
- **Verify the real pinned URLs against the origin.** For `app.js?v=<pin>` and
  `i18n.js?v=<pin>`, the `etag` from the edge (no extra query) must match the `etag` of the
  same URL with `&x=$(date +%s)` added, which goes around the edge to the origin. Checking the
  real URL for the new string works too. `last-modified` alone proves nothing: `git pull`
  leaves unchanged files with their old dates. A cache-busted check on its own reports a stale
  edge as healthy. If the two differ, bump the pin
  again. A purge fixes the edge, but not the browsers that already hold the stale file.

**After a change to `PAPAMAP_COUNTRIES`, check the served `area_key` before believing the
deploy.** The site's copy is bind-mounted and live within seconds of a `git pull`, while the
dataset only changes on the next build — so the two can disagree, and the failure is silent
prose rather than an error:

```bash
curl -s https://DOMAIN/data/stats.json | grep -o '"area_key": *"[^"]*"'   # want countries_49
curl -s https://DOMAIN/ | grep -c 'areaFallback">49 Länder'              # want 1
```

Both or neither. If `area_key` still counts the old set, the build has not run under the new
variable yet — run it by hand rather than waiting for cron, or the site claims a coverage it
does not have until the next morning. `/data/*` goes out with `max-age=900`, so allow up
to 15 minutes, or add `?x=1` to bust it. (Until 2026-09-17 it went out with the hour: the
site-wide `header Cache-Control` line in `deploy/papamap.Caddyfile` overwrote the `@data`
one. It is now `header ?Cache-Control`, a default that only applies where nothing more
specific has.)
