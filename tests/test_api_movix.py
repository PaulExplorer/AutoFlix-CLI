"""Movix is a text-search provider like the others: it must answer through
``api.search``/``api.get`` and the flags CLI, not only interactive menus."""

import json

import pytest

import autoflix_cli.api as af
from autoflix_cli.cli import _build_parser, run_cli
from autoflix_cli.scraping.objects import SearchResult


def _no_network(monkeypatch):
    monkeypatch.setattr(
        af.movix_scraper, "get_website_url", lambda: "https://movix.example"
    )


def _entry(source="Movix · Bravo", url="https://cdn.example/stream.m3u8"):
    return {"source": source, "url": url, "type": "M3U8", "headers": {}}


def test_movix_registered_and_inferred():
    assert "movix" in af.PROVIDERS
    assert af._infer_provider("movix:603:movie") == "movix"
    # A real Movix-instance URL is not a pseudo-url: never guessed as Movix.
    assert af._infer_provider("https://movix.ninja/movie/603") is None


def test_search_movix_single_provider(monkeypatch):
    _no_network(monkeypatch)
    monkeypatch.setattr(
        af.movix_scraper,
        "search",
        lambda query: [
            SearchResult("Matrix (1999)", "movix:603:movie", "", [], "603:movie")
        ],
    )

    hits = af.search("matrix", provider="movix")

    assert [(h.provider, h.url) for h in hits] == [("movix", "movix:603:movie")]


def test_get_movie_carry_title_and_players(monkeypatch):
    _no_network(monkeypatch)
    calls = {}

    def fake_streams(tmdb_id, is_movie=True, season=None, episode=None, imdb_id=None):
        calls.update(
            tmdb_id=tmdb_id, is_movie=is_movie, season=season, episode=episode
        )
        return [_entry(), _entry("Movix · FStream", "https://embed.example/e/1")]

    monkeypatch.setattr(af.movix_scraper.movix, "streams", fake_streams)

    content = af.get(af.Result("movix", "Matrix (1999)", "movix:603:movie"))

    assert content.kind == "movie"
    assert content.title == "Matrix (1999)"
    assert [p.url for p in content.players] == [
        "https://cdn.example/stream.m3u8",
        "https://embed.example/e/1",
    ]
    assert all(p.provider == "movix" for p in content.players)
    assert calls == {"tmdb_id": 603, "is_movie": True, "season": None, "episode": None}


def test_get_series_season_episode_chain(monkeypatch):
    _no_network(monkeypatch)
    monkeypatch.setattr(
        af.movix_scraper,
        "season_map",
        lambda tmdb_id, imdb_id=None: {
            1: [(1, "Pilot"), (2, "Second")],
            2: [(1, "Return")],
        },
    )
    monkeypatch.setattr(
        af.movix_scraper.movix, "streams", lambda *a, **k: [_entry()]
    )

    series = af.get("movix:603:tv")
    assert series.kind == "series"
    assert [(s.title, s.url) for s in series.seasons] == [
        ("Season 1", "movix:603:tv:1"),
        ("Season 2", "movix:603:tv:2"),
    ]

    season = af.get(series.seasons[0])
    assert season.kind == "season"
    assert [(e.title, e.url) for e in season.seasons[0].episodes] == [
        ("Pilot", "movix:603:tv:1:1"),
        ("Second", "movix:603:tv:1:2"),
    ]

    episode = af.get(season.seasons[0].episodes[1])
    assert isinstance(episode, af.Episode)
    assert episode.title == "S01E02"
    assert [p.url for p in episode.players] == ["https://cdn.example/stream.m3u8"]


def test_get_imdb_movie_resolves_tmdb_lazily(monkeypatch):
    _no_network(monkeypatch)
    monkeypatch.setattr(
        af.movix_scraper.metadata, "find_tmdb_id", lambda imdb_id, is_movie=None: 603
    )
    seen = {}
    monkeypatch.setattr(
        af.movix_scraper.movix,
        "streams",
        lambda tmdb_id, **k: seen.update(tmdb_id=tmdb_id, **k) or [_entry()],
    )

    content = af.get("movix:tt0133093:movie")

    assert content.kind == "movie"
    assert seen["tmdb_id"] == 603
    assert seen["imdb_id"] == "tt0133093"


@pytest.mark.parametrize(
    "url",
    ["movix:603", "movix:603:movie:1", "movix:603:tv:x", "movix::movie"],
)
def test_get_invalid_movix_url(monkeypatch, url):
    _no_network(monkeypatch)
    with pytest.raises(ValueError, match="Movix"):
        af.get(url)


def test_get_unresolvable_imdb_id(monkeypatch):
    _no_network(monkeypatch)
    monkeypatch.setattr(
        af.movix_scraper.metadata, "find_tmdb_id", lambda *a, **k: None
    )
    with pytest.raises(ValueError, match="TMDB id"):
        af.get("movix:tt0000000:movie")


def test_cli_providers_and_help_include_movix(capsys):
    assert run_cli(["--providers", "--json"]) == 0
    assert "movix" in json.loads(capsys.readouterr().out)
    assert "movix" in _build_parser().format_help()
