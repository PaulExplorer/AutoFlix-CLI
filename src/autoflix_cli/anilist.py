import math
import time
from typing import Any, Dict, List, Optional

from curl_cffi import requests

from .log import log

# AniList documents 90 requests/minute (temporarily lowered to 30, as
# observed live in the X-RateLimit-Limit header); a 429 answers with a
# ~1 minute timeout. Note that each GraphQL *alias* consumes one unit of
# budget (verified live: a two-alias query decrements the remaining count
# by two), so batching saves HTTP round trips, not quota. The
# recommendations section still costs at most 10 units uncached (5 list
# aliases + up to 5 seed aliases) and zero while its cache is fresh.
RECOMMENDATIONS_CACHE_TTL = 600
MAX_SEED_ANIME = 5
FALLBACK_SEED_ANIME = 3
RECOMMENDATIONS_PER_SEED = 10
MAX_RECOMMENDATIONS = 20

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


def _select_seed_entries(
    lists_by_status: Dict[str, List[Dict[str, Any]]],
    limit: int = MAX_SEED_ANIME,
) -> List[Dict[str, Any]]:
    """Pick the anime whose recommendations seed the personalized section.

    Highest-scored CURRENT/COMPLETED entries win. When nothing is scored,
    fall back to the most recently updated COMPLETED (then CURRENT) ones.
    """
    scored: List[Dict[str, Any]] = []
    seen: set[int] = set()
    for status in ("CURRENT", "COMPLETED"):
        for entry in lists_by_status.get(status) or []:
            media_id = entry.get("mediaId")
            score = entry.get("score")
            if not _is_int(media_id) or media_id in seen:
                continue
            if isinstance(score, (int, float)) and score > 0:
                seen.add(media_id)
                scored.append(entry)
    if scored:
        scored.sort(key=lambda e: -e["score"])
        return scored[:limit]

    fallback: List[Dict[str, Any]] = []
    seen.clear()
    for status in ("COMPLETED", "CURRENT"):
        for entry in lists_by_status.get(status) or []:
            media_id = entry.get("mediaId")
            if _is_int(media_id) and media_id not in seen:
                seen.add(media_id)
                fallback.append(entry)
    return fallback[:FALLBACK_SEED_ANIME]


def _aggregate_recommendations(
    batch_data: Dict[str, Any],
    seed_entries: List[Dict[str, Any]],
    known_ids: set[int],
    per_seed_limit: int = RECOMMENDATIONS_PER_SEED,
    limit: int = MAX_RECOMMENDATIONS,
) -> List[Dict[str, Any]]:
    """Merge per-seed ``Media.recommendations`` edges into one ranked list.

    ``batch_data`` maps the ``a{i}`` aliases of the batched query to their
    ``Media`` object. Scores are weighted by the seed's user score so a
    90/100 favourite pulls its recommendations harder than a 60/100 one.
    Anything already in the user's lists (or a seed itself) is excluded.
    """
    seed_ids = {
        e["mediaId"] for e in seed_entries if _is_int(e.get("mediaId"))
    }
    excluded = set(known_ids) | seed_ids
    aggregated: Dict[int, Dict[str, Any]] = {}

    for idx, seed in enumerate(seed_entries):
        media_obj = batch_data.get(f"a{idx}") or {}
        recommendations = media_obj.get("recommendations") or {}
        seed_score = seed.get("score")
        weight = (
            seed_score / 100.0
            if isinstance(seed_score, (int, float)) and seed_score > 0
            else 1.0
        )
        seen_for_seed: set[int] = set()
        for edge in (recommendations.get("edges") or [])[:per_seed_limit]:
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
                    "total_rating": 0,
                    "sources": [],
                }
            record["weighted_score"] += rating * weight
            record["total_rating"] += rating
            record["sources"].append(
                {
                    "mediaId": seed.get("mediaId"),
                    "title": _entry_title(seed),
                    "score": seed_score if isinstance(seed_score, (int, float)) else None,
                    "rating": rating,
                }
            )

    def sort_key(record: Dict[str, Any]):
        average = record["media"].get("averageScore")
        average = average if isinstance(average, (int, float)) else 0
        return (
            -record["weighted_score"],
            -record["total_rating"],
            -average,
            record["mediaId"],
        )

    return sorted(aggregated.values(), key=sort_key)[:limit]


def _build_recommendations_query(seed_ids: List[int]):
    """One HTTP request for every seed: ``a0: Media(id: $id0) { … }``."""
    variable_defs = ", ".join(f"$id{i}: Int" for i in range(len(seed_ids)))
    aliases = "\n".join(
        f"a{i}: Media(id: $id{i}) {{ recommendations(page: 1, perPage: {RECOMMENDATIONS_PER_SEED}, sort: RATING_DESC) {{ edges {{ node {{ rating mediaRecommendation {{ {_REC_MEDIA_FIELDS} }} }} }} }} }}"
        for i in range(len(seed_ids))
    )
    query = f"query ({variable_defs}) {{\n{aliases}\n}}"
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
        # Session caches for the recommendations section only; browsing a
        # list keeps its historical always-refetch behaviour.
        self._lists_cache: Dict[int, Any] = {}
        self._recommendations_cache: Dict[int, Any] = {}

    def set_token(self, token: str):
        """Set the authorization token."""
        if token != self.token:
            self._invalidate_recommendation_caches()
            self.rate_limit_limit = None
            self.rate_limit_remaining = None
            self.rate_limit_reset = None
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
        for attr, name in (
            ("rate_limit_limit", "X-RateLimit-Limit"),
            ("rate_limit_remaining", "X-RateLimit-Remaining"),
            ("rate_limit_reset", "X-RateLimit-Reset"),
        ):
            raw = self._header(headers, name)
            if raw is not None:
                try:
                    setattr(self, attr, int(float(raw)))
                except (TypeError, ValueError):
                    pass

    def _retry_after_seconds(self, headers: Any) -> int:
        raw = self._header(headers, "Retry-After")
        if raw is not None:
            try:
                return max(1, math.ceil(float(raw)))
            except (TypeError, ValueError):
                pass
        if self.rate_limit_reset is not None:
            return max(1, math.ceil(self.rate_limit_reset - time.time()))
        return 60

    def _raise_if_no_rate_budget(self, needed: int = 1):
        """Proactive guard: never start a batch we know will be refused.

        ``needed`` is the number of aliases the batch will spend, since
        AniList charges one budget unit per alias, not per HTTP request.
        """
        if (
            self.rate_limit_remaining is not None
            and self.rate_limit_remaining < needed
        ):
            if self.rate_limit_reset is not None:
                retry_after = max(
                    1, math.ceil(self.rate_limit_reset - time.time())
                )
            else:
                retry_after = 60
            raise AniListRateLimitError(retry_after)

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
        query = f"""
        query ($userId: Int) {{
            current: MediaListCollection(userId: $userId, type: ANIME, status: CURRENT, sort: UPDATED_TIME_DESC) {{{detailed}}}
            completed: MediaListCollection(userId: $userId, type: ANIME, status: COMPLETED, sort: UPDATED_TIME_DESC) {{{detailed}}}
            planning: MediaListCollection(userId: $userId, type: ANIME, status: PLANNING, sort: UPDATED_TIME_DESC) {{{light}}}
            dropped: MediaListCollection(userId: $userId, type: ANIME, status: DROPPED, sort: UPDATED_TIME_DESC) {{{light}}}
            paused: MediaListCollection(userId: $userId, type: ANIME, status: PAUSED, sort: UPDATED_TIME_DESC) {{{light}}}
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
        self, user_id: int
    ) -> List[Dict[str, Any]]:
        """Aggregate recommendations from the user's best-rated anime.

        Costs at most two HTTP requests (at most 10 budget units, one per
        alias) and is cached for the session, so reopening the section
        costs nothing against the rate limit.
        Raises :class:`AniListRateLimitError` on a 429 (or a known budget
        too small for the next batch) so the UI can fail cleanly instead
        of retrying.
        """
        cached = self._recommendations_cache.get(user_id)
        if cached and time.monotonic() - cached[0] < RECOMMENDATIONS_CACHE_TTL:
            return list(cached[1])

        lists = self._get_all_user_lists(user_id)
        if lists is None:
            return []
        lists_by_status, known_ids = lists

        seeds = _select_seed_entries(lists_by_status)
        if not seeds:
            self._recommendations_cache[user_id] = (time.monotonic(), [])
            return []

        self._raise_if_no_rate_budget(needed=len(seeds))
        query, variables = _build_recommendations_query(
            [seed["mediaId"] for seed in seeds]
        )
        data = self._query(query, variables, raise_on_rate_limit=True)
        if not data:
            return []

        recommendations = _aggregate_recommendations(data, seeds, known_ids)
        self._recommendations_cache[user_id] = (
            time.monotonic(),
            recommendations,
        )
        return list(recommendations)


# Global instance
anilist_client = AniListClient()
