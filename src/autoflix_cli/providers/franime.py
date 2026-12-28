from ..scraping import franime as scraper
from .base import Provider


def _episode(anime_id, season_index: int, lang: str, episode_index: int):
    """Fetch the FranimeEpisode object of one language slot of an episode."""
    season = scraper.get_season(scraper.season_url(anime_id, season_index))
    for episode in season.episodes.get(lang.upper(), []):
        if episode.index == episode_index:
            return episode
    raise ValueError(f"No episode {episode_index} in FRAnime season (lang {lang}).")


def resolve(url):
    """API adapter for ``autoflix_cli.api.get`` (see that module)."""
    from ..api import Content, Episode, Player, Season

    name = "franime"
    # Shorthand episode URL: resolve its players now.
    if url.startswith("franime://"):
        parts = url[len("franime://"):].split("/")
        anime_id, season_index, lang, episode_index = (
            parts[0], int(parts[1]), parts[2], int(parts[3])
        )
        episode = _episode(anime_id, season_index, lang, episode_index)
        players = [Player(p.name, p.url, name) for p in scraper.resolve_players(
            anime_id, season_index, episode, lang
        )]
        return Episode(episode.title, url, players, name)

    m = scraper.season_url_re.search(url)
    if m:
        anime_id, season_index = m.group(1), int(m.group(2))
        season = scraper.get_season(url)
        multi = len(season.lang) > 1
        seasons = [
            Season(
                lang if multi else season.title,
                url,
                [Episode(
                    e.title,
                    f"franime://{anime_id}/{season_index}/{lang.lower()}/{e.index}",
                    None,
                    name,
                ) for e in eps],
                name,
            )
            for lang, eps in season.episodes.items() if eps
        ]
        return Content(name, "season", season.title, url, None, [], seasons=seasons)

    s = scraper.get_series(url)
    seasons = [Season(sa.title, sa.url, None, name) for sa in s.seasons]
    return Content(name, "series", s.title, s.url, s.img, s.genres, seasons=seasons)


PROVIDER = Provider(
    key="franime",
    display_name="🎴 FRAnime (Anime)",
    history_name="FRAnime",
    languages=("fr",),
    handler=("autoflix_cli.handlers.franime", "handle_franime"),
    open_result=("autoflix_cli.handlers.franime", "open_result"),
    resume=("autoflix_cli.handlers.franime", "resume_franime"),
    scraper=scraper,
    search=scraper.search,
    website=scraper.get_website_url,
    resolve=resolve,
    url_markers=("franime",),
    api_key="franime",
    api_description="Anime catalogue (VO/VF, players resolved per episode)",
    anilist_menu_label="FrAnime (VF/VOSTFR)",
)
