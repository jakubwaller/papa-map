"""Postpass, Geofabrik's SQL endpoint over OSM, as the nightly build's source.

Overpass caps the computing time an IP may use per day, and a build that asks
it once per area is several times over: from 2026-12-21 it refused this host
every night. Postpass answers for the whole planet in two queries. Which area
an object lies in is worked out here instead of on their server, against area
boundaries fetched the same way and kept for a month.

answers() hands back Overpass-shaped answers, keyed by the Overpass query each
one stands in for (config.sweep_ql and friends), so run.py, the saved answers
(sweep_cache) and the count cache need not know where an answer came from.

Their terms (https://postpass.geofabrik.de/): one query at a time, a User-Agent
of our own, no promise that the service is there tomorrow. Hence the backup
rules in run.py.
"""
from __future__ import annotations

import json
import sys
import time
from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import date
from math import floor, inf
from pathlib import Path

import requests

from . import osm
from .classify import has_play_area
from .config import (BOUNDARIES_DIR, BOUNDARIES_MAX_DAYS, POSTPASS_CLIENT,
                     POSTPASS_MIN_OBJECTS, POSTPASS_MIN_TOILETS, POSTPASS_TIMEOUT_S,
                     POSTPASS_URL, area_selector, changing_table_ids_ql, highchair_ql,
                     sweep_ql, toilets_counts_ql)
from .export import write_json_atomic
from .toilet_counts import age_days, query_hash

# Every query returns `n`, the row count the database saw: Postpass can cut an
# answer short without an error (its worker.go never checks rows.Err()).
#
# The point is the middle of the bounding box, which is what Overpass's
# `out center` gives. The WHERE is a prefilter like config.PLAY_AREA_CLAUSES:
# split_sweep and is_highchair_place re-apply the rules.
OBJECTS_SQL = """SELECT osm_type, osm_id, tags, count(*) OVER () AS n,
  round(ST_X(c)::numeric, 7) AS lon, round(ST_Y(c)::numeric, 7) AS lat
FROM (SELECT osm_type, osm_id, tags, ST_Centroid(ST_Envelope(geom)) AS c
      FROM postpass_pointlinepolygon
      WHERE tags ?| array['changing_table','kids_area','kids_area:indoor','kids_area:outdoor','highchair']
        OR tags @> '{"leisure":"indoor_play"}'
        OR tags @> '{"leisure":"playground","indoor":"yes"}') o"""

# Every public toilet as "lat lon has_capacity_tag" in one string: far fewer
# bytes than one JSON row each.
TOILETS_SQL = """SELECT 1 AS n, string_agg(round(ST_Y(c)::numeric, 5) || ' '
  || round(ST_X(c)::numeric, 5) || ' ' || chambers::int, ',') AS toilets
FROM (SELECT ST_Centroid(ST_Envelope(geom)) AS c, EXISTS (
        SELECT 1 FROM jsonb_object_keys(tags) k WHERE k LIKE 'toilets:num_chambers%') AS chambers
      FROM postpass_pointlinepolygon WHERE tags @> '{"amenity":"toilets"}') t"""

# 0.0001 degrees is ~11 m, about how well a table's own position is mapped. One
# UNION arm per area, not a join on a list of selectors: each arm is sure to use
# the tag index, where a join could be planned as a scan of every polygon.
BOUNDARIES_SQL = """SELECT k, count(*) OVER () AS n,
  ST_AsGeoJSON(ST_Simplify(geom, 0.0001), 5)::json AS geom FROM ({}) p"""
BOUNDARY_ARM = "SELECT {} AS k, geom FROM postpass_polygon WHERE tags @> '{}'"
# Always one row, so that no match at all is not taken for a cut-short answer.
NO_BOUNDARY_ARM = "SELECT -1, NULL"
BOUNDARIES_PER_QUERY = 25

KIND = {"N": "node", "W": "way", "R": "relation"}


def _ask_once(sql: str) -> tuple[list, str]:
    resp = requests.post(POSTPASS_URL, data={"options[geojson]": "false", "data": sql},
                         headers={"User-Agent": POSTPASS_CLIENT}, timeout=POSTPASS_TIMEOUT_S)
    resp.raise_for_status()
    data = resp.json()
    rows, base = data["result"], data["postpass_properties"]["timestamp"]
    if not rows or rows[0]["n"] != len(rows):
        raise RuntimeError(f"{len(rows or ())} rows where the database saw "
                           f"{rows[0]['n'] if rows else 'none'}")
    osm.check_fresh({"osm3s": {"timestamp_osm_base": base}}, POSTPASS_URL)
    return rows, base


def _ask(sql: str) -> tuple[list, str]:
    """(rows, data timestamp). Two more tries, minutes apart, a 400 included:
    Postpass answers that for its own database errors too. None when they shut
    us out or the database is stale."""
    for wait in (60, 300, None):
        try:
            return _ask_once(sql)
        except (requests.RequestException, RuntimeError, ValueError, KeyError) as exc:
            status = getattr(getattr(exc, "response", None), "status_code", 500)
            if wait is None or status in (401, 403, 429) or isinstance(exc, osm.StaleMirror):
                raise
            print(f"  WARN Postpass: {exc}; trying again in {wait} s", file=sys.stderr)
            time.sleep(wait)


def _selector(area: tuple[str, str]) -> str:
    """The tags that pick an area's boundary, the ones Overpass picks it by.
    Like there, every place with these tags matches (two towns of one name)."""
    key, value = area_selector(*area)
    return json.dumps({key: value, "admin_level": area[1]}, ensure_ascii=False)


def _boundary_path(area: tuple[str, str]) -> Path:
    return Path(BOUNDARIES_DIR) / f"{query_hash(_selector(area))}.json"


def _load_boundary(area: tuple[str, str]) -> dict | None:
    """{"date", "places": [[ring, ...], ...]}, one entry per place, or None."""
    try:
        entry = json.loads(_boundary_path(area).read_text(encoding="utf-8"))
        return entry if entry["places"] else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def refresh_boundaries(areas: list, today: date) -> None:
    """Fetch the boundaries that are missing or over BOUNDARIES_MAX_DAYS old. A
    failure keeps the old file, whatever its age: borders hardly move, and an
    area without one goes to the backup in run.py."""
    due = []
    for area in areas:
        age = age_days(_load_boundary(area), today)
        if age is None or not 0 <= age <= BOUNDARIES_MAX_DAYS:
            due.append(area)
    for i in range(0, len(due), BOUNDARIES_PER_QUERY):
        batch = due[i:i + BOUNDARIES_PER_QUERY]
        arms = [BOUNDARY_ARM.format(k, _selector(area).replace("'", "''"))
                for k, area in enumerate(batch)] + [NO_BOUNDARY_ARM]
        try:
            rows, _ = _ask(BOUNDARIES_SQL.format(" UNION ALL ".join(arms)))
        except Exception as exc:
            print(f"  WARN boundaries not refreshed for {', '.join(a[0] for a in due[i:])}: "
                  f"{exc}", file=sys.stderr)
            return
        places = defaultdict(list)
        for row in rows:
            geom = row["geom"] or {}
            polygons = geom.get("coordinates") or []
            if geom.get("type") == "Polygon":
                polygons = [polygons]
            if polygons:
                places[row["k"]].append([ring for polygon in polygons for ring in polygon])
        for k, area in enumerate(batch):
            if places[k]:
                write_json_atomic({"date": today.isoformat(), "places": places[k]},
                                  str(_boundary_path(area)))
            else:
                print(f"  WARN {area[0]}: Postpass has no boundary for {_selector(area)}",
                      file=sys.stderr)


def within(points: list, rings: list):
    """Indexes of the (lat, lon, ...) points, sorted by latitude, that lie
    inside one place: an odd number of its edges (holes included) to the east.
    Edges are filed by hundredth of a degree of latitude, so a point is tested
    against the few beside it rather than a coastline's hundred thousand."""
    bands = defaultdict(list)
    for ring in rings:
        for (x1, y1), (x2, y2) in zip(ring, ring[1:]):
            for band in range(floor(min(y1, y2) * 100), floor(max(y1, y2) * 100) + 1):
                bands[band].append((x1, y1, x2, y2))
    lons = [x for ring in rings for x, _ in ring]
    lats = [y for ring in rings for _, y in ring]
    west, east = min(lons), max(lons)
    for i in range(bisect_left(points, (min(lats),)), bisect_right(points, (max(lats), inf))):
        lat, lon = points[i][:2]
        if not west <= lon <= east:
            continue
        odd = False
        for x1, y1, x2, y2 in bands.get(floor(lat * 100), ()):
            if (y1 > lat) != (y2 > lat) and lon < (x2 - x1) * (lat - y1) / (y2 - y1) + x1:
                odd = not odd
        if odd:
            yield i


def _inside(points: list, area: tuple[str, str]) -> set:
    """Indexes of the points inside an area, none when its boundary is unknown.
    A set: two places of one name can overlap (a town and its district)."""
    places = (_load_boundary(area) or {}).get("places", ())
    return {i for rings in places for i in within(points, rings)}


def _toilet_counts(areas: list, today: date) -> dict[str, dict]:
    rows, base = _ask(TOILETS_SQL)
    toilets = sorted((float(lat), float(lon), capacity == "1") for lat, lon, capacity in
                     (t.split() for t in (rows[0]["toilets"] or "").split(",") if t))
    if len(toilets) < POSTPASS_MIN_TOILETS:
        raise RuntimeError(f"only {len(toilets)} toilets worldwide")
    refresh_boundaries(areas, today)
    out = {}
    for area in areas:
        inside = _inside(toilets, area)
        if inside:
            out[toilets_counts_ql(*area)] = _answer(base, [
                {"type": "count", "tags": {"total": str(n)}}
                for n in (len(inside), sum(toilets[i][2] for i in inside))])
    return out


def _elements(rows: list) -> list:
    """The rows as Overpass elements, sorted by latitude for within()."""
    out = []
    for r in rows:
        if r["lat"] is None:
            continue  # a relation Postpass could build no geometry for
        at = {"lat": r["lat"], "lon": r["lon"]}
        out.append({"type": KIND[r["osm_type"]], "id": r["osm_id"], "tags": r["tags"],
                    **(at if r["osm_type"] == "N" else {"center": at})})
    return sorted(out, key=osm.element_coords)


def _objects(areas: list) -> dict[str, dict]:
    rows, base = _ask(OBJECTS_SQL)
    elements = _elements(rows)
    del rows  # with the tags in both, the server's memory gets tight
    if len(elements) < POSTPASS_MIN_OBJECTS:
        raise RuntimeError(f"only {len(elements)} objects worldwide")
    points = [osm.element_coords(el) for el in elements]
    out = {}
    for area in areas:
        # The same order every night, whatever moved.
        found = sorted((elements[i] for i in _inside(points, area)),
                       key=lambda el: (el["type"], el["id"]))
        tables = [el for el in found if "changing_table" in el["tags"]]
        others = [el for el in found if "changing_table" not in el["tags"]]
        play = [el for el in others if has_play_area(el["tags"])]
        out[sweep_ql(*area)] = _answer(base, tables + play)
        out[changing_table_ids_ql(*area)] = _answer(base, tables)
        out[highchair_ql(*area)] = _answer(base, [el for el in others if "highchair" in el["tags"]])
    return out


def _answer(base: str, elements: list) -> dict:
    return {"osm3s": {"timestamp_osm_base": base}, "elements": elements}


def answers(areas, cities, today: date) -> dict[str, dict]:
    """{Overpass query: answer} for every area and leaderboard city that has a
    toilet in it. They all do, so one without has no boundary or a broken one,
    and is left to the caller's backup. Raises when Postpass is down, stale or
    half empty."""
    every_area = list(dict.fromkeys([*areas, *((name, level) for _, name, level in cities)]))
    # One after the other, so the half million toilets are gone before the
    # objects arrive: together they were 800 MB, on a server with 900 free.
    counts = _toilet_counts(every_area, today)
    return {**counts, **_objects([a for a in every_area if toilets_counts_ql(*a) in counts])}
