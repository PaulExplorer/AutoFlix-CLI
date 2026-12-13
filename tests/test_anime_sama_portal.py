import pytest

from autoflix_cli.scraping import anime_sama


class FakeResponse:
    def __init__(self, text="", status_code=200, url=None):
        self.text = text
        self.status_code = status_code
        self.url = url

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class FakeScraper:
    def __init__(self, routes=None):
        self.routes = routes or {}
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append(url)
        for marker, response in self.routes.items():
            if marker in url:
                return response
        return FakeResponse(status_code=404)


SITE_PAGE = """<html><head><title>Anime-Sama</title></head><body>
<a class="btn-primary" href="/catalogue/">Catalogue</a>
</body></html>"""

STATUS_PAGE = """<html><head><title>Status des Domaines Anime-Sama</title></head><body>
<a class="btn-primary" href="https://anime-sama.test">Accéder à Anime-Sama</a>
</body></html>"""

TRANSFER_PAGE = """<html><head>
<title>Anime-Sama : transfert vers anime-sama.test</title>
</head><body>
<h1>Anime-Sama déménage sur anime-sama.test</h1>
<script>var TV = 'https://anime-sama.test'; location.replace(TV + '/');</script>
</body></html>"""


@pytest.fixture
def reset_origin(monkeypatch):
    monkeypatch.setattr(anime_sama, "website_origin", "")


def test_get_website_url_uses_the_site_directly(monkeypatch, reset_origin):
    fake = FakeScraper(
        {"anime-sama.test": FakeResponse(SITE_PAGE, url="https://anime-sama.test/")}
    )
    monkeypatch.setattr(anime_sama, "scraper", fake)

    assert anime_sama.get_website_url("https://anime-sama.test/") == (
        "https://anime-sama.test"
    )
    # The internal button of the site itself is not treated as a portal.
    assert fake.calls == ["https://anime-sama.test/"]


def test_get_website_url_follows_the_status_portal(monkeypatch, reset_origin):
    fake = FakeScraper(
        {
            "anime-sama.pw": FakeResponse(STATUS_PAGE, url="https://anime-sama.pw/"),
            "anime-sama.test": FakeResponse(
                SITE_PAGE, url="https://anime-sama.test/"
            ),
        }
    )
    monkeypatch.setattr(anime_sama, "scraper", fake)

    assert anime_sama.get_website_url("https://anime-sama.pw/") == (
        "https://anime-sama.test"
    )


def test_get_website_url_follows_a_domain_transfer_page(monkeypatch, reset_origin):
    fake = FakeScraper(
        {
            "old.test": FakeResponse(TRANSFER_PAGE, url="https://old.test/transfert/"),
            "anime-sama.test": FakeResponse(
                SITE_PAGE, url="https://anime-sama.test/"
            ),
        }
    )
    monkeypatch.setattr(anime_sama, "scraper", fake)

    assert anime_sama.get_website_url("https://old.test/") == "https://anime-sama.test"


def test_get_website_url_returns_the_origin_without_path(monkeypatch, reset_origin):
    fake = FakeScraper(
        {
            "anime-sama.test": FakeResponse(
                SITE_PAGE, url="https://anime-sama.test/catalogue/x/"
            )
        }
    )
    monkeypatch.setattr(anime_sama, "scraper", fake)

    assert anime_sama.get_website_url("https://anime-sama.test/catalogue/x/") == (
        "https://anime-sama.test"
    )
