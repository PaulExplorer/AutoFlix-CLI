import math
import re
import time

from ..anilist import AniListRateLimitError, anilist_client
from ..cli_utils import (
    clean_title,
    clear_screen,
    confirm,
    console,
    get_user_input,
    print_error,
    print_header,
    print_info,
    print_success,
    print_warning,
    select_from_list,
)
from ..providers import get_provider
from ..scraping import anime_sama as anime_sama_scraper
from ..scraping import franime as franime_scraper
from ..scraping import voiranime as voiranime_scraper
from ..scraping.utils import NoEpisodesFoundError
from ..tracker import tracker
from . import anime_sama as anime_sama_handler
from . import franime as franime_handler
from . import goldenanime
from . import voiranime as voiranime_handler
from .anilist_update import _update_anilist_progress
from .playback import play_episode_flow


def handle_anilist_continue():
    """Handle the 'Continue from AniList' flow - main menu."""
    token = tracker.get_anilist_token()
    if not token:
        print_error("Please configure your AniList token in Settings > AniList first.")
        return

    anilist_client.set_token(token)
    user = anilist_client.validate_token()
    if not user:
        print_error("Invalid AniList token.")
        return

    while True:
        clear_screen()
        print_header("📋 AniList Lists")

        opts = [
            "▶ Continue Watching (CURRENT)",
            "📅 Planning / To Watch (PLANNING)",
            "✅ Completed (COMPLETED)",
            "❌ Dropped (DROPPED)",
            "💡 Recommendations",
            "← Back to Main Menu",
        ]

        choice = select_from_list(opts, "Select List to Browse:")

        if choice == 0:
            _browse_anilist_list(user["id"], "CURRENT", "Continue Watching")
        elif choice == 1:
            _browse_anilist_list(user["id"], "PLANNING", "Planning")
        elif choice == 2:
            _browse_anilist_list(user["id"], "COMPLETED", "Completed")
        elif choice == 3:
            _browse_anilist_list(user["id"], "DROPPED", "Dropped")
        elif choice == 4:
            _browse_recommendations(user["id"])
        else:
            break


def _browse_anilist_list(user_id: int, status: str, display_name: str):
    """Browse and interact with an AniList list (CURRENT, PLANNING, COMPLETED, DROPPED)."""
    print_info(f"Fetching your {display_name.lower()} list from AniList...")
    entries = anilist_client.get_user_list(user_id, status)

    if not entries:
        print_warning(f"No anime found in {display_name}.")
        from ..cli_utils import pause
        pause()
        return

    while True:
        clear_screen()
        print_header(f"📋 {display_name}")

        display_options = []
        for e in entries:
            title = e["media"]["title"]["english"] or e["media"]["title"]["romaji"]
            progress = e["progress"] or 0
            total = e["media"]["episodes"] or "?"
            score = e.get("score")

            # Calculate latest released episode & episodes behind (like before)
            next_airing = e["media"].get("nextAiringEpisode")
            latest_released = None
            if next_airing and isinstance(next_airing, dict) and next_airing.get("episode"):
                latest_released = max(0, next_airing["episode"] - 1)
            elif isinstance(e["media"].get("episodes"), int):
                latest_released = e["media"]["episodes"]

            if isinstance(total, int) and progress >= total:
                status_info = f"Finished {progress}/{total}"
            else:
                status_info = f"Ep {progress+1}/{total}" if isinstance(total, int) else f"Ep {progress+1}/?"

            if latest_released is not None:
                behind = max(0, latest_released - progress)
                if behind > 0:
                    status_info += f" - {behind} ep behind"
                else:
                    status_info += " - Up to date"

            if score:
                status_info += f" - ⭐ {score}/100"

            display_options.append(f"{title} ({status_info})")

        display_options.append("← Back")

        choice_idx = select_from_list(display_options, f"Select Anime ({display_name}):")
        if choice_idx == len(entries):  # Back
            # Refresh entries in case something changed
            entries = anilist_client.get_user_list(user_id, status)
            return

        selected_entry = entries[choice_idx]
        _handle_entry_actions(user_id, selected_entry, status, entries)

        # After action, refresh the list
        entries = anilist_client.get_user_list(user_id, status)


def _browse_recommendations(user_id: int):
    """Browse personalized recommendations aggregated from the user's lists.

    The client batches and caches the underlying calls (see
    ``AniListClient.get_personalized_recommendations``), and this screen
    works on the in-memory result only, so navigating back and forth
    costs no extra AniList requests. Selecting a title opens its detail
    sheet; a separate row offers the deeper (more seeds) search, which
    is the only path allowed to wait out a rate-limit window, and only
    after explicit confirmation.
    """
    print_info("Fetching your recommendations from AniList...")

    try:
        recommendations = anilist_client.get_personalized_recommendations(user_id)
    except AniListRateLimitError as e:
        from ..cli_utils import pause

        print_warning(
            f"AniList rate limit reached. Please retry in ~{e.retry_after}s."
        )
        pause()
        return

    if not recommendations:
        from ..cli_utils import pause

        print_warning(
            "No recommendations found. Complete (ideally score) some anime first."
        )
        pause()
        return

    deep_done = False
    while recommendations:
        clear_screen()
        print_header("💡 Recommendations")

        display_options = []
        for reco in recommendations:
            media = reco["media"]
            title = media["title"]["english"] or media["title"]["romaji"]
            details = []
            if media.get("seasonYear"):
                details.append(str(media["seasonYear"]))
            if media.get("format"):
                details.append(media["format"])
            if isinstance(media.get("episodes"), int):
                details.append(f"{media['episodes']} ep")
            if media.get("averageScore"):
                details.append(f"⭐ {media['averageScore']}")
            sources = reco.get("sources") or []
            if sources and sources[0].get("title"):
                suffix = f"via {sources[0]['title']}"
                if len(sources) > 1:
                    suffix += f" +{len(sources) - 1}"
                details.append(suffix)
            display_options.append(
                f"{title} ({' · '.join(details)})" if details else title
            )

        deep_row_idx = None
        if not deep_done:
            deep_row_idx = len(display_options)
            display_options.append("🔍 Deep search (more seeds)")
        display_options.append("← Back")
        back_idx = len(display_options) - 1

        choice_idx = select_from_list(display_options, "Select Recommendation:")
        if choice_idx == back_idx:
            return
        if deep_row_idx is not None and choice_idx == deep_row_idx:
            deep_recos = _deep_search(user_id)
            if deep_recos:
                recommendations = deep_recos
                deep_done = True
            continue

        outcome = _handle_recommendation_actions(user_id, recommendations[choice_idx])
        if outcome == "planning":
            # Removed locally: no refetch needed (rate-limit friendly).
            recommendations.pop(choice_idx)


def _wait_for_rate_limit(seconds: int) -> bool:
    """Count down a rate-limit wait in interruptible 5 s slices.

    Returns ``False`` when the user aborts with Ctrl-C, so the caller can
    fall back to the list already on screen instead of crashing.
    """
    print_info(f"Waiting ~{seconds}s for the AniList rate-limit window...")
    remaining = float(seconds)
    try:
        while remaining > 0:
            chunk = min(5.0, remaining)
            time.sleep(chunk)
            remaining -= chunk
            if remaining > 0:
                print_info(f"… {math.ceil(remaining)}s left")
    except KeyboardInterrupt:
        print_warning("Wait aborted.")
        return False
    return True


def _deep_search(user_id: int):
    """Fetch the deeper recommendation set, waiting only if confirmed.

    Returns the new list, or ``None`` to keep showing the current one.
    A single post-wait attempt is made: if the budget is still too small
    (shared IP, other AniList clients), the client raises and we give up
    cleanly instead of looping on waits.
    """
    from ..cli_utils import pause

    wait = anilist_client.rate_limit_wait_seconds(needed=10)
    if wait:
        if not confirm(
            f"Deep search needs more AniList budget. Wait ~{wait}s for the "
            "rate-limit window to reset?",
            default=True,
        ):
            print_info("Deep search cancelled.")
            return None
        if not _wait_for_rate_limit(wait):
            return None

    print_info("Fetching deeper recommendations from AniList...")
    try:
        recommendations = anilist_client.get_personalized_recommendations(
            user_id, deep=True
        )
    except AniListRateLimitError as e:
        print_warning(
            f"AniList rate limit reached. Please retry in ~{e.retry_after}s."
        )
        pause()
        return None

    if not recommendations:
        print_warning("Deep search found no additional recommendations.")
        pause()
        return None
    print_success("Deep recommendations loaded.")
    return recommendations


def _show_recommendation_details(recommendation: dict):
    """Print a recommendation's detail sheet (description, tags, …).

    Details are fetched lazily for this one title (one budget unit,
    cached by the client). On a rate limit, fall back to the fields the
    candidate batch already carried. Returns the details dict or None.
    """
    media = recommendation["media"]
    media_id = recommendation["mediaId"]

    details = None
    try:
        details = anilist_client.get_media_details(media_id)
    except AniListRateLimitError:
        print_warning(
            "AniList rate limit: showing basic info only for now."
        )

    def field(name):
        if details and details.get(name) is not None:
            return details[name]
        return media.get(name)

    meta = []
    if field("format"):
        meta.append(str(field("format")))
    if field("seasonYear"):
        season = f"{field('season')} {field('seasonYear')}" if field("season") else str(field("seasonYear"))
        meta.append(season.strip())
    if isinstance(field("episodes"), int):
        ep = f"{field('episodes')} episodes"
        if isinstance(field("duration"), int):
            ep += f" · {field('duration')} min each"
        meta.append(ep)
    if field("status"):
        meta.append(str(field("status")).replace("_", " ").title())
    if meta:
        print_info(" · ".join(meta))

    if field("averageScore") or field("popularity"):
        bits = []
        if field("averageScore"):
            bits.append(f"⭐ Score {field('averageScore')}/100")
        if field("popularity"):
            bits.append(f"👥 {field('popularity')} members")
        print_info(" · ".join(bits))

    genres = field("genres") or []
    if genres:
        print_info(f"Genres: {', '.join(genres)}")

    if details:
        tags = details.get("tags") or []
        top_tags = sorted(
            (t for t in tags if isinstance(t, dict) and t.get("name")),
            key=lambda t: -(t.get("rank") or 0),
        )[:5]
        if top_tags:
            print_info(
                "Tags: " + ", ".join(
                    f"{t['name']} ({t['rank']}%)" if isinstance(t.get("rank"), int) else t["name"]
                    for t in top_tags
                )
            )
        if details.get("source"):
            print_info(f"Source: {details['source'].replace('_', ' ').title()}")
        studios = [
            n["name"]
            for n in ((details.get("studios") or {}).get("nodes") or [])
            if isinstance(n, dict) and n.get("name")
        ]
        if studios:
            print_info(f"Studio: {', '.join(studios)}")
        next_ep = details.get("nextAiringEpisode") or {}
        if next_ep.get("episode"):
            print_info(f"Next episode: {next_ep['episode']}")

    description = details.get("description") if details else None
    if description:
        console.print()
        # markup=False: a synopsis is free text, brackets and all.
        console.print(description, markup=False)
    elif details:
        print_info("No synopsis available.")
    return details


def _handle_recommendation_actions(user_id: int, recommendation: dict):
    """Watch a recommendation, or add it to Planning. Returns the outcome."""
    media = dict(recommendation["media"])
    title_dict = media.get("title") or {}
    media_title = title_dict.get("english") or title_dict.get("romaji") or "?"
    media_id = recommendation["mediaId"]

    clear_screen()
    print_header(f"💡 {media_title}")
    # Normalise the fields _continue_watching_entry indexes directly, so a
    # recommendation without cover/episodes cannot crash the watch flow.
    media.setdefault("episodes", None)
    if not isinstance(media.get("coverImage"), dict):
        media["coverImage"] = {}
    media["title"] = {
        "romaji": title_dict.get("romaji"),
        "english": title_dict.get("english"),
        "native": title_dict.get("native"),
    }

    # Clicking a recommendation first shows its detail sheet (synopsis,
    # genres, tags, …), then offers the watch/planning actions below.
    _show_recommendation_details(recommendation)

    actions = [
        "▶ Watch Now",
        "📅 Add to Planning",
        "← Back to Recommendations",
    ]
    action_idx = select_from_list(actions, "Action:")

    if action_idx == 0:  # Watch Now, through the usual provider flow
        synthetic_entry = {"mediaId": media_id, "progress": 0, "media": media}
        _continue_watching_entry(user_id, synthetic_entry)
        return "watched"
    if action_idx == 1:  # Add to Planning
        from ..cli_utils import pause

        added = anilist_client.update_status(media_id, "PLANNING", 0)
        if added:
            print_success("Added to Planning!")
        else:
            print_error("Failed to update status.")
        pause()
        return "planning" if added else None
    return None


def _handle_entry_actions(user_id: int, entry: dict, current_status: str, entries: list):
    """Handle actions for a selected AniList entry."""
    media = entry["media"]
    media_title = media["title"]["english"] or media["title"]["romaji"]
    media_id = entry["mediaId"]
    progress = entry["progress"] or 0
    total = media["episodes"] or "?"

    while True:
        clear_screen()
        print_header(f"📺 {media_title}")

        status_display = {
            "CURRENT": "🟢 Currently Watching",
            "PLANNING": "📅 Planning",
            "COMPLETED": "✅ Completed",
            "DROPPED": "❌ Dropped",
            "PAUSED": "⏸️ Paused",
        }.get(current_status, current_status)

        print_info(f"Status: {status_display}")
        print_info(f"Progress: {progress}/{total}" if isinstance(total, int) else f"Progress: {progress}/{total}")
        if entry.get("score"):
            print_info(f"Score: {entry['score']}/100")

        # Build action menu based on current status
        actions = []

        if current_status == "CURRENT":
            actions = [
                "▶ Continue Watching",
                "✅ Mark as Completed",
                "❌ Mark as Dropped",
                "⏸️ Mark as Paused",
                "🔄 Update Progress",
                "← Back to List",
            ]
        elif current_status == "PLANNING":
            actions = [
                "▶ Start Watching (mark as CURRENT)",
                "✅ Mark as Completed",
                "❌ Mark as Dropped",
                "🗑️ Remove from List",
                "← Back to List",
            ]
        elif current_status == "COMPLETED":
            actions = [
                "🔄 Rewatch (mark as CURRENT)",
                "❌ Mark as Dropped",
                "🗑️ Remove from List",
                "← Back to List",
            ]
        elif current_status == "DROPPED":
            actions = [
                "▶ Give Another Try (mark as CURRENT)",
                "📅 Move to Planning",
                "🗑️ Remove from List",
                "← Back to List",
            ]
        else:
            actions = [
                "🗑️ Remove from List",
                "← Back to List",
            ]

        action_idx = select_from_list(actions, "Action:")

        # --- CURRENT actions ---
        if current_status == "CURRENT":
            if action_idx == 0:  # Continue Watching
                _continue_watching_entry(user_id, entry)
                return  # Go back to main AniList menu after watching
            elif action_idx == 1:  # Mark Completed
                if anilist_client.update_status(media_id, "COMPLETED", total if isinstance(total, int) else progress):
                    print_success("Marked as Completed!")
                else:
                    print_error("Failed to update status.")
                from ..cli_utils import pause
                pause()
                return
            elif action_idx == 2:  # Mark Dropped
                if anilist_client.update_status(media_id, "DROPPED", progress):
                    print_success("Marked as Dropped!")
                else:
                    print_error("Failed to update status.")
                from ..cli_utils import pause
                pause()
                return
            elif action_idx == 3:  # Mark Paused
                if anilist_client.update_status(media_id, "PAUSED", progress):
                    print_success("Marked as Paused!")
                else:
                    print_error("Failed to update status.")
                from ..cli_utils import pause
                pause()
                return
            elif action_idx == 4:  # Update Progress
                new_progress = get_user_input(f"New episode number (current: {progress})")
                if new_progress and new_progress.isdigit():
                    new_progress = int(new_progress)
                    if anilist_client.update_status(media_id, "CURRENT", new_progress):
                        print_success(f"Progress updated to episode {new_progress}!")
                    else:
                        print_error("Failed to update progress.")
                else:
                    print_error("Invalid number or cancelled.")
                from ..cli_utils import pause
                pause()
            else:  # Back
                return

        # --- PLANNING actions ---
        elif current_status == "PLANNING":
            if action_idx == 0:  # Start Watching
                if anilist_client.update_status(media_id, "CURRENT", 0):
                    print_success("Moved to Currently Watching!")
                    _continue_watching_entry(user_id, entry)
                    return
                else:
                    print_error("Failed to update status.")
                    from ..cli_utils import pause
                    pause()
            elif action_idx == 1:  # Mark Completed
                if anilist_client.update_status(media_id, "COMPLETED", total if isinstance(total, int) else 1):
                    print_success("Marked as Completed!")
                else:
                    print_error("Failed to update status.")
                from ..cli_utils import pause
                pause()
                return
            elif action_idx == 2:  # Mark Dropped
                if anilist_client.update_status(media_id, "DROPPED", 0):
                    print_success("Marked as Dropped!")
                else:
                    print_error("Failed to update status.")
                from ..cli_utils import pause
                pause()
                return
            elif action_idx == 3:  # Remove from List
                if anilist_client.remove_from_list(media_id):
                    print_success("Removed from list!")
                else:
                    print_error("Failed to remove from list.")
                from ..cli_utils import pause
                pause()
                return
            else:  # Back
                return

        # --- COMPLETED actions ---
        elif current_status == "COMPLETED":
            if action_idx == 0:  # Rewatch
                if anilist_client.update_status(media_id, "CURRENT", 0):
                    print_success("Moved to Currently Watching for rewatch!")
                    _continue_watching_entry(user_id, entry)
                    return
                else:
                    print_error("Failed to update status.")
                    from ..cli_utils import pause
                    pause()
            elif action_idx == 1:  # Mark Dropped
                if anilist_client.update_status(media_id, "DROPPED", total if isinstance(total, int) else progress):
                    print_success("Marked as Dropped!")
                else:
                    print_error("Failed to update status.")
                from ..cli_utils import pause
                pause()
                return
            elif action_idx == 2:  # Remove from List
                if anilist_client.remove_from_list(media_id):
                    print_success("Removed from list!")
                else:
                    print_error("Failed to remove from list.")
                from ..cli_utils import pause
                pause()
                return
            else:  # Back
                return

        # --- DROPPED actions ---
        elif current_status == "DROPPED":
            if action_idx == 0:  # Give Another Try
                if anilist_client.update_status(media_id, "CURRENT", progress):
                    print_success("Moved to Currently Watching!")
                    _continue_watching_entry(user_id, entry)
                    return
                else:
                    print_error("Failed to update status.")
                    from ..cli_utils import pause
                    pause()
            elif action_idx == 1:  # Move to Planning
                if anilist_client.update_status(media_id, "PLANNING", progress):
                    print_success("Moved to Planning!")
                else:
                    print_error("Failed to update status.")
                from ..cli_utils import pause
                pause()
                return
            elif action_idx == 2:  # Remove from List
                if anilist_client.remove_from_list(media_id):
                    print_success("Removed from list!")
                else:
                    print_error("Failed to remove from list.")
                from ..cli_utils import pause
                pause()
                return
            else:  # Back
                return
        else:
            if action_idx == 0:  # Remove from List
                if anilist_client.remove_from_list(media_id):
                    print_success("Removed from list!")
                else:
                    print_error("Failed to remove from list.")
                from ..cli_utils import pause
                pause()
                return
            else:  # Back
                return


def _continue_watching_entry(user_id: int, entry: dict):
    """Launch the provider selection and playback flow for an entry."""
    media = entry["media"]
    media_title = media["title"]["english"] or media["title"]["romaji"]
    media_id = entry["mediaId"]
    progress = entry["progress"] or 0
    total = media["episodes"] or "?"
    next_episode_num = progress + 1
    romaji_title = media["title"]["romaji"]

    if isinstance(total, int) and progress >= total:
        print_info(
            f"Target: [cyan]{media_title}[/cyan] - [yellow]Completed ({progress}/{total})[/yellow]"
        )
        next_episode_num = progress
    else:
        print_info(f"Target: [cyan]{media_title}[/cyan] - Episode {next_episode_num}")

    # --- Provider Selection ---
    anilist_keys = ["anime_sama", "goldenanime", "voiranime", "franime"]
    providers = [get_provider(k).anilist_menu_label for k in anilist_keys] + ["← Back"]
    p_choice = select_from_list(providers, "Select Provider:")

    if p_choice == len(providers) - 1:  # Back
        return
    selected_key = anilist_keys[p_choice]

    # Extract cover URL
    cover_url = media.get("coverImage", {}).get(
        "large"
    ) or media.get("coverImage", {}).get("medium")

    if selected_key == "goldenanime":
        goldenanime.handle_goldenanime_episode(
            title=media_title,
            anilist_id=media_id,
            start_episode=next_episode_num,
            cover_url=cover_url,
        )
        return

    if selected_key == "voiranime":
        series = _search_and_select_series(voiranime_scraper, media_title, romaji_title)
        if not series or not series.seasons:
            if series and not series.seasons:
                print_warning("No seasons found.")
            return

        selected_season_access = _auto_select_season(series.seasons, media_title, romaji_title)
        if not selected_season_access:
            return

        print_info(f"Loading [cyan]{selected_season_access.title}[/cyan]...")
        try:
            season = voiranime_scraper.get_season(selected_season_access.url)
        except Exception as e:
            print_error(f"Could not load season: {e}")
            return

        langs = season.langs
        if not langs:
            print_warning("No episodes found.")
            return

        selected_lang = voiranime_handler._select_language(langs)
        if selected_lang is None:
            return
        episodes = season.episodes[selected_lang]

        tracker.set_anilist_mapping("VoirAnime", series.title, media_id, season.title)

        start_ep_idx = _auto_select_episode(episodes, next_episode_num)
        if start_ep_idx is None:
            return

        ep_idx = start_ep_idx
        while True:
            selected_episode = episodes[ep_idx]
            if not voiranime_handler._resolve_episode_players(selected_episode):
                break

            success = play_episode_flow(
                provider_name="VoirAnime",
                series_title=series.title,
                season_title=season.title,
                episode=selected_episode,
                series_url=series.url,
                season_url=selected_season_access.url,
                logo_url=series.img,
                headers={"Referer": voiranime_scraper.website_origin + "/"},
                anilist_id=media_id,
                anilist_callback=lambda episode=selected_episode: _update_anilist_progress(
                    "VoirAnime", series, season, episode
                ),
            )
            if success and ep_idx + 1 < len(episodes):
                if select_from_list(["Yes", "No"], f"Play next: {episodes[ep_idx+1].title}?") == 0:
                    ep_idx += 1
                    continue
            break
        return

    if selected_key == "franime":
        series = _search_and_select_series(franime_scraper, media_title, romaji_title)
        if not series or not series.seasons:
            if series and not series.seasons:
                print_warning("No seasons found.")
            return

        selected_season_access = _auto_select_season(series.seasons, media_title, romaji_title)
        if not selected_season_access:
            return

        # The season URL is "https://franime.fr/anime/<id>/<season_index>",
        # the index is what the FRAnime resolver endpoints expect.
        season_index = int(selected_season_access.url.rstrip("/").rsplit("/", 1)[1])

        print_info(f"Loading [cyan]{selected_season_access.title}[/cyan]...")
        try:
            season = franime_scraper.get_season(selected_season_access.url)
        except NoEpisodesFoundError:
            print_error("No links found for this content: it is probably not released yet.")
            return
        except Exception as e:
            print_error(f"Could not load season: {e}")
            return

        langs = list(season.episodes.keys())
        if not langs:
            print_warning("No episodes found.")
            return

        selected_lang = franime_handler._select_language(langs)
        if selected_lang is None:
            return
        episodes = season.episodes[selected_lang]

        tracker.set_anilist_mapping("FRAnime", series.title, media_id, season.title)

        start_ep_idx = _auto_select_episode(episodes, next_episode_num)
        if start_ep_idx is None:
            return

        ep_idx = start_ep_idx
        while True:
            selected_episode = episodes[ep_idx]
            if not franime_handler._resolve_episode_players(
                series.url, season_index, selected_episode, selected_lang
            ):
                break

            success = play_episode_flow(
                provider_name="FRAnime",
                series_title=series.title,
                season_title=season.title,
                episode=selected_episode,
                series_url=series.url,
                season_url=selected_season_access.url,
                logo_url=series.img,
                headers={"Referer": franime_scraper.website_origin + "/"},
                anilist_id=media_id,
                anilist_callback=lambda episode=selected_episode: _update_anilist_progress(
                    "FRAnime", series, season, episode
                ),
            )
            if success and ep_idx + 1 < len(episodes):
                if select_from_list(["Yes", "No"], f"Play next: {episodes[ep_idx+1].title}?") == 0:
                    ep_idx += 1
                    continue
            break
        return

    else:  # Anime-Sama
        series = _search_and_select_series(anime_sama_scraper, media_title, romaji_title)
        if not series or not series.seasons:
            if series and not series.seasons:
                print_warning("No seasons found.")
            return

        selected_season_access = _auto_select_season(series.seasons, media_title, romaji_title)
        if not selected_season_access:
            return

        print_info(f"Loading [cyan]{selected_season_access.title}[/cyan]...")
        season = anime_sama_scraper.get_season(
            selected_season_access.url, resolve_links=False
        )
        tracker.set_anilist_mapping("Anime-Sama", series.title, media_id, season.title)

        langs = list(season.episodes.keys())
        if not langs:
            print_warning("No episodes found.")
            return

        selected_lang = anime_sama_handler._select_language(langs)
        if selected_lang is None:
            return
        episodes = season.episodes[selected_lang]

        start_ep_idx = _auto_select_episode(episodes, next_episode_num)
        if start_ep_idx is None:
            return

        class SeriesDummy:
            def __init__(self, t): self.title = t
        series_dummy = SeriesDummy(series.title)

        ep_idx = start_ep_idx
        while True:
            selected_episode = episodes[ep_idx]
            if not anime_sama_handler._resolve_episode_players(selected_episode):
                break
            success = play_episode_flow(
                provider_name="Anime-Sama",
                series_title=series.title,
                season_title=season.title,
                episode=selected_episode,
                series_url=series.url,
                season_url=selected_season_access.url,
                logo_url=series.img,
                headers={"Referer": anime_sama_scraper.website_origin},
                anilist_id=media_id,
                anilist_callback=lambda episode=selected_episode: anime_sama_handler._update_anilist_progress(
                    "Anime-Sama", series_dummy, season, episode
                ),
            )
            if success and ep_idx + 1 < len(episodes):
                if select_from_list(["Yes", "No"], f"Play next: {episodes[ep_idx+1].title}?") == 0:
                    ep_idx += 1
                    continue
            break


def _search_and_select_series(scraper, media_title, romaji_title):
    scraper.get_website_url()
    cleaned_title = clean_title(media_title)

    # Try to extract a clean name for printing without 'autoflix_cli.scraping.'
    scraper_name = scraper.__name__.split('.')[-1]
    if scraper_name == "anime_sama": scraper_name = "Anime-Sama"
    elif scraper_name == "voiranime": scraper_name = "VoirAnime"
    elif scraper_name == "franime": scraper_name = "FRAnime"

    print_info(f"Searching for '{media_title}' on {scraper_name}...")
    results = scraper.search(media_title)

    if not results and cleaned_title != media_title:
        print_info(f"No results for full title. Trying cleaned: '{cleaned_title}'...")
        results = scraper.search(cleaned_title)

    if not results and romaji_title and romaji_title != media_title:
        print_warning(f"No results for English title. Trying Romaji: '{romaji_title}'...")
        results = scraper.search(romaji_title)
        if not results:
            cleaned_romaji = clean_title(romaji_title)
            if cleaned_romaji != romaji_title:
                print_info(f"Trying cleaned Romaji: '{cleaned_romaji}'...")
                results = scraper.search(cleaned_romaji)

    if not results:
        print_warning(f"No results found on {scraper_name}.")
        choice = select_from_list(["Try Manual Search", "Cancel"], "What would you like to do?")
        if choice == 0:
            manual_query = get_user_input("Enter search query")
            if not manual_query:
                return None
            results = scraper.search(manual_query)
            if not results:
                print_error("Still no results found.")
                return None
        else:
            return None

    r_idx = select_from_list([r.title for r in results] + ["Cancel"], "Select the matching result:")
    if r_idx == len(results):
        return None

    selection = results[r_idx]
    print_info(f"Loading [cyan]{selection.title}[/cyan]...")
    if hasattr(scraper, "get_content"):
        return scraper.get_content(selection.url)
    return scraper.get_series(selection.url)


# Roman numerals I–IV only (AniList only uses them up to part 4 in practice).
_ROMAN_TO_INT = {"I": 1, "II": 2, "III": 3, "IV": 4}
# Matches a trailing Roman numeral (I, II, III, IV) at the end of a title.
_TRAILING_ROMAN = re.compile(r"\s+(IV|III|II|I)$", re.IGNORECASE)


def _parse_roman(text: str) -> int | None:
    """Return the season number encoded as a trailing Roman numeral (I–IV), or None."""
    m = _TRAILING_ROMAN.search(text)
    if m:
        return _ROMAN_TO_INT[m.group(1).upper()]
    return None


def _auto_select_season(series_seasons, media_title, romaji_title):
    target_season_num = None
    for t in [media_title, romaji_title]:
        if not t: continue
        match = re.search(r"Season\s+(\d+)", t, re.IGNORECASE)
        if match:
            target_season_num = int(match.group(1))
            break
        match = re.search(r"\s+S(\d+)", t, re.IGNORECASE)
        if match:
            target_season_num = int(match.group(1))
            break
        # Match patterns like "2nd Season", "1st Season", "3rd Season", "4th Season"
        match = re.search(r"\b(\d+)(?:st|nd|rd|th)\s+Season\b", t, re.IGNORECASE)
        if match:
            target_season_num = int(match.group(1))
            break
        # Match trailing Roman numerals: "Title II" -> season 2
        roman = _parse_roman(t)
        if roman is not None:
            target_season_num = roman
            break

    if target_season_num is None:
        for t in [media_title, romaji_title]:
            if not t: continue
            match = re.search(r"Part\s+(\d+)", t, re.IGNORECASE)
            if match:
                target_season_num = int(match.group(1))
                break

    default_season_idx = 0
    if target_season_num is not None:
        for i, s in enumerate(series_seasons):
            s_match = re.search(r"(?:Saison|Season)\s+(\d+)", s.title, re.IGNORECASE)
            if s_match and int(s_match.group(1)) == target_season_num:
                default_season_idx = i
                break
            # Match patterns like "2nd Season", "1st Season", "3rd Season", "4th Season" in provider season titles
            s_match = re.search(r"\b(\d+)(?:st|nd|rd|th)\s+Season\b", s.title, re.IGNORECASE)
            if s_match and int(s_match.group(1)) == target_season_num:
                default_season_idx = i
                break
            # Match trailing Roman numerals in provider season titles
            roman_season = _parse_roman(s.title)
            if roman_season is not None and roman_season == target_season_num:
                default_season_idx = i
                break
            if target_season_num == 1 and "Saison" not in s.title and "Season" not in s.title:
                if len(series_seasons) == 1:
                    default_season_idx = 0
                    break

    season_idx = select_from_list(
        [s.title for s in series_seasons] + ["← Back"],
        "📺 Select Season:",
        default_index=default_season_idx,
    )

    if season_idx == len(series_seasons):
        return None

    if target_season_num is not None:
        print_info(f"AniList suggests [bold]Season {target_season_num}[/bold].")

    return series_seasons[season_idx]


def _auto_select_episode(episodes, next_episode_num):
    start_ep_idx = 0
    found = False
    for i, ep in enumerate(episodes):
        match = re.search(r"(\d+)", ep.title)
        if match and int(match.group(1)) == next_episode_num:
            start_ep_idx = i
            found = True
            break

    if not found:
        print_warning(f"Could not automatically find Episode {next_episode_num}. Please select:")
        ep_options = [e.title for e in episodes] + ["← Back"]
        start_ep_idx = select_from_list(ep_options, "📺 Select Episode:")
        if start_ep_idx == len(episodes):
            return None
    else:
        print_success(f"Found Episode {next_episode_num}: {episodes[start_ep_idx].title}")

    return start_ep_idx
