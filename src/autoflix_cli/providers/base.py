"""Provider descriptor: the single place describing one content source.

Adding a provider means declaring one :class:`Provider` (see
``providers/<name>.py``) plus its scraper/handler modules — the menu,
global search, history resume and the public API all read this
descriptor instead of keeping their own per-provider tables.

References to handlers are ``(module, attribute)`` tuples resolved
lazily, so importing this package never imports the interactive
handlers (which would be circular with the global-search handler).
Scraper functions may be given directly: provider modules already
import their scraper for their ``resolve()`` adapter.
"""

import importlib
from dataclasses import dataclass, field
from typing import Callable, Optional


def _resolve_ref(ref):
    """Resolve a callable or a ``(module, attribute)`` tuple to a callable."""
    if ref is None or callable(ref):
        return ref
    module_name, attr = ref
    return getattr(importlib.import_module(module_name), attr)


def normalize_key(name) -> str:
    """Canonical lookup form: lowercase, ``_``/space become ``-``."""
    return str(name).strip().lower().replace("_", "-").replace(" ", "-")


@dataclass(frozen=True)
class Provider:
    """Descriptor for one provider (see module docstring for references)."""

    key: str
    display_name: str
    history_name: Optional[str] = None
    languages: Optional[tuple] = None
    kind: str = "site"
    handler: object = None
    open_result: object = None
    resume: object = None
    scraper: object = None
    search: object = None
    website: object = None
    resolve: Optional[Callable] = None
    url_markers: tuple = ()
    portal_keys: tuple = ()
    api_key: Optional[str] = None
    api_description: Optional[str] = None
    referer_suffix: Optional[str] = None
    history_format: str = "standard"
    anilist_menu_label: Optional[str] = None
    catalog_ref: Optional[tuple] = None
    extra: dict = field(default_factory=dict)

    def supports_language(self, language: Optional[str]) -> bool:
        return not language or self.languages is None or language in self.languages

    def matches_url(self, url: str) -> bool:
        lowered = str(url).lower()
        return any(marker in lowered for marker in self.url_markers)

    @property
    def searchable(self) -> bool:
        """Usable by the global search: text search + open flow + website."""
        return (
            _resolve_ref(self.search) is not None
            and _resolve_ref(self.open_result) is not None
            and _resolve_ref(self.website) is not None
        )

    @property
    def handler_fn(self):
        return _resolve_ref(self.handler)

    @property
    def open_fn(self):
        return _resolve_ref(self.open_result)

    @property
    def resume_fn(self):
        return _resolve_ref(self.resume)

    @property
    def search_fn(self):
        return _resolve_ref(self.search)

    @property
    def website_fn(self):
        return _resolve_ref(self.website)

    @property
    def catalog(self):
        return _resolve_ref(self.catalog_ref)

    def ready(self) -> None:
        """Lazy per-provider init (base URL discovery), when the scraper has one."""
        website = self.website_fn
        if website is not None:
            website()
