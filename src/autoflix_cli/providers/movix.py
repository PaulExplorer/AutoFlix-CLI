from ..scraping import movix as scraper
from .base import Provider

PROVIDER = Provider(
    key="movix",
    display_name="🎥 Movix (Movies & Series)",
    history_name="Movix",
    kind="catalog",
    handler=("autoflix_cli.handlers.movix", "handle_movix"),
    open_result=("autoflix_cli.handlers.movix", "open_result"),
    resume=("autoflix_cli.handlers.movix", "resume_movix"),
    scraper=scraper,
    search=scraper.search,
    website=scraper.get_website_url,
    portal_keys=("movix", "movix-api"),
    history_format="standard_movie",
    catalog_ref=("autoflix_cli.scraping.movix", "movix"),
)
