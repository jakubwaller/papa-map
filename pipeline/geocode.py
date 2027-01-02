"""The search field's way to Geoapify: GET /geocode, and a hard daily stop.

The browser never calls Geoapify. Its free plan (3,000 requests a day) has soft
limits, its terms allow overage charges and it has no cap to set, so the cap is
here, and so is the key (GEOAPIFY_KEY, geocode.env on the server): a key in a
public repo's frontend could be used by anyone.

Only the typed text, the rounded map centre and the language are passed on.
Nothing of the visitor's request is forwarded, and neither that text nor an
address is ever logged. Standard library only. Without a key every request is a
503, and the search field asks Photon instead (web/search.js).
"""

from __future__ import annotations

import http.client
import json
import os
import re
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.request
from collections import deque
from datetime import date, datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

UPSTREAM = "https://api.geoapify.com/v1/geocode/autocomplete"
USER_AGENT = "papamap.de geocode (+https://papamap.de)"
DAILY_LIMIT = 2500   # the free plan has 3,000
PER_SECOND = 4       # over all visitors
TIMEOUT_S = 2.5
PORT = 8013


def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def _log(line: str) -> None:
    print(f"geocode: {line}", file=sys.stderr, flush=True)


class Budget:
    """Upstream requests per UTC day, in a file, and per second, in memory.

    Fails closed: a file that cannot be read or written, or holds anything else,
    refuses. Only a file missing at start counts as zero.
    """

    def __init__(self, path, *, limit=DAILY_LIMIT, per_second=PER_SECOND,
                 today=_today, clock=time.monotonic):
        self.path, self.limit, self.per_second = Path(path), limit, per_second
        self.today, self.clock = today, clock
        self.recent: deque = deque()
        self.lock = threading.Lock()
        try:
            if not self.path.exists():
                self._write(today(), 0)
        except OSError as e:
            _log(f"count file not writable: {type(e).__name__}")

    def _write(self, day: str, count: int) -> None:
        tmp = self.path.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as f:
            json.dump({"day": day, "count": count}, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)

    def take(self) -> int | None:
        """Count one request before it is made. None to go ahead, else the status."""
        with self.lock:
            now = self.clock()
            while self.recent and now - self.recent[0] >= 1:
                self.recent.popleft()
            if len(self.recent) >= self.per_second:
                return 429
            try:
                state = json.loads(self.path.read_text(encoding="utf-8"))
                day, count = state["day"], state["count"]
                today = self.today()
                date.fromisoformat(day)
                # A day ahead of the clock is a clock gone wrong, not a new day.
                if type(count) is not int or count < 0 or day > today:
                    raise ValueError
                if day != today:
                    count = 0
                if count >= self.limit:
                    return 503   # used up: the field stays away longer than for a burst
                self._write(today, count + 1)
            except (OSError, ValueError, KeyError, TypeError) as e:
                _log(f"count file unusable, refusing: {type(e).__name__}")
                return 503
            self.recent.append(now)
            return None


def parse(query: str) -> dict | None:
    """The upstream parameters for our own query string, or None if it is not one."""
    pairs = parse_qsl(query, keep_blank_values=True)
    p = dict(pairs)
    if len(p) != len(pairs) or set(p) - {"text", "lang", "lat", "lon"}:
        return None
    try:
        lat, lon = float(p["lat"]), float(p["lon"])
    except (KeyError, ValueError):
        return None
    text, lang = p.get("text", "").strip(), p.get("lang")
    # UTF-16 units, as the field counts them: an emoji is two.
    units = len(text.encode("utf-16-le")) // 2
    if not (-90 <= lat <= 90 and -180 <= lon <= 180 and 3 <= units <= 200):
        return None
    if lang is not None and not re.fullmatch("[a-z]{2}", lang):
        return None
    return {"text": text, "format": "json", "limit": "5", **({"lang": lang} if lang else {}),
            # Rounded here too: whatever the caller sends, Geoapify gets ~10 km.
            "bias": f"proximity:{lon:.1f},{lat:.1f}"}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # A followed redirect would be a second request nobody counted.
    def redirect_request(self, *args):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def _plain(value) -> str:
    """A name without case, accents or surrounding spaces; "" if it is not text."""
    if not isinstance(value, str):
        return ""
    chars = unicodedata.normalize("NFKD", value).casefold()
    return "".join(c for c in chars if not unicodedata.combining(c)).strip()


def _rank(result, text: str) -> tuple:
    result = result if isinstance(result, dict) else {}
    rank = result.get("rank")
    rank = rank if isinstance(rank, dict) else {}
    confidence, importance = (v if type(v) in (int, float) else 0
                              for v in (rank.get("confidence"), rank.get("importance")))
    # Geoapify's placeholder for an unknown importance; the cities seen with it are capitals.
    if result.get("result_type") == "city" and abs(importance - 0.20001) <= 0.001:
        importance = 1
    return _plain(result.get("name")) == _plain(text), confidence, round(importance, 1)


def ask(params: dict, key: str, upstream: str, timeout: float) -> tuple[int, dict]:
    """One request, no retry. Only the result list comes back, never an error body."""
    url = f"{upstream}?{urlencode({**params, 'apiKey': key})}"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with _opener.open(req, timeout=timeout) as res:
            results = json.loads(res.read(1_000_000))["results"]
        if not isinstance(results, list):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException) as e:
        # The status or the exception's name only: a message could carry the URL.
        _log(f"upstream {e.code if isinstance(e, urllib.error.HTTPError) else type(e).__name__}")
        slow = isinstance(e, TimeoutError) or isinstance(getattr(e, "reason", None), TimeoutError)
        return (504 if slow else 502), {}
    # Geoapify's order can put a village above the city of that name; ties keep it.
    results.sort(key=lambda r: _rank(r, params["text"]), reverse=True)
    return 200, {"results": results}


def make_server(address, key: str, budget: Budget, *, upstream=UPSTREAM, timeout=TIMEOUT_S):
    class Handler(BaseHTTPRequestHandler):
        timeout = 10   # a client that never finishes its request

        def do_GET(self):
            url = urlsplit(self.path)
            params = parse(url.query)
            if url.path != "/geocode":
                status, body = 404, {}
            elif params is None:
                status, body = 400, {}
            elif not key:
                status, body = 503, {}
            elif refused := budget.take():
                status, body = refused, {}
            else:
                status, body = ask(params, key, upstream, timeout_s)
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            # The store apps call from their own origin.
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):   # the request line holds the typed text
            pass

    class Server(ThreadingHTTPServer):
        daemon_threads = True

        def handle_error(self, request, client_address):   # the default prints the address
            _log(f"request failed: {sys.exc_info()[0].__name__}")

    timeout_s = timeout
    return Server(address, Handler)


def main() -> None:
    key = os.environ.get("GEOAPIFY_KEY", "").strip()
    budget = Budget(os.environ.get("PAPAMAP_GEOCODE_STATE", "geocode-data/count.json"))
    _log(f"listening on :{PORT}, {'key set' if key else 'NO KEY, every request is a 503'}")
    make_server(("0.0.0.0", PORT), key, budget).serve_forever()


if __name__ == "__main__":
    main()
