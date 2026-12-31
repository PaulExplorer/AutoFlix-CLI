"""Tests for the personalized AniList recommendations section.

Everything is mocked at the ``requests.post`` boundary: no test hits the
real AniList API (which is rate-limited, so it must never be exercised
by CI either).
"""
import time

import pytest

from autoflix_cli import anilist as anilist_module
from autoflix_cli.anilist import (
    AniListClient,
    AniListRateLimitError,
    _aggregate_recommendations,
    _build_recommendations_query,
    _clean_description,
    _negative_genres,
    _select_seed_entries,
)

# ---------------------------------------------------------------------------
# Fakes / helpers
# ---------------------------------------------------------------------------

class _FakeResponse:
    def __init__(self, payload, status_code=200, headers=None):
        self._payload = payload
        self.status_code = status_code
        self.headers = headers or {
            "X-RateLimit-Limit": "90",
            "X-RateLimit-Remaining": "89",
            "X-RateLimit-Reset": str(int(time.time()) + 60),
        }

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


def _media(media_id, title="Reco", **extra):
    media = {
        "id": media_id,
        "type": "ANIME",
        "title": {"romaji": title, "english": title, "native": title},
        "coverImage": {"medium": None, "large": None},
        "format": "TV",
        "episodes": 12,
        "seasonYear": 2024,
        "status": "FINISHED",
        "averageScore": 78,
        "genres": ["Action"],
    }
    media.update(extra)
    return media


def _seed_entry(media_id, score, title="Seed", genres=None):
    return {
        "mediaId": media_id,
        "score": score,
        "progress": 12,
        "media": {
            "id": media_id,
            "title": {"romaji": title, "english": title},
            "episodes": 12,
            "genres": genres or [],
        },
    }


def _lists_payload():
    return {
        "data": {
            "current": {
                "lists": [
                    {
                        "entries": [
                            _seed_entry(1, 90, "Seed A"),
                            _seed_entry(2, 80, "Seed B"),
                        ]
                    }
                ]
            },
            "completed": {
                "lists": [{"entries": [_seed_entry(3, None, "Seed C")]}]
            },
            # 100 is already planned: it must never be recommended.
            "planning": {"lists": [{"entries": [{"mediaId": 100}]}]},
            "dropped": {
                "lists": [
                    {"entries": [{"mediaId": 101, "media": {"genres": ["Horror"]}}]}
                ]
            },
            "paused": {"lists": [{"entries": []}]},
        }
    }


def _recommendations_payload():
    def edges(pairs):
        return {
            "edges": [
                {"node": {"rating": rating, "mediaRecommendation": media}}
                for rating, media in pairs
            ]
        }

    return {
        "data": {
            "a0": {
                "recommendations": edges(
                    [
                        (10, _media(200, "Reco Two Hundred")),
                        (10, _media(100, "Already Planned")),
                        (10, None),
                        (10, _media(201, "Manga Reco", type="MANGA")),
                    ]
                )
            },
            "a1": {
                "recommendations": edges(
                    [
                        (5, _media(200, "Reco Two Hundred")),
                        (7, _media(202, "Reco Two Oh Two")),
                    ]
                )
            },
        }
    }


def _details_payload():
    media = _media(200, "Reco Two Hundred")
    media.update(
        {
            "description": "A <b>bold</b> story<br>Second line &amp; more",
            "duration": 24,
            "season": "SPRING",
            "source": "MANGA",
            "popularity": 12345,
            "tags": [{"name": "Female Lead", "rank": 80, "category": "Character"}],
            "studios": {"nodes": [{"name": "Studio X"}]},
            "siteUrl": "https://anilist.co/anime/200",
            "nextAiringEpisode": None,
        }
    )
    return {"data": {"Media": media}}


def _dispatcher(calls):
    """Fake ``requests.post`` routing on the query content, counting calls."""

    def fake_post(url, json=None, headers=None, timeout=None):
        query = json["query"]
        calls.append(json)
        if "MediaListCollection" in query:
            return _FakeResponse(_lists_payload())
        if "SaveMediaListEntry" in query:
            return _FakeResponse({"data": {"SaveMediaListEntry": {"id": 1}}})
        if "recommendations" in query:
            return _FakeResponse(_recommendations_payload())
        if "description" in query:
            return _FakeResponse(_details_payload())
        raise AssertionError(f"unexpected AniList query: {query[:80]}")

    return fake_post


# ---------------------------------------------------------------------------
# Seed selection
# ---------------------------------------------------------------------------

def test_seed_selection_picks_highest_scored_first():
    lists = {
        "CURRENT": [_seed_entry(1, 70, "Alpha"), _seed_entry(2, 95, "Beta")],
        "COMPLETED": [_seed_entry(3, 80, "Gamma"), _seed_entry(4, None, "Delta")],
    }
    seeds = _select_seed_entries(lists)
    assert [s["mediaId"] for s in seeds] == [2, 3, 1]


def test_seed_selection_falls_back_to_recent_completed_when_unscored():
    lists = {
        "CURRENT": [_seed_entry(1, None, "Alpha")],
        "COMPLETED": [
            _seed_entry(2, 0, "Beta"),
            _seed_entry(3, None, "Gamma"),
            _seed_entry(4, None, "Delta"),
        ],
    }
    seeds = _select_seed_entries(lists)
    # COMPLETED first, capped at the fallback count.
    assert [s["mediaId"] for s in seeds] == [2, 3, 4]


def test_seed_selection_dedupes_same_franchise():
    lists = {
        "CURRENT": [
            _seed_entry(1, 95, "Cool Show"),
            _seed_entry(2, 90, "Cool Show Season 2"),
            _seed_entry(3, 85, "Cool Show II"),
            _seed_entry(4, 80, "Other Show"),
        ],
        "COMPLETED": [],
    }
    seeds = _select_seed_entries(lists)
    assert [s["mediaId"] for s in seeds] == [1, 4]


# ---------------------------------------------------------------------------
# Aggregation
# ---------------------------------------------------------------------------

def test_aggregate_weights_dedupes_and_excludes_known():
    seeds = [_seed_entry(1, 90, "Seed A"), _seed_entry(2, 80, "Seed B")]
    batch = _recommendations_payload()["data"]
    known = {1, 2, 3, 100, 101}

    recos = _aggregate_recommendations(batch, seeds, known)

    # Reciprocal-rank fusion (K=10): 200 is rank 1 for both seeds with
    # weights 1.0 and ~0.944, then gets the x1.25 convergence bonus;
    # 202 is rank 2 for Seed B only.
    assert [r["mediaId"] for r in recos] == [200, 202]
    top = recos[0]
    assert top["total_rating"] == 15
    assert top["source_count"] == 2
    assert top["weighted_score"] == pytest.approx(0.1768, abs=0.001)
    assert top["score"] == pytest.approx(0.221, abs=0.001)
    assert [s["title"] for s in top["sources"]] == ["Seed A", "Seed B"]
    # The already-planned, null and manga recommendations were dropped.
    assert all(r["mediaId"] not in known for r in recos)


def _edges(pairs):
    return {
        "edges": [
            {"node": {"rating": rating, "mediaRecommendation": media}}
            for rating, media in pairs
        ]
    }


def test_aggregate_convergence_beats_one_popular_seed():
    # Rank fusion: a title ranked low by two seeds beats a title ranked
    # first by one seed with 1000x the raw community votes.
    seeds = [_seed_entry(1, 100, "Popular Seed"), _seed_entry(2, 50, "Niche Seed")]
    batch = {
        "a0": {
            "recommendations": _edges(
                [
                    (9999, _media(302, "Popular Only")),
                    (10, _media(900, "Filler")),
                    (10, _media(901, "Filler")),
                    (10, _media(300, "Common")),
                ]
            )
        },
        "a1": {
            "recommendations": _edges(
                [
                    (10, _media(900, "Filler")),
                    (10, _media(901, "Filler")),
                    (10, _media(300, "Common")),
                ]
            )
        },
    }
    recos = _aggregate_recommendations(batch, seeds, {1, 2, 900, 901})
    assert [r["mediaId"] for r in recos] == [300, 302]
    assert recos[0]["source_count"] == 2


def test_aggregate_penalises_negative_genres():
    seeds = [_seed_entry(1, 90, "Seed")]
    batch = {
        "a0": {
            "recommendations": _edges(
                [
                    (10, _media(400, "Horror Pick", genres=["Horror"])),
                    (10, _media(401, "Drama Pick", genres=["Drama"])),
                ]
            )
        }
    }
    recos = _aggregate_recommendations(batch, seeds, {1}, negative_genres={"Horror"})
    assert [r["mediaId"] for r in recos] == [401, 400]
    assert recos[1]["score"] == pytest.approx(recos[1]["weighted_score"] * 0.7)


def test_aggregate_deprioritises_direct_relations_of_a_seed():
    seeds = [_seed_entry(1, 90, "Seed")]
    batch = {
        "a0": {
            "recommendations": _edges(
                [(10, _media(500, "Sequel")), (10, _media(501, "Standalone"))]
            ),
            "relations": {
                "edges": [{"node": {"id": 500}, "relationType": "SEQUEL"}]
            },
        }
    }
    recos = _aggregate_recommendations(batch, seeds, {1})
    assert [r["mediaId"] for r in recos] == [501, 500]
    assert recos[1]["related_to_seed"] is True


def test_aggregate_diversity_cap_per_primary_source():
    seeds = [_seed_entry(1, 100, "Seed A"), _seed_entry(2, 100, "Seed B")]
    fillers = [(10, _media(900 + i, "Filler")) for i in range(10)]
    batch = {
        "a0": {
            "recommendations": _edges(
                [(10, _media(600, "A One")), (10, _media(601, "A Two"))]
            )
        },
        "a1": {"recommendations": _edges(fillers + [(10, _media(610, "B One"))])},
    }
    known = {1, 2} | {900 + i for i in range(10)}
    recos = _aggregate_recommendations(batch, seeds, known, limit=2, per_source_cap=1)
    # A Two outranks B One but is capped out by A One (same primary seed).
    assert [r["mediaId"] for r in recos] == [600, 610]


def test_negative_genres_from_dropped_and_low_scores():
    lists = {
        "CURRENT": [_seed_entry(1, 90, "Loved", genres=["Action"])],
        "COMPLETED": [_seed_entry(2, 30, "Meh", genres=["Comedy"])],
        "DROPPED": [_seed_entry(3, None, "Hated", genres=["Horror"])],
        "PAUSED": [_seed_entry(4, None, "Stalled", genres=["Romance"])],
    }
    assert _negative_genres(lists) == {"Horror", "Romance", "Comedy"}


def test_build_recommendations_query_is_balanced():
    query, variables = _build_recommendations_query([154587, 21])
    assert query.count("{") == query.count("}")
    assert "perPage: 25" in query
    assert "relations" in query
    assert "a1: Media(id: $id1)" in query
    assert variables == {"id0": 154587, "id1": 21}
    # perPage is clamped to the AniList maximum.
    query, _ = _build_recommendations_query([1], per_page=500)
    assert "perPage: 25" in query


def test_clean_description_strips_html():
    raw = "A <b>bold</b> story<br>Second &amp; more<br><br><br>Next&nbsp;para"
    assert (
        _clean_description(raw)
        == "A bold story\nSecond & more\n\nNext para"
    )
    assert _clean_description("") is None
    assert _clean_description(None) is None


# ---------------------------------------------------------------------------
# Batched client + cache + invalidation
# ---------------------------------------------------------------------------

def test_personalized_recommendations_batches_and_caches(monkeypatch):
    calls = []
    monkeypatch.setattr(anilist_module.requests, "post", _dispatcher(calls))
    client = AniListClient(token="tok")

    recos = client.get_personalized_recommendations(user_id=42)
    assert [r["mediaId"] for r in recos] == [200, 202]

    # Two HTTP requests total: one aliased batch for the lists, one
    # aliased batch (a0/a1, variables id0/id1) for the recommendations.
    # (HTTP-wise; AniList still charges one budget unit per alias.)
    assert len(calls) == 2
    reco_call = calls[1]
    assert "a0: Media" in reco_call["query"]
    assert "a1: Media" in reco_call["query"]
    assert reco_call["variables"] == {"id0": 1, "id1": 2}
    # Same per-alias cost as 10: always ask for the maximum page, plus
    # the seed relations used for sequel deprioritisation.
    assert "perPage: 25" in reco_call["query"]
    assert "relations" in reco_call["query"]

    # Second call is served from the session cache: zero new requests.
    again = client.get_personalized_recommendations(user_id=42)
    assert again == recos
    assert len(calls) == 2


def test_deep_mode_cached_separately_and_reuses_lists_cache(monkeypatch):
    calls = []
    monkeypatch.setattr(anilist_module.requests, "post", _dispatcher(calls))
    client = AniListClient(token="tok")

    client.get_personalized_recommendations(user_id=42)
    assert len(calls) == 2

    # Deep: lists come from cache, only the recommendations batch is paid.
    client.get_personalized_recommendations(user_id=42, deep=True)
    assert len(calls) == 3

    # Both modes are then served from their own cache entries.
    client.get_personalized_recommendations(user_id=42)
    client.get_personalized_recommendations(user_id=42, deep=True)
    assert len(calls) == 3


def test_media_details_fetched_lazily_and_cached(monkeypatch):
    calls = []
    monkeypatch.setattr(anilist_module.requests, "post", _dispatcher(calls))
    client = AniListClient(token="tok")

    details = client.get_media_details(200)
    assert details["description"] == "A bold story\nSecond line & more"
    assert details["tags"][0]["name"] == "Female Lead"
    assert len(calls) == 1

    again = client.get_media_details(200)
    assert again == details
    assert len(calls) == 1  # cached: no second budget unit spent


def test_cache_invalidated_after_update_status(monkeypatch):
    calls = []
    monkeypatch.setattr(anilist_module.requests, "post", _dispatcher(calls))
    client = AniListClient(token="tok")

    client.get_personalized_recommendations(user_id=42)
    assert len(calls) == 2

    assert client.update_status(200, "PLANNING", 0) is True
    assert len(calls) == 3  # the mutation itself

    client.get_personalized_recommendations(user_id=42)
    assert len(calls) == 5  # lists + recommendations refetched once


def test_no_seeds_means_no_recommendations_request(monkeypatch):
    calls = []

    def fake_post(url, json=None, headers=None, timeout=None):
        calls.append(json)
        return _FakeResponse(
            {
                "data": {
                    alias: {"lists": [{"entries": []}]}
                    for alias in ("current", "completed", "planning", "dropped", "paused")
                }
            }
        )

    monkeypatch.setattr(anilist_module.requests, "post", fake_post)
    client = AniListClient(token="tok")

    assert client.get_personalized_recommendations(user_id=42) == []
    assert len(calls) == 1  # only the lists batch, no recommendations call


# ---------------------------------------------------------------------------
# Rate limiting
# ---------------------------------------------------------------------------

def test_429_raises_with_retry_after_and_never_retries(monkeypatch):
    calls = []

    def fake_post(url, json=None, headers=None, timeout=None):
        calls.append(json)
        return _FakeResponse(
            {},
            status_code=429,
            headers={
                "Retry-After": "42",
                "X-RateLimit-Remaining": "0",
                "X-RateLimit-Reset": str(int(time.time()) + 42),
            },
        )

    monkeypatch.setattr(anilist_module.requests, "post", fake_post)
    client = AniListClient(token="tok")

    with pytest.raises(AniListRateLimitError) as excinfo:
        client.get_personalized_recommendations(user_id=42)
    assert excinfo.value.retry_after == 42
    assert len(calls) == 1  # clean failure: no hammering the API


def test_429_keeps_historical_none_for_plain_queries(monkeypatch):
    def fake_post(url, json=None, headers=None, timeout=None):
        return _FakeResponse({}, status_code=429, headers={"Retry-After": "30"})

    monkeypatch.setattr(anilist_module.requests, "post", fake_post)
    client = AniListClient(token="tok")

    # Existing callers (validate_token, lists, …) still get None, not a crash.
    assert client.validate_token() is None


def test_empty_rate_budget_fails_before_any_request(monkeypatch):
    def fake_post(*args, **kwargs):  # pragma: no cover - must not be called
        raise AssertionError("no request should be attempted without budget")

    monkeypatch.setattr(anilist_module.requests, "post", fake_post)
    client = AniListClient(token="tok")
    client.rate_limit_remaining = 0
    client.rate_limit_reset = int(time.time()) + 30

    with pytest.raises(AniListRateLimitError) as excinfo:
        client.get_personalized_recommendations(user_id=42)
    assert 1 <= excinfo.value.retry_after <= 30


def test_budget_smaller_than_the_alias_batch_fails_before_any_request(monkeypatch):
    # AniList charges one budget unit per GraphQL alias (verified live),
    # so 4 remaining units cannot pay for the 5-alias lists batch.
    calls = []
    monkeypatch.setattr(anilist_module.requests, "post", _dispatcher(calls))
    client = AniListClient(token="tok")
    client.rate_limit_remaining = 4
    client.rate_limit_reset = int(time.time()) + 30

    with pytest.raises(AniListRateLimitError):
        client.get_personalized_recommendations(user_id=42)
    assert calls == []


def test_rate_limit_wait_seconds_estimates():
    client = AniListClient(token="tok")
    assert client.rate_limit_wait_seconds(needed=10) == 0  # unknown budget

    client.rate_limit_remaining = 25
    assert client.rate_limit_wait_seconds(needed=10) == 0  # covered

    client.rate_limit_remaining = 2
    client.rate_limit_reset = int(time.time()) + 30
    assert 29 <= client.rate_limit_wait_seconds(needed=10) <= 30

    # No Reset header (observed live): fall back to the 60 s window
    # measured from the last recorded response.
    client.rate_limit_reset = None
    client._rate_limit_observed_at = time.monotonic()
    assert 59 <= client.rate_limit_wait_seconds(needed=10) <= 60

    # A stale observation older than the window must not block forever.
    client._rate_limit_observed_at = time.monotonic() - 61
    assert client.rate_limit_wait_seconds(needed=10) == 0


def test_rate_limit_headers_are_recorded(monkeypatch):
    def fake_post(url, json=None, headers=None, timeout=None):
        return _FakeResponse(
            {"data": {"Viewer": {"id": 1, "name": "x"}}},
            headers={
                "X-RateLimit-Limit": "90",
                "X-RateLimit-Remaining": "57",
                "X-RateLimit-Reset": "1893456000",
            },
        )

    monkeypatch.setattr(anilist_module.requests, "post", fake_post)
    client = AniListClient(token="tok")

    assert client.validate_token()["id"] == 1
    assert client.rate_limit_remaining == 57
    assert client.rate_limit_limit == 90
    assert client.rate_limit_reset == 1893456000


# ---------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------

def _patched_handler(monkeypatch, action_index, stub_details=True):
    from autoflix_cli.handlers import anilist as handler

    monkeypatch.setattr(handler, "clear_screen", lambda: None)
    monkeypatch.setattr(handler, "print_header", lambda *a, **kw: None)
    monkeypatch.setattr(handler, "print_success", lambda *a, **kw: None)
    monkeypatch.setattr(handler, "print_error", lambda *a, **kw: None)
    monkeypatch.setattr(
        handler, "select_from_list", lambda options, prompt, **kw: action_index
    )
    monkeypatch.setattr("autoflix_cli.cli_utils.pause", lambda *a, **kw: None)
    # The detail sheet is stubbed here; it has its own tests below.
    if stub_details:
        monkeypatch.setattr(
            handler, "_show_recommendation_details", lambda reco: None
        )
    monkeypatch.setattr(handler, "confirm", lambda *a, **kw: True)
    return handler


def _recommendation_record(media_id=200, title="Reco Two Hundred"):
    return {
        "mediaId": media_id,
        "media": _media(media_id, title, coverImage=None, episodes=None),
        "sources": [],
    }


def test_handler_add_to_planning(monkeypatch):
    handler = _patched_handler(monkeypatch, action_index=1)
    updates = []
    monkeypatch.setattr(
        handler.anilist_client,
        "update_status",
        lambda media_id, status, progress=None: updates.append(
            (media_id, status, progress)
        )
        or True,
    )

    outcome = handler._handle_recommendation_actions(42, _recommendation_record())

    assert outcome == "planning"
    assert updates == [(200, "PLANNING", 0)]


def test_handler_watch_reuses_provider_flow_with_normalized_entry(monkeypatch):
    handler = _patched_handler(monkeypatch, action_index=0)
    watched = []
    monkeypatch.setattr(
        handler, "_continue_watching_entry", lambda uid, entry: watched.append(entry)
    )

    outcome = handler._handle_recommendation_actions(42, _recommendation_record())

    assert outcome == "watched"
    (entry,) = watched
    assert entry["mediaId"] == 200
    assert entry["progress"] == 0
    # Fields _continue_watching_entry indexes directly are guaranteed present.
    assert entry["media"]["coverImage"] == {}
    assert "episodes" in entry["media"]
    assert set(entry["media"]["title"]) == {"romaji", "english", "native"}


def test_browse_recommendations_fails_cleanly_when_rate_limited(monkeypatch):
    handler = _patched_handler(monkeypatch, action_index=0)
    warnings = []
    monkeypatch.setattr(handler, "print_warning", lambda msg: warnings.append(msg))
    monkeypatch.setattr(handler, "print_info", lambda *a, **kw: None)

    def raise_rate_limit(user_id):
        raise AniListRateLimitError(17)

    monkeypatch.setattr(
        handler.anilist_client,
        "get_personalized_recommendations",
        raise_rate_limit,
    )

    handler._browse_recommendations(42)  # must not raise
    assert warnings and "17s" in warnings[0]


def test_browse_deep_search_row_replaces_the_list(monkeypatch):
    handler = _patched_handler(monkeypatch, action_index=0)
    monkeypatch.setattr(handler, "print_info", lambda *a, **kw: None)
    monkeypatch.setattr(handler, "print_warning", lambda *a, **kw: None)

    shallow_list = [_recommendation_record(200, "Shallow Reco")]
    deep_list = [_recommendation_record(201, "Deep Reco")]

    def fake_get(user_id, deep=False):
        return list(deep_list if deep else shallow_list)

    monkeypatch.setattr(
        handler.anilist_client, "get_personalized_recommendations", fake_get
    )
    monkeypatch.setattr(
        handler.anilist_client, "rate_limit_wait_seconds", lambda needed=1: 0
    )

    seen_options = []

    def fake_select(options, prompt, **kw):
        seen_options.append(list(options))
        for idx, option in enumerate(options):
            if "Deep search" in option:
                return idx
        return len(options) - 1  # Back

    monkeypatch.setattr(handler, "select_from_list", fake_select)

    handler._browse_recommendations(42)

    assert any("Deep search" in o for o in seen_options[0])
    # After the deep search, the row is gone and Deep Reco is shown.
    assert not any("Deep search" in o for o in seen_options[-1])
    assert seen_options[-1][0].startswith("Deep Reco")


def test_deep_search_waits_only_after_confirm(monkeypatch):
    handler = _patched_handler(monkeypatch, action_index=0)
    monkeypatch.setattr(handler, "print_info", lambda *a, **kw: None)
    monkeypatch.setattr(
        handler.anilist_client, "rate_limit_wait_seconds", lambda needed=1: 12
    )
    waits = []
    monkeypatch.setattr(
        handler, "_wait_for_rate_limit", lambda s: waits.append(s) or True
    )
    monkeypatch.setattr(
        handler.anilist_client,
        "get_personalized_recommendations",
        lambda user_id, deep=False: [_recommendation_record()],
    )

    result = handler._deep_search(42)
    assert waits == [12]
    assert result and result[0]["mediaId"] == 200


def test_deep_search_declined_by_user_never_waits_or_fetches(monkeypatch):
    handler = _patched_handler(monkeypatch, action_index=0)
    monkeypatch.setattr(handler, "print_info", lambda *a, **kw: None)
    monkeypatch.setattr(
        handler.anilist_client, "rate_limit_wait_seconds", lambda needed=1: 12
    )
    monkeypatch.setattr(handler, "confirm", lambda *a, **kw: False)
    waits = []
    monkeypatch.setattr(
        handler, "_wait_for_rate_limit", lambda s: waits.append(s) or True
    )

    def forbidden_fetch(*a, **kw):  # pragma: no cover
        raise AssertionError("must not fetch after a declined wait")

    monkeypatch.setattr(
        handler.anilist_client, "get_personalized_recommendations", forbidden_fetch
    )

    assert handler._deep_search(42) is None
    assert waits == []


def test_wait_for_rate_limit_sleeps_in_slices_and_aborts_cleanly(monkeypatch):
    handler = _patched_handler(monkeypatch, action_index=0)
    monkeypatch.setattr(handler, "print_info", lambda *a, **kw: None)
    monkeypatch.setattr(handler, "print_warning", lambda *a, **kw: None)

    sleeps = []

    class _FakeTime:
        @staticmethod
        def sleep(seconds):
            sleeps.append(seconds)

    monkeypatch.setattr(handler, "time", _FakeTime)
    assert handler._wait_for_rate_limit(12) is True
    assert sleeps == [5, 5, 2]

    class _AbortingTime:
        @staticmethod
        def sleep(seconds):
            raise KeyboardInterrupt

    monkeypatch.setattr(handler, "time", _AbortingTime)
    assert handler._wait_for_rate_limit(12) is False


def test_show_details_prints_description_tags_and_studio(monkeypatch):
    handler = _patched_handler(monkeypatch, action_index=0, stub_details=False)
    infos = []
    monkeypatch.setattr(handler, "print_info", lambda msg: infos.append(msg))
    monkeypatch.setattr(handler, "print_warning", lambda *a, **kw: None)

    printed = []

    class _FakeConsole:
        @staticmethod
        def print(*a, **kw):
            printed.append(a[0] if a else "")

    monkeypatch.setattr(handler, "console", _FakeConsole)
    details = {
        "description": "A bold story\nSecond line",
        "genres": ["Action", "Drama"],
        "tags": [
            {"name": "Female Lead", "rank": 80},
            {"name": "School", "rank": 60},
        ],
        "averageScore": 82,
        "popularity": 999,
        "episodes": 12,
        "duration": 24,
        "format": "TV",
        "status": "FINISHED",
        "seasonYear": 2024,
        "season": "SPRING",
        "source": "MANGA",
        "studios": {"nodes": [{"name": "Studio X"}]},
        "nextAiringEpisode": None,
    }
    monkeypatch.setattr(
        handler.anilist_client, "get_media_details", lambda media_id: details
    )

    result = handler._show_recommendation_details(_recommendation_record())

    assert result == details
    assert any("A bold story" in p for p in printed)
    assert any("Female Lead (80%)" in i for i in infos)
    assert any("Studio X" in i for i in infos)
    assert any("999 members" in i for i in infos)


def test_show_details_falls_back_to_basic_info_when_rate_limited(monkeypatch):
    handler = _patched_handler(monkeypatch, action_index=0, stub_details=False)
    infos = []
    warnings = []
    monkeypatch.setattr(handler, "print_info", lambda msg: infos.append(msg))
    monkeypatch.setattr(handler, "print_warning", lambda msg: warnings.append(msg))

    def raise_rate(media_id):
        raise AniListRateLimitError(9)

    monkeypatch.setattr(handler.anilist_client, "get_media_details", raise_rate)

    result = handler._show_recommendation_details(_recommendation_record())

    assert result is None
    assert warnings and "rate limit" in warnings[0]
    # Basic fields from the candidate batch are still shown.
    assert any("Action" in i for i in infos)
