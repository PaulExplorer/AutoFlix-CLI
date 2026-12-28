from .cli_utils import (
    clear_screen,
    print_header,
    print_success,
    print_warning,
    select_from_list,
)
from .providers import get_provider_by_history_name
from .tracker import tracker


def handle_resume(data):
    """Dispatch resume to the provider named by the saved history entry."""
    provider = get_provider_by_history_name(data["provider"])
    if provider is not None and provider.resume_fn is not None:
        provider.resume_fn(data)


def format_history_entry(entry: dict) -> str:
    """Format the 'Series - Season - Episode' part of a history entry.

    Shared by the history view and the home "Resume" shortcut so the
    two can never diverge.
    """
    provider = get_provider_by_history_name(entry.get("provider", ""))
    fmt = provider.history_format if provider is not None else "standard"
    series = entry.get("series_title", "")
    season = entry.get("season_title", "")
    episode = entry.get("episode_title", "")
    is_movie = season == "Movie" or episode == "Movie"

    if fmt == "coflix":
        if is_movie:
            return f"{series} (Movie)"
        clean_season = season.replace(series, "").strip(" -")
        if not clean_season:
            clean_season = season
        return f"{series} - {clean_season} - {episode}"
    if fmt == "no_season_movie":
        if is_movie:
            return f"{series} (Movie)"
        return f"{series} - {episode}"
    if fmt == "series_episode":
        return f"{series} - {episode}"
    if fmt == "standard_movie":
        if is_movie:
            return f"{series} (Movie)"
        return f"{series} - {season} - {episode}"
    return f"{series} - {season} - {episode}"


def handle_history():
    """Display history list and allow resume/delete."""
    while True:
        clear_screen()
        print_header("📜 My History")

        history = tracker.get_history()
        if not history:
            print_warning("No history found.")
            input("\nPress Enter to go back...")
            return

        options = []
        for entry in history:
            provider = entry["provider"]
            text = f"[{provider}] {format_history_entry(entry)}"
            options.append(text)

        options.append("← Back")

        choice_idx = select_from_list(options, "Select an entry to resume or delete:")

        if choice_idx == len(history):  # Back
            return

        selected_entry = history[choice_idx]

        action = select_from_list(["▶ Resume", "❌ Delete", "← Cancel"], "Action:")

        if action == 0:  # Resume
            handle_resume(selected_entry)
        elif action == 1:  # Delete
            tracker.delete_history_item(
                selected_entry["provider"], selected_entry["series_title"]
            )
            print_success("Entry deleted.")
