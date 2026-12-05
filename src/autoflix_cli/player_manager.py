import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import time
import unicodedata
import urllib.parse
import webbrowser
from typing import Dict

from rich.progress import Progress, SpinnerColumn, TextColumn

from . import proxy
from .cli_utils import (
    console,
    print_error,
    print_info,
    print_success,
    print_warning,
    select_from_list,
)
from .scraping import player, stream_probe
from .tracker import tracker

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64; rv:144.0) Gecko/20100101 Firefox/144.0"
)

# Launch modes: "proxy" streams through the local Flask proxy (curl_cffi,
# impersonated TLS, retry/buffering), "direct" hands the upstream URL and the
# headers over to the external player.
MODE_PROXY = "proxy"
MODE_DIRECT = "direct"
VALID_MODES = (MODE_PROXY, MODE_DIRECT)
DEFAULT_MODE = MODE_PROXY

# Modes each player code is able to use. A browser plays the URL inside a web
# player page served by the proxy, so it can never play the upstream URL
# directly: there would be no way to set the Referer header.
PLAYER_MODES: Dict[str, tuple] = {
    "mpv": (MODE_PROXY, MODE_DIRECT),
    "vlc": (MODE_PROXY, MODE_DIRECT),
    "browser": (MODE_PROXY,),
}

# Sec-Fetch-* values sent when an embed declares no explicit sec_headers:
# they emulate the iframe context the real web player would use.
DEFAULT_IFRAME_SEC_HEADERS = {
    "Sec-Fetch-Dest": "iframe",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "same-origin",
}

# Applied in direct mode so mpv recovers from dead segments / flaky CDNs
# instead of dying on the first error (ffmpeg protocol options).
# "reconnect" and "reconnect_at_eof" are deliberately left off: they make
# ffmpeg retry every clean end of stream and stall playback while logging
# "Will reconnect at N in X second(s), error=End of file".
DEFAULT_DIRECT_MPV_OPTIONS = (
    "--cache=yes",
    "--stream-lavf-o=reconnect_streamed=1,reconnect_on_network_error=1,"
    "reconnect_delay_max=4",
)


def _guess_subtitle_ext(url: str) -> str:
    """Guess a subtitle file extension from its URL (.ass/.vtt/.srt...)."""
    path = url.split("?")[0].lower().rstrip("/")
    if path.endswith(".xz"):
        path = path[:-3].rstrip("/")
    for ext in (".ass", ".srt", ".vtt", ".ssa", ".sub"):
        if path.endswith(ext):
            return ext
    return ".srt"


# A bare language tag ("en", "pt-BR") can go in the file extension, where mpv
# reads it back to match --slang.
_LANG_TAG = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z]{2,4})?$")
_NAME_UNSAFE = re.compile(r"[^0-9A-Za-z]+")


def _ascii_name(value: str) -> str:
    """``Français`` -> ``Francais``: file names stay portable."""
    decomposed = unicodedata.normalize("NFKD", value)
    return decomposed.encode("ascii", "ignore").decode("ascii")


def _subtitle_name_parts(item) -> tuple:
    """``(label, code)`` used to name a downloaded subtitle file.

    Players list attached tracks by file name, so ``autoflix_sub_<random>.srt``
    left several languages indistinguishable. Providers are inconsistent:
    some put a code in ``lang`` and the English name in ``label``, MegaPlay puts
    the name in both. Both cases must give ``("English", "en")``.
    """
    if not isinstance(item, dict):
        return "", ""
    raw_lang = str(
        item.get("lang") or item.get("language") or item.get("srclang") or ""
    ).strip()
    label = str(item.get("label") or item.get("title") or "").strip()

    code = ""
    if _LANG_TAG.match(raw_lang):
        code = raw_lang.lower()
    elif raw_lang and not label:
        label = raw_lang

    if not code and label:
        from .languages import get_language_aliases

        code = {
            name: value for value, name in get_language_aliases().items()
        }.get(label.lower(), "")

    if label.lower() in ("", "?", "unknown") or label.lower() == code:
        label = ""
    return _NAME_UNSAFE.sub("_", _ascii_name(label)).strip("_")[:24], code


def _download_subtitles(subtitle_items) -> list:
    """
    Download subtitle file(s) and normalize them to clean UTF-8 SRT.

    Handles .xz/.gz/.zip, UTF-16/CP1252 payloads, VTT envelopes, ASS/SSA and
    the promotional cue injected by the stremio.homes add-on.

    Args:
        subtitle_items: List of dicts with a "url" key (or plain URL strings).
    Returns:
        List of local temp file paths.
    """
    import tempfile

    from curl_cffi import requests

    from .scraping.subtitles import normalize

    paths = []
    for item in subtitle_items:
        url = item["url"] if isinstance(item, dict) else item
        if not url or not isinstance(url, str) or not url.startswith("http"):
            continue
        try:
            headers = item.get("headers") if isinstance(item, dict) else None
            r = requests.get(url, timeout=15, impersonate="chrome", headers=headers)
            content = r.content
            if r.status_code != 200:
                print_error(f"Subtitle fetch failed ({r.status_code}): {url[:80]}")
                continue
            content = normalize.decompress(content, url)
            # Reject HTML error pages served with a 200 (they save to a
            # text track file the player refuses to open).
            if not normalize.looks_like_subtitle(content):
                print_error(f"Subtitle fetch returned an HTML page: {url[:80]}")
                continue
            text = normalize.to_srt(content, url)
            if not text.strip():
                print_error(f"Subtitle file is empty or unreadable: {url[:80]}")
                continue
            label, code = _subtitle_name_parts(item)
            prefix = f"autoflix_sub_{label}_" if label else "autoflix_sub_"
            suffix = f".{code}.srt" if code else ".srt"
            fd, temp_path = tempfile.mkstemp(suffix=suffix, prefix=prefix)
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
            paths.append(temp_path)
        except Exception as e:
            print_error(f"Failed to download subtitle: {e}")
    return paths


PLAYERS: Dict[str, Dict[str, str]] = {
    "mpv": {"display": "mpv"},
    "vlc": {"display": "vlc"},
    "browser": {"display": "browser"},
    "manual": {"display": "manual"},
}

CUSTOM_PREFIX = "custom:"


def slugify_custom_name(display: str) -> str:
    """Build a tracker code for a custom player from its display name."""
    import re

    slug = re.sub(r"[^a-z0-9_-]+", "_", display.strip().lower()).strip("_")
    return f"{CUSTOM_PREFIX}{slug or 'player'}"


def is_custom_player(code: str) -> bool:
    return isinstance(code, str) and code.startswith(CUSTOM_PREFIX)


def get_custom_player_config(code: str) -> dict | None:
    if not is_custom_player(code):
        return None
    return tracker.get_custom_player(code)


def get_player_display(code: str, default: str = "manual") -> str:
    if code in PLAYERS:
        return PLAYERS[code].get("display", default)
    custom = get_custom_player_config(code)
    if custom:
        return custom.get("display", code)
    return default


def get_all_players():
    items = [(code, f"{player['display']}") for code, player in PLAYERS.items()]
    for code, cfg in tracker.get_custom_players().items():
        items.append((code, f"{cfg.get('display', code)} (custom)"))
    return items


def list_playback_players() -> list:
    """Player codes offered at playback time (builtins + customs)."""
    return ["mpv", "vlc", "browser", *tracker.get_custom_players().keys()]


def get_player_modes(player_code: str) -> tuple:
    """Return the launch modes supported by a player code."""
    if is_custom_player(player_code):
        return (MODE_PROXY,)
    return PLAYER_MODES.get(player_code, (MODE_PROXY,))


def resolve_launch_mode(player_config: dict, player_code: str) -> str:
    """
    Resolve how a player must open the stream: through the proxy or directly.

    Precedence: the per-player "modes" entry, then the legacy global "mode"
    key, then the default. Unknown or unsupported values fall back to the
    proxy, which is the mode known to work everywhere.

    Args:
        player_config: Configuration of the matched embed player
        player_code: Player code ("mpv", "vlc", "browser")

    Returns:
        MODE_PROXY or MODE_DIRECT
    """
    player_config = player_config or {}
    if is_custom_player(player_code):
        return MODE_PROXY
    supported = get_player_modes(player_code)

    mode = None
    modes = player_config.get("modes")
    if isinstance(modes, dict):
        mode = modes.get(player_code)
    elif isinstance(modes, str):
        mode = modes
    if mode is None:
        mode = player_config.get("mode", DEFAULT_MODE)

    if not isinstance(mode, str) or mode not in VALID_MODES:
        if mode is not None:
            print_warning(
                f"Unknown launch mode '{mode}' for {player_code}, using '{DEFAULT_MODE}'."
            )
        return DEFAULT_MODE

    if mode not in supported:
        fallback = DEFAULT_MODE if DEFAULT_MODE in supported else supported[0]
        print_warning(
            f"{player_code} does not support '{mode}' mode, using '{fallback}'."
        )
        return fallback

    return mode


def get_vlc_path():
    """
    Find the VLC executable path.

    Returns:
        Path to VLC executable if found, None otherwise
    """
    # Check PATH first
    path = shutil.which("vlc")
    if path:
        return path

    if platform.system() == "Windows":
        # Check Registry
        try:
            import winreg

            for key_path in [
                r"SOFTWARE\VideoLAN\VLC",
                r"SOFTWARE\WOW6432Node\VideoLAN\VLC",
            ]:
                try:
                    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path) as key:
                        install_dir = winreg.QueryValueEx(key, "InstallDir")[0]
                        exe_path = os.path.join(install_dir, "vlc.exe")
                        if os.path.exists(exe_path):
                            return exe_path
                except FileNotFoundError:
                    continue
        except Exception:
            pass

        # Check common paths
        common_paths = [
            os.path.expandvars(r"%ProgramFiles%\VideoLAN\VLC\vlc.exe"),
            os.path.expandvars(r"%ProgramFiles(x86)%\VideoLAN\VLC\vlc.exe"),
        ]
        for p in common_paths:
            if os.path.exists(p):
                return p

    return None


def _get_player_executable(player_code: str) -> str | None:
    """Locate a player executable (the browser player needs none)."""
    if player_code == "browser":
        return None
    if is_custom_player(player_code):
        custom = get_custom_player_config(player_code)
        if not custom or not custom.get("command"):
            return None
        try:
            argv = shlex.split(custom["command"])
        except ValueError:
            return None
        if not argv:
            return None
        binary = argv[0]
        if os.path.exists(binary):
            return binary
        return shutil.which(binary)
    if player_code == "vlc":
        return get_vlc_path()
    return shutil.which(player_code)


def handle_player_error(context: str = "player") -> int:
    """
    Handle player errors and ask user what they want to do.

    Args:
        context: Context of the error (default: "player")

    Returns:
        User's choice index: 0 = try another, 1 = back
    """
    return select_from_list(
        ["Try another player", "← Back"],
        f"The {context} failed. What would you like to do?",
    )


def _player_exit_hint(code: int) -> str:
    """Human hint for a failed player exit code (see mpv(1) EXIT CODES)."""
    return {
        2: "the file could not be played (link likely dead or expired)",
    }.get(code, "")


class _PlaybackAborted(Exception):
    """Playback failed in a way that must not offer a retry."""


def _refresh_resolved_source(resolved):
    """Re-resolve a failed pre-resolved source (fresh CDN token).

    Signed-URL CDNs hand out short-lived, sometimes single-use tokens and
    occasionally serve a degraded playlist; relaunching the same URL then
    fails while a fresh resolve succeeds. Returns the fresh source, or None
    when the re-resolve itself fails (the caller keeps the old URL).
    """
    try:
        print_info("Link may have failed, resolving it again...")
        fresh = stream_probe.resolve_source(
            resolved.embed_name, resolved.embed_url, resolved.headers
        )
    except Exception as e:
        print_warning(f"Could not re-resolve source: {e}")
        return None
    if not fresh.ok or not fresh.stream_url:
        print_warning(
            f"Re-resolved source is unusable ({fresh.error or 'no stream'})."
        )
        return None
    return fresh


def _match_player_config(url: str) -> tuple:
    """Find the embed configuration matching the player host of an URL."""
    return player.match_player_config(url)


def _compute_referer(
    url: str, headers: dict, player_config: dict, domain: str, is_direct: bool
) -> str:
    """Compute the Referer to use for the upstream request."""
    if is_direct:
        return headers.get("Referer", "")

    setting = (player_config or {}).get("referrer")
    if setting == "full":
        referer = url
    elif setting == "path":
        referer = f"https://{domain}/"
    elif isinstance(setting, str):
        referer = setting
    else:
        referer = f"https://{domain}/"

    return referer if referer.endswith("/") else f"{referer}/"


def _resolve_stream(url: str, headers: dict, is_direct: bool):
    """Resolve the playable stream URL and optional extracted subtitle URL."""
    if is_direct:
        return url, None

    try:
        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            console=console,
        ) as progress:
            progress.add_task(description="Getting stream URL...", total=None)
            stream_res = player.get_hls_link(url, headers, return_subs=True)
    except Exception as e:
        print_error(f"Error resolving stream URL: {e}")
        return None, None

    if isinstance(stream_res, tuple):
        stream_url, extracted_sub = stream_res
    else:
        stream_url, extracted_sub = stream_res, None

    if stream_url and stream_url.startswith("/"):
        stream_url = (
            "https://"
            + url.removeprefix("https://")
            .removeprefix("http://")
            .split("/")[0]
            + stream_url
        )

    if not stream_url:
        print_error("Could not resolve stream URL.")

    return stream_url, extracted_sub


def _build_upstream_headers(
    headers: dict, referer: str, player_config: dict, domain: str
) -> dict:
    """Headers forwarded to the proxy for the upstream request."""
    proxy_headers = headers.copy()
    if referer:
        proxy_headers["Referer"] = referer

    if player_config.get("alt-used") is True:
        proxy_headers["Alt-Used"] = domain

    sec_headers = player_config.get("sec_headers")
    if isinstance(sec_headers, str):
        for part in sec_headers.split(";"):
            if ":" in part:
                key, value = part.split(":", 1)
                proxy_headers[key.strip()] = value.strip()
    return proxy_headers


def _build_proxy_url(
    stream_url: str, proxy_headers: dict, player_config: dict, is_mp4: bool
) -> str | None:
    """Build the local proxy URL for a stream (None if the proxy is down)."""
    if not proxy.PROXY_URL:
        return None

    # Some streams are served by the proxy itself (xtremestream /xs/master
    # decrypts the ftk segments). Wrapping an already-local URL a second time
    # would make /stream re-proxy every child URI, so hand it back untouched.
    parsed = urllib.parse.urlsplit(stream_url)
    if parsed.hostname in ("127.0.0.1", "localhost", "::1") and (
        parsed.port == proxy.PROXY_PORT or parsed.port is None
    ):
        return stream_url

    endpoint = "stream"
    if stream_url.lower().split("?")[0].endswith(".mpd"):
        # DASH manifests get their own route: /stream rewrites HLS only and
        # /video would force a single-file download path.
        endpoint = "mpd"
    elif player_config.get("ext") == "mp4" or is_mp4:
        endpoint = "video"

    encoded_url = urllib.parse.quote(stream_url)
    encoded_headers = urllib.parse.quote(json.dumps(proxy_headers))
    return (
        f"{proxy.PROXY_URL}/{endpoint}?url={encoded_url}"
        f"&headers={encoded_headers}"
    )


def _origin_from_referer(referer: str) -> str:
    """Build an Origin header value (scheme://host[:port]) from a referer."""
    if not referer:
        return ""

    parsed = urllib.parse.urlparse(referer)
    if not parsed.scheme or not parsed.netloc:
        return ""

    return f"{parsed.scheme}://{parsed.netloc}"


def _build_direct_headers(
    headers: dict, referer: str, player_config: dict, domain: str
) -> str:
    """
    Build the mpv --http-header-fields value used for direct playback.

    mpv expects a comma separated list of "Field: value" pairs. Referer and
    User-Agent are left out because they have dedicated mpv options.
    """
    player_config = player_config or {}
    if player_config.get("no-header") is True:
        return ""

    direct_headers = _build_upstream_headers(headers, referer, player_config, domain)
    direct_headers.pop("Referer", None)
    direct_headers.pop("User-Agent", None)

    origin = _origin_from_referer(referer)
    if origin:
        direct_headers.setdefault("Origin", origin)

    sec_headers = player_config.get("sec_headers")
    if not isinstance(sec_headers, str) or not sec_headers.strip():
        direct_headers.update(DEFAULT_IFRAME_SEC_HEADERS)

    return ",".join(f"{key}: {value}" for key, value in direct_headers.items())


def _extra_player_options(player_config: dict) -> list:
    """Extra CLI options for direct playback ("mpv_options" in the config)."""
    extra = (player_config or {}).get("mpv_options") or []
    if isinstance(extra, str):
        extra = extra.split()
    return [str(option) for option in extra]


def _mpv_subtitle_options() -> list:
    """Auto-select the user's language among embedded/attached tracks.

    ``--sub-auto=fuzzy`` picks up sidecar files the extractor downloaded and
    embedded tracks whose language tag is only approximate; ``--slang`` makes
    French (the configured language) win over the default English track.
    """
    language = tracker.get_language() or "fr"
    codes = [language] if language == "en" else [language, "en"]
    return [f"--slang={','.join(codes)}", "--sub-auto=fuzzy"]


def _build_proxy_command(
    stream_url: str,
    headers: dict,
    player_config: dict,
    referer: str,
    domain: str,
    is_mp4: bool,
    player_code: str,
    player_executable: str,
    title: str,
    subtitle_paths: list,
) -> list | None:
    """Build the external player command line pointing at the local proxy."""
    proxy_headers = _build_upstream_headers(headers, referer, player_config, domain)
    local_stream_url = _build_proxy_url(
        stream_url, proxy_headers, player_config, is_mp4
    )
    if local_stream_url is None:
        return None

    cmd = [player_executable, local_stream_url]
    if player_code == "vlc":
        cmd.append(f"--meta-title={title}")
    else:
        cmd.append(f"--title={title}")
        # mpv's ytdl_hook re-fetches the proxied URL a second time through
        # its own requests: on rate-limiting CDNs (VidLink...) that doubles
        # the upstream load for nothing. Raw proxy URLs need yt-dl anyway.
        cmd.append("--ytdl=no")
        if player_code == "mpv":
            cmd += _mpv_subtitle_options()

    for path in subtitle_paths:
        cmd.append(f"--sub-file={path}")

    return cmd


def _build_direct_command(
    stream_url: str,
    headers: dict,
    player_config: dict,
    referer: str,
    domain: str,
    player_code: str,
    player_executable: str,
    title: str,
    subtitle_paths: list,
) -> list:
    """Build the external player command line pointing at the upstream URL."""
    user_agent = headers.get("User-Agent", DEFAULT_USER_AGENT)

    cmd = [player_executable]
    if player_code == "vlc":
        cmd += [f":http-referrer={referer}", f":http-user-agent={user_agent}"]
        cmd.append(f"--meta-title={title}")
    else:
        cmd += [
            f"--referrer={referer}",
            f"--user-agent={user_agent}",
            f"--http-header-fields={_build_direct_headers(headers, referer, player_config, domain)}",
            f"--title={title}",
        ]
        cmd += list(DEFAULT_DIRECT_MPV_OPTIONS)
        cmd += _extra_player_options(player_config)
        if player_code == "mpv":
            cmd += _mpv_subtitle_options()

    for path in subtitle_paths:
        cmd.append(f"--sub-file={path}")

    cmd.append(stream_url)
    return cmd


def _build_browser_player_url(
    stream_url: str,
    headers: dict,
    player_config: dict,
    referer: str,
    domain: str,
    is_mp4: bool,
    subtitle_path: str | None,
) -> str | None:
    """Build the web player URL opened in the system browser."""
    proxy_headers = _build_upstream_headers(headers, referer, player_config, domain)
    local_stream_url = _build_proxy_url(
        stream_url, proxy_headers, player_config, is_mp4
    )
    if local_stream_url is None:
        return None

    browser_player_url = (
        f"{proxy.PROXY_URL}/player?url={urllib.parse.quote(local_stream_url)}"
    )
    if subtitle_path:
        browser_player_url += f"&sub_path={urllib.parse.quote(os.path.abspath(subtitle_path))}"

    return browser_player_url


def _play_in_browser(
    stream_url: str,
    headers: dict,
    player_config: dict,
    referer: str,
    domain: str,
    is_mp4: bool,
    subtitle_path: str | None,
) -> bool:
    """Open the stream in the system browser via the web player."""
    print_info("Launching [bold cyan]Browser[/bold cyan] Player...")

    browser_player_url = _build_browser_player_url(
        stream_url, headers, player_config, referer, domain, is_mp4, subtitle_path
    )
    if browser_player_url is None:
        print_error("Proxy server not initialized.")
        return False

    # Reset heartbeat and event
    proxy.player_finished_event.clear()
    proxy.player_heartbeat_time = time.time()

    webbrowser.open(browser_player_url)
    print_info(
        "Waiting for playback to finish in browser... (Close the tab to continue)"
    )

    try:
        # Polling loop
        while True:
            time.sleep(1)
            if proxy.player_finished_event.is_set():
                print_success(
                    "Playback finished (end of video or manually marked)."
                )
                return True

            # Check heartbeat timeout (e.g., > 6 seconds without heartbeat)
            if time.time() - proxy.player_heartbeat_time > 6.0:
                print_success("Browser tab closed or playback stopped.")
                return True
    except KeyboardInterrupt:
        print_info("\nPlayback interrupted by user.")
        return True
    except Exception as e:
        print_error(f"Error monitoring browser player: {e}")
        return False


def _play_via_proxy(
    stream_url: str,
    headers: dict,
    player_config: dict,
    referer: str,
    domain: str,
    is_mp4: bool,
    player_code: str,
    player_executable: str,
    title: str,
    subtitle_paths: list,
) -> bool:
    """Play the stream in an external player through the local proxy."""
    print_info(
        f"Launching [bold cyan]{player_code}[/bold cyan] via Proxy ({player_executable})..."
    )

    cmd = _build_proxy_command(
        stream_url,
        headers,
        player_config,
        referer,
        domain,
        is_mp4,
        player_code,
        player_executable,
        title,
        subtitle_paths,
    )
    if cmd is None:
        print_error("Proxy server not initialized.")
        return False

    if player_code == "vlc" and subtitle_paths:
        print_warning(
            "Note: VLC natively struggles to sync external subtitles on HLS/M3U8 streams (subtitles may flash). Strongly recommend using MPV instead."
        )

    try:
        subprocess.run(cmd, check=True)
        print_success("Playback completed successfully!")
        return True
    except subprocess.CalledProcessError as e:
        hint = _player_exit_hint(e.returncode)
        if hint:
            print_error(f"Error running player via proxy: {e} ({hint}).")
            raise _PlaybackAborted() from e
        print_error(f"Error running player via proxy: {e}")
    except Exception as e:
        print_error(f"Error running player via proxy: {e}")
    return False


def _play_direct(
    stream_url: str,
    headers: dict,
    player_config: dict,
    referer: str,
    domain: str,
    player_code: str,
    player_executable: str,
    title: str,
    subtitle_paths: list,
) -> bool:
    """Play the stream directly in an external player (no proxy)."""
    print_info(
        f"Launching [bold cyan]{player_code}[/bold cyan] directly ({player_executable})..."
    )

    cmd = _build_direct_command(
        stream_url,
        headers,
        player_config,
        referer,
        domain,
        player_code,
        player_executable,
        title,
        subtitle_paths,
    )
    if player_code == "mpv":
        print_info(f"Headers: {_build_direct_headers(headers, referer, player_config, domain)}")

    if player_code == "vlc" and subtitle_paths:
        print_warning(
            "Note: VLC natively struggles to sync external subtitles on HLS/M3U8 streams (subtitles may flash). Strongly recommend using MPV instead."
        )

    try:
        subprocess.run(cmd, check=True)
        print_success("Playback completed successfully!")
        return True
    except subprocess.CalledProcessError as e:
        hint = _player_exit_hint(e.returncode)
        if hint:
            print_error(f"Error running player: {e} ({hint}).")
            raise _PlaybackAborted() from e
        print_error(f"Error running player: {e}")
    except Exception as e:
        print_error(f"An unexpected error occurred: {e}")
    return False


def _build_custom_command(
    player_code: str,
    local_stream_url: str,
    title: str,
    subtitle_paths: list,
) -> list | None:
    """Build argv for a custom player (proxy URL only).

    Placeholders in the stored command: {url}, {title}, {sub} (first sub).
    Without {url}, the proxy URL is appended as the last argument.
    """
    custom = get_custom_player_config(player_code)
    if not custom or not custom.get("command"):
        return None
    try:
        argv = shlex.split(custom["command"])
    except ValueError:
        return None
    if not argv:
        return None
    first_sub = subtitle_paths[0] if subtitle_paths else ""
    expanded = [
        arg.replace("{url}", local_stream_url)
        .replace("{title}", title)
        .replace("{sub}", first_sub)
        for arg in argv
    ]
    if "{url}" not in custom["command"]:
        expanded.append(local_stream_url)
    return expanded


def _play_custom_via_proxy(
    stream_url: str,
    headers: dict,
    player_config: dict,
    referer: str,
    domain: str,
    is_mp4: bool,
    player_code: str,
    player_executable: str,
    title: str,
    subtitle_paths: list,
) -> bool:
    """Play the stream in a custom player through the local proxy."""
    custom = get_custom_player_config(player_code)
    display = (custom or {}).get("display", player_code)
    print_info(
        f"Launching [bold cyan]{display}[/bold cyan] via Proxy ({player_executable})..."
    )

    proxy_headers = _build_upstream_headers(headers, referer, player_config, domain)
    local_stream_url = _build_proxy_url(
        stream_url, proxy_headers, player_config, is_mp4
    )
    if local_stream_url is None:
        print_error("Proxy server not initialized.")
        return False

    cmd = _build_custom_command(player_code, local_stream_url, title, subtitle_paths)
    if cmd is None:
        print_error(f"Invalid command for custom player '{display}'.")
        return False

    try:
        subprocess.run(cmd, check=True)
        print_success("Playback completed successfully!")
        return True
    except subprocess.CalledProcessError as e:
        print_error(f"Error running player via proxy: {e}")
    except Exception as e:
        print_error(f"Error running player via proxy: {e}")
    return False


def _launch_player(
    stream_url: str,
    headers: dict,
    player_config: dict,
    player_code: str,
    mode: str,
    is_mp4: bool,
    referer: str,
    domain: str,
    title: str,
    subtitle_paths: list,
    subtitle_path: str | None = None,
) -> bool:
    """Launch a player on a stream using the requested mode."""
    if player_code == "browser":
        return _play_in_browser(
            stream_url,
            headers,
            player_config,
            referer,
            domain,
            is_mp4,
            subtitle_path,
        )

    if is_custom_player(player_code):
        if not proxy.PROXY_URL:
            print_error("Proxy server not initialized.")
            return False
        return _play_custom_via_proxy(
            stream_url,
            headers,
            player_config,
            referer,
            domain,
            is_mp4,
            player_code,
            _get_player_executable(player_code),
            title,
            subtitle_paths,
        )

    if mode == MODE_DIRECT:
        return _play_direct(
            stream_url,
            headers,
            player_config,
            referer,
            domain,
            player_code,
            _get_player_executable(player_code),
            title,
            subtitle_paths,
        )

    if mode == MODE_PROXY:
        if not proxy.PROXY_URL:
            print_error("Proxy server not initialized.")
            return False
        return _play_via_proxy(
            stream_url,
            headers,
            player_config,
            referer,
            domain,
            is_mp4,
            player_code,
            _get_player_executable(player_code),
            title,
            subtitle_paths,
        )

    print_error(f"Unknown launch mode: {mode}")
    return False


def _write_dev_debug_report(lines: list) -> str | None:
    """Save dev stream details to a file. Returns the path or None."""
    try:
        debug_dir = tracker.data_dir / "dev_debug"
        debug_dir.mkdir(parents=True, exist_ok=True)
        path = debug_dir / f"stream-{time.strftime('%Y%m%d-%H%M%S')}.txt"
        path.write_text("\n".join(lines), encoding="utf-8")
        return str(path)
    except OSError:
        return None


def _print_dev_stream_details(
    url: str,
    headers: dict,
    matched_player: str,
    player_config: dict,
    stream_url: str | None,
    extracted_sub: str | None,
) -> None:
    """Show resolved stream details in developer mode and save them."""
    extractor = (player_config or {}).get("type", "direct" if stream_url else "unknown")
    lines = [
        "[dev] embed URL: " + url,
        "[dev] headers: " + json.dumps(headers or {}),
        "[dev] matched player: " + (matched_player or "none"),
        "[dev] extractor type: " + str(extractor),
        "[dev] player config: " + json.dumps(player_config or {}),
        "[dev] stream URL: " + str(stream_url),
        "[dev] subtitle URL: " + str(extracted_sub),
    ]
    for line in lines:
        print_info(line)
    saved = _write_dev_debug_report(lines)
    if saved:
        print_info(f"[dev] details saved to: {saved}")


def _embed_domain(url: str, stream_url: str = None) -> str:
    """Host used for the Referer and the Alt-Used header.

    Shorthand embeds (``provider:9646``) carry no host and resolve to a
    stream that lives on the provider, so the stream host is used instead.
    """
    parts = url.split("/")
    if len(parts) > 2 and "." in parts[2]:
        return parts[2].lower()
    if stream_url:
        parts = stream_url.split("/")
        if len(parts) > 2 and "." in parts[2]:
            return parts[2].lower()
    return ""


def _config_for_resolved(player_config: dict, kind: str) -> tuple:
    """Embed config reconciled with what the probe actually found.

    Returns ``(config, is_mp4)``. An embed pinned to ``ext: "mp4"`` in the
    config can still answer with a playlist (uqload is the usual suspect), and
    serving a playlist through /video breaks playback, so the measured kind
    wins over the declared one.
    """
    player_config = player_config or {}
    is_mp4 = kind == stream_probe.KIND_MP4
    if not is_mp4 and player_config.get("ext") == "mp4":
        return {**player_config, "ext": "hls"}, False
    return player_config, is_mp4


def play_video(
    url: str,
    headers: dict,
    title: str = "AutoFlix Stream",
    subtitle_url: str = None,
    subtitles: list = None,
    is_direct: bool = False,
    is_mp4: bool = False,
    resolved=None,
) -> bool:
    """
    Attempt to play a video with the chosen player.

    Args:
        url: Video player URL
        headers: HTTP headers for the request
        title: Title of the video to display in the player
        subtitle_url: Single primary subtitle URL (kept for compatibility)
        subtitles: Optional list of subtitle track dicts ({"url", "label", ...})
            so the user can pick the language inside the player
        is_direct: Whether the URL is a direct media file
        is_mp4: Whether the stream is an MP4
        resolved: Optional already-probed ResolvedSource (auto source picker).
            When given, its stream URL, embed config and subtitle are used
            as is instead of resolving the embed a second time.

    Returns:
        True if playback succeeded, False otherwise
    """

    if hasattr(player, "wait_new_url"):
        player.wait_new_url()
    if hasattr(player, "new_url") and isinstance(player.new_url, dict):
        for old, new in player.new_url.items():
            url = url.replace(old, new)

    if resolved:
        print_info(
            f"Using pre-resolved source: [cyan]{resolved.embed_name}[/cyan]"
            f" ({resolved.quality_label})"
        )
    else:
        print_info(f"Resolving stream for: [cyan]{url}[/cyan]")

    subtitle_paths = []
    try:
        player_config, matched_player = _match_player_config(url)

        if resolved is not None:
            # The config must come from the embed the stream was taken from:
            # re-matching it on ``url`` would attach the wrong headers.
            player_config, is_mp4 = _config_for_resolved(
                resolved.player_config or player_config, resolved.kind
            )
            stream_url = resolved.stream_url
            extracted_sub = resolved.subtitle_url
        else:
            stream_url, extracted_sub = _resolve_stream(url, headers, is_direct)

        if tracker.get_developer_mode():
            _print_dev_stream_details(
                url, headers, matched_player, player_config, stream_url, extracted_sub
            )
        if extracted_sub and not subtitle_url:
            subtitle_url = extracted_sub

        if not stream_url:
            return False

        print_success(f"Stream URL: [cyan]{stream_url}[/cyan]")

        local_subtitle_path = subtitle_url
        subtitle_items = list(subtitles or [])
        if subtitle_url and subtitle_url.startswith("http"):
            subtitle_items.insert(0, subtitle_url)

        if subtitle_items:
            print_info("Downloading subtitle file(s) for compatibility...")
            subtitle_paths = _download_subtitles(subtitle_items)
            if subtitle_paths:
                local_subtitle_path = subtitle_paths[0]
                print_success(f"{len(subtitle_paths)} subtitle track(s) downloaded locally.")
            else:
                local_subtitle_path = None

        # Domain of the source page (used for Referer / Alt-Used headers).
        domain = _embed_domain(url, stream_url)

        force_manual_mode = False
        while True:  # Loop to allow retrying with another player
            player_pref = tracker.get_player()
            if force_manual_mode or not player_pref or player_pref == "manual":
                players = [*list_playback_players(), "← Back"]
                player_labels = [get_player_display(p, p) for p in players]
                player_choice = select_from_list(player_labels, "🎮 Select video player:")

                if players[player_choice] == "← Back":
                    return False

                player_name = players[player_choice]
            else:
                player_name = player_pref
                if (
                    player_name not in PLAYERS
                    and not is_custom_player(player_name)
                ):
                    print_warning(
                        f"Unknown player '{player_name}', pick one manually."
                    )
                    force_manual_mode = True
                    continue

            # Locate the player executable (the browser needs none).
            if player_name != "browser" and _get_player_executable(player_name) is None:
                if player_name == "vlc":
                    print_error("VLC not found. Please install it or add it to your PATH.")
                elif is_custom_player(player_name):
                    print_error(
                        f"Custom player '{get_player_display(player_name, player_name)}' not found. Check its command in Settings."
                    )
                else:
                    print_error(f"{player_name} is not installed or not in PATH.")
                retry = handle_player_error(player_name)
                if retry == 1:  # Back
                    return False
                force_manual_mode = True
                continue

            # Calculate Referer
            referer = _compute_referer(
                url, headers, player_config, domain, is_direct
            )

            # Determine Launch Mode from config
            mode = resolve_launch_mode(player_config, player_name)

            try:
                result = _launch_player(
                    stream_url=stream_url,
                    headers=headers,
                    player_config=player_config,
                    player_code=player_name,
                    mode=mode,
                    is_mp4=is_mp4,
                    referer=referer,
                    domain=domain,
                    title=title,
                    subtitle_paths=subtitle_paths,
                    subtitle_path=local_subtitle_path,
                )
            except _PlaybackAborted:
                return False

            if result:
                return True

            # Playback failed: ask what to do next.
            retry = select_from_list(
                [
                    "Try another player",
                    "Retry with same player",
                    "← Back",
                ],
                "The player failed. What would you like to do?",
            )
            if retry == 2:  # Back
                force_manual_mode = True
                return False
            # A failed launch often means a consumed/expired signed URL:
            # retry with a freshly resolved stream instead of the same one.
            if resolved is not None:
                fresh = _refresh_resolved_source(resolved)
                if fresh is not None:
                    resolved = fresh
                    player_config, is_mp4 = _config_for_resolved(
                        resolved.player_config or player_config, resolved.kind
                    )
                    stream_url = resolved.stream_url
                    domain = _embed_domain(url, stream_url)
            else:
                # Manual mode: the first resolve may have handed back a link
                # whose token already died (403 in the player) — re-resolving
                # mints a fresh one, like relaunching the episode would.
                fresh_stream, fresh_sub = _resolve_stream(url, headers, is_direct)
                if fresh_stream:
                    stream_url, extracted_sub = fresh_stream, fresh_sub
            # Otherwise loop to try again.

    finally:
        # Clean up temp subtitle files downloaded for playback compatibility.
        for path in subtitle_paths:
            try:
                os.remove(path)
            except OSError:
                pass
