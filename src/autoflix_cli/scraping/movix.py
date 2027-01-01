"""Movix: French movies and series served by a public Movix instance.

Movix (https://github.com/movixstream/MovixOpenSource) is an open-source
streaming platform. Each instance exposes its catalogs as JSON from the
Main API: FStream, Wiflix/Lynx, PurStream/Bravo, Cpasmal, Voirdrama,
FrenchStream and the community link list, all keyed by TMDB ids. There is no
DOM to scrape and no HTML to parse, so the format stays stable across
instances.

Instances rotate often (``movix.ninja`` today, another domain tomorrow).
Nothing is hardcoded: the landing page configured in ``source_portal.jsonc``
(``movix``) names the current official domain, then the API origin is read
from that site's front-end bundle. The official anchor is tried before the
clone domains the page mentions. The result is cached for the session, so a
rotation is fixed by updating the portal file (or ``movix-api``), not the code.

Only public catalog routes are used. ``?resolve=1`` (server-side m3u8
extraction) is VIP-gated upstream, so playback is resolved locally by
``scraping.player`` instead; several catalogs (PurStream) already answer with
direct m3u8 playlists. Catalogs that need a Turnstile proof (SwiftFlux,
MiamMiam) or a private database snapshot (Darkiworld) are not queried.
"""

from __future__ import annotations

import re
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed

from curl_cffi import requests as cffi_requests

from ..log import log
from . import metadata
from .config import PortalAttr
from .objects import SearchResult


def _http_get(url: str, **kwargs):
    """One browser-fingerprinted GET.

    A fresh request per call keeps the module thread-safe: the catalogs are
    queried in parallel and a shared ``Session`` is not.
    """
    return cffi_requests.get(
        url, impersonate="chrome", allow_redirects="safe", **kwargs
    )


# Landing page that lists the current official instance.
DEFAULT_PORTAL = "https://movix.ninja"

PORTAL_TIMEOUT = 10
API_TIMEOUT = 15
# Catalog answers are cached briefly: a season menu walks the same endpoints
# several times (episode list, then each source) and re-opening a title must
# not hammer the upstream API.
CACHE_TTL = 600
# Front-end bundles are ~400 KB each and the API origin only appears in a few
# of them, so discovery reads a bounded, parallel slice of the preloaded ones.
ASSET_LIMIT = 12
ASSET_WORKERS = 6
DISCOVERY_BUDGET = 12

# ``https://api.movix.ninja`` in a bundle, or a bare ``movix.ninja`` in the
# landing page text/schema.org answers.
_API_IN_BUNDLE = re.compile(r"https://api\.[a-z0-9.-]*movix[a-z0-9.-]+", re.I)
_MOVIX_HOST = re.compile(r"(?:[a-z0-9-]+\.)*movix\.[a-z]{2,12}", re.I)
_ASSET = re.compile(r"""(?:src|href)=["']([^"']*/assets/[^"']+\.js)["']""", re.I)
_NON_TLD = {"png", "svg", "jpg", "jpeg", "webp", "gif", "js", "css", "ico", "json"}

# Catalog keys returned by the different routes -> display labels.
_LANGUAGE_LABELS = {
    "vf": "VF",
    "vfq": "VF",
    "vff": "VF",
    "vostfr": "VOSTFR",
    "voeng": "VO",
    "vo": "VO",
    "default": "?",
}
_QUALITY = re.compile(r"(\d{3,4})\s*p", re.I)
_M3U8 = (".m3u8",)
_MP4 = (".mp4", ".webm", ".m4v", ".mov")
_MPD = (".mpd",)


def _stream_type(url: str) -> str:
    """Map a player URL to the project's stream vocabulary."""
    lowered = (url or "").lower()
    if any(token in lowered for token in _M3U8):
        return "M3U8"
    if any(token in lowered for token in _MPD):
        return "MPD"
    if any(token in lowered for token in _MP4):
        return "MP4"
    return "Player"


def _quality(value: str | None) -> str:
    """``"1080p"``-style label from a quality/label/name field, or ``Auto``."""
    match = _QUALITY.search(str(value or ""))
    return f"{match.group(1)}p" if match else "Auto"


def _language(value: str | None) -> str:
    """Normalize the many ``vf``/``VFQ``/``vostfr`` spellings."""
    key = str(value or "").strip().lower()
    return _LANGUAGE_LABELS.get(key, value.strip().upper() if value else "?")


class MovixClient:
    """Client for the public JSON catalogs of a Movix instance."""

    # ``movix`` is the landing page (or an instance itself); ``movix-api``
    # forces an API origin when discovery is not possible.
    portal = PortalAttr(lambda p: p.get("movix", DEFAULT_PORTAL))
    api_override = PortalAttr(lambda p: p.get("movix-api", ""))

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._discovery_lock = threading.Lock()
        self._api_base: str | None = None
        self._site: str | None = None
        self._cache: dict[tuple, tuple[float, object]] = {}

    # -- discovery ----------------------------------------------------
    def _reset(self) -> None:
        with self._lock:
            self._api_base = None
            self._site = None

    def _api_headers(self) -> dict:
        headers = {"Accept": "application/json"}
        if self._site:
            headers["Origin"] = self._site
            headers["Referer"] = f"{self._site}/"
        return headers

    def _resolve(self) -> tuple[str | None, str | None]:
        with self._lock:
            if self._api_base:
                return self._api_base, self._site

        # The catalogs are queried in parallel: only one thread may run the
        # discovery, the others wait for its result instead of scanning the
        # same bundles again.
        with self._discovery_lock:
            with self._lock:
                if self._api_base:
                    return self._api_base, self._site

            override = str(self.api_override or "").strip().rstrip("/")
            if override:
                with self._lock:
                    self._api_base = override
                    # The site origin is only used for Origin/Referer: fall
                    # back to the API host when the portal is bypassed.
                    self._site = self._site or override
                return self._api_base, self._site

            portal = str(self.portal or DEFAULT_PORTAL).rstrip("/")
            for origin in self._candidates(portal):
                api = self._api_from_origin(origin)
                if not api:
                    continue
                with self._lock:
                    self._api_base, self._site = api, origin
                log.debug("Movix: API %s discovered from %s", api, origin)
                return api, origin

            log.warning("Movix: no working API found from portal %s", portal)
            return None, None

    @staticmethod
    def _candidates(portal: str) -> list[str]:
        """Instances to try: the portal itself, its explicit links, then text."""
        origins: list[str] = []

        def add(origin: str) -> None:
            origin = origin.rstrip("/")
            if origin and origin not in origins:
                origins.append(origin)

        add(portal)
        try:
            page = _http_get(portal + "/", timeout=PORTAL_TIMEOUT)
            html = page.text if page.status_code == 200 else ""
        except Exception as exc:  # noqa: BLE001 - a dead portal is just a miss
            log.debug("Movix: portal %s unreachable: %s", portal, exc)
            html = ""

        # Explicit links first (the landing page anchors the official domain),
        # then every ``movix.<tld>`` seen in the text/schema.org answers.
        for match in re.finditer(r"""href=["'](https?://[^"']+)["']""", html, re.I):
            host = urllib.parse.urlsplit(match.group(1)).hostname or ""
            if MovixClient._is_movix_host(host):
                add(f"https://{host}")
        for host in _MOVIX_HOST.findall(html):
            if MovixClient._is_movix_host(host):
                add(f"https://{host}")
        return origins[:6]

    @staticmethod
    def _is_movix_host(host: str) -> bool:
        labels = (host or "").lower().strip(".").split(".")
        if len(labels) < 2 or labels[-2] != "movix":
            return False
        return labels[-1].isalpha() and labels[-1] not in _NON_TLD

    @staticmethod
    def _api_from_origin(origin: str) -> str | None:
        """Read the API origin from a Movix front-end bundle, or same-origin."""
        html = ""
        try:
            response = _http_get(origin + "/", timeout=PORTAL_TIMEOUT)
            if response.status_code == 200:
                html = response.text
        except Exception as exc:  # noqa: BLE001
            log.debug("Movix: %s unreachable: %s", origin, exc)
            return None

        assets = []
        for match in _ASSET.finditer(html):
            url = match.group(1)
            if url.startswith("//"):
                url = "https:" + url
            elif url.startswith("/"):
                url = origin + url
            if url not in assets:
                assets.append(url)

        deadline = time.monotonic() + DISCOVERY_BUDGET
        if assets:
            # The API origin is in the bundle of every catalog page; reading a
            # handful of preloaded chunks is enough and stops at the first hit.
            with ThreadPoolExecutor(max_workers=ASSET_WORKERS) as pool:
                futures = {
                    pool.submit(MovixClient._scan_bundle, url)
                    for url in assets[:ASSET_LIMIT]
                }
                for future in as_completed(futures):
                    found = future.result()
                    if found:
                        # Do not wait for the chunks still queued: the API
                        # origin is the same in every one of them.
                        for pending in futures:
                            pending.cancel()
                        return found
                    if time.monotonic() >= deadline:
                        break

        # Some instances serve the Main API from the same origin as the site.
        same_origin = f"{origin}/api/tmdb/movie/603"
        try:
            payload = _http_get(
                same_origin,
                timeout=PORTAL_TIMEOUT,
                headers={"Accept": "application/json"},
            ).json()
            if isinstance(payload, dict) and payload.get("tmdb_details"):
                return origin
        except Exception:  # noqa: BLE001 - not a JSON API, expected
            return None
        return None

    @staticmethod
    def _scan_bundle(url: str) -> str | None:
        try:
            response = _http_get(url, timeout=PORTAL_TIMEOUT)
            if response.status_code != 200:
                return None
            match = _API_IN_BUNDLE.search(response.text)
            return match.group(0).rstrip("/") if match else None
        except Exception:  # noqa: BLE001 - one broken chunk must not stop
            return None

    # -- HTTP ---------------------------------------------------------
    def _get(self, path: str, params: dict | None = None, timeout: int = API_TIMEOUT):
        """GET a catalog payload, rediscovering the instance after a move."""
        key = (path, tuple(sorted((params or {}).items())))
        cached = self._cache.get(key)
        if cached and time.monotonic() - cached[0] < CACHE_TTL:
            return cached[1]

        for attempt in (0, 1):
            base, _ = self._resolve()
            if not base:
                return None
            try:
                response = _http_get(
                    base + path,
                    params=params or {},
                    headers=self._api_headers(),
                    timeout=timeout,
                )
                if response.status_code == 200:
                    payload = response.json()
                    self._cache[key] = (time.monotonic(), payload)
                    return payload
                if response.status_code in (403, 502, 503) and attempt == 0:
                    # The instance moved (or is being redeployed): rediscover
                    # once before giving up on this catalog.
                    log.debug(
                        "Movix: %s answered %s, rediscovering",
                        path,
                        response.status_code,
                    )
                    self._reset()
                    continue
                return None
            except Exception as exc:  # noqa: BLE001 - network issues are expected
                if attempt == 0:
                    log.debug("Movix: %s failed (%s), rediscovering", path, exc)
                    self._reset()
                    continue
                log.debug("Movix: %s failed: %s", path, exc)
                return None
        return None

    # -- stream normalization ----------------------------------------
    @staticmethod
    def _entry(source, url, quality="Auto", language="?", server=None, kind=None):
        if not isinstance(url, str) or not url.startswith("http"):
            return None
        label = f"Movix · {source}"
        if server:
            label += f" · {server}"
        kind = kind or _stream_type(url)
        headers = {}
        if kind in ("M3U8", "MPD", "MP4"):
            # Direct playlists are often behind a host-level rule that wants a
            # Referer from the stream's own origin (the local proxy replays it
            # with a browser fingerprint, so this is the missing piece).
            parts = urllib.parse.urlsplit(url)
            if parts.scheme and parts.hostname:
                headers["Referer"] = f"{parts.scheme}://{parts.hostname}/"
        return {
            "source": label,
            "quality": _quality(quality),
            "url": url,
            "type": kind,
            "headers": headers,
            "language": _language(language),
        }

    def _from_players(self, source, languages: dict, episode=None):
        """Parse a ``{lang: [players]}`` block shared by most catalogs.

        FrenchStream wraps the list one level deeper (``{vf: {players: [...]}}``),
        so both shapes are accepted.
        """
        entries = []
        for lang_key, players in (languages or {}).items():
            if isinstance(players, dict):
                players = players.get("players") or []
            if not isinstance(players, list):
                continue
            for player in players:
                if not isinstance(player, dict):
                    continue
                if episode is not None and player.get("episode") not in (
                    None,
                    episode,
                    str(episode),
                ):
                    continue
                server = (
                    player.get("name")
                    or player.get("server")
                    or player.get("player")
                    or player.get("label")
                )
                entry = self._entry(
                    source,
                    player.get("url") or player.get("link"),
                    player.get("quality") or player.get("label") or server,
                    lang_key,
                    server,
                )
                if entry:
                    entries.append(entry)
        return entries

    # -- catalogs -----------------------------------------------------
    def _fstream_movie(self, tmdb_id):
        payload = self._get(f"/api/fstream/movie/{int(tmdb_id)}")
        if not isinstance(payload, dict):
            return []
        return self._from_players("FStream", payload.get("players"))

    def _fstream_tv(self, tmdb_id, season, episode):
        payload = self._get(f"/api/fstream/tv/{int(tmdb_id)}/season/{int(season)}")
        if not isinstance(payload, dict):
            return []
        node = (payload.get("episodes") or {}).get(str(episode)) or {}
        return self._from_players("FStream", node.get("languages"), episode=episode)

    def _wiflix_movie(self, tmdb_id):
        payload = self._get(f"/api/wiflix/movie/{int(tmdb_id)}")
        if not isinstance(payload, dict):
            return []
        return self._from_players("Lynx", payload.get("players"))

    def _wiflix_tv(self, tmdb_id, season, episode):
        payload = self._get(f"/api/wiflix/tv/{int(tmdb_id)}/{int(season)}")
        if not isinstance(payload, dict):
            return []
        node = (payload.get("episodes") or {}).get(str(episode)) or {}
        return self._from_players("Lynx", node, episode=episode)

    def _purstream(self, tmdb_id, is_movie, season, episode):
        if is_movie:
            payload = self._get(f"/api/purstream/movie/{int(tmdb_id)}/stream")
        else:
            payload = self._get(
                f"/api/purstream/tv/{int(tmdb_id)}/stream",
                {"season": season, "episode": episode},
            )
        if not isinstance(payload, dict):
            return []
        entries = []
        for source in payload.get("sources") or []:
            if not isinstance(source, dict):
                continue
            name = str(source.get("name") or "")
            server = name.split("|")[0].strip() or None
            language = next(
                (
                    token
                    for token in ("MULTI", "VOSTFR", "VF", "VO")
                    if token in name.upper()
                ),
                "?",
            )
            entry = self._entry(
                "Bravo",
                source.get("url"),
                name,
                language,
                server,
                kind=(source.get("format") or "").upper() or None,
            )
            if entry:
                entry["quality"] = _quality(name)
                entries.append(entry)
        return entries

    def _cpasmal(self, tmdb_id, is_movie, season, episode):
        if is_movie:
            payload = self._get(f"/api/cpasmal/movie/{int(tmdb_id)}")
        else:
            payload = self._get(
                f"/api/cpasmal/tv/{int(tmdb_id)}/{int(season)}/{int(episode)}"
            )
        if not isinstance(payload, dict):
            return []
        entries = []
        for lang_key, links in (payload.get("links") or {}).items():
            if not isinstance(links, list):
                continue
            for link in links:
                if not isinstance(link, dict):
                    continue
                entry = self._entry(
                    "Cpasmal",
                    link.get("url") or link.get("link"),
                    "Auto",
                    lang_key,
                    link.get("server") or link.get("name"),
                )
                if entry:
                    entries.append(entry)
        return entries

    def _voirdrama(self, tmdb_id, season, episode):
        payload = self._get(
            f"/api/drama/tv/{int(tmdb_id)}", {"season": season, "episode": episode}
        )
        if not isinstance(payload, dict):
            return []
        entries = []
        for link in payload.get("data") or []:
            if not isinstance(link, dict):
                continue
            entry = self._entry(
                "Voirdrama",
                link.get("link") or link.get("url"),
                "Auto",
                "?",
                link.get("name"),
            )
            if entry:
                entries.append(entry)
        return entries

    def _frenchstream_movie(self, imdb_id):
        payload = self._get(f"/api/imdb/movie/{imdb_id}")
        if not isinstance(payload, dict):
            return []
        entries = []
        for player in payload.get("player_links") or []:
            if not isinstance(player, dict):
                continue
            entry = self._entry(
                "FrenchStream",
                player.get("link"),
                "HD" if player.get("is_hd") else "Auto",
                "?",
                player.get("player"),
            )
            if entry:
                entries.append(entry)
        return entries

    def _frenchstream_tv(self, imdb_id, season, episode):
        payload = self._get(f"/api/imdb/tv/{imdb_id}")
        if not isinstance(payload, dict):
            return []
        entries = []
        for series in payload.get("series") or []:
            if not isinstance(series, dict):
                continue
            for season_node in series.get("seasons") or []:
                if not isinstance(season_node, dict):
                    continue
                if str(season_node.get("number")) != str(season):
                    continue
                for episode_node in season_node.get("episodes") or []:
                    if not isinstance(episode_node, dict):
                        continue
                    if str(episode_node.get("number")) != str(episode):
                        continue
                    entries.extend(
                        self._from_players(
                            "FrenchStream",
                            episode_node.get("versions"),
                            episode=episode,
                        )
                    )
        return entries

    def _links_movie(self, tmdb_id):
        payload = self._get(f"/api/links/movie/{int(tmdb_id)}")
        if not isinstance(payload, dict):
            return []
        data = payload.get("data") or {}
        return self._community_entries(data.get("links"))

    def _links_tv(self, tmdb_id, season, episode):
        payload = self._get(f"/api/links/tv/{int(tmdb_id)}")
        if not isinstance(payload, dict):
            return []
        entries = []
        for row in payload.get("data") or []:
            if not isinstance(row, dict):
                continue
            if str(row.get("season_number")) != str(season):
                continue
            if str(row.get("episode_number")) != str(episode):
                continue
            entries.extend(self._community_entries(row.get("links")))
        return entries

    def _community_entries(self, links):
        """Community-submitted links: either a bare URL or ``{"url": ...}``."""
        entries = []
        for link in links or []:
            url = link if isinstance(link, str) else (link or {}).get("url")
            entry = self._entry("Community", url, "Auto", "?")
            if entry:
                entries.append(entry)
        return entries

    # -- public API ---------------------------------------------------
    def streams(
        self,
        tmdb_id,
        is_movie=True,
        season=None,
        episode=None,
        imdb_id=None,
    ) -> list[dict]:
        """Every stream found for one movie/episode, direct links first.

        Catalogs answer independently and slowly in different orders, so they
        are requested in parallel and merged by priority instead of waiting for
        the whole set. A failing catalog only removes its own sources.
        """
        if not tmdb_id:
            return []

        jobs = []
        if is_movie:
            jobs = [
                (0, lambda: self._purstream(tmdb_id, True, None, None)),
                (1, lambda: self._fstream_movie(tmdb_id)),
                (2, lambda: self._wiflix_movie(tmdb_id)),
                (3, lambda: self._cpasmal(tmdb_id, True, None, None)),
                (4, lambda: self._links_movie(tmdb_id)),
            ]
            if imdb_id:
                jobs.append((5, lambda: self._frenchstream_movie(imdb_id)))
        elif season and episode:
            jobs = [
                (0, lambda: self._purstream(tmdb_id, False, season, episode)),
                (1, lambda: self._fstream_tv(tmdb_id, season, episode)),
                (2, lambda: self._wiflix_tv(tmdb_id, season, episode)),
                (3, lambda: self._cpasmal(tmdb_id, False, season, episode)),
                (4, lambda: self._voirdrama(tmdb_id, season, episode)),
                (5, lambda: self._links_tv(tmdb_id, season, episode)),
            ]
            if imdb_id:
                jobs.append(
                    (6, lambda: self._frenchstream_tv(imdb_id, season, episode))
                )

        if not jobs:
            return []

        found: list[tuple[int, dict]] = []
        with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
            futures = {pool.submit(fn): priority for priority, fn in jobs}
            for future in as_completed(futures):
                try:
                    entries = future.result() or []
                except Exception as exc:  # noqa: BLE001 - one catalog, one miss
                    log.debug("Movix: catalog failed: %s", exc)
                    continue
                priority = futures[future]
                found.extend((priority, entry) for entry in entries)

        found.sort(key=lambda item: item[0])
        seen = set()
        streams = []
        for _, entry in found:
            url = entry.get("url")
            if not url or url in seen:
                continue
            seen.add(url)
            streams.append(entry)
        return streams


movix = MovixClient()


def get_website_url() -> str:
    """Site origin currently serving Movix, or the configured portal."""
    _, site = movix._resolve()
    return site or str(movix.portal or DEFAULT_PORTAL)


def search(query: str) -> list[SearchResult]:
    """TMDB title search exposed to the global search.

    Movix is keyed by TMDB ids for both media types, so one query is run per
    type and the two candidate lists are merged. The TMDB id and the media
    type travel in the result ``url`` (``movix:<id>:movie|tv``) until the
    user picks it, which avoids another search in ``open_result``.
    """
    results: list[SearchResult] = []
    seen: set[tuple[str, bool]] = set()
    for is_movie in (True, False):
        kind = "movie" if is_movie else "tv"
        candidates = metadata.search_titles(query, is_movie)
        if not candidates:
            # The keyless TMDB proxy is down: keep search usable through
            # Cinemeta. The TMDB id is resolved lazily when the user opens
            # the result, instead of resolving every candidate here.
            candidates = metadata.cinemeta_candidates(query, is_movie)
        for candidate in candidates:
            tmdb_id = candidate.get("tmdb_id")
            imdb_id = candidate.get("imdb_id")
            key = str(tmdb_id or imdb_id or "")
            if not key or (key, is_movie) in seen:
                continue
            seen.add((key, is_movie))
            title = candidate.get("title") or query
            year = candidate.get("year")
            if year:
                title = f"{title} ({year})"
            results.append(
                SearchResult(
                    title=title,
                    url=f"movix:{tmdb_id or imdb_id}:{kind}",
                    img="",
                    genres=[],
                    id=f"{tmdb_id or imdb_id}:{kind}",
                )
            )
    return results


def season_map(
    tmdb_id: int, imdb_id: str | None = None
) -> dict[int, list[tuple[int, str]]]:
    """Season/episode list from TMDB, with a Cinemeta fallback.

    Movix catalogs are keyed by TMDB, so those numbers are authoritative. Only
    when the TMDB proxy is unreachable does the caller fall back to the
    Cinemeta episode list (IMDB numbering), which keeps series usable in a
    degraded mode.
    """
    result = _tmdb_season_map(tmdb_id)
    if not result and imdb_id:
        result = _cinemeta_season_map(imdb_id)
    return result


def _tmdb_season_map(tmdb_id: int) -> dict[int, list[tuple[int, str]]]:
    result: dict[int, list[tuple[int, str]]] = {}
    if not tmdb_id:
        return result
    for season in metadata.tmdb_seasons(tmdb_id):
        if season <= 0:
            continue
        episodes = metadata.tmdb_season_episodes(tmdb_id, season)
        result[season] = [
            (episode["episode"], episode.get("name") or f"Episode {episode['episode']}")
            for episode in episodes
            if episode.get("episode")
        ]
    return result


def _cinemeta_season_map(imdb_id: str) -> dict[int, list[tuple[int, str]]]:
    result: dict[int, list[tuple[int, str]]] = {}
    for video in metadata.cinemeta_meta(imdb_id, is_movie=False).get("videos") or []:
        if not isinstance(video, dict):
            continue
        try:
            season = int(video.get("season"))
            episode = int(video.get("episode"))
        except (TypeError, ValueError):
            continue
        if season <= 0 or episode <= 0:
            continue
        name = video.get("name") or f"Episode {episode}"
        result.setdefault(season, []).append((episode, name))
    for episodes in result.values():
        episodes.sort(key=lambda item: item[0])
    return result
