import threading

from autoflix_cli.config_loader import (
    AsyncConfig,
    load_config,
    load_config_async,
    strip_json_comments,
    strip_trailing_commas,
)


def test_strip_json_comments():
    raw = """
    {
        // line comment
        "a": 1, /* block
        comment */
        "b": "http://not-a-comment.com", // trailing
    }
    """
    cleaned = strip_json_comments(raw)
    assert "//" not in cleaned.replace("http://", "")
    assert "/*" not in cleaned


def test_strip_trailing_commas():
    assert strip_trailing_commas('{"a": 1,}') == '{"a": 1}'
    assert strip_trailing_commas("[1, 2,]") == "[1, 2]"


def test_load_config_precedence(monkeypatch):
    import autoflix_cli.config_loader as cl

    monkeypatch.setattr(
        cl, "load_remote_jsonc", lambda url, default: {"a": 2, "b": {"x": 2}}
    )
    monkeypatch.setattr(
        cl, "load_local_jsonc", lambda path, default=None: {"b": {"y": 3}}
    )

    config = load_config(
        "https://example.com/config.jsonc",
        {"a": 1, "b": {"x": 1, "z": 1}, "c": 3},
        "/some/local.jsonc",
    )

    # local overrides remote at the top level (shallow), remote overrides
    # default, and the merged result deep-merges with the defaults.
    assert config == {"a": 2, "b": {"x": 1, "z": 1, "y": 3}, "c": 3}


def test_load_config_without_local(monkeypatch):
    import autoflix_cli.config_loader as cl

    monkeypatch.setattr(cl, "load_remote_jsonc", lambda url, default: {"a": 2})
    config = load_config("https://example.com/c.jsonc", {"a": 1, "b": 9})
    assert config == {"a": 2, "b": 9}


def test_async_config_starts_with_defaults_then_applies_remote(monkeypatch):
    import autoflix_cli.config_loader as cl

    release = threading.Event()
    called_quiet = []

    def slow_remote(url, default, *, quiet=False):
        called_quiet.append(quiet)
        release.wait(timeout=2)
        return {"a": 2, "b": {"x": 2}, "extra": "remote"}

    monkeypatch.setattr(cl, "load_remote_jsonc", slow_remote)
    monkeypatch.setattr(cl, "load_local_jsonc", lambda path, default=None: {"b": {"y": 3}})

    target = {}
    loader = load_config_async(
        target,
        "https://example.com/config.jsonc",
        {"a": 1, "b": {"x": 1, "z": 1}, "c": 3},
        "/some/local.jsonc",
    )

    # Immediately available from defaults + local without waiting for remote
    assert target == {"a": 1, "b": {"x": 1, "z": 1, "y": 3}, "c": 3}

    release.set()
    returned = loader.wait(timeout=2)

    assert returned is target
    assert loader.is_ready()
    assert called_quiet == [True]
    assert target == {
        "a": 2,
        "b": {"x": 1, "z": 1, "y": 3},
        "c": 3,
        "extra": "remote",
    }


def test_async_config_unblocks_even_if_remote_raises(monkeypatch):
    import autoflix_cli.config_loader as cl

    def failing_remote(url, default, *, quiet=False):
        raise RuntimeError("boom")

    monkeypatch.setattr(cl, "load_remote_jsonc", failing_remote)
    monkeypatch.setattr(cl, "load_local_jsonc", lambda path, default=None: {})

    target = {}
    loader = AsyncConfig(target, "https://example.com/c.jsonc", {"a": 1}, None)
    loader.wait(timeout=2)

    assert loader.is_ready()
    assert target == {"a": 1}


def test_portals_consumers_wait_and_read_updated_portals(monkeypatch):
    from autoflix_cli.scraping import (
        anime_sama,
        coflix,
        config,
        french_stream,
        voiranime,
    )
    from autoflix_cli.scraping.goldenanime import AnimeExtractor
    from autoflix_cli.scraping.goldenms import MediaExtractor
    from autoflix_cli.scraping.megaplay import MegaPlayExtractor
    from autoflix_cli.scraping.meowtv import MeowTVExtractor

    wait_calls = 0

    def fake_wait(timeout=None):
        nonlocal wait_calls
        wait_calls += 1
        return config.portals

    monkeypatch.setattr(config, "wait_portals", fake_wait)
    monkeypatch.setattr(french_stream, "wait_portals", fake_wait)
    monkeypatch.setattr(voiranime, "wait_portals", fake_wait)
    monkeypatch.setattr(coflix, "wait_portals", fake_wait)
    monkeypatch.setattr(anime_sama, "wait_portals", fake_wait)

    # Instantiate extractors: must NOT block/wait on portals at __init__ time
    ga = AnimeExtractor()
    gm = MediaExtractor()
    mtv = MeowTVExtractor()
    mp = MegaPlayExtractor()
    assert wait_calls == 0

    monkeypatch.setitem(config.portals, "aniwatch", "https://aniwatch.updated")
    monkeypatch.setitem(config.portals, "vidlink", "https://vidlink.updated")
    monkeypatch.setitem(config.portals, "meowtv", "https://meowtv.updated/")
    monkeypatch.setitem(config.portals, "megaplay", "https://megaplay.updated/")
    monkeypatch.setitem(config.portals, "french-stream", "https://fs.updated/")

    assert ga.bases[0] == "https://aniwatch.updated"
    assert gm.vidlink_api == "https://vidlink.updated"
    assert mtv.api == "https://meowtv.updated"
    assert mp.base == "https://megaplay.updated"
    assert wait_calls == 4

    # Explicit override skips wait_portals
    ga.bases = ["https://override"]
    assert ga.bases == ["https://override"]
    assert wait_calls == 4

    # french_stream resolves lazily from current portals rather than import-time value
    monkeypatch.setattr(french_stream, "website_origin", "")
    assert french_stream.get_website_url() == "https://fs.updated"
    assert french_stream.website_origin == "https://fs.updated"
    assert wait_calls == 5

    # Default arguments on get_website_url do not freeze old portal values
    seen_portals = []

    def fake_voir_get(url, timeout=20):
        seen_portals.append(url)
        raise RuntimeError("stop")

    monkeypatch.setitem(config.portals, "voiranime", "https://voir.updated")
    monkeypatch.setattr(voiranime, "website_origin", "")
    monkeypatch.setattr(voiranime.scraper, "get", fake_voir_get)
    voiranime.get_website_url()
    assert seen_portals == ["https://voir.updated"]
    assert wait_calls == 6


def test_player_dispatch_waits_for_async_config(monkeypatch):
    from autoflix_cli.scraping import player

    players_waits = 0
    kaka_waits = 0

    def fake_wait_players(timeout=None):
        nonlocal players_waits
        players_waits += 1
        return player.players

    def fake_wait_kaka(timeout=None):
        nonlocal kaka_waits
        kaka_waits += 1
        return player.kakaflix_players

    monkeypatch.setattr(player, "wait_players", fake_wait_players)
    monkeypatch.setattr(player._kakaflix_loader, "wait", fake_wait_kaka)

    assert player.is_supported("https://vidoza.net/e/123") is True
    assert players_waits == 1
    assert kaka_waits == 0

    assert player.is_supported("https://kakaflix.example/moon2/123") is True
    assert kaka_waits == 1

    player.match_player_config("https://vidoza.net/e/123")
    assert players_waits == 2

    assert player.get_hls_link("https://unknown-host.invalid/e/1") is None
    assert players_waits == 3
