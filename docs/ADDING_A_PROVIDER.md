# Adding a provider

Providers are declared in one place: a `Provider` descriptor in
`src/autoflix_cli/providers/<name>.py`, listed in
`src/autoflix_cli/providers/__init__.py`. The interactive menu, the
global search, history/resume and the public API
(`autoflix_cli.api`) all read that descriptor — **do not** add
per-provider tables to `main.py`, `api.py`, `handlers/global_search.py`,
`history_ui.py` or `cli.py`.

## Checklist

1. **Scraper** — `src/autoflix_cli/scraping/<name>.py`:
   - text-search providers expose `search(query)`, `get_website_url()`
     and a module-level `website_origin`;
   - ID-catalog providers (AniList/TMDB-keyed, like GoldenAnime) just
     expose their extractor; they don't join the text search.
2. **Handler** — `src/autoflix_cli/handlers/<name>.py`:
   `handle_<name>()` (menu flow), `open_result(result)` (used by the
   global search) and `resume_<name>(data)` (history resume).
3. **Portals** (only if the site rotates domains): add the key(s) to
   `DEFAULT_SOURCE_PORTAL` in `src/autoflix_cli/defaults.py` **and** to
   `data/source_portal.jsonc`, and list them in the descriptor's
   `portal_keys`. If the domain is fixed, there is nothing to add.
4. **Descriptor** — `src/autoflix_cli/providers/<name>.py` (copy an
   existing one) and one line in `providers/__init__.py`, in menu
   order.
5. **API adapter** (only for `api.get()` support): a `resolve(url)`
   function in the descriptor module returning `api.Content` /
   `api.Episode`, set as the descriptor's `resolve`. All per-provider
   URL weirdness (episode vs season pages, shorthand URLs…) lives
   there, not in `api.py`.
6. **Tests** — `tests/test_<name>.py`, following the existing suites.
7. Run `.venv/bin/python -m pytest tests -q` and
   `.venv/bin/ruff check src tests`.

## Descriptor fields that matter

| Field | Meaning |
|---|---|
| `key` | Internal id (`"anime_sama"` style, `_` form). Never rename an existing one. |
| `api_key` | Public id in `autoflix_cli.api` (`"anime-sama"` style), or `None` if the provider is not in `api.search`/`api.get`. |
| `display_name` | Menu entry in the interactive UI (emoji included). |
| `history_name` | **Persisted** in users' history files (`"Anime-Sama"`, …). Renaming it orphans existing entries — treat as immutable. |
| `languages` | `("fr",)` or `None` for every language. |
| `kind` | `"site"` (text search), `"catalog"` (ID-keyed) or `"virtual"` (Global). |
| `url_markers` | Substrings used by `api` to infer the provider from a URL. |
| `portal_keys` | Keys in the portals config this provider reads. |
| `referer_suffix` | `""` or `"/"`: makes `api.extract()` send the site origin as `Referer`; `None` (default) sends nothing. |
| `search` / `website` / `open_result` | Set all three and the provider automatically joins the global search (`searchable` is derived from these). |
| `history_format` | History-line shape: `standard`, `standard_movie`, `no_season_movie`, `series_episode`, `coflix`. |
| `anilist_menu_label` | Label in the AniList "continue watching" provider picker, if applicable. |

Handler references are `(module, attribute)` tuples resolved lazily —
that keeps `autoflix_cli.providers` importable without the interactive
handlers. Scraper functions can be passed directly.

## Acceptance check

`tests/test_providers_registry.py` registers a fake provider and
asserts it shows up in the menu listing, global search sources,
history resume and `api.search`/`api.get`/URL inference — with zero
changes to those consumers. If your provider passes the same checks,
the wiring is done.
