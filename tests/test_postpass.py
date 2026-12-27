from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import pytest
import requests
from test_run import CITY_SWEEP, NOW, SWEEP, _fake_overpass, _run, _run_on

from pipeline import osm, postpass, run, sweep_cache
from pipeline.config import (area_selector, changing_table_ids_ql, highchair_ql, sweep_ql,
                             toilets_counts_ql)

TODAY = date(2026, 12, 28)
PACA = ("Provence-Alpes-Côte d'Azur", "4")
HESSEN = ("Hessen", "4")
SQUARE = [[4, 43], [7, 43], [7, 45], [4, 45], [4, 43]]
HOLE = [[5, 43.5], [6, 43.5], [6, 44], [5, 44], [5, 43.5]]


def _row(osm_type, osm_id, lat, lon, **tags):
    return {"osm_type": osm_type, "osm_id": osm_id, "lat": lat, "lon": lon, "tags": tags}


OBJECTS = [
    _row("N", 1, 44.5, 4.5, changing_table="yes"),
    _row("W", 2, 44.5, 6.5, changing_table="no", highchair="yes"),
    _row("N", 3, 43.7, 5.5, changing_table="yes"),           # in the hole
    _row("N", 4, 44.6, 6.5, kids_area="yes", highchair="2"),
    _row("N", 5, 44.7, 6.5, highchair="yes"),
    _row("R", 6, None, None, changing_table="yes"),          # no geometry
    _row("N", 7, 50.0, 9.0, changing_table="yes"),           # another area
]
TOILETS = "44.5 4.5 0,44.5 4.6 1,43.7 5.5 1,10.0 10.0 0"


class Server:
    """Stands in for requests.post; `down` lists SQL fragments that answer 503."""

    def __init__(self):
        self.sent, self.down, self.boundaries = [], [], {PACA: [[SQUARE, HOLE]]}

    def post(self, url, data, headers, timeout):
        sql = data["data"]
        self.sent.append(sql)
        resp = requests.Response()
        resp.status_code = 503 if any(part in sql for part in self.down) else 200
        if "string_agg" in sql:
            rows = [{"toilets": TOILETS}]
        elif "ST_Simplify" in sql:
            assert sql.count(postpass.NO_BOUNDARY_ARM) == 1
            rows = [{"k": k, "geom": {"type": "MultiPolygon", "coordinates": polygons}}
                    for k, polygons in enumerate(self._asked(sql)) if polygons]
            rows.append({"k": -1, "geom": None})
        else:
            rows = OBJECTS
        return self._answer(resp, rows)

    @staticmethod
    def _answer(resp, rows):
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        resp._content = json.dumps({
            "postpass_properties": {"timestamp": now},
            "result": [{**r, "n": len(rows)} for r in rows]}).encode()
        return resp

    def _asked(self, sql):
        for arm in sql.split(" UNION ALL ")[:-1]:
            selector = json.loads(arm.split("tags @> '")[1].rsplit("'", 1)[0].replace("''", "'"))
            yield next((polygons for area, polygons in self.boundaries.items()
                        if selector == dict([area_selector(*area), ("admin_level", area[1])])), None)


@pytest.fixture
def server(tmp_path, monkeypatch):
    srv = Server()
    monkeypatch.setattr(postpass.requests, "post", srv.post)
    monkeypatch.setattr(postpass.time, "sleep", lambda s: None)
    monkeypatch.setattr(postpass, "BOUNDARIES_DIR", str(tmp_path / "boundaries"))
    monkeypatch.setattr(postpass, "POSTPASS_MIN_OBJECTS", 1)
    monkeypatch.setattr(postpass, "POSTPASS_MIN_TOILETS", 1)
    return srv


def _ids(answer):
    return [(el["type"], el["id"]) for el in answer["elements"]]


def test_the_world_is_split_into_overpass_shaped_answers_per_area(server):
    got = postpass.answers([PACA], [], TODAY)
    # The hole's table, the one elsewhere and the relation without a geometry stay out.
    assert _ids(got[changing_table_ids_ql(*PACA)]) == [("node", 1), ("way", 2)]
    # A play area is swept with the tables, a high chair alone is not.
    assert _ids(got[sweep_ql(*PACA)]) == [("node", 1), ("way", 2), ("node", 4)]
    assert _ids(got[highchair_ql(*PACA)]) == [("node", 4), ("node", 5)]
    assert osm.parse_counts(got[toilets_counts_ql(*PACA)]) == [2, 1]
    node, way = got[changing_table_ids_ql(*PACA)]["elements"]
    assert osm.element_coords(node) == (44.5, 4.5) and "lat" in node
    assert osm.element_coords(way) == (44.5, 6.5) and "center" in way
    assert got[sweep_ql(*PACA)]["osm3s"]["timestamp_osm_base"].endswith("Z")


def test_an_area_without_a_boundary_is_left_out(server, capsys):
    got = postpass.answers([PACA], [("Hessen", *HESSEN)], TODAY)
    assert sweep_ql(*PACA) in got and changing_table_ids_ql(*HESSEN) not in got
    # The next night it is the only one due, and an empty answer is an answer.
    server.sent.clear()
    postpass.answers([PACA], [("Hessen", *HESSEN)], TODAY)
    assert sum("ST_Simplify" in sql for sql in server.sent) == 1
    assert capsys.readouterr().err.count("Hessen: Postpass has no boundary") == 2


def test_an_area_whose_boundary_holds_no_toilet_is_left_out(server):
    # A broken boundary: answered empty, the area would never reach the backup.
    server.boundaries[HESSEN] = [[[[0, 0], [1, 0], [1, 1], [0, 0]]]]
    got = postpass.answers([PACA, HESSEN], [], TODAY)
    assert sweep_ql(*PACA) in got and sweep_ql(*HESSEN) not in got


def test_boundaries_are_kept_for_a_month_and_survive_a_failed_refresh(server, capsys):
    def boundary_queries(day):
        server.sent.clear()
        assert sweep_ql(*PACA) in postpass.answers([PACA], [], day)
        return sum("ST_Simplify" in sql for sql in server.sent)
    assert boundary_queries(TODAY) == 1
    assert boundary_queries(TODAY + timedelta(days=30)) == 0
    server.down = ["ST_Simplify"]
    assert boundary_queries(TODAY + timedelta(days=31)) == 3  # tried again, then given up
    assert "boundaries not refreshed for Provence" in capsys.readouterr().err


def test_two_places_of_one_name_both_count_and_an_overlap_does_not_cancel(server):
    inner = [[4.2, 44.2], [5, 44.2], [5, 44.8], [4.2, 44.8], [4.2, 44.2]]
    postpass.write_json_atomic({"date": TODAY.isoformat(), "places": [[SQUARE], [inner]]},
                               str(postpass._boundary_path(PACA)))
    assert ("node", 1) in _ids(postpass.answers([PACA], [], TODAY)[sweep_ql(*PACA)])


def test_a_cut_short_answer_is_an_error(server, monkeypatch):
    whole = server.post

    def cut(*args, **kwargs):
        resp = whole(*args, **kwargs)
        data = json.loads(resp.content)
        data["result"] = data["result"][:-1]
        resp._content = json.dumps(data).encode()
        return resp
    monkeypatch.setattr(postpass.requests, "post", cut)
    with pytest.raises(RuntimeError, match="6 rows where the database saw 7"):
        postpass._ask(postpass.OBJECTS_SQL)


def test_a_half_loaded_database_is_an_error(server, monkeypatch):
    monkeypatch.setattr(postpass, "POSTPASS_MIN_OBJECTS", 1000)
    with pytest.raises(RuntimeError, match="only 6 objects worldwide"):
        postpass.answers([PACA], [], TODAY)


@pytest.mark.parametrize("status, tries", [(503, 3), (400, 3), (403, 1), (429, 1)])
def test_a_failure_is_tried_again_unless_they_shut_us_out(server, monkeypatch, status, tries):
    def fail(*args, **kwargs):
        server.sent.append(status)
        resp = requests.Response()
        resp.status_code = status
        return resp
    monkeypatch.setattr(postpass.requests, "post", fail)
    with pytest.raises(requests.HTTPError):
        postpass._ask("SELECT 1")
    assert len(server.sent) == tries


def test_a_stale_database_is_refused_without_a_retry(server, monkeypatch):
    monkeypatch.setattr(osm, "OVERPASS_MAX_DATA_AGE_H", -1)
    with pytest.raises(osm.StaleMirror):
        postpass._ask(postpass.OBJECTS_SQL)
    assert len(server.sent) == 1


# --- run.py: Postpass first, Overpass as the backup --------------------------

def _postpass(fetch, skip=()):
    """postpass.answers for a build: `fetch`'s answers under the queries they
    stand in for, minus the areas in `skip`."""
    def answers(areas, cities, today):
        every = [*areas, *((name, level) for _, name, level in cities)]
        return {ql(*a): fetch(ql(*a)) for a in every if a[0] not in skip
                for ql in (sweep_ql, highchair_ql, toilets_counts_ql, changing_table_ids_ql)}
    return answers


def _down(areas, cities, today):
    raise requests.ConnectionError("postpass is gone")


def _stats(tmp_path):
    return json.loads((tmp_path / "stats.json").read_text(encoding="utf-8"))


def _save_answers(ages):
    """A saved sweep answer per area, that many days old at NOW."""
    table = {"type": "node", "id": 1, "lat": 50.0, "lon": 9.0, "tags": {"changing_table": "yes"}}
    for area, days in ages.items():
        sweep_cache.save(run.SWEEP_CACHE_DIR, sweep_ql(*area), {"elements": [table]},
                         (NOW - timedelta(days=days)).date())


def test_a_night_answered_by_postpass_never_asks_overpass(tmp_path, load_fixture):
    def overpass(ql, **kwargs):
        raise AssertionError("Overpass was asked")

    summary = _run(tmp_path, load_fixture, overpass,
                   postpass_answers=_postpass(_fake_overpass(load_fixture)))
    assert summary["toilets_total"] == 3 * len(SWEEP)
    history = json.loads((tmp_path / "history.json").read_text(encoding="utf-8"))
    assert len(history["days"][-1]["cities"]) == len(CITY_SWEEP)
    assert _stats(tmp_path)["fallback_areas"] == {}


def test_postpass_recounts_an_area_counted_yesterday(tmp_path, load_fixture, capsys):
    fake = _fake_overpass(load_fixture)
    _run_on(tmp_path, load_fixture, fake, NOW - timedelta(days=1))
    capsys.readouterr()
    _run(tmp_path, load_fixture, fake, postpass_answers=_postpass(fake))
    assert f"{len(SWEEP)} area(s) counted tonight, 0 reused" in capsys.readouterr().err


def test_with_postpass_down_fresh_saved_answers_spare_overpass(tmp_path, load_fixture, capsys):
    fake = _fake_overpass(load_fixture)
    _run_on(tmp_path, load_fixture, fake, NOW - timedelta(days=2))
    fake.areas_seen.clear()
    fake.hc_seen.clear()
    _run(tmp_path, load_fixture, fake, postpass_answers=_down)
    assert fake.areas_seen == [] and fake.hc_seen == []
    assert "Postpass gave no data tonight: postpass is gone" in capsys.readouterr().err
    assert _stats(tmp_path)["fallback_areas"] == {name: 2 for name, _ in SWEEP}
    # No day without cities: it would take the city table off the leaderboard.
    history = json.loads((tmp_path / "history.json").read_text(encoding="utf-8"))
    assert [len(day["cities"]) for day in history["days"]] == [len(CITY_SWEEP)]


def test_a_long_outage_keeps_every_area_and_ring_on_one_query_an_area(
        tmp_path, load_fixture, monkeypatch):
    # 17 areas, 4 a night: production's 184 at 40.
    monkeypatch.setattr(run, "OVERPASS_BACKUP_AREAS", 4)
    chair = {"type": "node", "id": 77, "lat": 50.0, "lon": 9.0, "tags": {"highchair": "yes"}}
    fake = _fake_overpass(load_fixture, hc=[chair])
    _run_on(tmp_path, load_fixture, fake, NOW)
    for night in range(1, 21):
        fake.areas_seen.clear()
        fake.hc_seen.clear()
        run.run_pipeline(
            geojson_path=str(tmp_path / "ct.geojson"), stats_path=str(tmp_path / "stats.json"),
            highchair_geojson_path=str(tmp_path / "hc.geojson"), overpass_fetch=fake,
            taginfo_fetch=lambda url: {}, pages_dir=str(tmp_path / "pages"),
            areas_path=str(tmp_path / "areas.json"), history_path=str(tmp_path / "history.json"),
            now=NOW + timedelta(days=night), sweep_pause_s=0, postpass_answers=_down)
        assert max(_stats(tmp_path)["fallback_areas"].values()) <= 7
        rings = json.loads((tmp_path / "hc.geojson").read_text(encoding="utf-8"))["features"]
        assert [f["properties"]["osm_id"] for f in rings] == [77]
        # The tables, plus the odd count and high chair on their own night of 28.
        assert len(set(fake.areas_seen)) <= 4 and len(fake.areas_seen) + len(fake.hc_seen) <= 8


def test_with_postpass_down_overpass_gets_the_oldest_areas_up_to_the_cap(
        tmp_path, load_fixture, monkeypatch):
    monkeypatch.setattr(run, "OVERPASS_BACKUP_AREAS", 2)
    fake = _fake_overpass(load_fixture)
    _run_on(tmp_path, load_fixture, fake, NOW - timedelta(days=1))  # the counts to fall back on
    fake.areas_seen.clear()
    _save_answers({**{area: 1 for area in SWEEP}, SWEEP[3]: 4, SWEEP[5]: 6, SWEEP[7]: 5})
    _run(tmp_path, load_fixture, fake, postpass_answers=_down)
    assert list(dict.fromkeys(fake.areas_seen)) == [SWEEP[5], SWEEP[7]]
    fallback = _stats(tmp_path)["fallback_areas"]
    assert SWEEP[5][0] not in fallback and SWEEP[7][0] not in fallback
    assert fallback[SWEEP[3][0]] == 4


def test_the_overpass_backup_gets_one_round(tmp_path, load_fixture):
    _save_answers({area: 4 for area in SWEEP})
    asked = []

    def refused(ql, **kwargs):
        asked.append(ql)
        raise requests.ConnectionError("refused")

    # No cached toilet count either, so nothing can stand in: the build aborts.
    with pytest.raises(RuntimeError, match="after 1 rounds"):
        _run(tmp_path, load_fixture, refused, postpass_answers=_down)
    assert sorted(asked) == sorted(sweep_ql(*area) for area in SWEEP)


def test_an_area_postpass_left_out_goes_to_overpass_alone(tmp_path, load_fixture):
    backup = _fake_overpass(load_fixture)
    _run(tmp_path, load_fixture, backup,
         postpass_answers=_postpass(_fake_overpass(load_fixture), skip=("Hessen",)))
    assert set(backup.areas_seen) == {HESSEN}
    assert _stats(tmp_path)["fallback_areas"] == {}
