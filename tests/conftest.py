import json
import sys
from pathlib import Path

import pytest

# Make `import pipeline` work no matter how pytest is invoked (beer-map does
# this via pyproject pythonpath; that file isn't owned by the pipeline agent).
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

FIXTURES = Path(__file__).resolve().parent / "fixtures"


@pytest.fixture
def load_fixture():
    def _load(name: str):
        return json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    return _load


@pytest.fixture(autouse=True)
def _fresh_breaker():
    """osm.py's circuit breaker is module state; one test's failures must
    not rest a host for the next."""
    from pipeline import osm
    osm.reset_breaker()
    yield
    osm.reset_breaker()


@pytest.fixture(autouse=True)
def _no_pacing(monkeypatch):
    """The 20 s between two queries to one host, and the wait after a 429,
    would really be slept by any test that asks a host twice. test_osm.py's
    pacing tests put the real values back under a fake clock."""
    from pipeline import osm
    monkeypatch.setattr(osm, "OVERPASS_MIN_INTERVAL_S", 0)
    monkeypatch.setattr(osm, "OVERPASS_RATE_LIMIT_WAIT_S", 0)


@pytest.fixture(autouse=True)
def _isolated_toilet_counts(tmp_path, monkeypatch):
    """The toilets-count cache is state under web/data/; every run_pipeline
    call in the suite must read and write its own temp copy, never the
    checkout's. run_pipeline resolves the default at call time for this."""
    from pipeline import run
    monkeypatch.setattr(run, "TOILETS_COUNTS_PATH",
                        str(tmp_path / "toilets_counts.json"))


@pytest.fixture(autouse=True)
def _isolated_areas_bbox(tmp_path, monkeypatch):
    """web-data/private/areas-bbox.json (pipeline.delta's country-coverage
    filter) is state under the checkout the same way the toilets-count cache
    is — every run_pipeline call in the suite defaults to a temp copy unless
    a test passes its own areas_bbox_path. run.py resolves the default at
    call time from pipeline.delta.AREAS_BBOX_PATH."""
    from pipeline import delta
    monkeypatch.setattr(delta, "AREAS_BBOX_PATH", str(tmp_path / "areas-bbox.json"))


@pytest.fixture(autouse=True)
def _isolated_sweep_cache(tmp_path, monkeypatch):
    """Every area's last good answer (pipeline/sweep_cache.py) is written by
    every successful sweep; the suite keeps it in a temp directory, which
    starts empty, so no test falls back on another's answers."""
    from pipeline import run
    monkeypatch.setattr(run, "SWEEP_CACHE_DIR", str(tmp_path / "sweeps"))


@pytest.fixture(autouse=True)
def _isolated_web_output(tmp_path, monkeypatch):
    """Everything else run_pipeline writes by default — the two GeoJSON files,
    stats.json, areas.json, history.json and the pages directory — lives under
    the checkout's web/ as well. Until 2026-10-05 a test that left any of them
    at its default wrote fixture output over the real web/data/areas.json and
    play_places.geojson and every page under web/wickeltische/ (a browser check
    against that web/ then found three play places). run_pipeline resolves each
    default at call time, like the two above, so one temp directory covers them
    all; every writer goes through export.py's atomic write, which creates the
    parent directory itself."""
    from pipeline import run
    out = tmp_path / "web"
    for name, filename in (("GEOJSON_PATH", "changing_tables.geojson"),
                           ("PLAY_GEOJSON_PATH", "play_places.geojson"),
                           ("HIGHCHAIR_GEOJSON_PATH", "highchair_places.geojson"),
                           ("STATS_PATH", "stats.json"),
                           ("AREAS_PATH", "areas.json"),
                           ("HISTORY_PATH", "history.json")):
        monkeypatch.setattr(run, name, str(out / filename))
    monkeypatch.setattr(run, "PAGES_DIR", str(out / "wickeltische"))
    # The delta follower's high-chair base too: the tests pass the other two.
    from pipeline import delta
    monkeypatch.setattr(delta, "HIGHCHAIR_GEOJSON_PATH", str(out / "highchair_places.geojson"))
