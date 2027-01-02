"""pipeline.geocode against a fake upstream on localhost: nothing leaves the machine."""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from pipeline import geocode

KEY = "test-key-not-real"
GOOD = {"text": "Rathaus", "lang": "de", "lat": "53.5511", "lon": "9.9937"}
ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def serving(server):
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


@contextmanager
def upstream(status=200, body=None, delay=0.0, headers=()):
    seen = []

    class Fake(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, dict(self.headers)))
            time.sleep(delay)
            data = body if isinstance(body, bytes) else json.dumps(
                {"results": [{"name": "Musterstadt"}], "query": {"text": "x"}} if body is None else body).encode()
            self.send_response(status)
            for name, value in headers:
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    server.handle_error = lambda *args: None   # the timeout test hangs up on it
    with serving(server) as url:
        yield url + "/v1/geocode/autocomplete", seen


def get(base, params=GOOD, path="/geocode", headers=None, query=None):
    url = base + path + "?" + (urllib.parse.urlencode(params) if query is None else query)
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers or {}), timeout=5) as res:
            return res.status, res.headers, res.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read().decode()


@contextmanager
def proxy(tmp_path, key=KEY, budget=None, timeout=1.0, **fake):
    budget = budget or geocode.Budget(tmp_path / "count.json", per_second=1000)
    with upstream(**fake) as (target, seen), serving(geocode.make_server(
            ("127.0.0.1", 0), key, budget, upstream=target, timeout=timeout)) as base:
        yield base, seen


def count(tmp_path):
    return json.loads((tmp_path / "count.json").read_text())["count"]


def test_passes_text_rounded_centre_and_language_and_nothing_else(tmp_path, capfd):
    with proxy(tmp_path) as (base, seen):
        status, headers, body = get(base, headers={
            "User-Agent": "VisitorBrowser", "X-Forwarded-For": "203.0.113.7",
            "Cookie": "c=1", "Referer": "https://example.com/"})
    assert status == 200
    assert json.loads(body) == {"results": [{"name": "Musterstadt"}]}   # no echo of the query
    assert headers["Cache-Control"] == "no-store"
    assert headers["Access-Control-Allow-Origin"] == "*"
    (path, sent), = seen
    assert urlsplit(path).path == "/v1/geocode/autocomplete"
    assert parse_qs(urlsplit(path).query) == {
        "text": ["Rathaus"], "format": ["json"], "limit": ["5"], "lang": ["de"],
        "bias": ["proximity:10.0,53.6"], "apiKey": [KEY]}
    assert set(sent) <= {"Host", "User-Agent", "Accept-Encoding", "Connection"}
    assert sent["User-Agent"] == geocode.USER_AGENT
    out = "".join(capfd.readouterr())
    assert "Rathaus" not in out and "203.0.113.7" not in out and KEY not in out


# Reduced from real answers: (name, result_type, confidence, importance, formatted), in Geoapify's order.
REAL = {
    "Wien": [
        ("Wien", "city", 1, 0.20000999999999997, "Wien, Österreich"),
        ("Wiener Neustadt", "city", 1, 0.6015857476396522, "Wiener Neustadt, Niederösterreich, Österreich"),
        ("Bezirk Wiener Neustadt", "county", 1, 0.4814312788337345, "Bezirk Wiener Neustadt, Österreich"),
        ("Vientiane", "city", 0, 0.20000999999999997, "Vientiane, Präfektur Vientiane, Laos"),
    ],
    "London": [
        ("Groß-London", "city", 1, 0.8920997258748663, "Groß-London, ENG, Vereinigtes Königreich"),
        ("City of London", "city", 1, 0.6623892775866359, "City of London, ENG, Vereinigtes Königreich"),
        ("London", "city", 1, 0.20000999999999997, "London, ENG, Vereinigtes Königreich"),
        ("Groß-London", "county", 1, 0.6801224146866163, "Groß-London, England, Vereinigtes Königreich"),
        ("London", "city", 1, 0.6114082963930206, "London, ON, Kanada"),
    ],
    "Lissabon": [
        ("Lissabon", "city", 1, 0.10672134203097579, "Lissabon, Kungsberg, Schweden"),
        ("Lissaro", "city", 0.675, 0.45797629568530157, "Lissaro, Mestrino, VEN, Italien"),
        ("Lissabon", "city", 1, 0.7635036148306796, "Lissabon, Portugal"),
    ],
    "Rom": [
        ("Veldhoven", "city", 0, 0.5069117659820378, "Veldhoven, NB, Niederlande"),
        ("Rom", "city", 1, 0.8563247902186547, "Rom, LAZ, Italien"),
        ("Roma Capitale", "county", 1, 0.5686129565623993, "Roma Capitale, Italien"),
    ],
    "New York": [
        ("New York", "city", 1, 0.22489365626900393, "New York, LN4 4YD, United Kingdom"),
        ("New Earswick", "city", 0, 0.4736755564168844, "New Earswick, York, ENG, United Kingdom"),
        ("New York", "city", 1, 0.8817923363604117, "New York, NY, United States of America"),
    ],
    "Milano/de": [
        ("Mailand", "city", 1, None, "Mailand, Italien"),
        ("Milano", "city", 1, None, "Milano, 24030 Berbenno BG, Italien"),
        ("Mailand", "county", 0, 0.5591950659226008, "Mailand, Lombardei, Italien"),
    ],
    "Lisboa/en": [
        ("Lisbon", "city", 0.75, 0.7635036148306796, "Lisbon, Portugal"),
        ("Liscia", "city", 0, 0.528013030029361, "Liscia, ABR, Italy"),
        ("Lisboa", "city", 1, 0.1333846471351186, "Lisboa, Cabeceiras do Piauí, PI, Brazil"),
    ],
}


@pytest.mark.parametrize("key, first", [
    ("Wien", "Wien, Österreich"),
    ("London", "London, ENG, Vereinigtes Königreich"),
    ("Lissabon", "Lissabon, Portugal"),
    ("Rom", "Rom, LAZ, Italien"),
    ("New York", "New York, NY, United States of America"),
    ("Milano/de", "Mailand, Italien"),
    ("Lisboa/en", "Lisbon, Portugal"),
])
def test_the_place_meant_comes_first(tmp_path, key, first):
    results = [{"name": n, "result_type": t, "rank": {"confidence": c, "importance": i}, "formatted": f}
               for n, t, c, i, f in REAL[key]]
    with proxy(tmp_path, body={"results": results}) as (base, _):
        body = get(base, {**GOOD, "text": key.split("/")[0]})[2]
    got = [r["formatted"] for r in json.loads(body)["results"]]
    assert got[0] == first and sorted(got) == sorted(r["formatted"] for r in results)


def place(name, confidence=1, importance=0.5, result_type="city"):
    return {"name": name, "result_type": result_type,
            "rank": {"confidence": confidence, "importance": importance}}


@pytest.mark.parametrize("results, expected", [
    # Ties keep Geoapify's order, and the sum counts to one decimal only.
    ([place("a", importance=0.51), place("b", importance=0.54), place("c", importance=0.46)],
     ["a", "b", "c"]),
    # The placeholder counts as 1 for a city only.
    ([place("street", importance=0.20001, result_type="street"), place("known", importance=0.9),
      place("capital", importance=0.20000999999999997)], ["capital", "known", "street"]),
    # Missing or broken fields count as 0.
    ([{"name": "none"}, {"name": "null", "rank": None, "result_type": None}, {"name": "text", "rank": "high"},
      place("strings", "1", "1"), place("bool", True, True), place("nan", float("nan"), float("nan")),
      place("inf", float("inf"), float("-inf")), place("huge", 10**400, 10**400), place("range", 2, -1),
      "junk", None, 7, place("good", 0.1, 0.1)],
     ["good", "none", "null", "text", "strings", "bool", "nan", "inf", "huge", "range", "junk", None, 7]),
])
def test_ranking_rules_and_none_dropped(tmp_path, results, expected):
    with proxy(tmp_path, body={"results": results}) as (base, _):
        status, _, body = get(base)
    assert status == 200
    assert [r["name"] if isinstance(r, dict) else r for r in json.loads(body)["results"]] == expected


def test_length_is_counted_in_utf16_units_like_the_field():
    ok = lambda text: geocode.parse(urllib.parse.urlencode({"text": text, "lat": 1, "lon": 2}))
    assert ok("\U0001F476" * 2)          # two emoji: 4 units, 2 code points
    assert ok("\U0001F476" * 100)        # 200 units
    assert ok("\U0001F476" * 101) is None
    assert ok("x" * 199 + "\U0001F476") is None


def test_language_is_optional():
    assert "lang" not in geocode.parse("text=abc&lat=1&lon=2")


@pytest.mark.parametrize("change", [
    {"text": "ab"}, {"text": "  ab  "}, {"text": "x" * 201}, {"text": ""},
    {"lang": "deu"}, {"lang": "D1"}, {"lang": ""},
    {"lat": "91"}, {"lat": "nan"}, {"lat": "x"}, {"lon": "181"}, {"lon": "inf"},
    {"apiKey": "mine"}, {"limit": "20"},
])
def test_anything_else_is_400_and_costs_nothing(tmp_path, change):
    with proxy(tmp_path) as (base, seen):
        assert get(base, {**GOOD, **change})[0] == 400
    assert seen == [] and count(tmp_path) == 0


def test_missing_repeated_parameters_and_other_paths(tmp_path):
    with proxy(tmp_path) as (base, seen):
        assert get(base, query="text=abc&lat=1")[0] == 400
        assert get(base, query="text=abc&text=def&lat=1&lon=2")[0] == 400
        assert get(base, path="/v1/geocode/search")[0] == 404
    assert seen == []


def test_stops_at_exactly_the_daily_limit_and_survives_a_restart(tmp_path):
    day = ["2027-01-02"]
    make = lambda: geocode.Budget(tmp_path / "count.json", per_second=10**6, today=lambda: day[0])
    budget = make()
    assert geocode.DAILY_LIMIT == 2500
    (tmp_path / "count.json").write_text(json.dumps({"day": day[0], "count": 2498}))
    assert [budget.take(), budget.take(), budget.take()] == [None, None, 503]
    assert count(tmp_path) == 2500
    assert make().take() == 503        # a restarted process reads the same file
    day[0] = "2027-01-03"              # a new UTC day starts over
    assert make().take() is None
    assert count(tmp_path) == 1
    day[0] = "2027-01-02"              # a clock gone backwards does not
    assert make().take() == 503


@pytest.mark.parametrize("content", [
    "", "garbage", "[]", "{}", '{"day": "2027-01-02"}', '{"day": "2027-01-02", "count": -1}',
    '{"day": "2027-01-02", "count": "3"}', '{"day": "2027-01-02", "count": true}',
    '{"day": 5, "count": 1}', '{"day": "soon", "count": 1}',
])
def test_a_garbage_count_file_refuses_and_is_left_alone(tmp_path, content):
    (tmp_path / "count.json").write_text(content)
    with proxy(tmp_path) as (base, seen):
        assert get(base)[0] == 503
    assert seen == [] and (tmp_path / "count.json").read_text() == content


def test_unreadable_unwritable_or_vanished_file_refuses(tmp_path):
    (tmp_path / "count.json").mkdir()                                  # cannot be read
    assert geocode.Budget(tmp_path / "count.json").take() == 503
    assert geocode.Budget(tmp_path / "no-such-dir" / "count.json").take() == 503
    budget = geocode.Budget(tmp_path / "other.json")
    (tmp_path / "other.tmp").mkdir()                                   # cannot be written
    assert budget.take() == 503
    (tmp_path / "other.json").unlink()                                 # gone while running
    assert budget.take() == 503


def test_parallel_requests_at_the_last_slot(tmp_path):
    budget = geocode.Budget(tmp_path / "count.json", limit=1, per_second=1000)
    slow_read = geocode.json.loads
    got, barrier = [], threading.Barrier(8)

    def run():
        barrier.wait()
        got.append(budget.take())

    geocode.json.loads = lambda s: (time.sleep(0.02), slow_read(s))[1]   # widen the race
    try:
        threads = [threading.Thread(target=run) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    finally:
        geocode.json.loads = slow_read
    assert got.count(None) == 1 and got.count(503) == 7


def test_at_most_four_a_second(tmp_path):
    now = [100.0]
    budget = geocode.Budget(tmp_path / "count.json", clock=lambda: now[0])
    assert [budget.take() for _ in range(5)] == [None] * 4 + [429]
    assert count(tmp_path) == 4
    now[0] += 1
    assert budget.take() is None


def test_without_a_key_503_and_nothing_asked_or_counted(tmp_path):
    with proxy(tmp_path, key="") as (base, seen):
        status, headers, _ = get(base)
    assert status == 503 and headers["Access-Control-Allow-Origin"] == "*"
    assert seen == [] and count(tmp_path) == 0


@pytest.mark.parametrize("fake, expected", [
    ({"status": 401, "body": {"message": f"bad key {KEY}"}}, 502),
    ({"status": 429}, 502),
    ({"status": 302, "headers": [("Location", "/elsewhere")]}, 502),
    ({"body": b"<html>"}, 502),
    ({"body": {"results": "no"}}, 502),
    ({"delay": 0.5}, 504),
])
def test_upstream_failures_are_counted_once_and_tell_nothing(tmp_path, capfd, fake, expected):
    with proxy(tmp_path, timeout=0.2, **fake) as (base, seen):
        status, _, body = get(base)
    assert status == expected and body == "{}"
    assert len(seen) == 1 and count(tmp_path) == 1   # no retry, no redirect
    out = "".join(capfd.readouterr())
    assert "Rathaus" not in out and KEY not in out


def test_deployment_wiring():
    caddy = (ROOT / "deploy" / "papamap.Caddyfile").read_text(encoding="utf-8")
    assert "\t@geocode {\n\t\tmethod GET\n\t\tpath /geocode\n\t}" in caddy
    assert f"reverse_proxy @geocode papamap-geocode:{geocode.PORT}" in caddy
    # An error line would otherwise keep the query string and the visitor's address.
    for field in ("uri", "headers", "remote_ip", "client_ip"):
        assert f"request>{field} delete" in caddy
    assert "/geocode.env" not in caddy
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "container_name: papamap-geocode" in compose
    ignored = (ROOT / ".gitignore").read_text().split()
    assert {"geocode.env", "/geocode-data/"} <= set(ignored)
