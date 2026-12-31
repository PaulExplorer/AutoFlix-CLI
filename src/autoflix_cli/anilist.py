import html
import math
import re
import time
from typing import Any, Dict, List, Optional

from curl_cffi import requests

from .log import log

# AniList documents 90 requests/minute (temporarily lowered to 30, as
# observed live in the X-RateLimit-Limit header); a 429 answers with a
# ~1 minute timeout. Note that each GraphQL *alias* consumes one unit of
# budget (verified live: a two-alias query decrements the remaining count
# by two), so batching saves HTTP round trips, not quota. The
# recommendations section costs at most 10 units uncached in standard
# mode (5 list aliases + up to 5 seed aliases), 15 in deep mode (lists
# usually cached, so 10), and zero while the caches are fresh.
RECOMMENDATIONS_CACHE_TTL = 600
MAX_SEED_ANIME = 5
DEEP_MAX_SEED_ANIME = 10
FALLBACK_SEED_ANIME = 3
# AniList caps recommendations perPage at 25, and that costs the same one
# budget unit per alias as 10, so always ask for the full page.
RECOMMENDATIONS_PER_SEED = 25
MAX_RECOMMENDATIONS = 20
# Reciprocal-rank-fusion constant: contribution of a recommendation ranked
# r for a seed is weight / (RRF_K + r). Convergence (several seeds
# suggesting the same title) is rewarded on top of that.
RRF_K = 10
CONVERGENCE_BONUS = 0.25
GENRE_PENALTY = 0.7
RELATED_PENALTY = 0.5
MAX_PER_PRIMARY_SOURCE = 5

_REC_MEDIA_FIELDS = """
    id
    type
    title {
        romaji
        english
        native
    }
    coverImage {
        medium
        large
    }
    format
    episodes
    seasonYear
    status
    averageScore
    genres
"""


class AniListRateLimitError(Exception):
    """Raised by the batched recommendation calls when AniList says 429.

    Carries ``retry_after`` (seconds, from the ``Retry-After`` header) so
    the UI can tell the user when to come back instead of hammering the
    API with retries. Existing callers keep the historical behaviour
    (``_query`` returns ``None``) unless they opt in.
    """

    def __init__(self, retry_after: int = 60):
        super().__init__(f"AniList rate limit reached, retry in {retry_after}s")
        self.retry_after = max(1, int(retry_after))


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _entry_title(entry: Dict[str, Any]) -> Optional[str]:
    media = entry.get("media") or {}
    title = media.get("title") or {}
    return title.get("english") or title.get("romaji")


def _franchise_key(title: Optional[str]) -> str:
    """Normalise a title so several seasons of one show share a seed slot."""
    if not title:
        return ""
    key = title.lower().strip()
    key = re.sub(r"\s+\d+(?:st|nd|rd|th)\s+season\b.*$", "", key)
    key = re.sub(r"\s+(?:season|saison|part|cour)\s*\d*.*$", "", key)
    key = re.sub(r"\s+(?:iv|iii|ii|i)$", "", key)
    key = re.sub(r"[^0-9a-z]+", " ", key)
    return re.sub(r"\s+", " ", key).strip()


def _clean_description(text: Optional[str]) -> Optional[str]:
    """Turn an AniList synopsis (HTML-ish) into plain wrapped text."""
    if not text:
        return None
    cleaned = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    cleaned = re.sub(r"</p\s*>", "\n\n", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    cleaned = html.unescape(cleaned)
    lines = [
        re.sub(r"[ \t\xa0]+", " ", line).strip() for line in cleaned.splitlines()
    ]
    cleaned = "\n".join(lines)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned or None


def _negative_genres(lists_by_status: Dict[str, List[Dict[str, Any]]]) -> set[str]:
    """Genres the user rejected: DROPPED/PAUSED plus their lowest scores."""
    scored = [
        e["score"]
        for status in ("CURRENT", "COMPLETED")
        for e in lists_by_status.get(status) or []
        if isinstance(e.get("score"), (int, float)) and e["score"] > 0
    ]
    # Scores are usually out of 100, but respect a /10-style scale too.
    cutoff = 40 if not scored or max(scored) > 20 else 0.4 * max(scored)

    negative: set[str] = set()

    def collect(entry: Dict[str, Any]):
        genres = (entry.get("media") or {}).get("genres") or []
        negative.update(g for g in genres if isinstance(g, str))

    for status in ("DROPPED", "PAUSED"):
        for entry in lists_by_status.get(status) or []:
            collect(entry)
    for status in ("CURRENT", "COMPLETED"):
        for entry in lists_by_status.get(status) or []:
            score = entry.get("score")
            if isinstance(score, (int, float)) and 0 < score <= cutoff:
                collect(entry)
    return negative


def _pick_diverse_seeds(
    entries: List[Dict[str, Any]], limit: int
) -> List[Dict[str, Any]]:
    """Keep at most one seed per franchise, preserving the given order."""
    picked: List[Dict[str, Any]] = []
    seen_ids: set[int] = set()
    seen_franchises: set[str] = set()
    for entry in entries:
        media_id = entry.get("mediaId")
        if not _is_int(media_id) or media_id in seen_ids:
            continue
        franchise = _franchise_key(_entry_title(entry)) or str(media_id)
        if franchise in seen_franchises:
            continue
        seen_ids.add(media_id)
        seen_franchises.add(franchise)
        picked.append(entry)
        if len(picked) >= limit:
            break
    return picked


def _select_seed_entries(
    lists_by_status: Dict[str, List[Dict[str, Any]]],
    limit: int = MAX_SEED_ANIME,
    fallback_limit: int = FALLBACK_SEED_ANIME,
) -> List[Dict[str, Any]]:
    """Pick the anime whose recommendations seed the personalized section.

    Highest-scored CURRENT/COMPLETED entries win, one per franchise so
    several seasons of one show cannot monopolise the seed slots. When
    nothing is scored, fall back to the most recently updated COMPLETED
    (then CURRENT) ones.
    """
    scored: List[Dict[str, Any]] = []
    for status in ("CURRENT", "COMPLETED"):
        for entry in lists_by_status.get(status) or []:
            score = entry.get("score")
            if _is_int(entry.get("mediaId")) and isinstance(
                score, (int, float)
            ) and score > 0:
                scored.append(entry)
    if scored:
        scored.sort(key=lambda e: -e["score"])
        return _pick_diverse_seeds(scored, limit)

    fallback: List[Dict[str, Any]] = []
    for status in ("COMPLETED", "CURRENT"):
        fallback.extend(lists_by_status.get(status) or [])
    return _pick_diverse_seeds(fallback, fallback_limit)


def _aggregate_recommendations(
    batch_data: Dict[str, Any],
    seed_entries: List[Dict[str, Any]],
    known_ids: set[int],
    per_seed_limit: int = RECOMMENDATIONS_PER_SEED,
    limit: int = MAX_RECOMMENDATIONS,
    negative_genres: Optional[set[str]] = None,
    per_source_cap: int = MAX_PER_PRIMARY_SOURCE,
) -> List[Dict[str, Any]]:
    """Merge per-seed ``Media.recommendations`` edges into one ranked list.

    Ranking is reciprocal-rank fusion: a recommendation ranked ``r`` for
    a seed contributes ``seed_weight / (RRF_K + r)``, where the seed
    weight grows with the user's score for that seed. Using ranks (not
    raw community ratings) stops one popular seed's hundreds of votes
    from drowning a niche seed's handful. Titles suggested by several
    seeds get a convergence bonus, titles in genres from the user's
    DROPPED/lowscored entries are penalised, and direct relations of a
    seed (sequels, spin-offs, …) are deprioritised rather than excluded.
    Anything already in the user's lists (or a seed itself) is excluded.
    """
    seed_ids = {
        e["mediaId"] for e in seed_entries if _is_int(e.get("mediaId"))
    }
    excluded = set(known_ids) | seed_ids
    negative_genres = negative_genres or set()
    aggregated: Dict[int, Dict[str, Any]] = {}
    related_ids: set[int] = set()

    positive_scores = [
        e["score"]
        for e in seed_entries
        if isinstance(e.get("score"), (int, float)) and e["score"] > 0
    ]
    max_seed_score = max(positive_scores) if positive_scores else None

    for idx, seed in enumerate(seed_entries):
        media_obj = batch_data.get(f"a{idx}") or {}
        for rel_edge in (media_obj.get("relations") or {}).get("edges") or []:
            node_id = ((rel_edge or {}).get("node") or {}).get("id")
            if _is_int(node_id):
                related_ids.add(node_id)

        recommendations = media_obj.get("recommendations") or {}
        seed_score = seed.get("score")
        if isinstance(seed_score, (int, float)) and seed_score > 0 and max_seed_score:
            # 0.5..1.0: a beloved seed counts up to twice a tepid one,
            # instead of dominating by raw community vote volume.
            weight = 0.5 + 0.5 * (seed_score / max_seed_score)
        else:
            weight = 1.0

        seen_for_seed: set[int] = set()
        edges = (recommendations.get("edges") or [])[:per_seed_limit]
        for rank, edge in enumerate(edges, start=1):
            node = (edge or {}).get("node") or {}
            reco_media = node.get("mediaRecommendation")
            if not reco_media:
                continue
            reco_id = reco_media.get("id")
            if not _is_int(reco_id) or reco_id in excluded or reco_id in seen_for_seed:
                continue
            media_type = reco_media.get("type")
            if media_type is not None and media_type != "ANIME":
                continue
            seen_for_seed.add(reco_id)
            rating = node.get("rating")
            rating = rating if _is_int(rating) else 0

            record = aggregated.get(reco_id)
            if record is None:
                record = aggregated[reco_id] = {
                    "mediaId": reco_id,
                    "media": reco_media,
                    "weighted_score": 0.0,
                    "score": 0.0,
                    "total_rating": 0,
                    "sources": [],
                }
            record["weighted_score"] += weight / (RRF_K + rank)
            record["total_rating"] += rating
            record["sources"].append(
                {
                    "mediaId": seed.get("mediaId"),
                    "title": _entry_title(seed),
                    "score": seed_score if isinstance(seed_score, (int, float)) else None,
                    "rating": rating,
                    "rank": rank,
                }
            )

    for record in aggregated.values():
        record["source_count"] = len(record["sources"])
        score = record["weighted_score"] * (
            1 + CONVERGENCE_BONUS * (record["source_count"] - 1)
        )
        genres = record["media"].get("genres") or []
        overlap = sum(1 for g in genres if g in negative_genres)
        if overlap:
            score *= GENRE_PENALTY ** min(overlap, 2)
        record["related_to_seed"] = record["mediaId"] in related_ids
        if record["related_to_seed"]:
            score *= RELATED_PENALTY
        record["score"] = score

    def sort_key(record: Dict[str, Any]):
        average = record["media"].get("averageScore")
        average = average if isinstance(average, (int, float)) else 0
        return (
            -record["score"],
            -record["source_count"],
            -record["total_rating"],
            -average,
            record["mediaId"],
        )

    ranked = sorted(aggregated.values(), key=sort_key)

    # Light diversity pass: in the first pass cap how many titles share
    # the same primary (first) seed, then backfill from the capped rest
    # so the list still reaches ``limit`` when candidates run short.
    picked: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    per_source: Dict[Any, int] = {}
    for record in ranked:
        primary = record["sources"][0].get("mediaId") if record["sources"] else None
        if per_source.get(primary, 0) >= per_source_cap:
            skipped.append(record)
            continue
        per_source[primary] = per_source.get(primary, 0) + 1
        picked.append(record)
    picked.extend(skipped)
    return picked[:limit]


def _build_recommendations_query(
    seed_ids: List[int], per_page: int = RECOMMENDATIONS_PER_SEED
):
    """One HTTP request for every seed: ``a0: Media(id: $id0) { … }``.

    Each alias also carries the seed's relations, used locally to
    deprioritise direct sequels/spin-offs among the candidates.
    """
    per_page = max(1, min(int(per_page), 25))
    variable_defs = ", ".join(f"$id{i}: Int" for i in range(len(seed_ids)))
    aliases = []
    for i in range(len(seed_ids)):
        # Plain concatenation here: doubling braces in an f-string is
        # exactly how this query once ended up with two extra closers.
        alias = f"a{i}: Media(id: $id{i}) {{ "
        alias += (
            f"recommendations(page: 1, perPage: {per_page}, sort: RATING_DESC) "
            "{ edges { node { rating mediaRecommendation { "
        )
        alias += _REC_MEDIA_FIELDS
        alias += " } } } } relations { edges { node { id } } } }"
        aliases.append(alias)
    query = f"query ({variable_defs}) {{\n" + "\n".join(aliases) + "\n}"
    variables = {f"id{i}": seed_id for i, seed_id in enumerate(seed_ids)}
    return query, variables


class AniListClient:
    def __init__(self, token: Optional[str] = None):
        self.url = "https://graphql.anilist.co"
        self.token = token
        self.headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if self.token:
            self.headers["Authorization"] = f"Bearer {self.token}"
        # Last seen rate-limit headers (None until the first response).
        self.rate_limit_limit: Optional[int] = None
        self.rate_limit_remaining: Optional[int] = None
        self.rate_limit_reset: Optional[int] = None
        self._rate_limit_observed_at: Optional[float] = None
        # Session caches for the recommendations section only; browsing a
        # list keeps its historical always-refetch behaviour.
        self._lists_cache: Dict[int, Any] = {}
        # Keyed by (user_id, deep): the deep result must not overwrite the
        # standard one, they cost different amounts of budget.
        self._recommendations_cache: Dict[Any, Any] = {}
        self._media_details_cache: Dict[int, Any] = {}

    def set_token(self, token: str):
        """Set the authorization token."""
        if token != self.token:
            self._invalidate_recommendation_caches()
            self._media_details_cache.clear()
            self.rate_limit_limit = None
            self.rate_limit_remaining = None
            self.rate_limit_reset = None
            self._rate_limit_observed_at = None
        self.token = token
        self.headers["Authorization"] = f"Bearer {token}"

    def _invalidate_recommendation_caches(self):
        self._lists_cache.clear()
        self._recommendations_cache.clear()

    @staticmethod
    def _header(headers: Any, name: str) -> Optional[str]:
        if not headers:
            return None
        try:
            value = headers.get(name)
        except Exception:
            value = None
        if value is not None:
            return str(value)
        try:
            items = headers.items()
        except Exception:
            return None
        lowered = name.lower()
        for key, val in items:
            if str(key).lower() == lowered:
                return str(val)
        return None

    def _record_rate_limit_headers(self, headers: Any):
        recorded = False
        for attr, name in (
            ("rate_limit_limit", "X-RateLimit-Limit"),
            ("rate_limit_remaining", "X-RateLimit-Remaining"),
            ("rate_limit_reset", "X-RateLimit-Reset"),
        ):
            raw = self._header(headers, name)
            if raw is not None:
                try:
                    setattr(self, attr, int(float(raw)))
                    recorded = True
                except (TypeError, ValueError):
                    pass
        if recorded:
            self._rate_limit_observed_at = time.monotonic()

    def _retry_after_seconds(self, headers: Any) -> int:
        raw = self._header(headers, "Retry-After")
        if raw is not None:
            try:
                return max(1, math.ceil(float(raw)))
            except (TypeError, ValueError):
                pass
        return self.rate_limit_wait_seconds(needed=1) or 60

    def _expire_stale_rate_limit(self):
        """Forget a budget observation once its minute window has passed.

        ``X-RateLimit-Reset`` is not always present in real responses, so
        fall back to the monotonic timestamp of the last observation:
        after 60 s the recorded ``remaining`` no longer describes the
        server budget and must not block new calls forever.
        """
        if self.rate_limit_remaining is None:
            return
        if self.rate_limit_reset is not None:
            if self.rate_limit_reset > time.time():
                return
            self.rate_limit_remaining = None
            self._rate_limit_observed_at = None
            return
        if (
            self._rate_limit_observed_at is not None
            and time.monotonic() - self._rate_limit_observed_at >= 60
        ):
            self.rate_limit_remaining = None
            self._rate_limit_observed_at = None

    def rate_limit_wait_seconds(self, needed: int = 1) -> int:
        """Seconds to wait before ``needed`` budget units may be available.

        Zero when the last known budget already covers ``needed`` (or is
        unknown/stale). Otherwise estimated from ``X-RateLimit-Reset``
        when present, else from the observation timestamp (60 s window).
        """
        self._expire_stale_rate_limit()
        if (
            self.rate_limit_remaining is None
            or self.rate_limit_remaining >= needed
        ):
            return 0
        if self.rate_limit_reset is not None:
            return max(1, math.ceil(self.rate_limit_reset - time.time()))
        if self._rate_limit_observed_at is not None:
            elapsed = time.monotonic() - self._rate_limit_observed_at
            return max(1, math.ceil(60 - elapsed))
        return 60

    def _raise_if_no_rate_budget(self, needed: int = 1):
        """Proactive guard: never start a batch we know will be refused.

        ``needed`` is the number of aliases the batch will spend, since
        AniList charges one budget unit per alias, not per HTTP request.
        """
        wait = self.rate_limit_wait_seconds(needed=needed)
        if wait:
            raise AniListRateLimitError(wait)

    def _query(
        self,
        query: str,
        variables: Dict[str, Any] = None,
        raise_on_rate_limit: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """Send a GraphQL query to AniList.

        With ``raise_on_rate_limit`` the 429 case raises
        :class:`AniListRateLimitError` instead of returning ``None`` like
        every other failure (historical contract for existing callers).
        """
        try:
            response = requests.post(
                self.url,
                json={"query": query, "variables": variables},
                headers=self.headers,
                timeout=10,
            )
            self._record_rate_limit_headers(getattr(response, "headers", None))
            if getattr(response, "status_code", None) == 429:
                retry_after = self._retry_after_seconds(
                    getattr(response, "headers", None)
                )
                log.warning(
                    "AniList rate limit reached, retry after %ss", retry_after
                )
                if raise_on_rate_limit:
                    raise AniListRateLimitError(retry_after)
                return None
            response.raise_for_status()
            data = response.json()
            if "errors" in data:
                log.warning("AniList API Error: %s", data["errors"])
                return None
            return data["data"]
        except AniListRateLimitError:
            raise
        except Exception as e:
            log.warning("Request Error: %s", e)
            return None

    def validate_token(self) -> Optional[Dict[str, Any]]:
        """Check if the current token is valid and return user info."""
        query = """
        query {
            Viewer {
                id
                name
                avatar {
                    large
                }
            }
        }
        """
        data = self._query(query)
        if data and data.get("Viewer"):
            return data["Viewer"]
        return None

    def search_media(self, search: str) -> List[Dict[str, Any]]:
        """Search for an anime/manga by title."""
        query = """
        query ($search: String) {
            Page(page: 1, perPage: 10) {
                media(search: $search, type: ANIME, sort: SEARCH_MATCH) {
                    id
                    title {
                        romaji
                        english
                        native
                    }
                    coverImage {
                        medium
                    }
                    format
                    episodes
                    status
                    seasonYear
                }
            }
        }
        """
        variables = {"search": search}
        data = self._query(query, variables)
        if data and data.get("Page") and data.get("Page", {}).get("media"):
            return data["Page"]["media"]
        return []

    def get_media_status(self, media_id: int, user_id: int) -> Optional[Dict[str, Any]]:
        """Get the user's current status for a specific media."""
        query = """
        query ($mediaId: Int, $userId: Int) {
            MediaList(mediaId: $mediaId, userId: $userId) {
                id
                status
                progress
                score
            }
        }
        """
        variables = {"mediaId": media_id, "userId": user_id}
        # Note: MediaList returns 404/null if not found, we need to handle that gracefully
        try:
            data = self._query(
                query, variables
            )  # This might fail if not found depending on API behavior
            if data:
                return data.get("MediaList")
        except Exception:
            pass
        return None

    def update_progress(self, media_id: int, progress: int) -> bool:
        """Update the progress for a media item. Also sets status to CURRENT if not already."""
        query = """
        mutation ($mediaId: Int, $progress: Int, $status: MediaListStatus) {
            SaveMediaListEntry(mediaId: $mediaId, progress: $progress, status: $status) {
                id
                progress
                status
            }
        }
        """
        # We enforce status to CURRENT whenever we update progress,
        # unless it's already completed (logic could be refined)
        variables = {"mediaId": media_id, "progress": progress, "status": "CURRENT"}
        data = self._query(query, variables)
        ok = data is not None and "SaveMediaListEntry" in data
        if ok:
            self._invalidate_recommendation_caches()
        return ok

    def get_user_list(self, user_id: int, status: str) -> List[Dict[str, Any]]:
        """Get the user's anime list for a given status (CURRENT, PLANNING, COMPLETED, DROPPED, PAUSED)."""
        query = """
        query ($userId: Int, $status: MediaListStatus) {
            MediaListCollection(userId: $userId, type: ANIME, status: $status, sort: UPDATED_TIME_DESC) {
                lists {
                    entries {
                        mediaId
                        progress
                        status
                        score
                        media {
                            title {
                                romaji
                                english
                            }
                            coverImage {
                                medium
                            }
                            format
                            episodes
                            seasonYear
                            status
                            nextAiringEpisode {
                                episode
                                airingAt
                                timeUntilAiring
                            }
                        }
                    }
                }
            }
        }
        """
        variables = {"userId": user_id, "status": status}
        data = self._query(query, variables)
        if (
            data
            and data.get("MediaListCollection")
            and data["MediaListCollection"].get("lists")
        ):
            entries = []
            for lst in data["MediaListCollection"]["lists"]:
                entries.extend(lst.get("entries", []))
            return entries
        return []

    def get_user_watching(self, user_id: int) -> List[Dict[str, Any]]:
        """Get the user's current watching list (CURRENT)."""
        return self.get_user_list(user_id, "CURRENT")

    def get_user_planning(self, user_id: int) -> List[Dict[str, Any]]:
        """Get the user's planning list (anime à voir)."""
        return self.get_user_list(user_id, "PLANNING")

    def get_user_completed(self, user_id: int) -> List[Dict[str, Any]]:
        """Get the user's completed list."""
        return self.get_user_list(user_id, "COMPLETED")

    def get_user_dropped(self, user_id: int) -> List[Dict[str, Any]]:
        """Get the user's dropped list."""
        return self.get_user_list(user_id, "DROPPED")

    def update_status(self, media_id: int, status: str, progress: int = None) -> bool:
        """Update the status for a media item. Valid statuses: CURRENT, PLANNING, COMPLETED, DROPPED, PAUSED, REPEATING."""
        query = """
        mutation ($mediaId: Int, $status: MediaListStatus, $progress: Int) {
            SaveMediaListEntry(mediaId: $mediaId, status: $status, progress: $progress) {
                id
                progress
                status
            }
        }
        """
        variables = {"mediaId": media_id, "status": status}
        if progress is not None:
            variables["progress"] = progress
        data = self._query(query, variables)
        ok = data is not None and "SaveMediaListEntry" in data
        if ok:
            self._invalidate_recommendation_caches()
        return ok

    def remove_from_list(self, media_id: int) -> bool:
        """Remove a media item from the user's list by setting status to null (DELETE)."""
        query = """
        mutation ($mediaId: Int) {
            DeleteMediaListEntry(mediaId: $mediaId) {
                deleted
            }
        }
        """
        variables = {"mediaId": media_id}
        data = self._query(query, variables)
        ok = data is not None and data.get("DeleteMediaListEntry", {}).get("deleted", False)
        if ok:
            self._invalidate_recommendation_caches()
        return ok

    def get_media_with_relations(self, media_id: int) -> Optional[Dict[str, Any]]:
        """Get media details including episode count and relations (sequels)."""
        query = """
        query ($mediaId: Int) {
            Media(id: $mediaId) {
                id
                title {
                    romaji
                    english
                }
                episodes
                relations {
                    edges {
                        relationType
                        node {
                            id
                            title {
                                romaji
                                english
                            }
                            episodes
                            format
                        }
                    }
                }
            }
        }
        """
        variables = {"mediaId": media_id}
        data = self._query(query, variables)
        if data and data.get("Media"):
            return data["Media"]
        return None

    def _get_all_user_lists(self, user_id: int):
        """Every list in ONE aliased request, cached for the session.

        Returns ``(lists_by_status, known_ids)`` or ``None`` on failure.
        CURRENT/COMPLETED carry the fields seed selection needs; the
        other statuses only need their ``mediaId`` for exclusion.
        Costs 5 budget units (one per alias) when uncached.
        """
        cached = self._lists_cache.get(user_id)
        if cached and time.monotonic() - cached[0] < RECOMMENDATIONS_CACHE_TTL:
            return cached[1], cached[2]

        self._raise_if_no_rate_budget(needed=5)
        detailed = """
            lists {
                entries {
                    mediaId
                    progress
                    score
                    media {
                        title {
                            romaji
                            english
                        }
                        coverImage {
                            medium
                            large
                        }
                        format
                        episodes
                        seasonYear
                        status
                        genres
                        nextAiringEpisode {
                            episode
                            airingAt
                            timeUntilAiring
                        }
                    }
                }
            }
        """
        light = "lists { entries { mediaId } }"
        # Genres of dropped/paused entries feed the negative profile.
        with_genres = "lists { entries { mediaId media { genres } } }"
        query = f"""
        query ($userId: Int) {{
            current: MediaListCollection(userId: $userId, type: ANIME, status: CURRENT, sort: UPDATED_TIME_DESC) {{{detailed}}}
            completed: MediaListCollection(userId: $userId, type: ANIME, status: COMPLETED, sort: UPDATED_TIME_DESC) {{{detailed}}}
            planning: MediaListCollection(userId: $userId, type: ANIME, status: PLANNING, sort: UPDATED_TIME_DESC) {{{light}}}
            dropped: MediaListCollection(userId: $userId, type: ANIME, status: DROPPED, sort: UPDATED_TIME_DESC) {{{with_genres}}}
            paused: MediaListCollection(userId: $userId, type: ANIME, status: PAUSED, sort: UPDATED_TIME_DESC) {{{with_genres}}}
        }}
        """
        data = self._query(
            query, {"userId": user_id}, raise_on_rate_limit=True
        )
        if not data:
            return None

        lists_by_status: Dict[str, List[Dict[str, Any]]] = {}
        known_ids: set[int] = set()
        for status, alias in (
            ("CURRENT", "current"),
            ("COMPLETED", "completed"),
            ("PLANNING", "planning"),
            ("DROPPED", "dropped"),
            ("PAUSED", "paused"),
        ):
            entries: List[Dict[str, Any]] = []
            collection = data.get(alias) or {}
            for lst in collection.get("lists") or []:
                entries.extend((lst or {}).get("entries") or [])
            lists_by_status[status] = entries
            for entry in entries:
                media_id = entry.get("mediaId")
                if _is_int(media_id):
                    known_ids.add(media_id)

        self._lists_cache[user_id] = (
            time.monotonic(),
            lists_by_status,
            known_ids,
        )
        return lists_by_status, known_ids

    def get_personalized_recommendations(
        self, user_id: int, deep: bool = False
    ) -> List[Dict[str, Any]]:
        """Aggregate recommendations from the user's best-rated anime.

        Standard mode uses up to ``MAX_SEED_ANIME`` seeds; ``deep`` mode
        (explicitly confirmed by the user after a possible rate-limit
        wait in the UI) uses up to ``DEEP_MAX_SEED_ANIME``. Both ask for
        the maximum 25 recommendations per seed at the same per-alias
        cost, and each mode is cached separately for the session, so
        reopening the section costs nothing against the rate limit.
        Raises :class:`AniListRateLimitError` on a 429 (or a known budget
        too small for the next batch) so the UI can fail cleanly instead
        of retrying.
        """
        cache_key = (user_id, bool(deep))
        cached = self._recommendations_cache.get(cache_key)
        if cached and time.monotonic() - cached[0] < RECOMMENDATIONS_CACHE_TTL:
            return list(cached[1])

        lists = self._get_all_user_lists(user_id)
        if lists is None:
            return []
        lists_by_status, known_ids = lists

        seed_limit = DEEP_MAX_SEED_ANIME if deep else MAX_SEED_ANIME
        seeds = _select_seed_entries(
            lists_by_status,
            limit=seed_limit,
            fallback_limit=seed_limit if deep else FALLBACK_SEED_ANIME,
        )
        if not seeds:
            self._recommendations_cache[cache_key] = (time.monotonic(), [])
            return []

        self._raise_if_no_rate_budget(needed=len(seeds))
        query, variables = _build_recommendations_query(
            [seed["mediaId"] for seed in seeds]
        )
        data = self._query(query, variables, raise_on_rate_limit=True)
        if not data:
            return []

        recommendations = _aggregate_recommendations(
            data,
            seeds,
            known_ids,
            negative_genres=_negative_genres(lists_by_status),
        )
        self._recommendations_cache[cache_key] = (
            time.monotonic(),
            recommendations,
        )
        return list(recommendations)

    def get_media_details(self, media_id: int) -> Optional[Dict[str, Any]]:
        """Full detail sheet for one anime, fetched lazily on click.

        Costs one budget unit and is cached per media for the session.
        Returns ``None`` on a non-rate-limit failure; raises
        :class:`AniListRateLimitError` when the budget cannot pay for it.
        """
        cached = self._media_details_cache.get(media_id)
        if cached and time.monotonic() - cached[0] < RECOMMENDATIONS_CACHE_TTL:
            return cached[1]

        self._raise_if_no_rate_budget(needed=1)
        query = """
        query ($mediaId: Int) {
            Media(id: $mediaId) {
                id
                type
                title {
                    romaji
                    english
                    native
                }
                description
                coverImage {
                    medium
                    large
                }
                format
                episodes
                duration
                season
                seasonYear
                status
                source
                averageScore
                meanScore
                popularity
                favourites
                genres
                tags {
                    name
                    rank
                    category
                }
                studios {
                    nodes {
                        name
                    }
                }
                siteUrl
                nextAiringEpisode {
                    episode
                    airingAt
                    timeUntilAiring
                }
            }
        }
        """
        data = self._query(
            query, {"mediaId": media_id}, raise_on_rate_limit=True
        )
        if not data or not data.get("Media"):
            return None
        details = data["Media"]
        details["description"] = _clean_description(details.get("description"))
        self._media_details_cache[media_id] = (time.monotonic(), details)
        return details


# Global instance
anilist_client = AniListClient()
