from ..scraping import anime_sama as scraper
from .base import Provider

# Language codes used to detect a season URL (a season page ends with
# the language, e.g. .../saison1/vostfr).
_LANG_CODES = {"vostfr", "vf", "vj", "vcn", "vqc", "vkr", "va", "vf1", "vf2"}


def _season(url, name):
    """Load an Anime-Sama season page and merge its languages."""
    from ..api import Content, Episode, Player, Season

    season = scraper.get_season(url, resolve_links=True)
    multi = len(season.lang) > 1
    seasons = [
        Season(
            lang if multi else season.title,
            url,
            [Episode(e.title, None, [Player(p.name, p.url, name) for p in e.players], name) for e in eps],
            name,
        )
        for lang, eps in season.episodes.items() if eps
    ]
    return Content(name, "season", season.title, url, None, [], seasons=seasons)


def resolve(url):
    """API adapter for ``autoflix_cli.api.get`` (see that module)."""
    from ..api import Content, Season

    name = "anime-sama"
    if url.rstrip("/").rsplit("/", 1)[-1] in _LANG_CODES:
        return _season(url, name)
    s = scraper.get_series(url)
    seasons = [Season(sa.title, sa.url, None, name) for sa in s.seasons]
    return Content(name, "series", s.title, url, s.img, s.genres, seasons=seasons)


PROVIDER = Provider(
    key="anime_sama",
    display_name="🎌 Anime-Sama (Anime and animated movies)",
    history_name="Anime-Sama",
    languages=("fr",),
    handler=("autoflix_cli.handlers.anime_sama", "handle_anime_sama"),
    open_result=("autoflix_cli.handlers.anime_sama", "open_result"),
    resume=("autoflix_cli.handlers.anime_sama", "resume_anime_sama"),
    scraper=scraper,
    search=scraper.search,
    website=scraper.get_website_url,
    resolve=resolve,
    url_markers=("anime-sama", "/catalogue/"),
    portal_keys=("anime-sama",),
    api_key="anime-sama",
    api_description="Anime catalogue (VOSTFR, VF and more, seasons playable per language)",
    anilist_menu_label="Anime-Sama (VF/VOSTFR)",
)
