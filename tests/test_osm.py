import os
import re

import pytest
import requests

from pipeline import config, osm
from pipeline.classify import PLAY_AREA_VALUES
from pipeline.osm import element_coords, fetch_overpass


def test_element_coords_node_way_and_missing():
    assert element_coords({"lat": 53.5, "lon": 10.0}) == (53.5, 10.0)
    assert element_coords({"center": {"lat": 53.6, "lon": 9.9}}) == (53.6, 9.9)
    assert element_coords({"type": "way", "id": 1}) == (None, None)


def test_dedup_elements_keeps_first_occurrence_and_order():
    els = [{"type": "node", "id": 1, "v": "first"},
           {"type": "way", "id": 1},
           {"type": "node", "id": 2},
           {"type": "node", "id": 1, "v": "dup from second Land"}]
    out = osm.dedup_elements(els)
    assert out == els[:3]  # way#1 is not node#1; node#1's repeat dropped


def test_sweep_ql_unions_both_halves_into_one_query(load_fixture):
    ql = config.sweep_ql("Hamburg", "4")
    # One query, one area clause, one out — a second query would cost a whole
    # ~40 s Overpass slot per area for a few hundred objects nationwide.
    assert ql.count("out tags center;") == 1
    assert ql.count("area[") == 1
    assert 'nwr["changing_table"](area.a);' in ql
    assert 'nwr["leisure"="playground"]["indoor"="yes"](area.a);' in ql
    # The value regex is generated from the rule's own value set, so a value
    # added to PLAY_AREA_VALUES cannot be silently left out of the query.
    for value in PLAY_AREA_VALUES:
        assert value in ql
    assert "limited" not in ql
    # v97: a venue's outdoor play area counts, so both outdoor spellings are fetched.
    assert 'nwr["kids_area:outdoor"~' in ql
    assert re.search(r'nwr\["kids_area"~"\^\([^"]*\boutdoor\b', ql)
    assert f"[timeout:{config.OVERPASS_QL_TIMEOUT}]" in ql


def test_backfill_query_stays_narrow():
    # The leaderboard has only ever counted changing tables, and attic queries
    # already take ~3 min per Land — the play half must not ride along there.
    ql = config.changing_table_ql("Hamburg", "4", date="2026-07-17T00:00:00Z")
    assert "kids_area" not in ql
    assert '[date:"2026-07-17T00:00:00Z"]' in ql


def test_multilingual_countries_are_selected_by_name_en():
    # Belgium's own `name` is "België / Belgique / Belgien" and Switzerland's
    # "Schweiz/Suisse/Svizzera/Svizra", so area["name"="Belgium"] resolves to
    # nothing — and run.py can only read a zero-object area as a failed sweep,
    # which burns six rounds and kills the whole build with an error about a
    # stale mirror. Every builder goes through _area_ql, so all of them must
    # agree on the selector.
    assert ('area["name:en"="Belgium"]["admin_level"="2"]'
            in config.changing_table_ql("Belgium", "2"))
    assert ('area["name:en"="Switzerland"]["admin_level"="2"]'
            in config.sweep_ql("Switzerland", "2"))
    assert ('area["name:en"="Czechia"]["admin_level"="2"]'
            in config.toilets_counts_ql("Czechia", "2"))
    for name in sorted(config.NAME_EN_AREAS):
        ql = config.sweep_ql(name, "2")
        assert f'area["name:en"="{name}"]' in ql
        assert '["name"=' not in ql


def test_germany_and_denmark_keep_the_plain_name_selector():
    # "Deutschland" and "Danmark" are also the region keys in history.json and
    # the row labels on the leaderboard: selecting them by name:en would rename
    # them and orphan every existing baseline.
    for ql in (config.sweep_ql("Danmark", "2"), config.toilets_counts_ql("Danmark", "2"),
               config.changing_table_ql("Danmark", "2")):
        assert 'area["name"="Danmark"]["admin_level"="2"]' in ql
        assert "name:en" not in ql
    assert 'area["name"="Bayern"]["admin_level"="4"]' in config.sweep_ql("Bayern", "4")
    assert "name:en" not in config.changing_table_ql()  # defaults to Deutschland/2
    # The city sweep names Kommuner and Kreise in their own language too.
    assert ('area["name"="Københavns Kommune"]["admin_level"="7"]'
            in config.changing_table_ids_ql("Københavns Kommune", "7"))


def test_split_sweep_sorts_the_union_into_pins_and_prospects(load_fixture):
    elements = (load_fixture("overpass_changing_tables.json")["elements"]
                + load_fixture("overpass_play_places.json")["elements"])
    ct, play = osm.split_sweep(elements)
    # Every changing_table object stays on the pin side whatever its value —
    # `no` and junk still feed the stats.
    assert len(ct) == 9
    assert all("changing_table" in el["tags"] for el in ct)
    # ...including the café that has both a table and a play corner: it is
    # already a pin, and its corner rides along as the feature's `play` flag.
    assert 3 in [el["id"] for el in ct]
    # The outdoor kids' area is the Overpass prefilter being looser than the
    # rule, and must not survive the split.
    assert [el["id"] for el in play] == [9001, 9002, 9003, 9005]


def test_split_sweep_ignores_objects_matching_neither_half():
    ct, play = osm.split_sweep([{"type": "node", "id": 1, "tags": {"amenity": "cafe"}},
                                {"type": "node", "id": 2}])
    assert (ct, play) == ([], [])


def test_fetch_retries_on_runtime_error_remark(monkeypatch):
    # Overpass answers a blown [timeout:...] budget with HTTP 200, partial
    # elements and a "runtime error" remark — that must retry, not pass.
    responses = [{"elements": [], "remark": 'runtime error: Query timed out in "query"'},
                 {"elements": [{"type": "node", "id": 1}]}]
    calls = []

    def get(url, params=None, headers=None, timeout=None):
        calls.append(url)
        r = _resp(200, url)
        r.json = lambda i=len(calls) - 1: responses[i]
        return r

    monkeypatch.setattr(osm.requests, "get", get)
    monkeypatch.setattr(osm.time, "sleep", lambda s: None)
    assert fetch_overpass("out;", urls=["http://m1"], retries=2, backoff=0) == responses[1]
    assert calls == ["http://m1", "http://m1"]


def test_http_timeout_outlives_ql_timeout():
    # A Germany-wide query legitimately runs for minutes; requests must not
    # hang up on a server that is still within its own [timeout:...] budget.
    from pipeline import config
    assert config.OVERPASS_HTTP_TIMEOUT > config.OVERPASS_QL_TIMEOUT
    assert f"[timeout:{config.OVERPASS_QL_TIMEOUT}]" in config.changing_table_ql()


def _resp(status, url):
    r = requests.Response()
    r.status_code = status
    r.url = url
    r._content = b'{"elements": []}'
    return r


def _fake_get(sequence):
    """Return a stand-in for requests.get that yields one entry of `sequence`
    per call (an int status code -> Response, an Exception -> raised) and
    records the URLs and headers it was hit with."""
    seen, headers_seen = [], []

    def _get(url, params=None, headers=None, timeout=None):
        seen.append(url)
        headers_seen.append(headers or {})
        item = sequence[len(seen) - 1]
        if isinstance(item, Exception):
            raise item
        return _resp(item, url)

    return _get, seen, headers_seen


def test_fetch_sends_identifying_user_agent(monkeypatch):
    get, seen, headers = _fake_get([200])
    monkeypatch.setattr(osm.requests, "get", get)
    fetch_overpass("out;", urls=["http://m1"], retries=1, backoff=0)
    assert headers[0]["User-Agent"].startswith("papa-map/0.1")
    assert "papamap@jakubwaller.eu" in headers[0]["User-Agent"]


def test_fetch_retries_transient_then_succeeds(monkeypatch):
    get, seen, _ = _fake_get([503, 200])
    monkeypatch.setattr(osm.requests, "get", get)
    monkeypatch.setattr(osm.time, "sleep", lambda s: None)
    assert fetch_overpass("out;", urls=["http://m1"], retries=3, backoff=0)["elements"] == []
    assert seen == ["http://m1", "http://m1"]  # retried the same mirror


def test_fetch_falls_over_to_next_mirror(monkeypatch):
    get, seen, _ = _fake_get([504, 504, 200])
    monkeypatch.setattr(osm.requests, "get", get)
    monkeypatch.setattr(osm.time, "sleep", lambda s: None)
    assert fetch_overpass("out;", urls=["http://m1", "http://m2"],
                          retries=2, backoff=0)["elements"] == []
    assert seen == ["http://m1", "http://m1", "http://m2"]  # m1 exhausted, then m2


def test_fetch_retries_transport_error(monkeypatch):
    get, seen, _ = _fake_get([requests.ConnectionError("reset"), 200])
    monkeypatch.setattr(osm.requests, "get", get)
    monkeypatch.setattr(osm.time, "sleep", lambda s: None)
    assert fetch_overpass("out;", urls=["http://m1"], retries=2, backoff=0)["elements"] == []
    assert seen == ["http://m1", "http://m1"]


def test_fetch_raises_on_non_transient_status(monkeypatch):
    get, seen, _ = _fake_get([400])  # bad query — no mirror will differ
    monkeypatch.setattr(osm.requests, "get", get)
    monkeypatch.setattr(osm.time, "sleep", lambda s: None)
    with pytest.raises(requests.HTTPError):
        fetch_overpass("out;", urls=["http://m1", "http://m2"], retries=3, backoff=0)
    assert seen == ["http://m1"]  # aborted before retrying or falling over


def test_fetch_raises_when_all_mirrors_exhausted(monkeypatch, capsys):
    get, seen, _ = _fake_get([504, 504, requests.ConnectTimeout("slow"), 504])
    monkeypatch.setattr(osm.requests, "get", get)
    monkeypatch.setattr(osm.time, "sleep", lambda s: None)
    with pytest.raises(requests.HTTPError):
        fetch_overpass("out;", urls=["http://m1", "http://m2"], retries=2, backoff=0)
    assert seen == ["http://m1", "http://m1", "http://m2", "http://m2"]
    # Each exhausted mirror says so, with its own last excuse — the log must
    # show why the main instance failed, not just what the last fallback said.
    err = capsys.readouterr().err
    assert "WARN http://m1: gave up after 2 attempts (HTTP 504)" in err
    assert "WARN http://m2: gave up after 2 attempts (HTTP 504)" in err


def test_fetch_success_after_retry_logs_nothing(monkeypatch, capsys):
    get, seen, _ = _fake_get([503, 200])
    monkeypatch.setattr(osm.requests, "get", get)
    monkeypatch.setattr(osm.time, "sleep", lambda s: None)
    fetch_overpass("out;", urls=["http://m1"], retries=3, backoff=0)
    assert capsys.readouterr().err == ""  # a healthy night stays quiet


def _fake_get_json(sequence):
    """Like _fake_get, but each entry is the JSON body a 200 answer carries."""
    seen = []

    def _get(url, params=None, headers=None, timeout=None):
        seen.append(url)
        r = _resp(200, url)
        r.json = lambda i=len(seen) - 1: sequence[i]
        return r

    return _get, seen


def test_check_fresh_accepts_recent_and_missing_timestamp():
    from datetime import datetime, timezone
    now = datetime(2026, 8, 15, 8, 0, tzinfo=timezone.utc)
    osm.check_fresh({"osm3s": {"timestamp_osm_base": "2026-08-15T07:34:33Z"},
                     "elements": []}, "http://m1", now=now)
    osm.check_fresh({"elements": []}, "http://m1", now=now)  # no osm3s block at all


def test_check_fresh_rejects_frozen_database():
    # overpass.kumi.systems, 2026-08-15: HTTP 200, no remark, database from May.
    from datetime import datetime, timezone
    now = datetime(2026, 8, 15, 8, 0, tzinfo=timezone.utc)
    with pytest.raises(osm.StaleMirror, match="75 days old"):
        osm.check_fresh({"osm3s": {"timestamp_osm_base": "2026-05-31T22:37:44Z"},
                         "elements": []}, "http://m1", now=now)


def test_fetch_skips_stale_mirror_without_retrying(monkeypatch, capsys):
    from datetime import datetime, timezone
    stale = {"osm3s": {"timestamp_osm_base": "2026-05-31T22:37:44Z"},
             "elements": [{"type": "node", "id": 1}]}
    fresh = {"osm3s": {"timestamp_osm_base": datetime.now(timezone.utc).isoformat()},
             "elements": [{"type": "node", "id": 1}, {"type": "node", "id": 2}]}
    get, seen = _fake_get_json([stale, fresh])
    monkeypatch.setattr(osm.requests, "get", get)
    monkeypatch.setattr(osm.time, "sleep", lambda s: None)
    assert fetch_overpass("out;", urls=["http://m1", "http://m2"],
                          retries=3, backoff=0) == fresh
    assert seen == ["http://m1", "http://m2"]  # m1 dropped after one look, no retries
    assert "WARN http://m1: database is" in capsys.readouterr().err


def test_fetch_raises_stale_when_no_mirror_is_fresh(monkeypatch):
    stale = {"osm3s": {"timestamp_osm_base": "2026-05-31T22:37:44Z"}, "elements": []}
    get, seen = _fake_get_json([stale, stale])
    monkeypatch.setattr(osm.requests, "get", get)
    monkeypatch.setattr(osm.time, "sleep", lambda s: None)
    with pytest.raises(osm.StaleMirror):
        fetch_overpass("out;", urls=["http://m1", "http://m2"], retries=3, backoff=0)
    assert seen == ["http://m1", "http://m2"]


class _Text:
    def __init__(self, text):
        self.text = text


def test_slot_wait_parses_the_main_instance_status_page():
    api = "https://overpass-api.de/api/interpreter"
    free = _Text("Connected as: 1\nRate limit: 2\n2 slots available now.\n")
    one_free = _Text("Rate limit: 2\n1 slots available now.\n"
                     "Slot available after: 2026-08-15T10:48:03Z, in 36 seconds.\n")
    none_free = _Text("Rate limit: 2\n"
                      "Slot available after: 2026-08-15T10:48:03Z, in 29 seconds.\n"
                      "Slot available after: 2026-08-15T10:48:07Z, in 33 seconds.\n")
    assert osm.slot_wait_s(api, get=lambda *a, **k: free) == 0
    assert osm.slot_wait_s(api, get=lambda *a, **k: one_free) == 0
    assert osm.slot_wait_s(api, get=lambda *a, **k: none_free) == 30  # soonest slot + 1


def test_slot_wait_is_capped_and_zero_for_mirrors_or_errors():
    api = "https://overpass-api.de/api/interpreter"
    far = _Text("Slot available after: 2026-08-15T11:00:00Z, in 900 seconds.\n")
    assert osm.slot_wait_s(api, get=lambda *a, **k: far) == osm.OVERPASS_SLOT_WAIT_MAX_S

    def boom(*a, **k):
        raise requests.ConnectionError("status down")
    assert osm.slot_wait_s(api, get=boom) == 0
    # Mirrors have no such page: never even asked.
    assert osm.slot_wait_s("https://overpass.kumi.systems/api/interpreter",
                           get=boom) == 0
    assert osm.slot_wait_s("http://m1", get=boom) == 0


def test_gall_is_asked_for_a_slot_like_the_balancer():
    # overpass-api.de balances over lambert and gall; gall is reached directly
    # as the second host since 2026-09-24 and rate-limits per IP the same way
    # (2 slots, /api/status), so it must be asked before every query too.
    gall = "https://gall.openstreetmap.de/api/interpreter"
    busy = _Text("Rate limit: 2\n"
                 "Slot available after: 2026-09-24T06:00:03Z, in 12 seconds.\n"
                 "Slot available after: 2026-09-24T06:00:07Z, in 16 seconds.\n")
    assert osm.slot_wait_s(gall, get=lambda *a, **k: busy) == 13
    if "OVERPASS_URLS" not in os.environ:
        assert osm.OVERPASS_URLS[1] == gall  # right behind the balancer


def test_fetch_sleeps_the_reported_slot_wait_before_querying(monkeypatch):
    slept, asked = [], []
    monkeypatch.setattr(osm, "slot_wait_s", lambda url: asked.append(url) or 7)
    monkeypatch.setattr(osm.time, "sleep", lambda s: slept.append(s))
    get, seen, _ = _fake_get([200])
    monkeypatch.setattr(osm.requests, "get", get)
    fetch_overpass("out;", urls=["http://m1"], retries=1, backoff=0)
    assert asked == ["http://m1"] and slept == [7]  # asked first, waited, then queried


def test_toilets_query_asks_for_two_counts_not_objects():
    ql = config.toilets_counts_ql("Bayern", "4")
    assert ql.count("out count;") == 2
    assert "out tags" not in ql  # the whole point: no objects come back
    # The capacity scan must still catch the prefixed variants people map,
    # exactly as the Python `k.startswith("toilets:num_chambers")` it replaced
    # did — toilets:num_chambers:female is the common form.
    assert '[~"^toilets:num_chambers"~"."]' in ql


def test_parse_counts_reads_totals_in_statement_order():
    # Shaped like the real answer, verified against Bremen on 19 Aug 2026.
    answer = {"elements": [
        {"type": "count", "id": 0,
         "tags": {"nodes": "143", "ways": "120", "relations": "0",
                  "areas": "0", "total": "263"}},
        {"type": "count", "id": 0,
         "tags": {"nodes": "0", "ways": "1", "relations": "0",
                  "areas": "0", "total": "1"}}]}
    assert osm.parse_counts(answer) == [263, 1]


def test_parse_counts_ignores_anything_that_is_not_a_count():
    mixed = {"elements": [{"type": "node", "id": 1, "tags": {"total": "999"}},
                          {"type": "count", "id": 0, "tags": {"total": "7"}}]}
    assert osm.parse_counts(mixed) == [7]


def test_parse_counts_on_an_empty_answer_is_empty_not_zero():
    # An empty body is a mirror with no area database, not an area with no
    # toilets — run.py must be able to tell those apart.
    assert osm.parse_counts({"elements": []}) == []
    assert osm.parse_counts({}) == []


# --- circuit breaker ---------------------------------------------------------

def test_refused_connection_rests_the_host_without_retrying(monkeypatch, capsys):
    # What a firewall ban looks like: the port never opens. Three more knocks
    # five seconds apart are pointless and exactly what a ban punishes.
    get, seen, _ = _fake_get([requests.ConnectionError("[Errno 111] Connection refused"), 200])
    monkeypatch.setattr(osm.requests, "get", get)
    monkeypatch.setattr(osm.time, "sleep", lambda s: None)
    assert fetch_overpass("out;", urls=["http://m1", "http://m2"],
                          retries=3, backoff=0)["elements"] == []
    assert seen == ["http://m1", "http://m2"]  # one knock on m1, then straight to m2
    assert osm.is_tripped("http://m1") and not osm.is_tripped("http://m2")
    assert "WARN http://m1: resting it for 15 min" in capsys.readouterr().err


def test_reset_mid_transfer_is_still_retried():
    # A reset or a timeout is not a refusal; the next attempt may get through.
    assert not osm._refused(requests.ConnectionError("Connection reset by peer"))
    assert not osm._refused(requests.ConnectTimeout("slow"))
    assert not osm._refused(requests.ReadTimeout("slow"))
    assert osm._refused(requests.ConnectionError("[Errno 101] Network is unreachable"))
    assert osm._refused(requests.ConnectionError(
        "HTTPSConnectionPool(host='x'): Max retries exceeded with url: / "
        "(Caused by NewConnectionError('Failed to establish a new connection'))"))


def test_host_rests_after_three_queries_in_a_row_exhaust_their_retries(monkeypatch):
    get, seen, _ = _fake_get([504, 504, 200, 504, 504, 200, 504, 504, 200, 200])
    monkeypatch.setattr(osm.requests, "get", get)
    monkeypatch.setattr(osm.time, "sleep", lambda s: None)
    urls = ["http://m1", "http://m2"]
    for _ in range(3):
        fetch_overpass("out;", urls=urls, retries=2, backoff=0)
    assert not osm.is_tripped("http://m2")
    assert osm.is_tripped("http://m1")
    fetch_overpass("out;", urls=urls, retries=2, backoff=0)
    assert seen[-1] == "http://m2" and seen.count("http://m1") == 6  # m1 not contacted again


def test_a_successful_answer_clears_the_strikes(monkeypatch):
    get, seen, _ = _fake_get([504, 504, 200, 504, 504, 200, 200, 504, 504, 200])
    monkeypatch.setattr(osm.requests, "get", get)
    monkeypatch.setattr(osm.time, "sleep", lambda s: None)
    urls = ["http://m1", "http://m2"]
    for _ in range(4):
        fetch_overpass("out;", urls=urls, retries=2, backoff=0)
    assert not osm.is_tripped("http://m1")  # two strikes, a success, one strike


def test_every_host_resting_raises_at_once_without_contact(monkeypatch):
    refused = requests.ConnectionError("[Errno 111] Connection refused")
    get, seen, _ = _fake_get([refused, refused])
    monkeypatch.setattr(osm.requests, "get", get)
    monkeypatch.setattr(osm.time, "sleep", lambda s: None)
    urls = ["http://m1", "http://m2"]
    with pytest.raises(requests.ConnectionError):
        fetch_overpass("out;", urls=urls, retries=3, backoff=0)
    assert seen == ["http://m1", "http://m2"]
    with pytest.raises(osm.OverpassUnavailable, match="next one back in 15 min"):
        fetch_overpass("out;", urls=urls, retries=3, backoff=0)
    assert seen == ["http://m1", "http://m2"]  # not a single further request
    assert 0 < osm.breaker_wait_s(urls) <= osm.OVERPASS_TRIP_COOLDOWN_S


def test_rest_doubles_with_each_consecutive_trip_and_caps(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(osm.time, "monotonic", lambda: clock[0])
    rests = []
    for _ in range(5):
        osm._trip("http://m1", "refused")
        rests.append(osm._state("http://m1")["until"] - clock[0])
        clock[0] = osm._state("http://m1")["until"] + 1  # let it expire
    assert rests == [900, 1800, 3600, 7200, 7200]
    assert not osm.is_tripped("http://m1")
    osm._recover("http://m1")
    osm._trip("http://m1", "refused")
    assert osm._state("http://m1")["until"] - clock[0] == 900  # a success resets the ladder


# --- stale-host rest (2026-09-24 lambert incident) ---------------------------

def _stale(ts="2026-09-22T08:45:00Z"):
    return {"osm3s": {"timestamp_osm_base": ts}, "elements": []}


def _fresh():
    from datetime import datetime, timezone
    return {"osm3s": {"timestamp_osm_base": datetime.now(timezone.utc).isoformat()},
            "elements": [{"type": "node", "id": 1}]}


def test_stale_host_is_rested_and_skipped_on_a_later_call(monkeypatch):
    stale, fresh = _stale(), _fresh()
    get, seen = _fake_get_json([stale, fresh, fresh])
    monkeypatch.setattr(osm.requests, "get", get)
    monkeypatch.setattr(osm.time, "sleep", lambda s: None)
    urls = ["http://a", "http://b"]
    assert fetch_overpass("out;", urls=urls, retries=1, backoff=0) == fresh
    assert seen == ["http://a", "http://b"]
    # a's database froze; a later call must not pay to rediscover that.
    assert fetch_overpass("out;", urls=urls, retries=1, backoff=0) == fresh
    assert seen == ["http://a", "http://b", "http://b"]  # a not contacted again


def test_stale_rest_length_and_strikes_and_trips_untouched(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(osm.time, "monotonic", lambda: clock[0])
    get, seen = _fake_get_json([_stale()])
    monkeypatch.setattr(osm.requests, "get", get)
    monkeypatch.setattr(osm.time, "sleep", lambda s: None)
    with pytest.raises(osm.StaleMirror):
        fetch_overpass("out;", urls=["http://a"], retries=1, backoff=0)
    st = osm._state("http://a")
    assert st["until"] - clock[0] == config.OVERPASS_STALE_REST_S
    assert st["strikes"] == 0 and st["trips"] == 0


def test_stale_rest_expires_and_the_host_is_contacted_again(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(osm.time, "monotonic", lambda: clock[0])
    stale, fresh = _stale(), _fresh()
    get, seen = _fake_get_json([stale, fresh])
    monkeypatch.setattr(osm.requests, "get", get)
    monkeypatch.setattr(osm.time, "sleep", lambda s: None)
    with pytest.raises(osm.StaleMirror):
        fetch_overpass("out;", urls=["http://a"], retries=1, backoff=0)
    clock[0] += config.OVERPASS_STALE_REST_S + 1  # rest over
    assert fetch_overpass("out;", urls=["http://a"], retries=1, backoff=0) == fresh
    assert seen == ["http://a", "http://a"]


def test_every_host_stale_then_unavailable_without_contact(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(osm.time, "monotonic", lambda: clock[0])
    get, seen = _fake_get_json([_stale(), _stale()])
    monkeypatch.setattr(osm.requests, "get", get)
    monkeypatch.setattr(osm.time, "sleep", lambda s: None)
    urls = ["http://a", "http://b"]
    with pytest.raises(osm.StaleMirror):
        fetch_overpass("out;", urls=urls, retries=1, backoff=0)
    assert seen == ["http://a", "http://b"]
    with pytest.raises(osm.OverpassUnavailable):
        fetch_overpass("out;", urls=urls, retries=1, backoff=0)
    assert seen == ["http://a", "http://b"]  # not a single further request
    assert osm.breaker_wait_s(urls) == config.OVERPASS_STALE_REST_S


def test_stale_rest_does_not_shorten_a_longer_existing_rest(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(osm.time, "monotonic", lambda: clock[0])
    osm._state("http://a")["until"] = clock[0] + 7200
    osm._state("http://a")["trips"] = 3
    osm._rest_stale("http://a", osm.StaleMirror("http://a: database is 2 days old (ts)"))
    st = osm._state("http://a")
    assert st["until"] == clock[0] + 7200  # the longer rest wins
    assert st["trips"] == 3  # untouched by the stale path


def test_stale_is_not_retried_within_the_call(monkeypatch):
    stale, fresh = _stale(), _fresh()
    get, seen = _fake_get_json([stale, fresh])
    monkeypatch.setattr(osm.requests, "get", get)
    monkeypatch.setattr(osm.time, "sleep", lambda s: None)
    fetch_overpass("out;", urls=["http://a", "http://b"], retries=3, backoff=0)
    assert seen.count("http://a") == 1  # one look, no retries, straight to b


def test_stale_rest_logs_the_thirty_minutes(monkeypatch, capsys):
    get, seen = _fake_get_json([_stale()])
    monkeypatch.setattr(osm.requests, "get", get)
    monkeypatch.setattr(osm.time, "sleep", lambda s: None)
    with pytest.raises(osm.StaleMirror):
        fetch_overpass("out;", urls=["http://a"], retries=1, backoff=0)
    assert "resting it for 30 min" in capsys.readouterr().err


# --- pacing ------------------------------------------------------------------

@pytest.fixture
def clock(monkeypatch):
    """A fake monotonic clock that only sleeping advances, with the real
    pacing defaults that conftest.py switches off."""
    now = [1000.0]
    monkeypatch.setattr(osm.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(osm.time, "sleep", lambda s: now.__setitem__(0, now[0] + s))
    monkeypatch.setattr(osm, "OVERPASS_MIN_INTERVAL_S", config.OVERPASS_MIN_INTERVAL_S)
    monkeypatch.setattr(osm, "OVERPASS_RATE_LIMIT_WAIT_S",
                        config.OVERPASS_RATE_LIMIT_WAIT_S)
    return now


def _timed_get(monkeypatch, clock, statuses):
    """requests.get through _fake_get, recording when each request started."""
    get, _, _ = _fake_get(statuses)
    at = []

    def timed(url, **kw):
        at.append(clock[0])
        return get(url, **kw)

    monkeypatch.setattr(osm.requests, "get", timed)
    return at


def test_queries_to_one_host_are_spaced_from_the_start_of_the_request(monkeypatch, clock):
    at = _timed_get(monkeypatch, clock, [200, 200, 200])
    fetch_overpass("out;", urls=["http://m1"])
    fetch_overpass("out;", urls=["http://m1"])
    clock[0] += 50  # a slow query has already paid the pause
    fetch_overpass("out;", urls=["http://m1"])
    assert at == [1000, 1020, 1070]


def test_two_hosts_are_not_spaced_against_each_other(monkeypatch, clock):
    at = _timed_get(monkeypatch, clock, [200, 200])
    fetch_overpass("out;", urls=["http://m1"])
    fetch_overpass("out;", urls=["http://m2"])
    assert at == [1000, 1000]


def test_a_429_is_waited_out_on_the_retry_and_on_the_next_call(monkeypatch, clock):
    at = _timed_get(monkeypatch, clock, [429, 429, 200])
    with pytest.raises(requests.HTTPError):
        fetch_overpass("out;", urls=["http://m1"], retries=2)
    fetch_overpass("out;", urls=["http://m1"])
    assert at == [1000, 1030, 1060]


def test_a_429_from_the_balancer_holds_back_gall_too(monkeypatch, clock):
    monkeypatch.setattr(osm, "slot_wait_s", lambda url: 0)
    at = _timed_get(monkeypatch, clock, [429, 200])
    fetch_overpass("out;", retries=1,
                   urls=["https://overpass-api.de/api/interpreter",
                         "https://gall.openstreetmap.de/api/interpreter"])
    assert at == [1000, 1030]


def test_a_406_rests_the_host_without_a_retry_and_falls_over(monkeypatch):
    get, seen, _ = _fake_get([406, 200])
    monkeypatch.setattr(osm.requests, "get", get)
    fetch_overpass("out;", urls=["http://m1", "http://m2"], retries=3, backoff=0)
    assert seen == ["http://m1", "http://m2"]
    assert osm.is_tripped("http://m1")


# --- which host answered, and host-specific 4xx -------------------------------

def test_fetch_stamps_the_host_that_answered(monkeypatch):
    # run.py pins the recount of an empty sweep to the host that gave it, so
    # the answer must say where it came from — after a fall-over too.
    get, seen, _ = _fake_get([504, 504, 200])
    monkeypatch.setattr(osm.requests, "get", get)
    monkeypatch.setattr(osm.time, "sleep", lambda s: None)
    data = fetch_overpass("out;", urls=["http://m1", "http://m2"], retries=2, backoff=0)
    assert data[osm.ANSWERED_BY] == "http://m2"


def test_a_host_specific_4xx_rests_that_host_and_falls_over(monkeypatch, capsys):
    # A 403 is one host shutting its door on us, not a bad query: the next
    # mirror gets the query, and the blocking host is not knocked on again.
    get, seen, _ = _fake_get([403, 200])
    monkeypatch.setattr(osm.requests, "get", get)
    monkeypatch.setattr(osm.time, "sleep", lambda s: None)
    data = fetch_overpass("out;", urls=["http://m1", "http://m2"], retries=3, backoff=0)
    assert data[osm.ANSWERED_BY] == "http://m2"
    assert seen == ["http://m1", "http://m2"]  # no retry against the block
    assert osm.is_tripped("http://m1") and not osm.is_tripped("http://m2")
    assert "WARN http://m1: resting it for 15 min (HTTP 403)" in capsys.readouterr().err


def test_a_4xx_on_every_host_is_retryable_then_unavailable(monkeypatch):
    get, seen, _ = _fake_get([404, 403])
    monkeypatch.setattr(osm.requests, "get", get)
    monkeypatch.setattr(osm.time, "sleep", lambda s: None)
    urls = ["http://m1", "http://m2"]
    with pytest.raises(requests.HTTPError) as err:
        fetch_overpass("out;", urls=urls, retries=3, backoff=0)
    # A later round may find a host that lets us in: not an unfixable error.
    assert osm.is_transient(err.value)
    assert seen == ["http://m1", "http://m2"]
    with pytest.raises(osm.OverpassUnavailable):
        fetch_overpass("out;", urls=urls, retries=3, backoff=0)
    assert seen == ["http://m1", "http://m2"]  # both resting, nothing sent


def test_only_query_faults_are_unfixable():
    def http(status):
        return requests.HTTPError(response=_resp(status, "http://m1"))
    for status in (401, 403, 404, 406, 410, 451):
        assert osm.is_transient(http(status)), status
    for status in (400, 413, 414):
        assert not osm.is_transient(http(status)), status


def test_highchair_ql_prefilter_accepts_every_true_highchair_value():
    import re
    from pipeline.classify import is_highchair_place
    ql = config.highchair_ql("Hamburg", "4")
    assert ql.count("out tags center;") == 1 and ql.count("area[") == 1
    assert '[!"changing_table"]' in ql
    rx = re.search(r'\["highchair"~"([^"]+)",i\]', ql).group(1)
    for value in ["yes", "Yes", "YES", " yes ", "1", "2", "10", "007", "no", "0", "00",
                  "limited", "1+", "", "ja", "\u0663"]:
        if is_highchair_place({"highchair": value}):
            assert re.search(rx, value, re.I), value


def test_split_sweep_keeps_a_venues_outdoor_play_area_and_drops_a_public_playground():
    outdoor = {"type": "node", "id": 1, "tags": {"kids_area:outdoor": "yes"}}
    indoor_no = {"type": "node", "id": 2, "tags": {"kids_area": "yes", "kids_area:indoor": "no"}}
    park = {"type": "node", "id": 3,
            "tags": {"leisure": "playground", "kids_area:outdoor": "yes"}}
    ct, play = osm.split_sweep([outdoor, indoor_no, park])
    assert ct == [] and [el["id"] for el in play] == [1, 2]
