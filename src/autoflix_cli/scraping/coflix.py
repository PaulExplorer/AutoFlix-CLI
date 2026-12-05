import base64
import json
import re

from bs4 import BeautifulSoup
from curl_cffi import requests as cffi_requests

from ..proxy import DNS_OPTIONS
from .botblocker import is_check_page, solve
from .objects import (
    CoflixMovie,
    CoflixSeason,
    CoflixSeries,
    Episode,
    EpisodeAccess,
    Player,
    SearchResult,
)

website_origin = ""
scraper = cffi_requests.Session(impersonate="chrome", curl_options=DNS_OPTIONS, allow_redirects=True)


from .config import portals, wait_portals


def _get(url, headers=None, retries=3):
    """GET a page, automatically resolving a BotBlocker check when detected."""
    for attempt in range(retries):
        response = scraper.get(url, headers=headers)
        if not is_check_page(response.text):
            return response
        if not solve(scraper, response.text, url=url) and attempt == retries - 1:
            break
    raise RuntimeError(f"Unable to bypass BotBlocker for {url}")


def get_website_url(portal=None):
    global website_origin

    if website_origin:
        return

    if portal is None:
        wait_portals()
        portal = portals["coflix"]

    if not portal.startswith("http"):
        portal = "https://" + portal

    response = _get(portal)
    response.raise_for_status()

    content = response.text

    if 'redirect_url":"' in content:
        website_origin = content.split('redirect_url":"')[1].split('"')[0]
        if website_origin.startswith("http://"):
            website_origin = "https://" + website_origin[7:]
    else:
        website_origin = response.url

    website_origin = website_origin.rstrip("/")
    scraper.headers.update({"Accept-Language": "fr-FR,en-US;q=0.7,en;q=0.3"})

    _get(website_origin)


def search(query: str) -> list[SearchResult]:
    page = website_origin + f"/?s={query}"

    response = _get(page)
    response.raise_for_status()

    content = response.text
    soup = BeautifulSoup(content, "html5lib")

    results: list[SearchResult] = []

    for result in soup.find_all("div", {"class": "md-manga-card"}):
        try:
            if result.find("img").attrs["src"]:
                image: str = "https:" + result.find("img").attrs["src"]
            else: image = None
        except Exception: image = None

        title = result.find("p", {"class": "md-manga-card-name"}).text
        url = result.find("a").attrs["href"]

        results.append(SearchResult(title, url, image, []))

    return results


def get_players(players_url: str) -> list[Player]:
    """
    Get list of players from a player URL.

    Args:
        players_url: URL to fetch players from

    Returns:
        List of Player objects
    """

    headers = {
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "fr-FR,en-US;q=0.7,en;q=0.3",
        "Sec-GPC": "1",
        "Upgrade-Insecure-Requests": "1",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "cross-site",
        "Sec-Fetch-User": "?1",
        "Priority": "u=0, i",
        "Referer": website_origin,
    }

    response = _get(players_url, headers=headers)
    response.raise_for_status()

    content = response.text
    soup = BeautifulSoup(content, "html5lib")

    players = []
    for li in soup.find_all("li"):
        if "onclick" in li.attrs and "showVideo" in li.attrs["onclick"]:
            player_name = li.find("span").text.strip()
            player_name = player_name.split(" /")[0]
            link = base64.b64decode(li.attrs["onclick"].split("'")[1].split("'")[0])
            players.append(Player(player_name, str(link, "utf-8")))

    return players


def _parse_cfservers(content: str) -> list[Player]:
    start = content.find('var cfServers = ')
    if start == -1:
        return []
    bracket_start = content.find('[', start)
    if bracket_start == -1:
        return []
    depth = 0
    bracket_end = -1
    for i in range(bracket_start, len(content)):
        if content[i] == '[':
            depth += 1
        elif content[i] == ']':
            depth -= 1
            if depth == 0:
                bracket_end = i + 1
                break
    if bracket_end == -1:
        return []
    try:
        servers = json.loads(content[bracket_start:bracket_end])
        return [Player(s["nombre"], s["embed_url"]) for s in servers]
    except (json.JSONDecodeError, KeyError):
        return []


def get_episode(url: str) -> Episode:
    """
    Get episode details including players.

    Args:
        url: Episode URL

    Returns:
        Episode object with title and players
    """
    response = _get(url)
    response.raise_for_status()

    content = response.text
    soup = BeautifulSoup(content, "html5lib")

    title: str = soup.find("h1").text

    players = _parse_cfservers(content)
    if len(players) > 0 and "lecteurvideo.com" in players[0].url:
        players = get_players(players[0].url)

    return Episode(title, players)

def get_genres(soup) -> list[str]:
    genres: list[str] = []
    genres_container = soup.find("div", {"class": "cf-movie-tags-row"})

    if genres_container:
        for genre_link in genres_container.find_all("a"):
            genres.append(genre_link.text)

    return genres

def get_content_img(soup) -> str:
    try:
        if soup.find("img", {"class": "cf-movie-cover-img"}).attrs["src"]:
            return soup.find("img", {"class": "cf-movie-cover-img"}).attrs["src"]
    except Exception: pass

    return None

def get_movie(url: str) -> CoflixMovie:
    response = _get(url)
    response.raise_for_status()

    content = response.text
    soup = BeautifulSoup(content, "html5lib")

    title: str = soup.find("h1").text.strip()
    img: str = get_content_img(soup)
    genres: list[str] = get_genres(soup)

    players = _parse_cfservers(content)
    if len(players) > 0 and "lecteurvideo.com" in players[0].url:
        players = get_players(players[0].url)

    return CoflixMovie(title, url, img, genres, players)

def get_season_name(soup, id):
    season_container = soup.find("div", {"id": "cfSeasonTabs"})

    for season in season_container.find_all("button"):
        if season.attrs["data-season"] == id:
            title = season.get_text(strip=True)
            span_text = season.find('span', class_='cf-server-tab-lang').get_text(strip=True)

            title = title.replace(span_text, "")
            result = f"{title} ({span_text})"

            return result

    try:
        return "Saison" + (int(id) + 1)
    except Exception:
        return "Saison Inconnu"

def get_series(url: str) -> CoflixSeries:
    response = _get(url)
    response.raise_for_status()

    content = response.text
    soup = BeautifulSoup(content, "html5lib")

    title: str = soup.find("h1").text.strip()
    img: str = get_content_img(soup)
    genres: list[str] = get_genres(soup)

    seasons: list[CoflixSeason] = []

    for season in soup.find_all("div", {"class": "cf-episodes-panel"}):
        episodes: list[EpisodeAccess] = []
        for episode in season.find_all("div", {"class": "cf-episode-item"}):
            episode_name = episode.find("span", {"class": "cf-episode-title"}).text
            onclick = episode.attrs.get("onclick", "")
            match = re.search(r"https?://[^\s'\"<>]+", onclick)
            episode_url = match.group(0) if match else onclick

            episodes.append(EpisodeAccess(episode_name, episode_url))

        season_name = get_season_name(soup, season.attrs["data-panel"])

        seasons.append(CoflixSeason(season_name, episodes))

    return CoflixSeries(title, url, img, genres, seasons)


def get_content(url: str):
    """
    Auto-detect and get content (movie or series) based on URL.

    Args:
        url: Content URL

    Returns:
        CoflixMovie if URL contains '/film/', CoflixSeries otherwise
    """
    if "/film/" in url:
        return get_movie(url)
    return get_series(url)


if __name__ == "__main__":
    # print(search("mercredi"))
    # print(get_series("https://coflix.foo/serie/game-of-thrones/"))
    # print(get_season("https://coflix.foo/wp-json/apiflix/v1/series/14261/4"))
    print(get_episode("https://coflix.foo/episode/game-of-thrones-4x9/"))
