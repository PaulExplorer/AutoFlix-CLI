from .base import Provider

PROVIDER = Provider(
    key="goldenanime",
    display_name="✨ GoldenAnime (VO and Subtitles)",
    history_name="GoldenAnime",
    kind="catalog",
    handler=("autoflix_cli.handlers.goldenanime", "handle_goldenanime"),
    resume=("autoflix_cli.handlers.goldenanime", "resume_goldenanime"),
    portal_keys=("aniwatch", "aniwatch-fallback", "aniwatch-fallback2", "aniwatch-referer", "megaplay", "multi-decrypt"),
    history_format="series_episode",
    anilist_menu_label="GoldenAnime (VO)",
    catalog_ref=("autoflix_cli.scraping.goldenanime", "goldenanime"),
)
