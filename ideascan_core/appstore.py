"""Public iTunes Search API client: polite (spaced, cached) and injectable.

Search results already carry price, ratings, release date and description, so no
second lookup is needed. The API is limited to about 20 calls a minute; calls
are spaced by `[scan] min_interval_s` and every response is cached on disk.
In-app purchases and subscriptions are NOT visible through this API.
"""
import hashlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SEARCH_URL = "https://itunes.apple.com/search"
USER_AGENT = "ideascan/0.1 (personal market research)"
ENTITY = {"ios": "software", "ipad": "iPadSoftware", "mac": "macSoftware"}


class ScanError(Exception):
    """A live call failed (rate limit, network). The scan keeps what it has."""


def normalize(raw: dict) -> dict | None:
    """One search result as the small dict the scorer reads. None if not an app."""
    if not isinstance(raw, dict) or raw.get("trackId") is None:
        return None
    if raw.get("wrapperType") not in (None, "software") and raw.get("kind") not in ("software", "mac-software"):
        return None

    def num(key, default=0.0):
        try:
            return float(raw.get(key))
        except (TypeError, ValueError):
            return default

    return {
        "id": raw["trackId"],
        "name": str(raw.get("trackName", "")),
        "seller": str(raw.get("sellerName", "")),
        "genre": str(raw.get("primaryGenreName", "")),
        "price": num("price"),
        "rating": num("averageUserRating"),
        "ratings": int(num("userRatingCount")),
        "released": str(raw.get("releaseDate", ""))[:10],
        "updated": str(raw.get("currentVersionReleaseDate", ""))[:10],
        "url": str(raw.get("trackViewUrl", "")),
        "description": str(raw.get("description", ""))[:600],
    }


class Client:
    def __init__(self, cfg: dict, *, fetch=None, sleep=time.sleep, clock=time.monotonic,
                 refresh: bool = False, cache_dir=None):
        s = cfg["scan"]
        self.min_interval = float(s.get("min_interval_s", 3.2))
        self.ttl = float(s.get("cache_ttl_hours", 24)) * 3600
        self.cache_dir = Path(str(cache_dir or s.get("cache_dir", "~/.cache/ideascan"))).expanduser()
        self.fetch = fetch or self._fetch_live
        self.sleep, self.clock, self.refresh = sleep, clock, refresh
        self._last = None
        self.live_calls = 0
        self.cache_hits = 0

    @staticmethod
    def _fetch_live(url: str) -> dict:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code in (403, 429):
                raise ScanError(f"rate limited by Apple (HTTP {e.code}); cached results are kept, retry in a minute")
            raise ScanError(f"HTTP {e.code} from the App Store search API")
        except (urllib.error.URLError, OSError) as e:
            raise ScanError(f"cannot reach the App Store search API: {e}")
        except ValueError as e:
            raise ScanError(f"unreadable response from the App Store search API: {e}")

    def _cache_path(self, url: str) -> Path:
        return self.cache_dir / (hashlib.sha1(url.encode()).hexdigest() + ".json")

    def _cached(self, url: str):
        if self.refresh:
            return None
        p = self._cache_path(url)
        try:
            if time.time() - p.stat().st_mtime > self.ttl:
                return None
            return json.loads(p.read_text())
        except (OSError, ValueError):
            return None

    def _store(self, url: str, data: dict) -> None:
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            tmp = self._cache_path(url).with_suffix(".tmp")
            tmp.write_text(json.dumps(data))
            tmp.replace(self._cache_path(url))
        except OSError:
            pass  # a cache that cannot be written is only a slower run

    def _get(self, url: str) -> dict:
        data = self._cached(url)
        if data is not None:
            self.cache_hits += 1
            return data
        if self._last is not None:
            wait = self.min_interval - (self.clock() - self._last)
            if wait > 0:
                self.sleep(wait)
        try:
            data = self.fetch(url)
        finally:
            self._last = self.clock()
        self.live_calls += 1
        self._store(url, data)
        return data

    def search(self, term: str, country: str, platform: str, limit: int) -> list[dict]:
        q = urllib.parse.urlencode({"term": term, "country": country, "media": "software",
                                    "entity": ENTITY.get(platform, "software"), "limit": limit})
        data = self._get(f"{SEARCH_URL}?{q}")
        results = data.get("results") if isinstance(data, dict) else None
        if not isinstance(results, list):
            raise ScanError("search response had no results list")
        return [a for a in (normalize(r) for r in results) if a]


def parse_platforms(spec) -> list[str]:
    """'ios', 'ios,mac' or ['ios', 'mac'] -> ['ios', 'mac']. Raises ValueError on an unknown store."""
    items = spec if isinstance(spec, (list, tuple)) else str(spec).split(",")
    out = []
    for p in (str(i).strip().lower() for i in items):
        if not p:
            continue
        if p not in ENTITY:
            raise ValueError(f"unknown platform '{p}' (choose from {', '.join(ENTITY)})")
        if p not in out:
            out.append(p)
    if not out:
        raise ValueError("no platform given")
    return out


def _saved_results(saved: dict | None, country: str) -> dict:
    """{(platform, term): [apps]} for every search a saved scan completed in this country."""
    if not saved or saved.get("country") != country:
        return {}
    default_plat = str(saved.get("platform") or "ios").split("+")[0]
    out = {}
    for q in saved.get("queries", []):
        if q.get("error") is None:
            out[(q.get("platform") or default_plat, q["term"])] = []
    for a in saved.get("apps", []):
        for plat in a.get("platforms") or [default_plat]:
            for term in a.get("found_by", []):
                if (plat, term) in out:
                    out[(plat, term)].append({k: v for k, v in a.items() if k not in ("found_by", "platforms", "hits")})
    return out


def run_scan(card: dict, cfg: dict, client: Client, as_of, *, platform=None, country=None,
             progress=None, reuse: dict | None = None) -> dict:
    """Search each card keyword in each store; merge and dedupe. Stops early if rate limited.

    `platform` is one store or several ('ios,mac'). An app found in more than one
    store (a universal purchase shares its trackId) is kept once, tagged with each.
    """
    s = cfg["scan"]
    platforms = parse_platforms(platform or s.get("platform", "ios"))
    country = country or s.get("country", "us")
    apps: dict = {}
    queries = []
    terms = card["keywords"][: s["max_terms"]]
    jobs = [(p, t) for p in platforms for t in terms]
    tag = len(platforms) > 1
    saved = _saved_results(reuse, country)
    stopped = False
    for n, (plat, term) in enumerate(jobs, 1):
        if stopped:
            break
        if (plat, term) in saved:
            found = saved[(plat, term)]
            queries.append({"term": term, "platform": plat, "count": len(found), "error": None, "reused": True})
            for a in found:
                app = apps.setdefault(a["id"], {**a, "found_by": [], "platforms": []})
                if term not in app["found_by"]:
                    app["found_by"].append(term)
                if plat not in app["platforms"]:
                    app["platforms"].append(plat)
            continue
        if progress:
            progress(f"  [{n}/{len(jobs)}] {plat + ' ' if tag else ''}\"{term}\"…")
        if client is None:
            raise ScanError("internal: a live search was needed but no client was given")
        try:
            found = client.search(term, country, plat, s["results_per_term"])
        except ScanError as e:
            if progress:
                progress(f"        failed: {e}")
            queries.append({"term": term, "platform": plat, "count": 0, "error": str(e)})
            stopped = "rate limited" in str(e)  # the rest would fail the same way
            continue
        if progress:
            progress(f"        {len(found)} apps")
        queries.append({"term": term, "platform": plat, "count": len(found), "error": None})
        for a in found:
            app = apps.setdefault(a["id"], {**a, "found_by": [], "platforms": []})
            if term not in app["found_by"]:
                app["found_by"].append(term)
            if plat not in app["platforms"]:
                app["platforms"].append(plat)
    reused = sum(1 for q in queries if q.get("reused"))
    if progress and reused:
        progress(f"  {reused} of {len(jobs)} searches reused from the saved scan"
                 + ("" if reused == len(jobs) else "; the rest searched live"))
    return {"as_of": as_of.isoformat(), "country": country, "platform": "+".join(platforms),
            "platforms": platforms, "queries": queries, "apps": list(apps.values()),
            "complete": all(q["error"] is None for q in queries) and len(queries) == len(jobs)}
