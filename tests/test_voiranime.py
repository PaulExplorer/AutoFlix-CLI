"""Offline tests for the VoirAnime scraper (no network)."""

from autoflix_cli.scraping import voiranime


class _StubResponse:
    def __init__(self, text, url="https://voir.test/"):
        self.text = text
        self.url = url
        self.status_code = 200

    def raise_for_status(self):
        pass


def _stub_get(monkeypatch, html, url="https://voir.test/"):
    calls = []

    def get(target, timeout=30):
        calls.append(target)
        return _StubResponse(html, target)

    monkeypatch.setattr(voiranime, "website_origin", "https://voir.test")
    monkeypatch.setattr(voiranime.scraper, "get", get)
    return calls


SEARCH_HTML = """
<main>
  <div class="anime-grid">
    <a class="card-base" href="/solo-leveling-5/">
      <img class="card-image" alt="Solo Leveling"
           src="https://img.test/solo.jpg">
      <h2 class="card-title">Solo Leveling</h2>
    </a>
    <a class="card-base" href="/solo-leveling-5/">
      <img class="card-image" alt="Solo Leveling"
           src="https://img.test/solo.jpg">
      <h2 class="card-title">Solo Leveling</h2>
    </a>
    <a class="card-base" href="/frieren/">
      <img class="card-image" alt="Frieren" src="https://img.test/frieren.jpg">
      <h2 class="card-title">Frieren</h2>
    </a>
  </div>
</main>
"""

SERIES_HTML = """
<header class="hero">
  <div class="hero-backdrop">
    <img alt="Naruto" src="https://img.test/naruto.jpg">
  </div>
  <h1 class="hero-title">Naruto</h1>
  <div class="hero-genres">
    <span class="genre-link">Animes</span>
    <span class="genre-link">Action</span>
    <span class="genre-link">Aventure</span>
    <span class="genre-link">Top Animes</span>
  </div>
</header>
<section id="seasons">
  <div class="seasons-grid">
    <a class="season-card" href="/naruto/avec-fillers/">
      <h3 class="season-title">Avec Fillers</h3>
    </a>
    <a class="season-card" href="/naruto/kai/">
      <h3 class="season-title">Kai</h3>
    </a>
  </div>
</section>
"""

SEASON_HTML = """
<header class="hero"><h1 class="hero-title">Solo Leveling Saison 1</h1></header>
<div class="episodes-grid">
  <a class="episode-card" data-langs="vostfr vf" href="/solo-leveling-5/saison-1/episode-1/vostfr/">
    <h3 class="episode-title">Episode 1</h3>
    <div class="episode-langs">
      <span class="lang-badge">VOSTFR</span>
      <span class="lang-badge">VF</span>
    </div>
  </a>
  <a class="episode-card" data-langs="vostfr" href="/solo-leveling-5/saison-1/episode-2/vostfr/">
    <h3 class="episode-title">Episode 2</h3>
    <div class="episode-langs"><span class="lang-badge">VOSTFR</span></div>
  </a>
</div>
"""

EPISODE_HTML = """
<header class="hero"><h1 class="episode-title">Saison 1 — Episode 1</h1></header>
<select id="epLecteurSelect">
  <option value="https://ansembed.net/embed-abc.html">Voiranime Player</option>
  <option value="https://jeremy.example/e/xyz">Lecteur 2</option>
  <option value="https://ansembed.net/embed-abc.html">Lecteur 3</option>
  <option value="about:blank">Vide</option>
</select>
"""


def test_search_parses_cards_and_deduplicates(monkeypatch):
    calls = _stub_get(monkeypatch, SEARCH_HTML)

    results = voiranime.search("solo leveling")

    assert [r.title for r in results] == ["Solo Leveling", "Frieren"]
    assert results[0].url == "https://voir.test/solo-leveling-5/"
    assert results[0].img == "https://img.test/solo.jpg"
    assert results[0].genres == []
    assert calls[0].endswith("/search/?q=solo%20leveling")


def test_search_empty_query_does_not_hit_the_site(monkeypatch):
    calls = _stub_get(monkeypatch, SEARCH_HTML)

    assert voiranime.search("   ") == []
    assert calls == []


def test_get_series_parses_title_image_genres_and_seasons(monkeypatch):
    _stub_get(monkeypatch, SERIES_HTML)

    series = voiranime.get_series("https://voir.test/naruto/")

    assert series.title == "Naruto"
    assert series.img == "https://img.test/naruto.jpg"
    assert series.genres == ["Action", "Aventure"]
    assert [s.title for s in series.seasons] == ["Avec Fillers", "Kai"]
    assert series.seasons[0].url == "https://voir.test/naruto/avec-fillers/"


def test_get_series_falls_back_to_watch_button(monkeypatch):
    html = """
    <header class="hero"><h1 class="hero-title">Your Name</h1></header>
    <a class="btn-watch" href="/your-name-1/film/">Regarder maintenant</a>
    """
    _stub_get(monkeypatch, html)

    series = voiranime.get_series("https://voir.test/your-name-1/")

    assert [s.title for s in series.seasons] == ["Your Name"]
    assert series.seasons[0].url == "https://voir.test/your-name-1/film/"


def test_get_season_groups_episodes_per_language(monkeypatch):
    _stub_get(monkeypatch, SEASON_HTML)

    season = voiranime.get_season("https://voir.test/solo-leveling-5/saison-1/")

    assert season.title == "Solo Leveling Saison 1"
    assert season.langs == ["VOSTFR", "VF"]
    assert [e.title for e in season.episodes["VOSTFR"]] == ["Episode 1", "Episode 2"]
    assert [e.title for e in season.episodes["VF"]] == ["Episode 1"]
    assert (
        season.episodes["VF"][0].url
        == "https://voir.test/solo-leveling-5/saison-1/episode-1/vf/"
    )


def test_get_episode_parses_and_deduplicates_players(monkeypatch):
    _stub_get(monkeypatch, EPISODE_HTML)

    episode = voiranime.get_episode(
        "https://voir.test/solo-leveling-5/saison-1/episode-1/vostfr/"
    )

    assert episode.title == "Saison 1 — Episode 1"
    assert [p.url for p in episode.players] == [
        "https://ansembed.net/embed-abc.html",
        "https://jeremy.example/e/xyz",
    ]
    assert [p.name for p in episode.players] == ["Voiranime Player", "Lecteur 2"]


def test_resolve_players_only_fetches_once(monkeypatch):
    calls = _stub_get(monkeypatch, EPISODE_HTML)
    episode = voiranime.VoirEpisode(
        "Episode 1",
        players=[],
        url="https://voir.test/solo-leveling-5/saison-1/episode-1/vostfr/",
        lang="VOSTFR",
    )

    first = voiranime.resolve_players(episode)
    second = voiranime.resolve_players(episode)

    assert first is second
    assert len(calls) == 1


def test_is_episode_url():
    assert voiranime.is_episode_url(
        "https://voir.test/solo-leveling-5/saison-1/episode-1/vostfr/"
    )
    assert not voiranime.is_episode_url("https://voir.test/solo-leveling-5/saison-1/")
    assert not voiranime.is_episode_url("https://voir.test/solo-leveling-5/")


def test_page_has_seasons():
    from bs4 import BeautifulSoup

    assert voiranime.page_has_seasons(
        BeautifulSoup('<section id="seasons"></section>', "html.parser")
    )
    assert not voiranime.page_has_seasons(
        BeautifulSoup('<div class="episodes-grid"></div>', "html.parser")
    )
