from .base import Provider

PROVIDER = Provider(
    key="goldenms",
    display_name="🌟 GoldenMS (Movies & Series)",
    history_name="GoldenMS",
    kind="catalog",
    handler=("autoflix_cli.handlers.goldenms", "handle_goldenms"),
    resume=("autoflix_cli.handlers.goldenms", "resume_goldenms"),
    portal_keys=("vidlink", "multi-decrypt", "meowtv", "tmdb"),
    history_format="standard_movie",
    catalog_ref=("autoflix_cli.scraping.goldenms", "goldenms_extractor"),
)
