from ..cli_utils import (
    get_user_input,
    pause,
    print_error,
    print_header,
    print_info,
    print_success,
    print_warning,
    select_from_list,
)
from ..scraping import voiranime
from ..tracker import tracker
from .anilist_update import _update_anilist_progress
from .playback import play_episode_flow

# VoirAnime exposes the original version as "VOSTFR" and the French dub as
# "VF"; some entries also carry VA (English) and VKR (Korean) dubs.
VOSTFR_CODE = "VOSTFR"
VF_CODE = "VF"


def pick_language_auto(langs):
    """Return a language key to auto-select, or None to ask the user."""
    pref = tracker.get_sama_lang_pref()

    if pref == "vo":
        return VOSTFR_CODE if VOSTFR_CODE in langs else None

    if pref == "other":
        if VF_CODE in langs:
            return VF_CODE
        if len(langs) == 2 and VOSTFR_CODE in langs:
            return next(code for code in langs if code != VOSTFR_CODE)

    return None


def _select_language(langs, prompt="🌍 Select Language:"):
    """Pick the language using the user's preference, else prompt for it."""
    if len(langs) == 1:
        return langs[0]

    auto_lang = pick_language_auto(langs)
    if auto_lang:
        print_info(f"Language automatically set to [cyan]{auto_lang}[/cyan]")
        return auto_lang

    lang_options = langs + ["← Back"]
    lang_idx = select_from_list(lang_options, prompt)
    if lang_idx == len(langs):
        return None
    return langs[lang_idx]


def _resolve_episode_players(selected_episode):
    """Fetch and store the players of the selected episode."""
    if selected_episode.players:
        return True

    print_info(f"Resolving sources for [cyan]{selected_episode.title}[/cyan]...")
    try:
        selected_episode.players = voiranime.resolve_players(selected_episode)
    except Exception as e:
        print_error(f"Could not load sources: {e}")
        pause()
        return False

    if selected_episode.players:
        print_success(f"{len(selected_episode.players)} source(s) resolved.")
        return True

    print_error("No source could be resolved for this episode.")
    pause()
    return False


def open_result(selection):
    """Open a search result: load the anime, browse and play."""
    print_info(f"Loading [cyan]{selection.title}[/cyan]...")
    try:
        series = voiranime.get_series(selection.url)
    except Exception as e:
        print_error(f"Could not load the anime: {e}")
        pause()
        return

    if not series.seasons:
        print_warning("No seasons found.")
        pause()
        return

    saved_progress = tracker.get_series_progress("VoirAnime", series.title)
    if saved_progress:
        choice = select_from_list(
            [
                f"Resume {saved_progress['season_title']} - {saved_progress['episode_title']}",
                "Browse Seasons",
                "← Cancel",
            ],
            f"Found saved progress for {series.title}:",
        )
        if choice == 0:
            resume_voiranime(saved_progress)
            return
        if choice == 2:
            return

    season_options = [s.title for s in series.seasons] + ["← Back"]
    season_idx = select_from_list(season_options, "📺 Select Season:")
    if season_idx == len(series.seasons):
        return
    selected_season_access = series.seasons[season_idx]

    print_info(f"Loading [cyan]{selected_season_access.title}[/cyan]...")
    try:
        season = voiranime.get_season(selected_season_access.url)
    except Exception as e:
        print_error(f"Could not load season: {e}")
        pause()
        return

    langs = season.langs
    if not langs:
        print_warning("No episodes found.")
        pause()
        return

    selected_lang = _select_language(langs)
    if selected_lang is None:
        return
    episodes = season.episodes[selected_lang]

    ep_options = [e.title for e in episodes] + ["← Back"]
    ep_idx = select_from_list(ep_options, "📺 Select Episode:")
    if ep_idx == len(episodes):
        return

    while True:
        selected_episode = episodes[ep_idx]

        if not _resolve_episode_players(selected_episode):
            break

        success = play_episode_flow(
            provider_name="VoirAnime",
            series_title=series.title,
            season_title=season.title,
            episode=selected_episode,
            series_url=series.url,
            season_url=selected_season_access.url,
            logo_url=series.img,
            headers={"Referer": voiranime.website_origin + "/"},
            anilist_callback=lambda episode=selected_episode: _update_anilist_progress(
                "VoirAnime", series, season, episode
            ),
        )

        if success:
            if ep_idx + 1 < len(episodes):
                next_ep = episodes[ep_idx + 1]
                choice = select_from_list(
                    ["Yes", "No"], f"Play next episode: {next_ep.title}?"
                )
                if choice == 0:
                    ep_idx += 1
                    continue
            break
        else:
            break


def handle_voiranime():
    """Handle the VoirAnime provider flow."""
    voiranime.get_website_url()

    print_header("📺 VoirAnime")

    while True:
        query = get_user_input("Search query (or 'exit' to back)")
        if not query or query.lower() == "exit":
            return

        print_info(f"Searching for: [cyan]{query}[/cyan]")
        try:
            results = voiranime.search(query)
        except Exception as e:
            print_error(f"Error searching: {e}")
            pause()
            continue

        if not results:
            print_warning("No results found.")
            pause()
            continue

        options = [f"{r.title}" for r in results] + ["← Back"]
        choice_idx = select_from_list(options, "📺 Search Results:")

        if choice_idx == len(results):
            continue

        open_result(results[choice_idx])


def resume_voiranime(data):
    """Resume VoirAnime playback."""
    voiranime.get_website_url()

    print_info(f"Resuming [cyan]{data['series_title']}[/cyan]...")

    try:
        series = voiranime.get_series(data["series_url"])
    except Exception as e:
        print_error(f"Could not load content: {e}")
        pause()
        return

    season = None
    for candidate in series.seasons:
        if candidate.url == data.get("season_url") or candidate.title == data.get("season_title"):
            season = candidate
            break

    if not season:
        print_error("Could not find the saved season.")
        pause()
        return

    try:
        season_data = voiranime.get_season(season.url)
    except Exception as e:
        print_error(f"Could not load season: {e}")
        pause()
        return

    langs = season_data.langs
    if not langs:
        print_warning("No episodes found in season.")
        pause()
        return

    # Reuse the language of the saved episode URL when possible.
    saved_url = data.get("episode_url") or ""
    saved_lang = saved_url.rstrip("/").rsplit("/", 1)[-1].upper()
    if saved_lang in langs:
        selected_lang = saved_lang
    else:
        selected_lang = _select_language(langs)
        if selected_lang is None:
            return

    episodes = season_data.episodes[selected_lang]
    start_ep_idx = 0
    saved_ep_title = data["episode_title"]

    for i, episode in enumerate(episodes):
        if episode.title == saved_ep_title:
            start_ep_idx = i
            break

    options = [
        (
            f"Continue (Next: {episodes[start_ep_idx + 1].title})"
            if start_ep_idx + 1 < len(episodes)
            else "No next episode"
        ),
        f"Watch again ({saved_ep_title})",
        "Cancel",
    ]
    choice = select_from_list(options, "What would you like to do?")

    if choice == 2:
        return
    if choice == 0:
        if start_ep_idx + 1 < len(episodes):
            start_ep_idx += 1
        else:
            return

    ep_idx = start_ep_idx

    class SeriesDummy:
        def __init__(self, title):
            self.title = title

    series_dummy = SeriesDummy(data["series_title"])

    while True:
        selected_episode = episodes[ep_idx]

        if not _resolve_episode_players(selected_episode):
            return

        success = play_episode_flow(
            provider_name="VoirAnime",
            series_title=data["series_title"],
            season_title=season.title,
            episode=selected_episode,
            series_url=data["series_url"],
            season_url=season.url,
            logo_url=data.get("logo_url"),
            headers={"Referer": voiranime.website_origin + "/"},
            anilist_callback=lambda episode=selected_episode: _update_anilist_progress(
                "VoirAnime", series_dummy, season, episode
            ),
        )

        if success:
            if ep_idx + 1 < len(episodes):
                if (
                    select_from_list(
                        ["Yes", "No"],
                        f"Play next: {episodes[ep_idx + 1].title}?",
                    )
                    == 0
                ):
                    ep_idx += 1
                    continue
            break
        else:
            return
