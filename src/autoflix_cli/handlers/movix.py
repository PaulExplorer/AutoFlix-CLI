"""Movix provider: French movies and series from a public Movix instance.

The catalogs behind Movix are keyed by TMDB ids and answer in JSON, so this
handler only has to resolve a title to its TMDB id, then let
``scraping.movix`` gather the players. Playback reuses the project's player
extractors, exactly like GoldenMS, so a Movix catalog that exposes an embed we
already support needs no new code.
"""

import threading
import time

from rich.progress import Progress, SpinnerColumn, TextColumn

from ..cli_utils import (
    console,
    get_user_input,
    pause,
    print_header,
    print_info,
    print_success,
    print_warning,
    select_from_list,
    supports_live_refresh,
)
from ..languages import get_language_label
from ..player_manager import play_video
from ..scraping import metadata, stream_probe
from ..scraping import player as player_scraper
from ..scraping.movix import movix
from ..scraping.subtitles import subtitle_extractor
from ..tracker import tracker
from .playback import AUTO_OPTION
from .subtitle_prompt import describe_subtitle

DIRECT_TYPES = ("M3U8", "MPD", "MP4", "HLS")

# Background checks are best effort: a movix catalog can list a dozen embeds
# and Auto mode should not keep the user waiting on the slowest dead one.
CHECK_WORKERS = 6
CHECK_SLOT_WAIT = 30
AUTO_TIMEOUT = 45.0

# Returned by the stream menu when Auto found nothing and the list must be
# shown again (as opposed to "back", which leaves the provider).
_RETRY = object()


def _is_playable(entry) -> bool:
    """A direct stream, or an embed one of our extractors knows."""
    if (entry.get("type") or "").upper() in DIRECT_TYPES:
        return True
    return player_scraper.is_supported(entry.get("url", ""))


def _is_direct(entry) -> bool:
    return (entry.get("type") or "").upper() in DIRECT_TYPES


def _probe_entry(entry: dict) -> dict:
    """Check one stream with the headers playback will use.

    Direct playlists are read as-is; an embed is resolved by the same
    extractor playback would pick, so a link Movix lists twice is only
    extracted once.

    Returns a verdict dict (``ok``, ``heights``, ``error``...) mirroring
    ``stream_probe``; ``resolved`` keeps the ``ResolvedSource`` of an embed so
    playback can reuse it instead of extracting the link a second time.
    """
    started = time.monotonic()
    headers = dict(entry.get("headers") or {})
    if _is_direct(entry):
        probe = stream_probe.probe_stream(entry["url"], headers, direct=True)
        return {
            "ok": bool(probe.get("ok")),
            "heights": list(probe.get("heights") or []),
            "bandwidths": list(probe.get("bandwidths") or []),
            "kind": probe.get("kind"),
            "error": probe.get("error"),
            "elapsed": time.monotonic() - started,
            "resolved": None,
        }

    source = stream_probe.resolve_source(
        entry.get("source") or "Movix", entry["url"], headers
    )
    return {
        "ok": source.ok,
        "heights": list(source.heights or []),
        "bandwidths": list(source.bandwidths or []),
        "kind": source.kind,
        "error": source.error,
        "elapsed": source.elapsed,
        # A failed check is not trusted at playback time: the embed is
        # extracted again, which is exactly what "trying anyway" means.
        "resolved": source if source.ok else None,
    }


class _LinkChecker:
    """Check every stream in the background and attach the verdict.

    The verdict lands in ``entry["probe"]``, which is the dict the menu reads,
    so a frame rendered before a check finishes simply shows no marker yet.
    Threads are daemons and never print: an abandoned check must not delay the
    interpreter exit or corrupt the menu.
    """

    def __init__(self, entries):
        self._entries = list(entries)
        self._slots = threading.Semaphore(CHECK_WORKERS)
        self._lock = threading.Lock()
        self._pending = len(self._entries)
        self._stop = threading.Event()
        self._done = threading.Event()
        self.total = len(self._entries)
        if not self._entries:
            self._done.set()

    def start(self):
        for entry in self._entries:
            threading.Thread(target=self._check, args=(entry,), daemon=True).start()
        return self

    def stop(self):
        self._stop.set()

    def wait(self, timeout=None):
        return self._done.wait(timeout)

    def is_done(self):
        return self._done.is_set()

    def pending(self):
        with self._lock:
            return self._pending

    def _finish(self):
        with self._lock:
            self._pending -= 1
            if self._pending <= 0:
                self._done.set()

    def _check(self, entry):
        if not self._slots.acquire(timeout=CHECK_SLOT_WAIT):
            self._finish()
            return
        try:
            if self._stop.is_set():
                return
            try:
                entry["probe"] = _probe_entry(entry)
            except Exception as exc:  # noqa: BLE001 - one dead link is expected
                entry["probe"] = {
                    "ok": False,
                    "heights": [],
                    "bandwidths": [],
                    "error": f"{type(exc).__name__}: {exc}",
                    "elapsed": 0.0,
                    "resolved": None,
                }
        finally:
            self._slots.release()
            self._finish()


def _probe_reason(error) -> str:
    """Condense a probe error into a few characters for the menu."""
    text = str(error or "unreachable").strip()
    lowered = text.lower()
    if text.startswith("HTTP "):
        text = text[5:]
    elif "timed out" in lowered or "timeout" in lowered:
        text = "timeout"
    elif text == "not a playlist":
        text = "no playlist"
    return text[:16]


def _probe_marker(entry) -> str:
    """Verdict suffix shown after a stream (" ✓", " ✗ 403").

    Rows are never reordered or hidden: the menu tells the user what the
    background check saw, and picking a flagged link still tries it.
    """
    probe = entry.get("probe")
    if not probe:
        return ""
    if probe.get("ok"):
        return " ✓"
    return f" ✗ {_probe_reason(probe.get('error'))}"


def _checked_label(entry) -> str:
    """One line for the Auto picker: source, measured quality and cost."""
    probe = entry.get("probe") or {}
    height = max(probe.get("heights") or [0])
    quality = f"{height}p" if height else entry.get("quality") or "Auto"
    return (
        f"{entry['source']} · {quality} · {entry.get('language') or '?'} "
        f"· {probe.get('elapsed') or 0:.1f}s"
    )


def _checked_ranked(entries) -> list:
    """Working entries, best measured quality first."""
    working = [entry for entry in entries if (entry.get("probe") or {}).get("ok")]
    working.sort(
        key=lambda entry: (
            -max(entry["probe"].get("heights") or [0]),
            -max(entry["probe"].get("bandwidths") or [0]),
            entry["probe"].get("elapsed") or 0.0,
        )
    )
    return working


def _wait_for_checks(checker) -> bool:
    """Wait for the background checks, reporting progress as they land."""
    if checker.is_done():
        return True
    deadline = time.monotonic() + AUTO_TIMEOUT
    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        console=console,
    ) as progress:
        task = progress.add_task(description="Testing sources...", total=None)
        while not checker.wait(0.15):
            checked = checker.total - checker.pending()
            progress.update(
                task, description=f"Testing sources... ({checked}/{checker.total})"
            )
            if time.monotonic() >= deadline:
                return False
    return True


def _select_checked(entries, checker):
    """Probe every stream, then let the user pick among the working ones."""
    complete = _wait_for_checks(checker)
    working = _checked_ranked(entries)
    dead = [entry for entry in entries if (entry.get("probe") or {}).get("ok") is False]

    if not working:
        if not complete:
            print_warning("The checks are taking too long; select a stream manually.")
        else:
            print_warning("No source answered the check.")
        return None

    print_success(
        f"{len(working)}/{len(entries)} source(s) ready, best is "
        f"[cyan]{working[0]['source']}[/cyan]"
    )
    options = [_checked_label(entry) for entry in working]
    if dead:
        options.extend(["", f"── Unreachable ({len(dead)}) ──"])
        options.extend(
            f"── ✗ {entry['source']} · {_probe_reason(entry['probe'].get('error'))}"
            for entry in dead
        )
    options.append("← Back to stream list")

    index = select_from_list(options, "⚡ Select source (best quality first):")
    return working[index] if index < len(working) else None


def _select_stream(entries, checker, live_menu):
    """The stream menu, with a live verdict marker while checks land."""
    auto_row = len(entries) > 1

    def build_menu():
        prompt = "📺 Select Stream:"
        if live_menu:
            checking = sum(1 for entry in entries if "probe" not in entry)
            unreachable = sum(
                1 for entry in entries if (entry.get("probe") or {}).get("ok") is False
            )
            status = [f"{len(entries)} source(s)"]
            if checking:
                status.append(f"{checking} checking")
            if unreachable:
                status.append(f"{unreachable} unreachable")
            prompt = f"📺 Select Stream · {' · '.join(status)}:"

        options = [AUTO_OPTION] if auto_row else []
        options.extend(
            f"{entry['source']} - {entry['quality']} · {entry['language']} "
            f"({entry['type']}){_probe_marker(entry)}"
            for entry in entries
        )
        options.append("← Back")
        return options, prompt

    options, prompt = build_menu()
    choice = select_from_list(
        options, prompt, refresher=build_menu if live_menu else None
    )

    if choice == len(options) - 1:
        return None
    if auto_row and choice == 0:
        selection = _select_checked(entries, checker)
        return _RETRY if selection is None else selection
    return entries[choice - (1 if auto_row else 0)]


def _play_entry(selection, subtitle_tracks, display_title) -> bool:
    """Play a picked stream, reusing the embed resolution when there is one."""
    probe = selection.get("probe") or {}
    resolved = probe.get("resolved")
    if resolved is not None:
        return play_video(
            selection["url"],
            headers=resolved.headers,
            title=display_title,
            subtitle_url=None,
            subtitles=subtitle_tracks,
            resolved=resolved,
        )
    return play_video(
        selection["url"],
        headers=dict(selection.get("headers") or {}),
        title=display_title,
        subtitle_url=None,
        subtitles=subtitle_tracks,
        is_direct=_is_direct(selection),
        is_mp4=(selection.get("type") or "").upper() == "MP4",
    )


def _display_title(title, is_movie, season, episode):
    if is_movie:
        return f"{title} (Movie)"
    return f"{title} - S{season:02d}E{episode:02d}"


def _season_map(
    tmdb_id: int, imdb_id: str | None = None
) -> dict[int, list[tuple[int, str]]]:
    """Season/episode list from TMDB, with a Cinemeta fallback.

    Movix catalogs are keyed by TMDB, so those numbers are authoritative. Only
    when the TMDB proxy is unreachable does the handler fall back to the
    Cinemeta episode list (IMDB numbering), which keeps series usable in a
    degraded mode.
    """
    season_map = _tmdb_season_map(tmdb_id)
    if not season_map and imdb_id:
        season_map = _cinemeta_season_map(imdb_id)
    return season_map


def _tmdb_season_map(tmdb_id: int) -> dict[int, list[tuple[int, str]]]:
    season_map: dict[int, list[tuple[int, str]]] = {}
    if not tmdb_id:
        return season_map
    for season in metadata.tmdb_seasons(tmdb_id):
        if season <= 0:
            continue
        episodes = metadata.tmdb_season_episodes(tmdb_id, season)
        season_map[season] = [
            (episode["episode"], episode.get("name") or f"Episode {episode['episode']}")
            for episode in episodes
            if episode.get("episode")
        ]
    return season_map


def _cinemeta_season_map(imdb_id: str) -> dict[int, list[tuple[int, str]]]:
    season_map: dict[int, list[tuple[int, str]]] = {}
    for video in metadata.cinemeta_meta(imdb_id, is_movie=False).get("videos") or []:
        if not isinstance(video, dict):
            continue
        try:
            season = int(video.get("season"))
            episode = int(video.get("episode"))
        except (TypeError, ValueError):
            continue
        if season <= 0 or episode <= 0:
            continue
        name = video.get("name") or f"Episode {episode}"
        season_map.setdefault(season, []).append((episode, name))
    for episodes in season_map.values():
        episodes.sort(key=lambda item: item[0])
    return season_map


def _ask_movie_or_series() -> bool | None:
    choice = select_from_list(["Movie", "Series", "← Back"], "Select Type:")
    if choice == 2:
        return None
    return choice == 0


def _search(title: str, is_movie: bool) -> list[dict]:
    candidates = metadata.search_titles(title, is_movie)
    if candidates:
        return candidates
    # The keyless TMDB proxy occasionally only answers through Cinemeta.
    print_info(
        "[dim]TMDB unavailable: falling back to Cinemeta (original titles).[/dim]"
    )
    return metadata.cinemeta_candidates(title, is_movie)


def _pick_title(title: str, is_movie: bool) -> dict | None:
    print_info(f"Searching TMDB for '{title}'...")
    metas = _search(title, is_movie)
    if not metas:
        print_warning("No results found.")
        pause()
        return None

    options = [
        f"{meta.get('title') or meta.get('name') or 'Unknown'} "
        f"({meta.get('year') or '?'})"
        for meta in metas
    ]
    options.append("← Cancel")
    index = select_from_list(options, "Select Match:")
    if index == len(metas):
        return None
    return metas[index]


def _pick_episode(tmdb_id: int, imdb_id: str | None = None) -> tuple[int, int] | None:
    """Season/episode choice from the episode list, with a manual path."""
    season_map = _season_map(tmdb_id, imdb_id)
    if not season_map:
        season_str = get_user_input("Enter season number", default="1")
        if season_str is None:
            return None
        season = int(season_str) if season_str.isdigit() else 1
        ep_str = get_user_input("Enter episode number", default="1")
        if ep_str is None:
            return None
        episode = int(ep_str) if ep_str.isdigit() else 1
        return season, episode

    seasons = sorted(season_map)
    options = [f"Season {season}" for season in seasons] + [
        "Manual Input",
        "← Back",
    ]
    index = select_from_list(options, "Select Season:")
    if index == len(seasons) + 1:
        return None
    if index == len(seasons):
        season_str = get_user_input("Enter season number", default="1")
        if season_str is None:
            return None
        season = int(season_str) if season_str.isdigit() else 1
        ep_str = get_user_input("Enter episode number", default="1")
        if ep_str is None:
            return None
        episode = int(ep_str) if ep_str.isdigit() else 1
        return season, episode

    season = seasons[index]
    episodes = season_map[season]
    ep_options = [f"E{number:02d} - {name}" for number, name in episodes] + [
        "Manual Input",
        "← Cancel",
    ]
    ep_index = select_from_list(ep_options, f"Select Episode (Season {season}):")
    if ep_index == len(episodes) + 1:
        return None
    if ep_index == len(episodes):
        ep_str = get_user_input("Enter episode number", default="1")
        if ep_str is None:
            return None
        episode = int(ep_str) if ep_str.isdigit() else 1
        return season, episode
    return season, episodes[ep_index][0]


def _pick_subtitles(selection, title, imdb_id, is_movie, season, episode):
    """Ask for external subtitles; returns a track list, ``"back"`` or None."""
    embedded = selection.get("subtitles") or []
    if embedded:
        use_embedded = select_from_list(
            [
                f"Yes (load {len(embedded)} tracks)",
                "No (search external subtitles)",
                "← Back",
            ],
            "The stream has embedded subtitle tracks:",
        )
        if use_embedded == 0:
            return embedded
        if use_embedded == 2:
            return "back"

    user_lang = tracker.get_language() or "fr"
    lang_name = get_language_label(user_lang)
    want_subs = select_from_list(
        ["Yes", "No", "← Back"], f"Search for {lang_name} subtitles?"
    )
    if want_subs == 2:
        return "back"
    if want_subs == 1:
        return None

    current_imdb = imdb_id
    if not current_imdb:
        current_imdb = get_user_input(
            "Enter IMDB ID (e.g. tt0388629, leave blank to skip subtitles)"
        )
    if not current_imdb:
        return None

    print_info(f"Searching for {lang_name} subtitles...")
    subs = subtitle_extractor.search(
        imdb_id=current_imdb,
        season=None if is_movie else season,
        episode=None if is_movie else episode,
        lang_filter=user_lang,
        release=title,
    )
    if not subs:
        print_warning(f"No {lang_name} subtitles found.")
        pause()
        return None

    options = [describe_subtitle(sub) for sub in subs] + ["← Back", "Skip Subtitles"]
    index = select_from_list(options, "Select Subtitle:")
    if index == len(subs):
        return "back"
    if index == len(subs) + 1:
        return None
    return [subs[index]]


def _play(
    title: str,
    tmdb_id: int,
    imdb_id: str | None,
    is_movie: bool,
    season: int | None = None,
    episode: int | None = None,
    logo_url: str | None = None,
) -> bool:
    """Fetch the streams for one movie/episode, let the user pick, and play."""
    print_info("Searching Movix catalogs...")
    streams = movix.streams(
        tmdb_id,
        is_movie=is_movie,
        season=season,
        episode=episode,
        imdb_id=imdb_id,
    )
    playable = [entry for entry in streams if _is_playable(entry)]
    skipped = len(streams) - len(playable)
    if skipped:
        print_info(f"[dim]Skipped {skipped} unsupported link(s).[/dim]")

    if not playable:
        print_warning("No supported streams found on Movix.")
        pause()
        return False

    checker = _LinkChecker(playable).start()
    live_menu = supports_live_refresh()

    # The auto-source setting probes every source and launches the best one
    # without ever showing the stream menu (same behaviour as the other
    # providers). Background checks keep running even when the menu is shown.
    best = None
    if tracker.get_auto_source() and len(playable) > 1:
        print_info("Testing sources...")
        if _wait_for_checks(checker):
            ranked = _checked_ranked(playable)
            best = ranked[0] if ranked else None
        if best is None:
            print_warning("No source answered the check, select one manually.")
        else:
            print_success(f"Auto-picked: [cyan]{_checked_label(best)}[/cyan]")

    try:
        while True:
            if best is not None:
                selection, best = best, None
            else:
                selection = _select_stream(playable, checker, live_menu)
                if selection is _RETRY:
                    continue
                if selection is None:
                    return False

            subtitle_tracks = _pick_subtitles(
                selection, title, imdb_id, is_movie, season, episode
            )
            if subtitle_tracks == "back":
                continue

            display_title = _display_title(title, is_movie, season, episode)
            print_info(f"Starting playback: [cyan]{display_title}[/cyan]")

            probe = selection.get("probe") or {}
            if probe.get("ok") is False:
                print_warning(
                    f"{selection['source']} did not answer the check "
                    f"({_probe_reason(probe.get('error'))}); trying anyway."
                )

            success = _play_entry(selection, subtitle_tracks, display_title)

            if success:
                tracker.save_progress(
                    provider="Movix",
                    series_title=title,
                    season_title="Movie" if is_movie else f"Season {season}",
                    episode_title="Movie" if is_movie else f"Episode {episode}",
                    series_url=f"tmdb:{tmdb_id}|imdb:{imdb_id or ''}",
                    season_url="",
                    episode_url="",  # links expire: re-search on resume
                    logo_url=logo_url,
                )
                print_success("Local progress saved.")
                return True

            # Many provider links are dead or expired: offer another source.
            retry = select_from_list(
                ["Try another source", "← Back"],
                "Playback failed or was cancelled. What would you like to do?",
            )
            if retry == 1:
                pause()
                return False
    finally:
        checker.stop()


def _episode_loop(
    title: str,
    tmdb_id: int,
    imdb_id: str | None,
    is_movie: bool,
    season: int | None = None,
    episode: int | None = None,
    logo_url: str | None = None,
):
    """Play one episode, then propose the next one until the user backs out."""
    while True:
        success = _play(
            title=title,
            tmdb_id=tmdb_id,
            imdb_id=imdb_id,
            is_movie=is_movie,
            season=season,
            episode=episode,
            logo_url=logo_url,
        )
        if not success or is_movie:
            return
        choice = select_from_list(
            [f"▶ Play Episode {episode + 1}", "← Back"],
            f"Episode {episode} finished:",
        )
        if choice != 0:
            return
        episode += 1


def handle_movix():
    """Main entry point for the Movix provider (movies and series)."""
    print_header("🎥 Movix (Movies & Series)")

    is_movie = _ask_movie_or_series()
    if is_movie is None:
        return

    title = get_user_input("Search query (or 'exit' to back)")
    if not title or title.lower() == "exit":
        return

    selected = _pick_title(title, is_movie)
    if not selected:
        return

    media_title = selected.get("title") or selected.get("name") or title
    tmdb_id = selected.get("tmdb_id")
    imdb_id = selected.get("imdb_id")
    if not tmdb_id and imdb_id:
        # Cinemeta only carries IMDB ids; Movix catalogs are keyed by TMDB.
        tmdb_id = metadata.find_tmdb_id(imdb_id, is_movie)
    if not tmdb_id:
        print_warning("No TMDB id for this title; Movix cannot be queried.")
        pause()
        return

    if is_movie:
        _episode_loop(media_title, tmdb_id, imdb_id, True)
        return

    picked = _pick_episode(tmdb_id, imdb_id)
    if not picked:
        return
    season, episode = picked
    _episode_loop(media_title, tmdb_id, imdb_id, False, season, episode)


def open_result(selection):
    """Open a Movix entry coming from the global search."""
    parts = (selection.url or "").split(":")
    if len(parts) != 3 or parts[0] != "movix":
        print_warning("Invalid Movix result.")
        return
    is_movie = parts[2] == "movie"
    title = selection.title or f"TMDB {parts[1]}"

    if parts[1].startswith("tt"):
        # Cinemeta fallback result: the TMDB id is resolved on demand.
        tmdb_id = metadata.find_tmdb_id(parts[1], is_movie)
        if not tmdb_id:
            print_warning("Could not resolve this title to a TMDB id.")
            return
    else:
        try:
            tmdb_id = int(parts[1])
        except ValueError:
            print_warning("Invalid Movix result.")
            return

    if is_movie:
        _episode_loop(title, tmdb_id, None, True)
        return

    picked = _pick_episode(tmdb_id)
    if not picked:
        return
    season, episode = picked
    _episode_loop(title, tmdb_id, None, False, season, episode)


def resume_movix(data):
    """Resume Movix playback from history."""
    title = data["series_title"]
    is_movie = data.get("season_title") == "Movie"

    season_str = data.get("season_title", "").replace("Season ", "")
    season = int(season_str) if season_str.isdigit() else 1

    episode_str = data.get("episode_title", "").replace("Episode ", "")
    episode = int(episode_str) if episode_str.isdigit() else 1

    tmdb_id = None
    imdb_id = None
    for part in (data.get("series_url") or "").split("|"):
        key, _, value = part.partition(":")
        if key == "tmdb" and value.isdigit():
            tmdb_id = int(value)
        elif key == "imdb" and value.startswith("tt"):
            imdb_id = value

    if not tmdb_id:
        print_warning("This history entry no longer knows its TMDB id.")
        return

    display_title = _display_title(title, is_movie, season, episode)
    options = ["▶ Watch again", "← Cancel"]
    if not is_movie:
        options = [
            f"▶ Continue (Episode {episode + 1})",
            f"🔁 Watch again (Episode {episode})",
            "← Cancel",
        ]

    print_info(f"Found progress: [cyan]{display_title}[/cyan]")
    choice = select_from_list(options, "What would you like to do?")
    if choice == len(options) - 1:
        return
    if not is_movie and choice == 0:
        episode += 1

    _episode_loop(
        title,
        tmdb_id,
        imdb_id,
        is_movie,
        None if is_movie else season,
        None if is_movie else episode,
        data.get("logo_url"),
    )
