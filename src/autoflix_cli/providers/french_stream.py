from ..scraping import french_stream as scraper
from .base import Provider


def resolve(url):
    """API adapter for ``autoflix_cli.api.get`` (see that module)."""
    from ..api import Content, Episode, Player, Season

    name = "french-stream"
    c = scraper.get_content(url)
    if isinstance(c, scraper.FrenchStreamMovie):
        players = [Player(p.name, p.url, name) for p in c.players]
        return Content(name, "movie", c.title, url, c.img, c.genres, players=players)
    # FrenchStreamSeason: episodes keyed by language.
    seasons = [
        Season(
            lang,
            c.url,
            [Episode(f"{ep.title}", None, [Player(p.name, p.url, name) for p in ep.players], name) for ep in eps],
            name,
        )
        for lang, eps in c.episodes.items()
    ]
    return Content(name, "season", c.title, url, None, [], seasons=seasons)


PROVIDER = Provider(
    key="french_stream",
    display_name="🇫🇷 French-Stream (Series and movies)",
    history_name="French-Stream",
    languages=("fr",),
    handler=("autoflix_cli.handlers.french_stream", "handle_french_stream"),
    open_result=("autoflix_cli.handlers.french_stream", "open_result"),
    resume=("autoflix_cli.handlers.french_stream", "resume_french_stream"),
    scraper=scraper,
    search=scraper.search,
    website=scraper.get_website_url,
    resolve=resolve,
    url_markers=("french-stream",),
    portal_keys=("french-stream",),
    api_key="french-stream",
    api_description="French catalogue (movies and series)",
    history_format="no_season_movie",
)
