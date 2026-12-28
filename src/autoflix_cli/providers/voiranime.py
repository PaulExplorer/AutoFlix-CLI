from ..scraping import voiranime as scraper
from .base import Provider


def resolve(url):
    """API adapter for ``autoflix_cli.api.get`` (see that module)."""
    from ..api import Content, Episode, Player, Season

    name = "voiranime"
    if scraper.is_episode_url(url):
        episode = scraper.get_episode(url)
        players = [Player(p.name, p.url, name) for p in episode.players]
        return Episode(episode.title, url, players, name)

    soup, page_url = scraper.get_page(url)
    if scraper.page_has_seasons(soup):
        series = scraper.parse_series(soup, page_url)
        seasons = [Season(sa.title, sa.url, None, name) for sa in series.seasons]
        return Content(
            name, "series", series.title, series.url,
            series.img, series.genres, seasons=seasons,
        )

    season = scraper.parse_season(soup, page_url)
    multi = len(season.langs) > 1
    seasons = [
        Season(
            lang if multi else season.title,
            page_url,
            [Episode(e.title, e.url, None, name) for e in eps],
            name,
        )
        for lang, eps in season.episodes.items() if eps
    ]
    return Content(name, "season", season.title, page_url, None, [], seasons=seasons)


PROVIDER = Provider(
    key="voiranime",
    display_name="📺 VoirAnime (Anime VF/VOSTFR)",
    history_name="VoirAnime",
    languages=("fr",),
    handler=("autoflix_cli.handlers.voiranime", "handle_voiranime"),
    open_result=("autoflix_cli.handlers.voiranime", "open_result"),
    resume=("autoflix_cli.handlers.voiranime", "resume_voiranime"),
    scraper=scraper,
    search=scraper.search,
    website=scraper.get_website_url,
    resolve=resolve,
    url_markers=("voiranime",),
    portal_keys=("voiranime",),
    api_key="voiranime",
    api_description="Anime catalogue (VOSTFR/VF, players resolved per episode)",
    referer_suffix="/",
    anilist_menu_label="📺 VoirAnime (VF/VOSTFR)",
)
