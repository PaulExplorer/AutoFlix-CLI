import pytest

from autoflix_cli.handlers.anime_sama import _select_language
from autoflix_cli.handlers.language_pref import pick_language_auto
from autoflix_cli.tracker import tracker


@pytest.fixture
def no_output(monkeypatch):
    """Silence the info message printed when a language is auto-picked."""
    monkeypatch.setattr(
        "autoflix_cli.handlers.language_pref.print_info", lambda *a, **k: None
    )


def test_pref_vo_picks_vostfr(monkeypatch):
    monkeypatch.setattr(tracker, "get_anime_lang_pref", lambda: "vo")

    assert pick_language_auto(["vostfr", "vf"]) == "vostfr"
    assert pick_language_auto(["vostfr"]) == "vostfr"


def test_pref_vo_prefers_vostfr_over_raw(monkeypatch):
    monkeypatch.setattr(tracker, "get_anime_lang_pref", lambda: "vo")

    assert pick_language_auto(["vj", "vostfr"]) == "vostfr"
    assert pick_language_auto(["vj"]) == "vj"


def test_pref_vo_falls_back_when_missing(monkeypatch):
    monkeypatch.setattr(tracker, "get_anime_lang_pref", lambda: "vo")

    assert pick_language_auto(["vf", "vf1"]) is None


def test_pref_vf_picks_french_dub(monkeypatch):
    monkeypatch.setattr(tracker, "get_anime_lang_pref", lambda: "vf")

    assert pick_language_auto(["vostfr", "vf"]) == "vf"
    assert pick_language_auto(["vf", "vostfr"]) == "vf"
    assert pick_language_auto(["vostfr", "vqc", "vf"]) == "vf"


def test_pref_vf_does_not_pick_foreign_dubs(monkeypatch):
    monkeypatch.setattr(tracker, "get_anime_lang_pref", lambda: "vf")

    assert pick_language_auto(["vostfr", "va", "vkr"]) is None


def test_pref_manual_does_nothing(monkeypatch):
    monkeypatch.setattr(tracker, "get_anime_lang_pref", lambda: "manual")

    assert pick_language_auto(["vostfr", "vf"]) is None
    assert pick_language_auto(["vostfr"]) is None


def test_provider_codes_are_normalized(monkeypatch):
    """The same preference works with every provider's spelling."""
    monkeypatch.setattr(tracker, "get_anime_lang_pref", lambda: "vo")
    assert pick_language_auto(["VO", "VF"]) == "VO"  # FRAnime
    assert pick_language_auto(["VOSTFR", "VF"]) == "VOSTFR"  # VoirAnime

    monkeypatch.setattr(tracker, "get_anime_lang_pref", lambda: "vf")
    assert pick_language_auto(["VO", "VF"]) == "VF"
    assert pick_language_auto(["VOSTFR", "VF", "VA"]) == "VF"


def test_select_language_single_option_auto_picked(no_output):
    assert _select_language(["vf"]) == "vf"


def test_select_language_returns_none_on_back(
    monkeypatch, no_output, capsys
):
    monkeypatch.setattr(tracker, "get_anime_lang_pref", lambda: "manual")
    monkeypatch.setattr(
        "autoflix_cli.handlers.language_pref.select_from_list",
        lambda options, prompt: len(options) - 1,
    )

    assert _select_language(["vostfr", "vf"]) is None


def test_select_language_manual_choice(monkeypatch, no_output):
    monkeypatch.setattr(tracker, "get_anime_lang_pref", lambda: "manual")
    monkeypatch.setattr(
        "autoflix_cli.handlers.language_pref.select_from_list",
        lambda options, prompt: 1,
    )

    assert _select_language(["vostfr", "vf"]) == "vf"
