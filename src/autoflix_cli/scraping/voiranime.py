"""Scraper for VoirAnime (https://voiranime.rip).

VoirAnime serves regular HTML pages, so the flow is:

1. ``GET /search/?q=...`` lists the matching series and films.
2. An anime page exposes its seasons in ``section#seasons``.
3. A season page exposes every episode and the languages it is available in.
4. An episode page carries the embed players in ``select#epLecteurSelect``.

Players are resolved only when an episode is selected: the page is fetched
once and every option of the player selector becomes a :class:`Player`.
"""

import re
from urllib.parse import quote, urlsplit

from bs4 import BeautifulSoup
from curl_cffi import requests as cffi_requests

from ..proxy import DNS_OPTIONS
from .config import portals, wait_portals
from .objects import (
    Player,
    SearchResult,
    SeasonAccess,
    VoirEpisode,
    VoirSeason,
    VoirSeries,
)

website_origin = ""

scraper = cffi_requests.Session(
    impersonate="chrome",
    curl_options=DNS_OPTIONS,
    allow_redirects="safe",
    headers={
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.8",
    },
)

# Languages VoirAnime exposes on its season pages. They are also the last
# path segment of an episode URL (``/episode-1/vostfr/``).
LANG_CODES = ("vostfr", "vf", "va", "vkr", "vj", "vcn", "vqc", "vf1", "vf2")

# Labels used for navigation/categories rather than real genres.
_NON_GENRES = {"animes", "films", "top animes"}

_EPISODE_URL_RE = re.compile(r"/episode-[^/]+/[^/]+/?$", re.IGNORECASE)


def _origin_of(url):
    """Return ``scheme://host`` for a URL, without its path."""
    parts = urlsplit(url)
    if parts.scheme and parts.netloc:
        return f"{parts.scheme}://{parts.netloc}"
    return url.rstrip("/")


def get_website_url(portal=None):
    """Resolve and remember the site origin.

    Visiting the homepage first primes the cookies a real browser would
    have and follows a domain change when the portal is redirected.
    """
    global website_origin

    if website_origin:
        return website_origin

    if portal is None:
        wait_portals()
        portal = portals["voiranime"]

    if not portal.startswith("http"):
        portal = "https://" + portal

    try:
        response = scraper.get(portal, timeout=20)
        response.raise_for_status()
        website_origin = _origin_of(response.url or portal)
    except Exception:
        website_origin = _origin_of(portal)

    scraper.headers.update(
        {"Referer": website_origin + "/", "Origin": website_origin}
    )
    return website_origin


def _url(path):
    """Make a site path absolute, leaving full URLs untouched."""
    path = str(path or "").strip()
    if not path:
        return ""
    if path.startswith(("http://", "https://")):
        return path
    if path.startswith("//"):
        return "https:" + path
    if not path.startswith("/"):
        path = "/" + path
    return get_website_url() + path


def _fetch(path, timeout=30):
    response = scraper.get(_url(path), timeout=timeout)
    response.raise_for_status()
    return response


def _soup(response):
    return BeautifulSoup(response.text, "html.parser")


def get_page(url):
    """Fetch a page and return ``(soup, final_url)``."""
    response = _fetch(url)
    return _soup(response), response.url or _url(url)


def _text(element):
    return element.get_text(" ", strip=True) if element else ""


def _page_title(soup):
    """Readable page title without the site suffix."""
    title = _text(soup.select_one(".hero-title")) or _text(soup.find("h1"))
    if title:
        return title
    raw = _text(soup.title)
    return raw.split(" en streaming")[0].split(" | ")[0].strip()


def _genres(soup):
    genres = []
    for element in soup.select(".hero-genres .genre-link"):
        genre = _text(element)
        if genre and genre.casefold() not in _NON_GENRES:
            genres.append(genre)
    return genres


def _cover(soup):
    image = soup.select_one(".hero-backdrop img") or soup.select_one(
        ".card-image, img"
    )
    return (image.get("src") or image.get("data-src") or "").strip() if image else ""


def search(query: str) -> list[SearchResult]:
    """Search the VoirAnime catalogue and return its cards."""
    query = (query or "").strip()
    if not query:
        return []

    response = _fetch(f"/search/?q={quote(query)}")
    soup = _soup(response)

    results = []
    seen = set()
    for card in soup.select(".anime-grid a.card-base, a.card-base"):
        href = card.get("href")
        if not href:
            continue

        title = _text(card.select_one(".card-title"))
        image = card.select_one("img")
        if not title and image:
            title = (image.get("alt") or "").strip()
        if not title:
            continue

        url = _url(href)
        if url in seen:
            continue
        seen.add(url)

        results.append(
            SearchResult(
                title=title,
                url=url,
                img=(image.get("src") or "").strip() if image else "",
                genres=[],
            )
        )

    return results


def _season_from_card(card):
    href = card.get("href")
    if not href:
        return None

    title = _text(card.select_one(".season-title"))
    if not title:
        title = (card.get("title") or "").strip()
    if not title:
        return None

    return SeasonAccess(title, _url(href))


def parse_series(soup, url=""):
    """Build a :class:`VoirSeries` from an already fetched anime page."""
    page_url = url or ""
    title = _page_title(soup) or "Unknown"

    seasons = []
    for card in soup.select("section#seasons a.season-card"):
        season = _season_from_card(card)
        if season:
            seasons.append(season)

    # A page without a season section still has a "watch" button pointing
    # at its single season (older entries and some films).
    if not seasons:
        watch = soup.select_one("a.btn-watch[href]")
        if watch:
            seasons.append(SeasonAccess(title, _url(watch["href"])))

    return VoirSeries(
        title=title,
        url=page_url,
        img=_cover(soup),
        genres=_genres(soup),
        seasons=seasons,
    )


def get_series(url: str) -> VoirSeries:
    soup, page_url = get_page(url)
    return parse_series(soup, page_url)


def _episode_url(href, lang):
    """Swap the language segment of an episode URL."""
    base = href.rstrip("/")
    head, _, _ = base.rpartition("/")
    if not head:
        return _url(href)
    return _url(f"{head}/{lang}/")


def _episode_langs(card, href):
    langs = [
        _text(badge).lower()
        for badge in card.select(".episode-langs .lang-badge")
        if _text(badge)
    ]
    if not langs:
        langs = [
            code.lower()
            for code in (card.get("data-langs") or "").split()
            if code
        ]
    if not langs:
        langs = [href.rstrip("/").rsplit("/", 1)[-1].lower()]
    return [code for code in langs if code in LANG_CODES]


def _append_episode(episodes, title, href, lang):
    url = _episode_url(href, lang)
    bucket = episodes.setdefault(lang.upper(), [])
    if any(episode.url == url for episode in bucket):
        return
    bucket.append(VoirEpisode(title, players=[], url=url, lang=lang.upper()))


def parse_season(soup, url=""):
    """Build a :class:`VoirSeason` from an already fetched season page."""
    page_url = url or ""
    title = _page_title(soup) or "Season"

    episodes: dict[str, list[VoirEpisode]] = {}
    for card in soup.select(".episodes-grid a.episode-card"):
        href = card.get("href")
        if not href:
            continue
        episode_title = _text(card.select_one(".episode-title")) or _text(
            card.select_one(".episode-number")
        )
        if not episode_title:
            episode_title = "Episode"
        for lang in _episode_langs(card, href):
            _append_episode(episodes, episode_title, href, lang)

    # Fallback for a page whose grid markup changed: use every episode link.
    if not episodes:
        for link in soup.select("a[href*='/episode-']"):
            href = link.get("href")
            if not href:
                continue
            episode_title = _text(link) or "Episode"
            for lang in _episode_langs(link, href):
                _append_episode(episodes, episode_title, href, lang)

    return VoirSeason(
        title=title,
        url=page_url,
        langs=list(episodes.keys()),
        episodes=episodes,
    )


def get_season(url: str) -> VoirSeason:
    soup, page_url = get_page(url)
    return parse_season(soup, page_url)


def _parse_players(soup):
    players: dict[str, Player] = {}

    selector = soup.select_one("select#epLecteurSelect")
    if selector:
        for option in selector.select("option"):
            url = (option.get("value") or "").strip()
            if not url or url.startswith(("about:", "javascript:", "#")):
                continue
            url = _url(url)
            if url and url not in players:
                players[url] = Player(_text(option) or "Lecteur", url)

    # Fallback when the selector is absent (layout change or plain embed).
    if not players:
        for frame in soup.select("iframe[src], video[src]"):
            url = (frame.get("src") or "").strip()
            if not url or url.startswith(("about:", "javascript:", "#")):
                continue
            url = _url(url)
            if url and url not in players:
                players[url] = Player("Embed", url)

    return list(players.values())


def parse_episode(soup, url=""):
    """Build a :class:`VoirEpisode` (players included) from an episode page."""
    page_url = url or ""
    title = _text(soup.select_one(".episode-title")) or _page_title(soup)
    return VoirEpisode(
        title=title or "Episode",
        players=_parse_players(soup),
        url=page_url,
    )


def get_episode(url: str) -> VoirEpisode:
    soup, page_url = get_page(url)
    return parse_episode(soup, page_url)


def get_episode_players(url: str) -> list[Player]:
    return get_episode(url).players


def resolve_players(episode: VoirEpisode) -> list[Player]:
    """Fill and return the players of one selected episode."""
    if not episode.players:
        episode.players = get_episode_players(episode.url)
    return episode.players


def is_episode_url(url: str) -> bool:
    return bool(_EPISODE_URL_RE.search(str(url or "")))


def page_has_seasons(soup) -> bool:
    return bool(soup.select_one("section#seasons, a.season-card"))


if __name__ == "__main__":
    print(search("one piece"))
