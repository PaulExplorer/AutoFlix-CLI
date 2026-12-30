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


def _seed_entry(media_id, score, title="Seed"):
    return {
        "mediaId": media_id,
        "score": score,
        "progress": 12,
        "media": {
            "id": media_id,
            "title": {"romaji": title, "english": title},
            "episodes": 12,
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
            "dropped": {"lists": [{"entries": [{"mediaId": 101}]}]},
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
        raise AssertionError(f"unexpected AniList query: {query[:80]}")

    return fake_post


# ---------------------------------------------------------------------------
# Seed selection
# ---------------------------------------------------------------------------

def test_seed_selection_picks_highest_scored_first():
    lists = {
        "CURRENT": [_seed_entry(1, 70), _seed_entry(2, 95)],
        "COMPLETED": [_seed_entry(3, 80), _seed_entry(4, None)],
    }
    seeds = _select_seed_entries(lists)
    assert [s["mediaId"] for s in seeds] == [2, 3, 1]


def test_seed_selection_falls_back_to_recent_completed_when_unscored():
    lists = {
        "CURRENT": [_seed_entry(1, None)],
        "COMPLETED": [_seed_entry(2, 0), _seed_entry(3, None), _seed_entry(4, None)],
    }
    seeds = _select_seed_entries(lists)
    # COMPLETED first, capped at the fallback count.
    assert [s["mediaId"] for s in seeds] == [2, 3, 4]


# ---------------------------------------------------------------------------
# Aggregation
# ---------------------------------------------------------------------------

def test_aggregate_weights_dedupes_and_excludes_known():
    seeds = [_seed_entry(1, 90, "Seed A"), _seed_entry(2, 80, "Seed B")]
    batch = _recommendations_payload()["data"]
    known = {1, 2, 3, 100, 101}

    recos = _aggregate_recommendations(batch, seeds, known)

    # 200: 10*0.9 + 5*0.8 = 13 ; 202: 7*0.8 = 5.6
    assert [r["mediaId"] for r in recos] == [200, 202]
    top = recos[0]
    assert top["total_rating"] == 15
    assert [s["title"] for s in top["sources"]] == ["Seed A", "Seed B"]
    # The already-planned, null and manga recommendations were dropped.
    assert all(r["mediaId"] not in known for r in recos)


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

    # Second call is served from the session cache: zero new requests.
    again = client.get_personalized_recommendations(user_id=42)
    assert again == recos
    assert len(calls) == 2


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

def _patched_handler(monkeypatch, action_index):
    from autoflix_cli.handlers import anilist as handler

    monkeypatch.setattr(handler, "clear_screen", lambda: None)
    monkeypatch.setattr(handler, "print_header", lambda *a, **kw: None)
    monkeypatch.setattr(handler, "print_success", lambda *a, **kw: None)
    monkeypatch.setattr(handler, "print_error", lambda *a, **kw: None)
    monkeypatch.setattr(
        handler, "select_from_list", lambda options, prompt, **kw: action_index
    )
    monkeypatch.setattr("autoflix_cli.cli_utils.pause", lambda *a, **kw: None)
    return handler


def _recommendation_record():
    return {
        "mediaId": 200,
        "media": _media(200, "Reco Two Hundred", coverImage=None, episodes=None),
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
