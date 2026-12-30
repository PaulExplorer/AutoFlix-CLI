import binascii
import json
import time
import urllib.parse

from Crypto.Cipher import AES
from Crypto.Util.Padding import pad, unpad

from .common import get_scraper

# VidHigh player (smoothpre/minochinos embeds now redirect to
# vidhigh-player.com / vidhigh-stream.com SPA pages). The page bundle
# fetches GET /api/stream/tracking?c=<hex>&transport=body where the slug is
# AES-CBC encrypted with a key/IV derived from fixed char tables and the
# page hostname, and the response payload rides in the x-tracking header
# (204) as AES-CBC hex. Decrypted JSON carries stream lanes:
# tiktok / tiktok_alt / hls / direct. The tiktok lanes fail in mpv even
# through the proxy (verified), so the plain hls lane wins when present.

_KEY_CHARS = ["𝕊", "𝔼", "𝕮", "𝚁", "𝔼", "𝚃", "𝓚", "𝓔", "𝓨", "𝟙", "𝟚", "𝟛"]
_SALT_CHARS = ["🔐", "🗝️", "🔑", "🚪", "🛡️", "⚡"]


def _vidhigh_key_hex() -> str:
    """Hex key from the bundle's generateKey() (truncated to 32 chars)."""
    key = "".join(format(ord(char[0]), "x") for char in _KEY_CHARS)
    key += format(int(time.time() / 86400000), "x")
    return key[:32].ljust(32, "0")


def _vidhigh_iv_hex(seed: str) -> str:
    """Hex IV from generateIV(seed): salt chars + hex of the seed string."""
    iv = "".join(format(ord(char[0]), "x") for char in _SALT_CHARS)
    if seed:
        iv += "".join(format(byte, "02x") for byte in seed.encode())
    return iv[:32].ljust(32, "0")


def _vidhigh_crypt(data: bytes, seed: str, decrypt: bool) -> bytes:
    cipher = AES.new(
        binascii.unhexlify(_vidhigh_key_hex()),
        AES.MODE_CBC,
        binascii.unhexlify(_vidhigh_iv_hex(seed)),
    )
    if decrypt:
        return unpad(cipher.decrypt(data), AES.block_size)
    return cipher.encrypt(pad(data, AES.block_size))


def get_hls_link_vidhigh(url: str, headers: dict = None, config: dict = None) -> str | None:
    """Extract the HLS link from a VidHigh-backed embed.

    Args:
        url: Player URL (smoothpre/minochinos/vidhigh embed page URL)
        headers: HTTP headers for the request
        config: Player config (unused)

    Returns:
        HLS stream URL (hls lane preferred), or None on failure.
    """
    response = get_scraper().get(
        url, headers=dict(headers or {}), impersonate="chrome"
    )
    response.raise_for_status()
    final_url = str(response.url or url)
    parsed = urllib.parse.urlparse(final_url)
    host = parsed.hostname or ""
    slug = parsed.path.rstrip("/").rsplit("/", 1)[-1]
    if not host or not slug:
        return None

    # Mixed hosts: some older embeds still serve the legacy EarnVids page
    # instead of redirecting to VidHigh. Those go through the default
    # extractor (which unlocks them with the caller's Referer).
    if "vidhigh" not in host:
        from .default import get_hls_link_default

        return get_hls_link_default(url, headers or {}, config)

    cipher_hex = _vidhigh_crypt(slug.encode(), host, decrypt=False).hex()
    tracking_url = (
        f"https://{host}/api/stream/tracking"
        f"?c={cipher_hex}&transport=body"
    )
    tracking = get_scraper().get(
        tracking_url,
        headers={
            **dict(headers or {}),
            "Referer": final_url,
            "Accept": "application/json, text/plain, */*",
        },
        impersonate="chrome",
    )
    payload = tracking.headers.get("x-tracking")
    if not payload:
        try:
            payload = tracking.json().get("tracking")
        except Exception:
            payload = tracking.text.strip() or None
    if not payload:
        return None

    if payload.lstrip().startswith("{"):
        data = json.loads(payload)
    else:
        try:
            plain = _vidhigh_crypt(
                binascii.unhexlify(payload.strip()), host, decrypt=True
            )
            data = json.loads(plain.decode("utf-8"))
        except Exception:
            return None

    stream = data.get("stream") if isinstance(data, dict) else None
    if not isinstance(stream, dict):
        return None
    for lane in ("hls", "tiktok", "tiktok_alt", "direct"):
        lane_url = stream.get(lane)
        if isinstance(lane_url, str) and lane_url:
            return lane_url
    return None
