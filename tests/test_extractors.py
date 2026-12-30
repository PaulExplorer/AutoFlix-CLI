"""Offline tests for the repaired extractors (no network)."""

import base64
import codecs
import json
import urllib.parse

from autoflix_cli.scraping import player
from autoflix_cli.scraping.extractors import (
    common,
    filemoon,
    uqload,
    vidhigh,
    voe,
    xupload,
)


def _xupload_blob(url: str, hostname: str, width_n: int | None) -> str:
    """Craft an XUpload-style blob encoding ``url`` (mirrors the web player)."""
    seed = sum(hostname.encode()) & 255
    bc = (96 + width_n) // 2 if width_n is not None else 0
    raw = bytes(
        char ^ ((0x3D + i * 89 + seed + bc) & 255)
        for i, char in enumerate(url.encode())
    )[::-1]
    return base64.b64encode(raw).decode()


class _StubResponse:
    def __init__(self, text, url):
        self.text = text
        self.url = url
        self.status_code = 200

    def raise_for_status(self):
        pass


def _stub_fetch(monkeypatch, html, url="https://vidzy.cc/embed-abc123.html"):
    monkeypatch.setattr(
        xupload, "_fetch_embed_page", lambda u, h: _StubResponse(html, url)
    )


def test_player_reexports_extractors():
    """The dispatcher keeps exposing extractor functions (backward compat)."""
    assert player.get_hls_link_xupload is xupload.get_hls_link_xupload
    assert player.get_hls_link_default is not None
    assert set(player.PLAYER_EXTRACTORS) >= {
        "default", "xupload", "vidzy", "filemoon", "uqload", "voe",
    }


def test_xtremestream_emits_local_ftk_pipeline_url(monkeypatch):
    from autoflix_cli import proxy
    from autoflix_cli.scraping.extractors import xtremestream

    monkeypatch.setattr(proxy, "PROXY_PORT", 48913)
    monkeypatch.setattr(proxy, "PROXY_URL", "http://127.0.0.1:48913")
    source = "https://lecteur1.xtremestream.xyz/player/index.php?data=abc123"
    result = xtremestream.get_hls_link_xtremestream(source, {})
    assert result is not None
    assert result.startswith("http://127.0.0.1:48913/xs/master?data=abc123")
    assert "u=" in result
    # The proxy already serves the full pipeline (extractor + pass-through in
    # player_manager), so no second /stream wrapping is needed.
    assert "/stream?url=" not in result
    # Nothing extractable -> None, and never a proxy start.
    monkeypatch.setattr(proxy, "start_proxy_server", lambda port=0: (_ for _ in ()).throw(AssertionError("must not start")))
    assert xtremestream.get_hls_link_xtremestream("https://lecteur1.xtremestream.xyz/player/x.html", {}) is None


def test_xupload_decode_with_width_constant(monkeypatch):
    stream = "https://u14.vidzy.cc/hls2/02/00046/abc123_o/master.m3u8?t=tok"
    blob = _xupload_blob(stream, "vidzy.cc", 126)
    html = (
        "player = videojs('vjsplayer', {sources: [{src: (function(s){"
        "var h=(location&&location.hostname)||\"\",H=0;"
        "var BC=0;try{var _p=document.createElement(\"div\");"
        "_p.style.cssText=\"position:absolute;width:calc(1in + 126px)\";"
        "BC=_ch.offsetWidth|0;}catch(e){}"
        "var b=atob(s),a=b.split(\"\").reverse().join(\"\"),r=\"\";"
        "for(var i=0;i<a.length;i++){var kk=(0x3d+i*89+H+BC)&255;"
        "r+=String.fromCharCode(a.charCodeAt(i)^kk)}"
        "return r})(\"" + blob + "\"), type: \"application/x-mpegURL\"}]});"
    )
    _stub_fetch(monkeypatch, html)
    assert xupload.get_hls_link_xupload("https://vidzy.cc/embed-abc123.html", {}) == stream


def test_xupload_decode_brute_force_without_width(monkeypatch):
    # Browser check present but width constant unreadable: BC is brute-forced.
    stream = "https://r1.fsvid.lol/hls2/03/00025/xyz_o/master.m3u8?t=tok"
    blob = _xupload_blob(stream, "fsvid.lol", 100)
    html = (
        'sources: [{src: (function(s){var BC=0;'
        'try{BC=_ch.offsetWidth|0;}catch(e){}return atob(s)})("' + blob + '")}]'
    )
    _stub_fetch(monkeypatch, html, "https://fsvid.lol/embed-xyz.html")
    assert xupload.get_hls_link_xupload("https://fsvid.lol/embed-xyz.html", {}) == stream


def test_xupload_returns_none_without_blob(monkeypatch):
    _stub_fetch(monkeypatch, "<html><body>no player here</body></html>")
    assert xupload.get_hls_link_xupload("https://vidzy.cc/embed-abc.html", {}) is None


def test_streamhide_links_priority_and_relative():
    html = (
        'jwplayer("vjsplayer").setup({sources:[{file:links.hls4||links.hls3||links.hls2}]});'
        'links={"hls4":"/stream/abc/def/123/master.m3u8",'
        '"hls3":"https://cdn.example.com/h3/master.txt",'
        '"hls2":"https://cdn.example.com/h2/master.m3u8"}'
    )
    assert (
        common._extract_streamhide_links(html, "https://wishonly.site/e/xyz")
        == "https://wishonly.site/stream/abc/def/123/master.m3u8"
    )


def test_streamhide_links_falls_back_to_hls2():
    html = 'links={"hls2":"https://cdn.example.com/h2/master.m3u8"}'
    assert (
        common._extract_streamhide_links(html, "https://x.test/e/1")
        == "https://cdn.example.com/h2/master.m3u8"
    )


def test_streamhide_links_invalid_json():
    assert common._extract_streamhide_links("links={not json", "https://x/") is None
    assert common._extract_streamhide_links("no links here", "https://x/") is None


def test_streamhide_candidates_priority_order():
    html = (
        'links={"hls2":"https://a.test/h2/master.m3u8",'
        '"hls4":"/stream/x/y/z/master.txt",'
        '"hls3":"https://b.test/h3/master.txt"}'
    )
    assert common._extract_streamhide_candidates(html, "https://wishonly.site/e/x") == [
        "https://wishonly.site/stream/x/y/z/master.txt",
        "https://b.test/h3/master.txt",
        "https://a.test/h2/master.m3u8",
    ]


def test_jwplayer_source_absolute_and_relative():
    assert (
        common._extract_jwplayer_source(
            'setup({sources:[{file:"https://cdn.example.com/v/master.m3u8"}]})',
            "https://x.test/e/1",
        )
        == "https://cdn.example.com/v/master.m3u8"
    )
    assert (
        common._extract_jwplayer_source(
            "sources:[{file:'/s/abc/master.m3u8'}]", "https://uqload.cx/embed-1.html"
        )
        == "https://uqload.cx/s/abc/master.m3u8"
    )


def test_filemoon_select_parts_versioned():
    parts = [f"part-{i}" for i in range(30)]
    playback = {"version": "7"}
    assert filemoon._filemoon_select_parts(playback, parts) == ["part-6", "part-23"]
    playback = {"version": "1"}
    assert filemoon._filemoon_select_parts(playback, parts) == ["part-0", "part-29"]


def test_filemoon_select_parts_unknown_version_keeps_all():
    parts = ["a", "b"]
    assert filemoon._filemoon_select_parts({"version": "99"}, parts) == parts
    assert filemoon._filemoon_select_parts({}, parts) == parts
    short = ["only-one"]
    assert filemoon._filemoon_select_parts({"version": "7"}, short) == short


def test_uqload_delegates_to_default(monkeypatch):
    seen = {}

    def fake_default(url, headers, config=None, _depth=0):
        seen["url"] = url
        return "https://cdn.example.com/master.m3u8"

    monkeypatch.setattr(uqload, "get_hls_link_default", fake_default)
    assert (
        uqload.get_hls_link_uqload("https://uqload.cx/embed-abc.html", {})
        == "https://cdn.example.com/master.m3u8"
    )
    assert seen["url"] == "https://uqload.cx/embed-abc.html"


class _FullStubResponse:
    def __init__(self, text, url, headers=None, status_code=200):
        self.text = text
        self.url = url
        self.headers = headers or {}
        self.status_code = status_code

    def raise_for_status(self):
        pass

    def json(self):
        return json.loads(self.text)


def _voe_encode_ct(payload: dict) -> str:
    """Inverse of voe._voe_decode for a symbols-only LUT pair set."""
    step1 = base64.b64encode(json.dumps(payload).encode()).decode()
    step2 = "".join(chr(ord(ch) + 3) for ch in step1[::-1])
    step3 = base64.b64encode(step2.encode()).decode()
    with_pairs = "@$".join(step3[i : i + 8] for i in range(0, len(step3), 8))
    return codecs.encode(with_pairs, "rot_13")


def test_voe_finds_loader_script_not_adjacent_to_payload(monkeypatch):
    # Current template: payload script, then unrelated inline scripts, then
    # the /js/loader.<hash>.js holding the LUT.
    ct = _voe_encode_ct({"source": "https://cdn.example.com/master.m3u8"})
    page = (
        '<script type="application/json">["' + ct + '"]</script>\n'
        "<script>(function(){var langs=['en','fr']})()</script>\n"
        '<script src="/js/loader.abc123.js"></script>\n'
        '<script src="https://ads.example.com/x.js"></script>'
    )
    embed = "https://brittanytotalunder.com/e/abc123XYZ9"

    class _Session:
        def get(self, url, headers=None, impersonate=None):
            if "loader" in url:
                return _FullStubResponse(
                    "var l=['@$','^^','~@','%?','*~','!!','#&'];", url
                )
            return _FullStubResponse(page, embed)

    monkeypatch.setattr(voe, "get_scraper", lambda: _Session())
    assert (
        voe.get_hls_link_voe(embed, {})
        == "https://cdn.example.com/master.m3u8"
    )


def test_vidhigh_prefers_hls_lane_and_encrypts_with_hostname(monkeypatch):
    host = "vidhigh-player.com"
    slug = "abc123XYZ9"
    payload = json.dumps(
        {
            "stream": {
                "tiktok": "https://tt.example.com/master.txt",
                "hls": "https://hls.example.com/master.txt",
            }
        }
    ).encode()
    cipher_hex = vidhigh._vidhigh_crypt(payload, host, decrypt=False).hex()
    seen = {}

    class _Session:
        def get(self, url, headers=None, impersonate=None):
            if "/api/stream/tracking" in url:
                query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
                seen["c"] = query["c"][0]
                return _FullStubResponse(
                    "", url, headers={"x-tracking": cipher_hex}, status_code=204
                )
            return _FullStubResponse(
                "<html>vidhigh</html>", f"https://{host}/{slug}"
            )

    monkeypatch.setattr(vidhigh, "get_scraper", lambda: _Session())
    result = vidhigh.get_hls_link_vidhigh(
        "https://smoothpre.com/embed/abc123XYZ9", {}
    )
    assert result == "https://hls.example.com/master.txt"
    # The slug must be encrypted with the page hostname as IV seed.
    plain = vidhigh._vidhigh_crypt(
        bytes.fromhex(seen["c"]), host, decrypt=True
    )
    assert plain.decode() == slug


def test_vidhigh_delegates_legacy_page_to_default(monkeypatch):
    from autoflix_cli.scraping.extractors import default as default_mod

    class _Session:
        def get(self, url, headers=None, impersonate=None):
            return _FullStubResponse("<html>EarnVids</html>", url)

    monkeypatch.setattr(vidhigh, "get_scraper", lambda: _Session())
    monkeypatch.setattr(
        default_mod,
        "get_hls_link_default",
        lambda url, headers, config=None, _depth=0: "https://cdn.example.com/legacy.m3u8",
    )
    assert (
        vidhigh.get_hls_link_vidhigh("https://smoothpre.com/embed/old12345", {})
        == "https://cdn.example.com/legacy.m3u8"
    )
