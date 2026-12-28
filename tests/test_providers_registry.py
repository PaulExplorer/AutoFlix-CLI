"""Registry invariants + proof that a new provider needs no other edits."""

from types import SimpleNamespace

import pytest

from autoflix_cli import api
from autoflix_cli.defaults import DEFAULT_SOURCE_PORTAL
from autoflix_cli.handlers import global_search
from autoflix_cli.history_ui import format_history_entry, handle_resume
from autoflix_cli.providers import (
    Provider,
    all_providers,
    get_provider,
    normalize_key,
    providers_for_language,
    register_provider,
    unregister_provider,
)
from autoflix_cli.providers_registry import registry as legacy_registry

MENU_ORDER = [
    "global",
    "anime_sama",
    "franime",
    "voiranime",
    "goldenanime",
    "goldenms",
    "movix",
    "coflix",
    "french_stream",
]


def test_menu_order_is_preserved():
    assert [p.key for p in all_providers()] == MENU_ORDER


def test_keys_are_unique_after_normalization():
    keys = [normalize_key(p.key) for p in all_providers()]
    assert len(keys) == len(set(keys))


def test_every_provider_has_a_resolvable_handler():
    for provider in all_providers():
        assert callable(provider.handler_fn), provider.key


def test_history_names_are_unique_and_resumable():
    names = [p.history_name for p in all_providers() if p.history_name]
    assert len(names) == len(set(names))
    for provider in all_providers():
        if provider.history_name is not None:
            assert callable(provider.resume_fn), provider.key


def test_searchable_set_matches_global_search_sources():
    searchable = {p.key for p in all_providers() if p.searchable}
    assert searchable == {
        "anime_sama", "franime", "voiranime", "coflix", "french_stream", "movix",
    }


def test_api_providers_are_the_five_text_providers_with_resolve():
    assert list(api.PROVIDERS) == [
        "coflix", "anime-sama", "french-stream", "voiranime", "franime",
    ]
    for entry in api._api_providers():
        assert entry.api_description
        assert entry.search_fn is not None
        assert entry.resolve is not None
        assert entry.url_markers


def test_movix_is_searchable_but_not_an_api_text_provider():
    assert get_provider("movix").searchable
    assert "movix" not in api.PROVIDERS


def test_portal_keys_exist_in_defaults():
    for provider in all_providers():
        for key in provider.portal_keys:
            assert key in DEFAULT_SOURCE_PORTAL, (provider.key, key)


def test_lookup_normalizes_key_forms():
    assert get_provider("Anime_Sama") is get_provider("anime-sama")
    assert get_provider("french stream") is get_provider("french-stream")


def test_language_filtering():
    assert [p.key for p in providers_for_language("fr")] == MENU_ORDER
    assert [p.key for p in providers_for_language("en")] == [
        "global", "goldenanime", "goldenms", "movix",
    ]
    assert [p.key for p in providers_for_language(None)] == MENU_ORDER


def test_legacy_registry_shim():
    entries = legacy_registry.get_providers("fr")
    assert {e["key"] for e in entries} == set(MENU_ORDER)
    by_key = {e["key"]: e for e in entries}
    assert by_key["anime_sama"]["supported_languages"] == ["fr"]
    assert callable(by_key["coflix"]["handler"])


class TestFakeProviderEndToEnd:
    """A provider declared only here appears everywhere, with no other edits."""

    @pytest.fixture
    def fake(self):
        self.resumed = []
        self.opened = []

        def fake_resolve(url):
            return api.Content("fake", "movie", "Fake", url, players=[])

        provider = Provider(
            key="fake",
            display_name="Fake (test)",
            history_name="Fake",
            handler=lambda: None,
            open_result=lambda result: self.opened.append(result),
            resume=lambda data: self.resumed.append(data),
            search=lambda query: [
                SimpleNamespace(title=f"Hit {query}", url="https://fake.example/x", img="", genres=[])
            ],
            website=lambda: "https://fake.example",
            resolve=fake_resolve,
            url_markers=("fake.example",),
            api_key="fake",
            api_description="Fake test provider",
        )
        register_provider(provider)
        yield provider
        unregister_provider("fake")

    def test_appears_in_menu_listing(self, fake):
        assert fake in providers_for_language(None)

    def test_appears_in_global_search(self, fake):
        sources = global_search._select_sources({"fake"})
        assert [s["key"] for s in sources] == ["fake"]
        assert sources[0]["label"] == "Fake"

    def test_resume_dispatches_by_history_name(self, fake):
        handle_resume({"provider": "Fake"})
        assert self.resumed == [{"provider": "Fake"}]

    def test_history_format_falls_back_to_standard(self, fake):
        entry = {
            "provider": "Fake",
            "series_title": "S",
            "season_title": "Season 1",
            "episode_title": "E1",
        }
        assert format_history_entry(entry) == "S - Season 1 - E1"

    def test_api_search_get_and_inference(self, fake):
        assert api._infer_provider("https://fake.example/x") == "fake"
        assert api.provider_descriptions()["fake"] == "Fake test provider"
        hits = api.search("dune", provider="fake")
        assert [(h.provider, h.title) for h in hits] == [("fake", "Hit dune")]
        content = api.get("https://fake.example/x")
        assert (content.provider, content.title) == ("fake", "Fake")
