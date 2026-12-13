"""Movix catalogs are plain JSON: these tests pin each response shape.

Every payload below is a trimmed copy of a real answer from a public Movix
instance, so a shape change upstream fails here before it reaches the menu.
Discovery is tested separately: the landing page given by the portal must lead
to the official domain even when it is surrounded by clone domains.
"""

import autoflix_cli.scraping.movix as movix_module
from autoflix_cli.handlers import movix as movix_handler
from autoflix_cli.scraping.movix import MovixClient


def _client(monkeypatch, payloads):
    client = MovixClient()

    def fake_get(path, params=None, timeout=None):
        for marker, payload in payloads.items():
            if marker in path:
                return payload
        return None

    monkeypatch.setattr(client, "_get", fake_get)
    return client


def test_movie_catalogs_are_merged_in_priority_order(monkeypatch):
    client = _client(
        monkeypatch,
        {
            "/api/purstream/movie/603/stream": {
                "sources": [
                    {
                        "url": "https://free.example/movies/603/master.m3u8",
                        "name": "pulse | 1080p | MULTI",
                        "format": "m3u8",
                    }
                ]
            },
            "/api/fstream/movie/603": {
                "players": {
                    "VFQ": [
                        {
                            "url": "https://fsvid.lol/e/a",
                            "name": "Premium",
                            "quality": "HD",
                        }
                    ],
                    "Default": [{"url": "https://vidzy.org/e/b", "name": "Vidzy"}],
                }
            },
            "/api/wiflix/movie/603": {
                "players": {
                    "vf": [
                        {"name": "voe.sx", "url": "https://voe.sx/e/c", "episode": 1}
                    ],
                    "vostfr": [{"name": "uqload.vc", "url": "https://uqload.vc/e/d"}],
                }
            },
            "/api/cpasmal/movie/603": {
                "links": {"vf": [{"server": "voe", "url": "https://voe.sx/e/e"}]}
            },
            "/api/links/movie/603": {
                "data": {
                    "links": ["https://bysebuho.com/e/f", {"url": "https://neo/e/g"}]
                }
            },
            "/api/imdb/movie/tt0133093": {
                "player_links": [
                    {
                        "player": "Dropload",
                        "link": "https://dr0pstream.com/e/h",
                        "is_hd": False,
                    }
                ]
            },
        },
    )

    streams = client.streams(603, is_movie=True, imdb_id="tt0133093")

    assert [stream["source"] for stream in streams] == [
        "Movix · Bravo · pulse",
        "Movix · FStream · Premium",
        "Movix · FStream · Vidzy",
        "Movix · Lynx · voe.sx",
        "Movix · Lynx · uqload.vc",
        "Movix · Cpasmal · voe",
        "Movix · Community",
        "Movix · Community",
        "Movix · FrenchStream · Dropload",
    ]

    direct = streams[0]
    assert direct["type"] == "M3U8"
    assert direct["quality"] == "1080p"
    assert direct["language"] == "MULTI"
    # A direct playlist carries the Referer of its own origin.
    assert direct["headers"] == {"Referer": "https://free.example/"}

    assert streams[1]["language"] == "VF"
    assert streams[2]["language"] == "?"
    assert streams[4]["language"] == "VOSTFR"


def test_duplicate_urls_keep_the_first_catalog(monkeypatch):
    client = _client(
        monkeypatch,
        {
            "/api/purstream/movie/1/stream": {
                "sources": [{"url": "https://same.example/a.m3u8", "name": "auto"}]
            },
            "/api/fstream/movie/1": {
                "players": {"VF": [{"url": "https://same.example/a.m3u8"}]}
            },
        },
    )

    streams = client.streams(1, is_movie=True)

    assert len(streams) == 1
    assert streams[0]["source"].startswith("Movix · Bravo")


def test_fstream_tv_reads_one_episode_and_its_language_buckets(monkeypatch):
    client = _client(
        monkeypatch,
        {
            "/api/fstream/tv/1399/season/1": {
                "episodes": {
                    "1": {
                        "languages": {
                            "VF": [{"url": "https://fsvid.lol/e/s1e1", "episode": 1}],
                            "VOSTFR": [
                                {"url": "https://uqload.vc/e/s1e1", "episode": 1}
                            ],
                            "VOENG": [],
                        }
                    },
                    "2": {"languages": {"VF": [{"url": "https://fsvid.lol/e/s1e2"}]}},
                }
            }
        },
    )

    streams = client._fstream_tv(1399, 1, 1)

    assert [stream["language"] for stream in streams] == ["VF", "VOSTFR"]
    assert all("s1e2" not in stream["url"] for stream in streams)


def test_wiflix_tv_uses_the_season_route(monkeypatch):
    client = _client(
        monkeypatch,
        {
            "/api/wiflix/tv/1399/2": {
                "episodes": {
                    "3": {"vf": [{"name": "voe.sx", "url": "https://voe.sx/e/x"}]}
                }
            }
        },
    )

    streams = client._wiflix_tv(1399, 2, 3)

    assert len(streams) == 1
    assert streams[0]["language"] == "VF"


def test_frenchstream_tv_matches_season_and_episode(monkeypatch):
    client = _client(
        monkeypatch,
        {
            "/api/imdb/tv/tt0944947": {
                "series": [
                    {
                        "seasons": [
                            {
                                "number": 1,
                                "episodes": [
                                    {
                                        "number": "1",
                                        "versions": {
                                            "vf": {
                                                "title": "Épisode 1",
                                                "players": [
                                                    {
                                                        "name": "frembed.rest",
                                                        "link": "https://frembed.rest/e/1",
                                                    }
                                                ],
                                            }
                                        },
                                    }
                                ],
                            }
                        ]
                    }
                ]
            }
        },
    )

    streams = client._frenchstream_tv("tt0944947", 1, 1)

    assert len(streams) == 1
    assert streams[0]["source"] == "Movix · FrenchStream · frembed.rest"
    assert streams[0]["language"] == "VF"
    assert streams[0]["type"] == "Player"


def test_community_links_are_filtered_by_episode(monkeypatch):
    client = _client(
        monkeypatch,
        {
            "/api/links/tv/1399": {
                "data": [
                    {
                        "season_number": 1,
                        "episode_number": 1,
                        "links": [
                            "https://a.example/e/1",
                            {"url": "https://b.example/e/1"},
                        ],
                    },
                    {
                        "season_number": 1,
                        "episode_number": 2,
                        "links": ["https://a.example/e/2"],
                    },
                ]
            }
        },
    )

    streams = client._links_tv(1399, 1, 1)

    assert [stream["url"] for stream in streams] == [
        "https://a.example/e/1",
        "https://b.example/e/1",
    ]


def test_tv_without_season_skips_every_catalog(monkeypatch):
    client = _client(monkeypatch, {})

    def boom(path, params=None, timeout=None):
        raise AssertionError("no request expected")

    monkeypatch.setattr(client, "_get", boom)

    assert client.streams(1399, is_movie=False) == []


class _FakeResponse:
    def __init__(self, text):
        self.status_code = 200
        self.text = text


def test_discovery_reads_the_official_link_before_clone_domains(monkeypatch):
    landing = (
        '<a href="https://movix.ninja/">official</a>'
        "<p>clones: movix.tax movix.paris movix.news</p>"
    )
    monkeypatch.setattr(
        movix_module, "_http_get", lambda url, **kwargs: _FakeResponse(landing)
    )

    origins = MovixClient._candidates("https://movix.online")

    assert origins[0] == "https://movix.online"
    assert origins[1] == "https://movix.ninja"
    assert "https://movix.tax" in origins


def test_is_movix_host_rejects_lookalikes():
    assert MovixClient._is_movix_host("movix.ninja")
    assert MovixClient._is_movix_host("api.movix.ninja")
    assert not MovixClient._is_movix_host("movix.js")
    assert not MovixClient._is_movix_host("notmovix.com")
    assert not MovixClient._is_movix_host("movix")


def test_website_url_falls_back_to_the_portal(monkeypatch):
    client = MovixClient()
    client.portal = "https://portal.example"
    monkeypatch.setattr(MovixClient, "_candidates", staticmethod(lambda portal: []))
    monkeypatch.setattr(movix_module, "movix", client)

    assert movix_module.get_website_url() == "https://portal.example"


def test_search_returns_both_media_types(monkeypatch):
    def fake_search(title, is_movie):
        if is_movie:
            return [{"tmdb_id": 603, "title": "Matrix", "year": 1999}]
        return [{"tmdb_id": 1399, "title": "Game of Thrones", "year": 2011}]

    monkeypatch.setattr(movix_module.metadata, "search_titles", fake_search)

    results = movix_module.search("matrix")

    assert [result.title for result in results] == [
        "Matrix (1999)",
        "Game of Thrones (2011)",
    ]
    assert [result.url for result in results] == ["movix:603:movie", "movix:1399:tv"]


def test_search_falls_back_to_cinemeta_imdb_ids(monkeypatch):
    monkeypatch.setattr(movix_module.metadata, "search_titles", lambda *a, **k: [])
    monkeypatch.setattr(
        movix_module.metadata,
        "cinemeta_candidates",
        lambda query, is_movie=None, year=None: [
            {
                "imdb_id": "tt1" if is_movie else "tt2",
                "title": query,
                "year": 2022,
                "is_movie": is_movie,
            }
        ],
    )

    results = movix_module.search("mercredi")

    assert [result.url for result in results] == [
        "movix:tt1:movie",
        "movix:tt2:tv",
    ]


def test_display_title_marks_movies_and_seasons():
    assert movix_handler._display_title("Matrix", True, None, None) == "Matrix (Movie)"
    assert movix_handler._display_title("Show", False, 2, 3) == "Show - S02E03"


def test_season_map_prefers_tmdb_numbers(monkeypatch):
    monkeypatch.setattr(movix_handler.metadata, "tmdb_seasons", lambda tmdb_id: [1])
    monkeypatch.setattr(
        movix_handler.metadata,
        "tmdb_season_episodes",
        lambda tmdb_id, season: [{"episode": 1, "name": "TMDB"}],
    )

    def boom(*args, **kwargs):
        raise AssertionError("Cinemeta should not be needed")

    monkeypatch.setattr(movix_handler.metadata, "cinemeta_meta", boom)

    assert movix_handler._season_map(1, "tt1") == {1: [(1, "TMDB")]}


def test_season_map_falls_back_to_cinemeta(monkeypatch):
    monkeypatch.setattr(movix_handler.metadata, "tmdb_seasons", lambda tmdb_id: [])
    monkeypatch.setattr(
        movix_handler.metadata,
        "cinemeta_meta",
        lambda imdb_id, is_movie=None: {
            "videos": [
                {"season": 1, "episode": 2, "name": "Ep 2"},
                {"season": 0, "episode": 1, "name": "Special"},
                {"season": 1, "episode": 1, "name": "Ep 1"},
            ]
        },
    )

    season_map = movix_handler._season_map(603, "tt1")

    assert season_map == {1: [(1, "Ep 1"), (2, "Ep 2")]}


def _stream(url, rtype="Player", quality="HD", language="VF"):
    return {
        "source": "Movix · Test",
        "url": url,
        "type": rtype,
        "quality": quality,
        "language": language,
        "headers": {},
    }


def test_probe_entry_checks_direct_links_as_is(monkeypatch):
    calls = {}

    def fake_probe(url, headers, direct=False):
        calls.update(url=url, direct=direct)
        return {
            "ok": True,
            "kind": "hls",
            "heights": [1080],
            "bandwidths": [5],
            "size": 0,
        }

    monkeypatch.setattr(movix_handler.stream_probe, "probe_stream", fake_probe)

    verdict = movix_handler._probe_entry(
        _stream("https://cdn.example/master.m3u8", "M3U8")
    )

    assert calls["direct"] is True
    assert verdict["ok"] is True
    assert verdict["heights"] == [1080]
    assert verdict["resolved"] is None


def test_probe_entry_resolves_embeds_once(monkeypatch):
    from types import SimpleNamespace

    resolved = SimpleNamespace(
        ok=True,
        heights=[720],
        bandwidths=[2],
        error=None,
        elapsed=1.2,
        kind="hls",
        stream_url="https://cdn.example/e.m3u8",
        headers={},
    )
    calls = {}

    def fake_resolve(name, url, headers):
        calls.update(name=name, url=url)
        return resolved

    monkeypatch.setattr(movix_handler.stream_probe, "resolve_source", fake_resolve)

    verdict = movix_handler._probe_entry(_stream("https://fsvid.lol/e/a"))

    assert calls == {"name": "Movix · Test", "url": "https://fsvid.lol/e/a"}
    assert verdict["ok"] is True
    assert verdict["resolved"] is resolved


def test_link_checker_attaches_verdicts(monkeypatch):
    entries = [_stream(f"https://e.example/{index}") for index in range(3)]
    monkeypatch.setattr(
        movix_handler,
        "_probe_entry",
        lambda entry: {
            "ok": True,
            "heights": [],
            "bandwidths": [],
            "error": None,
            "elapsed": 0.0,
            "resolved": None,
        },
    )

    checker = movix_handler._LinkChecker(entries).start()

    assert checker.wait(2)
    assert checker.is_done()
    assert all(entry["probe"]["ok"] for entry in entries)


def test_link_checker_keeps_a_failing_probe_dead(monkeypatch):
    entry = _stream("https://e.example/1")

    def boom(target):
        raise RuntimeError("down")

    monkeypatch.setattr(movix_handler, "_probe_entry", boom)

    checker = movix_handler._LinkChecker([entry]).start()

    assert checker.wait(2)
    assert entry["probe"]["ok"] is False
    assert "down" in entry["probe"]["error"]


def test_checked_ranked_puts_best_quality_first():
    entries = [
        {**_stream("u720"), "probe": {"ok": True, "heights": [720], "bandwidths": []}},
        {
            **_stream("u1080"),
            "probe": {"ok": True, "heights": [1080], "bandwidths": []},
        },
        {**_stream("dead"), "probe": {"ok": False, "heights": [], "error": "HTTP 403"}},
    ]

    assert [entry["url"] for entry in movix_handler._checked_ranked(entries)] == [
        "u1080",
        "u720",
    ]


def test_probe_marker_shows_the_verdict():
    assert movix_handler._probe_marker({}) == ""
    assert movix_handler._probe_marker({"probe": {"ok": True}}) == " ✓"
    assert (
        movix_handler._probe_marker({"probe": {"ok": False, "error": "HTTP 403"}})
        == " ✗ 403"
    )
    assert (
        movix_handler._probe_marker(
            {"probe": {"ok": False, "error": "Timeout: timed out"}}
        )
        == " ✗ timeout"
    )


def test_select_stream_lists_auto_first_and_maps_entries(monkeypatch):
    entries = [_stream("https://e.example/1"), _stream("https://e.example/2")]
    captured = {}

    def fake_select(options, prompt, refresher=None, **kwargs):
        captured["options"] = options
        return 2  # second stream, after the Auto row

    monkeypatch.setattr(movix_handler, "select_from_list", fake_select)

    selection = movix_handler._select_stream(entries, checker=None, live_menu=False)

    assert captured["options"][0] == movix_handler.AUTO_OPTION
    assert captured["options"][-1] == "← Back"
    assert selection is entries[1]


def test_select_stream_returns_none_on_back(monkeypatch):
    entries = [_stream("https://e.example/1")]

    def fake_select(options, prompt, refresher=None, **kwargs):
        assert options[0] != movix_handler.AUTO_OPTION
        return len(options) - 1

    monkeypatch.setattr(movix_handler, "select_from_list", fake_select)

    assert movix_handler._select_stream(entries, None, False) is None


def test_play_entry_reuses_the_resolved_embed(monkeypatch):
    from types import SimpleNamespace

    resolved = SimpleNamespace(headers={"Referer": "https://embed/"})
    calls = {}
    monkeypatch.setattr(
        movix_handler,
        "play_video",
        lambda url, **kwargs: calls.update(url=url, **kwargs) or True,
    )

    selection = {**_stream("https://embed/e/1"), "probe": {"resolved": resolved}}

    assert movix_handler._play_entry(selection, None, "Title")
    assert calls["url"] == "https://embed/e/1"
    assert calls["resolved"] is resolved
    assert calls["headers"] == {"Referer": "https://embed/"}


def test_play_entry_plays_a_direct_link(monkeypatch):
    calls = {}
    monkeypatch.setattr(
        movix_handler,
        "play_video",
        lambda url, **kwargs: calls.update(url=url, **kwargs) or True,
    )

    assert movix_handler._play_entry(
        _stream("https://cdn/x.m3u8", "M3U8"), None, "Title"
    )
    assert calls["is_direct"] is True
    assert calls["is_mp4"] is False
    assert "resolved" not in calls


def test_play_auto_source_launches_the_best_without_menu(monkeypatch):
    entry = {
        **_stream("https://cdn/x.m3u8", "M3U8"),
        "probe": {"ok": True, "heights": [1080], "bandwidths": []},
    }
    fallback = {
        **_stream("https://cdn/y.m3u8", "M3U8"),
        "probe": {"ok": True, "heights": [720], "bandwidths": []},
    }

    class _FakeChecker:
        total = 2

        def __init__(self, entries):
            pass

        def start(self):
            return self

        def stop(self):
            pass

        def wait(self, timeout=None):
            return True

        def is_done(self):
            return True

        def pending(self):
            return 0

    monkeypatch.setattr(movix_handler, "_LinkChecker", _FakeChecker)
    monkeypatch.setattr(
        movix_handler.movix, "streams", lambda *a, **k: [fallback, entry]
    )
    monkeypatch.setattr(movix_handler.tracker, "get_auto_source", lambda: True)
    monkeypatch.setattr(movix_handler, "_pick_subtitles", lambda *a, **k: None)
    monkeypatch.setattr(movix_handler.tracker, "save_progress", lambda **k: None)
    played = {}

    def fake_play(selection, tracks, title):
        played["url"] = selection["url"]
        return True

    monkeypatch.setattr(movix_handler, "_play_entry", fake_play)

    def no_menu(*args, **kwargs):
        raise AssertionError("the stream menu must not be shown")

    monkeypatch.setattr(movix_handler, "_select_stream", no_menu)

    assert movix_handler._play("Matrix", 603, None, True)
    assert played["url"] == "https://cdn/x.m3u8"
