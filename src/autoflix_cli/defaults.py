# Default configurations acting as fallback
# These values are used if remote configuration cannot be loaded
#
# This is a plain Python mirror of data/players_info.jsonc, kept in sync by hand.
# See the comment block at the top of that file for what every key does.
#
# Launch mode keys (remembered here for quick reference):
#   mode        Default mode for every player: "proxy" or "direct"
#               (optional, defaults to "proxy").
#   modes       Per-player mode, overrides "mode":
#               "modes": {"mpv": "direct", "vlc": "proxy"}
#               "proxy"  -> through the local proxy (curl_cffi, browser-like
#                            TLS, retries, buffering); works everywhere.
#               "direct" -> upstream URL + headers handed to the player
#                            itself; faster, but the player must be able to
#                            fake the headers, which Cloudflare hosts refuse.
#               Only mpv and vlc accept "direct": a browser player always
#               goes through the proxy, since a Referer cannot be set on a
#               <video> tag. Use the "Test playback modes" dev tool to find
#               what works on a given embed, then pin it here.
#   mpv_options Extra mpv CLI options, only used in "direct" mode.
#               e.g. "mpv_options": ["--tls-verify=no"]

DEFAULT_PLAYERS = {
    "wishonly": {
        "type": "default",
        "referrer": "full",
        "alt-used": True,
        "sec_headers": "Sec-Fetch-Dest:empty;Sec-Fetch-Mode:cors;Sec-Fetch-Site:cross-site;Content-Cache: no-cache",
        "mode": "proxy",
    },
    "hgbazooka": {"type": "default"},
    "hailindihg": {"type": "default"},
    "gradehgplus": {"type": "default"},
    "taylorplayer": {"type": "default"},
    "vidmoly": {"type": "vidmoly"},
    # "oneupload": {"type": "default"},
    "tipfly": {"type": "default"},
    "lulustream": {"type": "default"},
    "luluvdo": {"type": "default"},
    "luluvdoo": {"type": "default"},
    "luluvid": {"type": "default"},
    "ups2up": {"type": "default"},
    "ico3c": {"type": "default"},
    "fsvid": {"type": "xupload"},
  "waaw": {"type": "default"},
    "darkibox": {"type": "default"},
    "minochinos": {"type": "vidhigh"},
    "movearnpre": {
        "type": "default",
        "referrer": "full",
        "alt-used": False,
        "sec_headers": "Sec-Fetch-Dest:empty;Sec-Fetch-Mode:cors;Sec-Fetch-Site:same-origin",
    },
    "smoothpre": {
        "type": "vidhigh",
        "mode": "proxy",
    },
    "vidhigh": {"type": "vidhigh"},
    "vidhideplus": {"type": "default"},
    "dinisglows": {
        "type": "default",
        "referrer": "full",
        "alt-used": True,
        "sec_headers": "Sec-Fetch-Dest:empty;Sec-Fetch-Mode:cors;Sec-Fetch-Site:same-origin",
    },
    "mivalyo": {"type": "default"},
    "dingtezuni": {"type": "default"},
    "bingezove": {"type": "default"},
    "ok.ru": {"type": "default"},
    "ansembed": { "type": "vidmoly" },
    "morencius": { "type": "default" },
    "videzz": {
        "type": "vidoza",
        "mode": "proxy",
        "no-header": True,
        "ext": "mp4",
    },
    "vidoza": {
        "type": "vidoza",
        "mode": "proxy",
        "no-header": True,
        "ext": "mp4",
    },
    "sendvid": {"type": "sendvid", "mode": "proxy", "ext": "mp4"},
    "sibnet": {
        "type": "sibnet",
        "mode": "proxy",
        "ext": "mp4",
        "referrer": "full",
        "no-header": True,
    },
    "uqload": {
        "type": "default",
        "sec_headers": "Sec-Fetch-Dest:video;Sec-Fetch-Mode:no-cors;Sec-Fetch-Site:same-site",
        "ext": "mp4",
    },
    "filemoon": {
        "type": "filemoon",
        "referrer": "https://ico3c.com/",
        "no-header": True,
    },
    "bysebuho": {
        "type": "filemoon",
        "referrer": "https://ico3c.com/",
        "no-header": True,
    },
    "bysekoze": {
        "type": "filemoon",
        "referrer": "https://ico3c.com/",
        "no-header": True,
    },
    "bysedikamoum": {
        "type": "filemoon",
        "referrer": "https://ico3c.com/",
        "no-header": True,
    },
    "kakaflix": {"type": "kakaflix"},
    # "myvidplay": {"type": "myvidplay", "referrer": "https://myvidplay.com/"},
    "embed4me": {"type": "embed4me"},
    "coflix.upn": {"type": "embed4me"},
    "veev": {"type": "veev", "ext": "mp4"},
    "xtremestream": {"type": "xtremestream", "referrer": "path"},
    "vidzy": { "type": "xupload", "referrer": "https://vidzy.org/", },
    "voe": { "type": "voe" },
    "voe.sx": { "type": "voe" },
    "jeremyparticipantanything": { "type": "voe" },
    "teresapoliticallearn": { "type": "voe" },
    "derricknationtop": { "type": "voe" },
    "brittanytotalunder": { "type": "voe" },
    "megankiddifference": { "type": "voe" },
    "caseyseemavoid": { "type": "voe" },
    "shanelocaldog": { "type": "voe" },
    "arianathankspecial": { "type": "voe" },
    "allisonargueworker": { "type": "voe" },
    "loritrainingstate": { "type": "voe" },
    "jamespatterncamera": { "type": "voe" },
    "claireguessthousand": { "type": "voe" }
}

DEFAULT_NEW_URL = {
    "lulustream": "luluvdo",
    "vidoza.net": "videzz.net",
    "uqload.cx": "uqload.is",
    # Dinisglows Player
    "mivalyo": "dinisglows",
    "vidhideplus": "dinisglows",
    "dingtezuni": "dinisglows",
    # Vidmoly Player
    "vidmoly.to": "vidmoly.biz",
    "vidmoly.me": "vidmoly.biz",
    "vidmoly.net": "vidmoly.biz",
}

DEFAULT_KAKAFLIX_PLAYERS = {
    "moon2": "ico3c",
    "viper": "ico3c",
    # "tokyo": "myvidplay"
}

DEFAULT_SOURCE_PORTAL = {
    "french-stream": "https://french-stream.one",
    "anime-sama": "https://anime-sama.tv",
    "voiranime": "https://voiranime.rip",
    "coflix": "https://coflix.domains",
    "aniwatch": "https://anivexa.otakunaija.name.ng",
    "aniwatch-fallback": "https://anivexa-api-navy.vercel.app",
    "aniwatch-fallback2": "https://bashapi.tech",
    "aniwatch-referer": "https://anizone.to",
    "animetosho": "https://feed.animetosho.net",
    "opensubtitles-stremio": "https://opensubtitles-v3.strem.io",
    "vidlink": "https://vidlink.pro",
    "megaplay": "https://megaplay.buzz",
    "meowtv": "https://api.meowtv.ru",
    "tmdb": "https://theemoviedb.hexa.su/api/tmdb",
    "hexa": "https://theemoviedb.hexa.su",
    "hexa-referer": "https://hexa.su",
    "multi-decrypt": "https://enc-dec.app/api",
    "mapple": "https://mapple.uk",
    "movix": "https://movix.ninja",
    "movix-api": "",
}
