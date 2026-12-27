from __future__ import annotations

import sys
import time
from datetime import datetime, timezone

from .classify import is_highchair_place
from . import (delta, export, leaderboard, osm, pages, postpass, stats, sweep_cache,
               timezones, toilet_counts)
from .room_choices import answer_men_only_table, answer_play_table, answer_status_table
from .config import (AREA_COUNTRY, AREAS_PATH, BUNDESLAENDER, CITY_AREAS,
                     GEOJSON_PATH, HIGHCHAIR_GEOJSON_PATH, HISTORY_PATH,
                     OVERPASS_BACKUP_AFTER_DAYS, OVERPASS_BACKUP_AREAS,
                     PAGES_DIR, PLAY_GEOJSON_PATH, POSTPASS_URL, STATS_PATH,
                     SWEEP_FIXED_ROUNDS,
                     SWEEP_CACHE_DIR, SWEEP_CACHE_MAX_DAYS,
                     SWEEP_DEADLINE_S, SWEEP_PAUSE_S, SWEEP_ROUNDS,
                     TOILETS_COUNTS_PATH,
                     TOILETS_COUNTS_PERIOD_DAYS, changing_table_ids_ql,
                     display_area as configured_area, highchair_ql, sweep_areas, sweep_ql,
                     toilets_counts_ql)


def _usable_count(entry, admin_level: str, count_key: str, today,
                  period_days: int) -> dict | None:
    """A cached count that may stand in for a failed recount: made at this
    admin_level by this very query (toilet_counts.is_due's own rule),
    non-zero, and one prune() would keep — dated, at most four periods old.
    Checked here rather than left to prune(), which runs only after the
    sweep and only on a night something was recounted; an old number beats
    a published zero, but not without limit."""
    if not isinstance(entry, dict):
        return None
    age = toilet_counts.age_days(entry, today)
    if age is None or not 0 <= age <= 4 * max(period_days, 1):
        return None
    if not all(isinstance(entry.get(k), int) and not isinstance(entry.get(k), bool)
               for k in ("total", "capacity")):
        return None
    if entry.get("level") != admin_level or entry.get("query") != count_key:
        return None
    return entry if entry["total"] > 0 else None


def _fetch_count(overpass_fetch, count_ql: str, sweep: dict) -> dict:
    """The toilet count, from the host that answered the sweep when the sweep
    came back empty. The zero-objects check needs two answers from the same
    area database: an empty sweep from a mirror that never generated one,
    vouched for by a count from a healthy host, would publish the area with
    no pins. A non-empty sweep needs no such pairing and keeps the cascade.
    A pinned host that is resting fails this area alone, not — through
    OverpassUnavailable — every area left in the round."""
    url = sweep.get(osm.ANSWERED_BY)
    if sweep.get("elements") or not url:
        return overpass_fetch(count_ql)
    try:
        return overpass_fetch(count_ql, urls=[url])
    except osm.OverpassUnavailable as exc:
        raise RuntimeError(f"recount host {url} is resting: {exc}") from exc


def _no_query(ql: str, **kwargs) -> dict:
    """The fetch for an area built from its cached answer: Overpass is done
    for the night, so a due toilet recount falls back on the cached count."""
    raise RuntimeError("no Overpass query after the sweep gave up")


def run_pipeline(geojson_path=None, stats_path=None, areas=None,
                 display_area=None, area_key=None, overpass_fetch=osm.fetch_overpass,
                 taginfo_fetch=stats.fetch_taginfo, now=None,
                 sweep_rounds=None, sweep_pause_s=None,
                 sweep_deadline_s=None, pages_dir=None,
                 cities=None, history_path=None,
                 play_geojson_path=None, highchair_geojson_path=None,
                 counts_path=None, counts_period_days=None,
                 areas_path=None, areas_bbox_path=None, postpass_answers=None):
    """One idempotent build: OSM (per sweep area) -> classify -> GeoJSON +
    play_places.geojson + stats.json + the per-Bundesland pages, plus (on a
    full build) the per-region history and the leaderboard pages rendered from
    it. An area whose queries fail on every
    mirror — including one that resolves to zero objects (stale mirror area
    database, typo'd PAPAMAP_AREA_NAME) — is retried in later sweep rounds
    after a cool-down, until SWEEP_DEADLINE_S; an area still failing then is
    built from its last good answer (sweep_cache), and only one with no such
    answer aborts the build, before anything is written (old files survive).
    A taginfo failure only degrades the global block to the previous one.

    With `postpass_answers` (postpass.answers, what the nightly passes) Postpass
    is asked first and Overpass is only the backup: an area Postpass left out is
    built from its saved answer, and swept with Overpass, in a single round,
    once that is OVERPASS_BACKUP_AFTER_DAYS old."""
    areas = areas or sweep_areas()
    # The leaderboard compares regions over time, so it only makes sense on
    # the full default build: a partial or single-area sweep writing history
    # would poison every later delta with a day that misses most regions.
    # A build without all 16 Länder writes none; one with them still never
    # replaces a same-day entry that covers more regions (the guard below,
    # at the history write).
    if cities is None:
        # `n in BUNDESLAENDER`, not just `lvl == "4"`: France's 13 régions are
        # also admin_level=4, so the level alone stopped identifying a German
        # Land the day France joined. Same in land_names below.
        lands = {n for n, lvl in areas if lvl == "4" and n in BUNDESLAENDER}
        # Only the cities of the countries this build swept: city_membership
        # drops every other city's ids anyway, and their queries would cost
        # Overpass slots to file a bogus [0, 0, 0] for, say, Wien on a
        # PAPAMAP_COUNTRIES=de run.
        swept = {AREA_COUNTRY.get(n) for n, _ in areas}
        cities = (tuple(c for c in CITY_AREAS if AREA_COUNTRY.get(c[0]) in swept)
                  if len(lands) == len(BUNDESLAENDER) else ())
    # A hand-passed display_area is a name only — no translation can exist for
    # it, so its area_key stays None unless the caller supplies one too.
    if display_area is None:
        display_area, configured_key = configured_area()
        area_key = configured_key if area_key is None else area_key
    rounds = SWEEP_ROUNDS if sweep_rounds is None else sweep_rounds
    pause = SWEEP_PAUSE_S if sweep_pause_s is None else sweep_pause_s
    budget = SWEEP_DEADLINE_S if sweep_deadline_s is None else sweep_deadline_s
    # Every path this build writes is resolved at call time, not in the
    # signature, so a test can point the module at a temp directory and never
    # touch the checkout's web/ (tests/conftest.py, _isolated_web_output).
    # Until 2026-10-05 only the two state files below were, and a test that
    # left the others at their defaults wrote fixture output over the real
    # web/data/areas.json and play_places.geojson and every page under
    # web/wickeltische/ — a browser check against that web/ found three play
    # places where the map has thousands.
    geojson_path = GEOJSON_PATH if geojson_path is None else geojson_path
    play_geojson_path = PLAY_GEOJSON_PATH if play_geojson_path is None else play_geojson_path
    highchair_geojson_path = (HIGHCHAIR_GEOJSON_PATH if highchair_geojson_path is None
                              else highchair_geojson_path)
    stats_path = STATS_PATH if stats_path is None else stats_path
    areas_path = AREAS_PATH if areas_path is None else areas_path
    history_path = HISTORY_PATH if history_path is None else history_path
    pages_dir = PAGES_DIR if pages_dir is None else pages_dir
    counts_path = TOILETS_COUNTS_PATH if counts_path is None else counts_path
    areas_bbox_path = delta.AREAS_BBOX_PATH if areas_bbox_path is None else areas_bbox_path
    counts_period = (TOILETS_COUNTS_PERIOD_DAYS if counts_period_days is None
                     else counts_period_days)
    # One clock read for the whole build, taken at its START: the rota dates
    # its entries and the leaderboard its history from the same instant, so a
    # build that crosses UTC midnight cannot date its counts a day before the
    # history it shipped. generated_at was read at the end of the build until
    # 2026-09-05; the start is what the runbook's cron argument counts on.
    build_time = now or datetime.now(timezone.utc)
    today = build_time.date()
    counts_cache = toilet_counts.load(counts_path)
    counts_fresh: dict[str, tuple[int, int, str, str]] = {}  # recounted tonight
    counts_reused = 0
    counts_fellback = 0  # reused because tonight's recount failed, not by the rota
    # Each area's objects, kept apart until the sweep is over and then
    # assembled in the canonical `areas` order: the sweep order varies by
    # night (oldest saved answer first, retries), and which copy of a boundary
    # object wins (dedup_elements, the *_area maps) must not flicker with it.
    parts: dict[str, tuple[list, list, list]] = {}
    # Toilets arrive as two server-side counts per area, not objects
    # (config.toilets_counts_ql). Keyed by area and *assigned*, never added to
    # a running total, so a retried area overwrites its earlier attempt
    # instead of counting it twice — the job dedup_elements does for the
    # object halves.
    toilets_by_area: dict[str, int] = {}
    toilets_capacity_by_area: dict[str, int] = {}
    # Which sweep area each changing-table object came from. The geojson
    # carries coordinates and no region field, so the Overpass area query is
    # the only authority on which Land an object sits in — and it is free,
    # since the sweep is already chunked per Land. First sweep wins for an
    # object on (or area-assigned across) a boundary, which is the same copy
    # dedup_elements() keeps.
    ct_area = {}
    # The same, for the play-only half of the same per-area sweep (v48's
    # per-area delta bboxes, compute_area_bboxes below): a play place never
    # gets a `ct_area` entry (build_features never sees it), but it comes
    # from the very same area's Overpass answer, so it is free here too.
    play_area = {}
    hc_area = {}   # the same for the high-chair places (v110)
    # The minimum osm3s.timestamp_osm_base across every Overpass answer of
    # the night — the DATA timestamp, not the build time, which can lag it by
    # a day (CLAUDE.md). Persisted into stats.json as data_base so
    # pipeline.delta knows exactly which replication sequence the nightly
    # build is reconciled to and can reset itself there when a new build
    # lands. Not every mirror reports it (osm.check_fresh already tolerates
    # that), so this stays None when none of tonight's answers did.
    base_timestamps: list[str] = []

    def _note_base(data: dict) -> None:
        ts = (data.get("osm3s") or {}).get("timestamp_osm_base")
        if ts:
            base_timestamps.append(ts)

    # Which leaderboard city each object lies in, from an ids-only query per
    # city — the same area-query authority as ct_area, at a fraction of the
    # payload. City sweeps are non-fatal: the map must never be held hostage
    # by the leaderboard, so a city that fails every round is WARNed and
    # simply absent from today's history entry.
    city_ids: dict[str, set] = {}
    remaining = list(areas)
    remaining_cities = list(cities)
    last_exc: Exception | None = None
    given_up_cities: list = []
    given_up_areas: list = []
    # A cached toilet count and a saved high-chair answer may stand in for four
    # of these periods. With Postpass that is a year: in an outage Overpass's few
    # queries all go to the tables, and an old count must not fail the build.
    kept_period = counts_period if postpass_answers is None else 13 * counts_period
    hc_max_days = max(SWEEP_CACHE_MAX_DAYS, 4 * kept_period)
    sweep_cache.prune(SWEEP_CACHE_DIR, hc_max_days)

    def saved_age(area) -> float:
        return sweep_cache.age(SWEEP_CACHE_DIR, sweep_ql(*area), today, SWEEP_CACHE_MAX_DAYS)

    answered: dict[str, dict] = {}  # Overpass query -> Postpass's answer to it
    if postpass_answers is not None:
        try:
            answered = postpass_answers(areas, cities, today)
        except Exception as exc:
            print(f"  WARN Postpass gave no data tonight: {exc}", file=sys.stderr)
        left_out = sorted((a for a in areas if sweep_ql(*a) not in answered),
                          key=lambda a: -saved_age(a))
        backup = [a for a in left_out
                  if saved_age(a) >= OVERPASS_BACKUP_AFTER_DAYS][:OVERPASS_BACKUP_AREAS]
        given_up_areas = [a for a in left_out if a not in backup]
        remaining = [a for a in areas if a not in given_up_areas]
        given_up_cities = [c for c in cities if changing_table_ids_ql(*c[1:]) not in answered]
        remaining_cities = [c for c in cities if c not in given_up_cities]
        rounds = 1

    def fetch(ql: str, **kwargs) -> dict:
        return answered[ql] if ql in answered else overpass_fetch(ql, **kwargs)

    def rota(ql: str) -> int:
        """How often to ask for a count or the high chairs: weekly spares
        Overpass, Postpass's answer is already here, and while Postpass is down
        whatever is kept will do."""
        if ql in answered:
            return 1
        return counts_period if answered or postpass_answers is None else 4 * kept_period

    def sweep_area(area_name: str, admin_level: str, saved: dict | None = None) -> None:
        """Sweep one area into the night's collections, or raise. `saved` is
        its last good answer (sweep_cache), used once Overpass is done for the
        night: no query is sent then, the toilet count included."""
        nonlocal counts_fellback, counts_reused
        ql = sweep_ql(area_name, admin_level)
        sweep = fetch(ql) if saved is None else saved
        _note_base(sweep)
        # The toilets are recounted on the area's night of the rota
        # (toilet_counts.is_due) — and whenever the sweep came back
        # empty, whatever the rota says: the zero-objects check below
        # needs a count fetched tonight, and a cached number would
        # vouch for an area database it never saw.
        count_ql = toilets_counts_ql(area_name, admin_level)
        count_key = toilet_counts.query_hash(count_ql)
        recount = (not sweep.get("elements") or toilet_counts.is_due(
            counts_cache, area_name, admin_level, today, rota(count_ql),
            query=count_key))
        remember = False
        # Set when a cached count stands in for a recount that failed
        # or answered nothing usable; its age goes on the area line.
        fallback = None
        if recount:
            # Only a NON-empty sweep may fall back: it proves the area
            # resolved on that mirror, so the count is a statistic
            # tonight, not evidence. An empty sweep fetched tonight needs
            # the real count for the zero-objects check below. A `saved`
            # one already passed that check on its own night, so it may
            # fall back too (Andorra, the Northwest Territories).
            usable = (_usable_count(counts_cache.get(area_name), admin_level,
                                    count_key, today, kept_period)
                      if sweep.get("elements") or saved is not None else None)
            # The fallback takes only an entry at most four periods
            # old (the cache's own bound), and past that a failing
            # count fails the area again. Say so in the log, where
            # the ops page's warning list picks it up.
            prune_note = (f"; the cache drops it after "
                          f"{4 * max(kept_period, 1)} d, and a count "
                          "still failing then fails the area")
            try:
                count_answer = _fetch_count(fetch if saved is None else _no_query,
                                            count_ql, sweep)
                _note_base(count_answer)
                counts = osm.parse_counts(count_answer)
                # A real answer carries one count per `out count;`
                # statement, two zeros included when the area resolved
                # to nothing — so *no* counts at all is not "no
                # toilets", it is a response that was never a count
                # answer (the empty body a mirror with no area database
                # returns), and the zero-objects check below names that
                # properly. Exactly one count is the genuinely broken
                # case: reading the missing one as zero would publish
                # "no capacity tags anywhere" as though it were a fact.
                if len(counts) == 1:
                    raise RuntimeError(
                        f"area {area_name!r}: toilets query answered 1 "
                        "count, expected 2")
            except osm.OverpassUnavailable:
                raise  # the whole service is resting: fail the round as one
            except Exception as exc:
                if usable is None:
                    raise
                print(f"  WARN {area_name}: toilet count failed ({exc}); "
                      f"using the count from "
                      f"{toilet_counts.age_days(usable, today)} d ago"
                      f"{prune_note}", file=sys.stderr)
                fallback = usable
                counts = []
            if fallback is None and usable is not None and not (counts and counts[0]):
                # Nothing, or two zeros, next to a sweep full of
                # objects: a mirror without (or with an empty) area
                # database answered the count. Every swept area has
                # mapped toilets, so last week's number is the better
                # statement tonight than "0 public toilets".
                print(f"  WARN {area_name}: toilet count answered "
                      f"{counts or 'nothing'}; using the count from "
                      f"{toilet_counts.age_days(usable, today)} d ago"
                      f"{prune_note}", file=sys.stderr)
                fallback = usable
            if fallback is not None:
                toilets_total, capacity_total = fallback["total"], fallback["capacity"]
            else:
                toilets_total, capacity_total = counts or (0, 0)
                # Only a real, non-zero two-count answer is worth
                # remembering. With no cached count to fall back on,
                # the empty body a mirror without an area database
                # returns reads as (0, 0) tonight, as it always did —
                # and so does a mirror whose area database has the
                # area but nothing in it (two zero counts). A cached
                # zero would stand for a week. Every swept area has
                # mapped toilets, so a zero total is never worth a
                # week.
                remember = len(counts) == 2 and toilets_total > 0
        else:
            cached = counts_cache[area_name]
            toilets_total, capacity_total = cached["total"], cached["capacity"]
        # Every sweep area has at least one amenity=toilets or
        # changing_table object. Both empty means the *area* didn't
        # resolve — a fallback mirror whose area database is stale/
        # ungenerated answers 200 with no elements, and writing that
        # through would silently drop the area (or, single-area, wipe
        # the served dataset). Retryable: a later round may hit a
        # mirror with a healthy area database.
        if not sweep.get("elements") and not toilets_total:
            raise RuntimeError(
                f"area {area_name!r} resolved to zero objects on this "
                "mirror (stale area database or typo'd "
                "PAPAMAP_AREA_NAME?)")
        if saved is None:
            try:
                sweep_cache.save(SWEEP_CACHE_DIR, ql, sweep, today)
            except OSError as exc:
                print(f"  WARN {area_name}: answer not kept as a fallback: {exc}",
                      file=sys.stderr)
        # The high-chair places (v110): their own small query (config.
        # highchair_ql), on the toilet counts' weekly rota, with the area's
        # saved answer standing in on the other nights, on a night built from
        # the saved sweep, and when the query fails. A failure, a resting
        # service included, costs the area nothing else: failing the area
        # would build it from its saved sweep (v99), and the next area's sweep
        # still fails the round as one. A reused answer does not pull
        # data_base back; its places are at most a period old.
        hc_ql = highchair_ql(area_name, admin_level)
        hc_hit = sweep_cache.load(SWEEP_CACHE_DIR, hc_ql, today, hc_max_days)
        hc_answer = hc_hit[0] if hc_hit else {}
        # Pinned to the host that answered tonight's sweep, as the recount is
        # (_fetch_count): a mirror without an area database answers 200 and
        # nothing, and saved, that empty answer would stand for a week.
        hc_host = sweep.get(osm.ANSWERED_BY)
        if saved is None and toilet_counts.due_by_age(
                area_name, hc_hit[1] if hc_hit else None, today, rota(hc_ql)):
            try:
                hc_answer = fetch(hc_ql, **({"urls": [hc_host]} if hc_host else {}))
            except Exception as exc:
                kept = (f"keeping its answer from {hc_hit[1]} d ago" if hc_hit
                        else "no high-chair places from this area tonight")
                print(f"  WARN {area_name}: high-chair query failed ({exc}); {kept}",
                      file=sys.stderr)
            else:
                _note_base(hc_answer)
                try:
                    sweep_cache.save(SWEEP_CACHE_DIR, hc_ql, hc_answer, today)
                except OSError as exc:
                    print(f"  WARN {area_name}: high-chair answer not kept: {exc}",
                          file=sys.stderr)
        hc = [el for el in hc_answer.get("elements", ())
              if "changing_table" not in (el.get("tags") or {})
              and is_highchair_place(el.get("tags") or {})]
        # A retried area re-fetches both queries; dedup absorbs any
        # elements its first, half-successful attempt already collected,
        # and the toilet counts are assigned rather than accumulated.
        ct, play = osm.split_sweep(sweep["elements"])
        parts[area_name] = (ct, play, hc)
        toilets_by_area[area_name] = toilets_total
        toilets_capacity_by_area[area_name] = capacity_total
        if remember:
            counts_fresh[area_name] = (toilets_total, capacity_total,
                                       admin_level, count_key)
        elif fallback is not None:
            counts_fellback += 1
        elif not recount:
            counts_reused += 1
        # The suffix ops_page.AREA_LINE expects whenever the published
        # number is not tonight's: the rota's reuse, or a fallback.
        counted = ("" if recount and fallback is None else
                   f" (counted {toilet_counts.age_days(counts_cache[area_name], today)} d ago"
                   f"{', recount failed' if fallback is not None else ''})")
        print(f"  {area_name}: ct={len(ct)} play={len(play)} hc={len(hc)} "
              f"toilets={toilets_total}{counted}", file=sys.stderr)

    deadline = time.monotonic() + budget
    # Per area/city: failures a later round cannot fix (osm.is_transient).
    # Keyed by kind as well: Berlin and Hamburg are both an area and a city.
    hard_fails: dict[tuple[str, str], int] = {}
    rnd = 0
    while True:
        if rnd:
            if not remaining and not remaining_cities:
                break
            if rounds is not None and rnd >= rounds:
                break
            # An area that keeps failing the same way (a 400, a pipeline bug)
            # is not retried until the deadline: it goes to its saved answer
            # below, and the other areas keep their rounds. Without a saved
            # answer the build is doomed, so the sweep stops right away.
            stuck = [a for a in remaining
                     if hard_fails.get(("area", a[0]), 0) >= SWEEP_FIXED_ROUNDS]
            if stuck:
                given_up_areas.extend(stuck)
                remaining = [a for a in remaining if a not in stuck]
                if any(sweep_cache.load(SWEEP_CACHE_DIR, sweep_ql(*a), today,
                                        SWEEP_CACHE_MAX_DAYS) is None for a in stuck):
                    break
            # Only the leaderboard is left: it gets the old fixed rounds, not
            # the deadline — the map is not held until 06:30 for a city. A
            # city that keeps failing the same way is only dropped from
            # today's leaderboard.
            if not remaining and rnd >= SWEEP_FIXED_ROUNDS:
                break
            hopeless = [c for c in remaining_cities
                        if hard_fails.get(("city", c[0]), 0) >= SWEEP_FIXED_ROUNDS]
            if hopeless:
                given_up_cities.extend(hopeless)
                remaining_cities = [c for c in remaining_cities if c not in hopeless]
                if not remaining and not remaining_cities:
                    break
            # When every host is resting (osm.py's breaker), a 120 s pause
            # would only spend the round on instant failures — wait for the
            # first host to come back instead. Each consecutive trip doubles
            # that rest, so rounds against a dead service stretch over
            # hours with a handful of requests, not thousands.
            rest = osm.breaker_wait_s()
            if time.monotonic() + max(pause, rest) > deadline:
                print(f"  no round {rnd + 1}: it would start past the "
                      f"{budget / 3600:g} h sweep deadline", file=sys.stderr)
                break
            names = ([name for name, _ in remaining]
                     + [display for display, _, _ in remaining_cities])
            print(f"  round {rnd + 1}: retrying {', '.join(names)}",
                  file=sys.stderr)
            if rest > pause:
                print(f"  every Overpass host is resting — waiting "
                      f"{rest / 60:.0f} min before round {rnd + 1}", file=sys.stderr)
            time.sleep(max(pause, rest))
        # Cities first: past the deadline an area falls back on its saved
        # answer (below), a city has none and drops off today's leaderboard.
        # Round 1 runs right at the deadline, so whatever goes last is the
        # part that gets cut.
        failed_cities = []
        for i, (display, area_name, admin_level) in enumerate(remaining_cities):
            if time.monotonic() > deadline:
                failed_cities.extend(remaining_cities[i:])
                break
            try:
                ids = fetch(changing_table_ids_ql(area_name, admin_level))
                _note_base(ids)
                # Every listed city has changing tables in reality, so zero
                # elements means the area didn't resolve — same stale-mirror
                # trap as above, and retryable for the same reason.
                if not ids.get("elements"):
                    raise RuntimeError(
                        f"city area {area_name!r} resolved to zero objects "
                        "on this mirror")
            except osm.OverpassUnavailable as exc:
                print(f"  WARN {display} and {len(remaining_cities) - i - 1} more: {exc}",
                      file=sys.stderr)
                failed_cities.extend(remaining_cities[i:])
                break
            except Exception as exc:
                print(f"  WARN {display}: {exc}", file=sys.stderr)
                if not osm.is_transient(exc):
                    key = ("city", display)
                    hard_fails[key] = hard_fails.get(key, 0) + 1
                failed_cities.append((display, area_name, admin_level))
                continue
            city_ids[display] = {(el.get("type"), el.get("id"))
                                 for el in ids["elements"]}
        # Oldest saved answer first (none = oldest): the deadline cuts the
        # tail of the round, and a fallback never refreshes the cache, so a
        # fixed tail would see all its answers expire together. Stable, so a
        # night where everything is equally fresh keeps the canonical order.
        remaining = sorted(remaining, key=lambda a: -saved_age(a))
        failed = []
        late = []
        for i, (area_name, admin_level) in enumerate(remaining):
            # Past the deadline, the first round's included, no query starts
            # for an area with a saved answer: it falls back on that below.
            # One without is still swept late, as before the fallback existed.
            if time.monotonic() > deadline and sweep_cache.load(
                    SWEEP_CACHE_DIR, sweep_ql(area_name, admin_level), today,
                    SWEEP_CACHE_MAX_DAYS):
                late.append(area_name)
                failed.append((area_name, admin_level))
                continue
            try:
                sweep_area(area_name, admin_level)
            except osm.OverpassUnavailable as exc:
                # Nothing was contacted and nothing will be until the rest is
                # over: the remaining areas fail as one, silently.
                print(f"  WARN {area_name} and {len(remaining) - i - 1} more: {exc}",
                      file=sys.stderr)
                last_exc = exc
                failed.extend(remaining[i:])
                break
            except Exception as exc:
                print(f"  WARN {area_name}: {exc}", file=sys.stderr)
                last_exc = exc
                if not osm.is_transient(exc):
                    key = ("area", area_name)
                    hard_fails[key] = hard_fails.get(key, 0) + 1
                failed.append((area_name, admin_level))
                continue
        if late:
            print(f"  WARN not swept, past the {budget / 3600:g} h sweep deadline: "
                  f"{', '.join(late)}", file=sys.stderr)
        remaining, remaining_cities = failed, failed_cities
        rnd += 1
    remaining = given_up_areas + remaining
    fallback_ages = {}
    if remaining:
        # Overpass is done for the night. An area still failing is built from
        # its last good answer instead of throwing the other areas away; its
        # older osm_base pulls data_base back, so the delta replays the gap.
        unswept = []
        for area_name, admin_level in remaining:
            hit = sweep_cache.load(SWEEP_CACHE_DIR, sweep_ql(area_name, admin_level),
                                   today, SWEEP_CACHE_MAX_DAYS)
            if hit is None:
                unswept.append((area_name, admin_level))
                continue
            print(f"  WARN {area_name}: no answer tonight, using its sweep from "
                  f"{hit[1]} d ago", file=sys.stderr)
            try:
                sweep_area(area_name, admin_level, saved=hit[0])
                fallback_ages[area_name] = hit[1]
            except Exception as exc:
                print(f"  WARN {area_name}: {exc}", file=sys.stderr)
                last_exc = exc
                unswept.append((area_name, admin_level))
        remaining = unswept
    if remaining:
        raise RuntimeError(
            f"sweep failed for {', '.join(name for name, _ in remaining)} "
            f"after {rnd} rounds, with no usable answer from the last "
            f"{SWEEP_CACHE_MAX_DAYS} days to fall back on — refusing to "
            f"overwrite existing data (last error: {last_exc})")
    remaining_cities = given_up_cities + remaining_cities
    if remaining_cities:
        print(f"  WARN: leaderboard skips "
              f"{', '.join(d for d, _, _ in remaining_cities)} today "
              f"(city sweep failed after {rnd} rounds)", file=sys.stderr)
    ct_elements, play_elements, hc_elements = [], [], []
    # Freshly swept areas first, fallback ones last (both canonical): a stale
    # copy of a boundary object must never beat tonight's.
    for area_name, _ in sorted(areas, key=lambda a: a[0] in fallback_ages):
        if area_name not in parts:
            continue
        ct, play, hc = parts[area_name]
        ct_elements.extend(ct)
        play_elements.extend(play)
        hc_elements.extend(hc)
        for els, owner in ((ct, ct_area), (play, play_area), (hc, hc_area)):
            for el in els:
                owner.setdefault((el.get("type"), el.get("id")), area_name)
    # An object on (or area-assigned across) a Länder boundary shows up in two
    # sweeps — count and plot it once.
    ct_data = {"elements": osm.dedup_elements(ct_elements)}
    play_data = {"elements": osm.dedup_elements(play_elements)}
    features = export.build_features(ct_data, ct_area)
    # A place answered `changing_table=no` comes from the ct half, so ct_area
    # knows it; the open questions are play_area's.
    play_features = export.build_play_features(play_data, ct_data, {**play_area, **ct_area})
    # A reused high-chair answer can be a period old, and even tonight's can
    # lag the sweep: an object tonight's sweep found as a table, an answered-no
    # place or a play place is that (it is a pin, a dashed ring from the ct
    # half, or a play ring), never an open high-chair ring beside it.
    swept = {(el.get("type"), el.get("id")) for el in ct_elements + play_elements}
    hc_data = {"elements": osm.dedup_elements(
        [el for el in hc_elements if (el.get("type"), el.get("id")) not in swept])}
    hc_features = export.build_play_features(hc_data, ct_data, {**hc_area, **ct_area},
                                             highchair=True)
    # The key-locked tables ride along in the GeoJSON for the wheelchair chip
    # (v26) and nowhere else: the pages, the leaderboard and the history
    # count pins, and a table behind a Euro key is not one.
    open_features = [f for f in features if f["properties"]["key"] is None]
    # Summed, where the object halves are deduped: a count cannot tell us
    # whether a toilet on a Länder boundary was already counted next door.
    # Overpass assigns a node to exactly one area, so only a *way* straddling
    # a boundary can be double-counted; on 19 Aug 2026 the per-area sums
    # matched the deduped totals exactly (73,860) across all 24 areas.
    toilets_counts = {"total": sum(toilets_by_area.values()),
                      "capacity_tagged": sum(toilets_capacity_by_area.values())}
    local = stats.local_stats(ct_data, toilets_counts, play_data, hc_data)

    try:
        global_block = stats.global_stats(fetch=taginfo_fetch)
        global_source = "taginfo"
    except Exception as exc:  # taginfo down must not kill the build
        print(f"WARN: taginfo stats failed, keeping previous global block: {exc}",
              file=sys.stderr)
        global_block = stats.previous_global(stats_path)
        global_source = "previous" if global_block else None

    generated_at = build_time.isoformat(timespec="seconds")
    exported = export.export_geojson(features, geojson_path)
    export.export_geojson(play_features, play_geojson_path)
    export.export_geojson(hc_features, highchair_geojson_path)
    export.export_stats({
        "generated_at": generated_at,
        "area_name": display_area,
        "area_key": area_key,
        "local": local,
        "global": global_block,
        # The DATA timestamp (min across tonight's Overpass answers), not the
        # build time above — pipeline.delta resets against this. None on a
        # mirror that never reports osm3s.timestamp_osm_base.
        "data_base": min(base_timestamps) if base_timestamps else None,
        # v99: {area: days} for each area built from an older answer tonight
        # (sweep_cache); pipeline.ops alerts once one is STALE_AFTER_H old.
        "fallback_areas": fallback_ages,
        # CONTRACT.md's live-updates amendment: every room a reader can
        # answer with, mapped to the status classify() gives it — the one
        # lookup the frontend may use for its own answer, in room_choices.py
        # so both this and pipeline.delta build it the same way.
        "answer_status": answer_status_table(),
        # Its v50 companion: whether that answer is the men's room only.
        "answer_men_only": answer_men_only_table(),
        # v100: whether a reader's own play answer draws the blue ring.
        "answer_play": answer_play_table(),
        # v80: the zone each swept area's opening hours are meant in, for the
        # popup's "Open now"; a feature off its area's default carries `tz`.
        "area_tz": timezones.area_tz_table(name for name, _ in areas),
    }, stats_path)
    # One padded bbox per sweep area (pipeline.delta's real country-coverage
    # filter, v48 follow-up) — never served (web-data/private/, like
    # delta-state.json), written whole on every build the same way
    # toilets_counts.json is, from every changing-table and play-place
    # object this build found, each already knowing its own area (ct_area/
    # play_area, the same per-area sweep authority the pages use). A write
    # failure (a read-only mount) must not stop the pages the way the
    # toilets-count cache's own failure doesn't — the delta follower falls
    # back to its own whole-dataset approximation and logs it.
    try:
        elements_with_area = (
            [(*osm.element_coords(el), ct_area.get((el.get("type"), el.get("id"))))
             for el in ct_data["elements"]]
            + [(*osm.element_coords(el), play_area.get((el.get("type"), el.get("id"))))
               for el in play_data["elements"]])
        export.write_json_atomic(delta.compute_area_bboxes(elements_with_area), areas_bbox_path)
    except OSError as exc:
        print(f"  WARN area bboxes not saved to {areas_bbox_path}: {exc} — "
              "pipeline.delta falls back to its own whole-dataset approximation",
              file=sys.stderr)
    counted_tonight = len(toilets_by_area) - counts_reused - counts_fellback
    print(f"  toilet counts: {counted_tonight} area(s) counted tonight, "
          f"{counts_reused} reused from {counts_path}"
          + (f", {counts_fellback} fell back after a failed recount"
             if counts_fellback else ""), file=sys.stderr)

    # The area pages, written last: they are derived from the same features
    # the map just got, and the map data is the artifact that must never be
    # missing. German pages only appear when all 16 Länder were swept
    # (PAPAMAP_COUNTRIES=dk must not publish an index claiming Germany has one
    # Bundesland — and a partial German sweep can't reach here, the sweep
    # above aborts unless every area succeeded); every other swept country
    # gets one page in its own language, France additionally its 13 région
    # pages. The routing and the reasoning live in config.COUNTRY_PAGES and
    # pages.write_all_pages.
    # areas.json goes next to stats.json: the map footer reads it to name the
    # area page for the view on screen (CONTRACT.md v32).
    written = pages.write_all_pages(areas, open_features, ct_area, toilets_by_area,
                                    pages_dir, generated_at, areas_path=areas_path)

    # History + leaderboard, only when the city sweep ran (i.e. a full build).
    # The history append replaces a same-date entry, so a manual re-run after
    # the nightly cron updates today rather than fabricating a second day. A
    # night without a single city (Postpass down) keeps yesterday's pages: a day
    # without cities would take the city table off all of them.
    if city_ids:
        # Scoped to the city's country: a level-8 "Birmingham" is also a
        # town in Alabama, and since the US is swept its ids would match.
        city_by_key = leaderboard.city_membership(cities, city_ids, ct_area)
        region_counts, city_counts = leaderboard.counts_from_features(
            open_features, ct_area, city_by_key,
            region_names=[name for name, _ in areas],
            city_names=list(city_ids))
        try:
            history = leaderboard.load_history(history_path)
        except (ValueError, OSError) as exc:
            history, narrower = None, None
            print(f"  WARN: history.json unreadable ({exc}) — history and "
                  "leaderboard left unchanged", file=sys.stderr)
        else:
            narrower = leaderboard.narrows_day(history, generated_at[:10], region_counts,
                                              city_counts)
        if history is None:
            pass
        elif narrower:
            # A same-day re-run over fewer countries (an operator checking a
            # German fix with PAPAMAP_COUNTRIES=de) would replace the night's
            # full entry and drop every other region from the leaderboard.
            print(f"  WARN: this build swept fewer regions or cities than today's "
                  f"history entry ({', '.join(narrower[:5])}"
                  f"{' ...' if len(narrower) > 5 else ''} missing) — history "
                  "and leaderboard left unchanged", file=sys.stderr)
        else:
            leaderboard.append_day(history, generated_at[:10],
                                   region_counts, city_counts)
            export.write_json_atomic(history, history_path)
            written += leaderboard.write_leaderboard_pages(history, pages_dir)

    # The recounts are remembered last, once everything they served is on
    # disk: a build that died anywhere before this line must recount
    # tomorrow rather than trust numbers it never published — and a cache
    # that cannot be written (a read-only mount) must not stop the pages.
    if counts_fresh:
        for name, (total, capacity, level, key) in counts_fresh.items():
            counts_cache[name] = {"total": total, "capacity": capacity,
                                  "level": level, "query": key,
                                  "date": today.isoformat()}
        try:
            toilet_counts.save(
                counts_path, toilet_counts.prune(counts_cache, today, kept_period))
        except OSError as exc:
            print(f"  WARN toilet counts not saved to {counts_path}: {exc} — "
                  "every area is recounted tomorrow", file=sys.stderr)

    # play_places is the open questions, as in stats.json, not the file's
    # length: the answered-no places (v27) ride in the same file and get
    # their own number, so the ops page prints one meaning per label.
    return {"features": exported, "play_places": local["play_places"],
            "play_places_no": local["play_places_no"],
            "ct_objects": local["ct_objects"],
            "toilets_total": local["toilets_total"],
            "global_source": global_source, "pages": len(written)}


if __name__ == "__main__":
    print(run_pipeline(postpass_answers=postpass.answers if POSTPASS_URL else None))
