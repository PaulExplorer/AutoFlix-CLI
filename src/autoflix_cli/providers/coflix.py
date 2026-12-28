from ..scraping import coflix as scraper
from .base import Provider


def resolve(url):
    """API adapter for ``autoflix_cli.api.get`` (see that module)."""
    from ..api import Content, Episode, Player, Season

    name = "coflix"
    if "/episode/" in url:
        ep = scraper.get_episode(url)
        players = [Player(p.name, p.url, name) for p in ep.players]
        return Episode(ep.title, url, players, name)
    c = scraper.get_content(url)
    if isinstance(c, scraper.CoflixMovie):
        players = [Player(p.name, p.url, name) for p in c.players]
        return Content(name, "movie", c.title, url, c.img, c.genres, players=players)
    seasons = [
        Season(s.title, None, [Episode(e.title, e.url, None, name) for e in s.episodes], name)
        for s in c.seasons
    ]
    return Content(name, "series", c.title, url, c.img, c.genres, seasons=seasons)


PROVIDER = Provider(
    key="coflix",
    display_name="🎬 Coflix (Series and movies)",
    history_name="Coflix",
    languages=("fr",),
    handler=("autoflix_cli.handlers.coflix", "handle_coflix"),
    open_result=("autoflix_cli.handlers.coflix", "open_result"),
    resume=("autoflix_cli.handlers.coflix", "resume_coflix"),
    scraper=scraper,
    search=scraper.search,
    website=scraper.get_website_url,
    resolve=resolve,
    url_markers=("coflix",),
    portal_keys=("coflix",),
    api_key="coflix",
    api_description="Movies and series (VF/VOSTFR)",
    referer_suffix="",
    history_format="coflix",
)
