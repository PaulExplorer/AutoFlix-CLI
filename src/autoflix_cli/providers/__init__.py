"""Provider registry: one explicit list, read by every consumer.

To add a provider: create its scraper (`scraping/<name>.py`) and
handler (`handlers/<name>.py`), declare a descriptor in
`providers/<name>.py`, and add one line below. The menu, global
search, history and public API need no changes. See
docs/ADDING_A_PROVIDER.md.
"""

from .anime_sama import PROVIDER as _anime_sama
from .base import Provider, normalize_key
from .coflix import PROVIDER as _coflix
from .franime import PROVIDER as _franime
from .french_stream import PROVIDER as _french_stream
from .global_provider import PROVIDER as _global
from .goldenanime import PROVIDER as _goldenanime
from .goldenms import PROVIDER as _goldenms
from .movix import PROVIDER as _movix
from .voiranime import PROVIDER as _voiranime

__all__ = [
    "Provider",
    "all_providers",
    "get_provider",
    "get_provider_by_history_name",
    "normalize_key",
    "providers_for_language",
    "register_provider",
    "unregister_provider",
]

# Explicit list, in menu order (Global first, as before).
_providers = [
    _global,
    _anime_sama,
    _franime,
    _voiranime,
    _goldenanime,
    _goldenms,
    _movix,
    _coflix,
    _french_stream,
]


def all_providers() -> list:
    return list(_providers)


def register_provider(provider: Provider) -> Provider:
    """Register an additional provider (tests, future plugins)."""
    _providers.append(provider)
    return provider


def unregister_provider(key: str) -> None:
    normalized = normalize_key(key)
    _providers[:] = [
        p for p in _providers
        if normalize_key(p.key) != normalized
        and not (p.api_key and normalize_key(p.api_key) == normalized)
    ]


def get_provider(name) -> Provider:
    """Look up by internal key or API key, ``_``/``-`` normalized."""
    normalized = normalize_key(name)
    for provider in _providers:
        if normalize_key(provider.key) == normalized:
            return provider
        if provider.api_key and normalize_key(provider.api_key) == normalized:
            return provider
    raise ValueError(
        f"Unknown provider {name!r}. "
        f"Valid: {', '.join(p.key for p in _providers)}"
    )


def get_provider_by_history_name(name: str):
    """Provider whose persisted history label is ``name``, or None."""
    for provider in _providers:
        if provider.history_name == name:
            return provider
    return None


def providers_for_language(language=None) -> list:
    return [p for p in _providers if p.supports_language(language)]
