"""Shared audio-version preference for every anime provider.

Providers spell their versions differently (``vostfr`` on Anime-Sama,
``VO`` on FRAnime, ``VOSTFR`` on VoirAnime) and some expose extra dubs
(``vj``, ``va``, ``vkr``, ``vcn``...).  The user preference is stored under
one canonical key and applied through the helpers below, so the setting
means the same thing on every anime provider.
"""

from ..cli_utils import print_info, select_from_list
from ..tracker import tracker

# Original Japanese audio, best first: the subtitled version, then raw.
_ORIGINAL_PRIORITY = ("vostfr", "vo", "vj")
# French dubs, best first: standard VF, then regional/numbered variants.
_FRENCH_DUB_PRIORITY = ("vf", "vfq", "vff", "vf1", "vf2", "vqc")


def _find(langs, priority):
    """Return the provider's own code matching ``priority``, if any."""
    by_key = {str(code).strip().lower(): code for code in langs}
    for key in priority:
        if key in by_key:
            return by_key[key]
    return None


def pick_language_auto(langs):
    """Auto-select the preferred version, or return ``None`` to ask.

    ``langs`` are the provider's own keys (any case).  The preference comes
    from :meth:`ProgressTracker.get_anime_lang_pref`:

    - ``"vo"`` takes the original version (VOSTFR preferred, then VJ);
    - ``"vf"`` takes the French dub (VF first);
    - ``"manual"`` never auto-selects.
    """
    pref = tracker.get_anime_lang_pref()

    if pref == "vo":
        return _find(langs, _ORIGINAL_PRIORITY)

    if pref == "vf":
        return _find(langs, _FRENCH_DUB_PRIORITY)

    return None


def select_language(langs, prompt="🌍 Select Language:"):
    """Pick the language using the user's preference, else prompt for it.

    Returns ``None`` when the user cancels the manual prompt.
    """
    if not langs:
        return None

    # Without a real choice to make, there is nothing to prefer.
    if len(langs) == 1:
        return langs[0]

    auto_lang = pick_language_auto(langs)
    if auto_lang is not None:
        print_info(f"Language automatically set to [cyan]{auto_lang.upper()}[/cyan]")
        return auto_lang

    lang_options = list(langs) + ["← Back"]
    lang_idx = select_from_list(lang_options, prompt)
    if lang_idx == len(langs):
        return None
    return langs[lang_idx]
