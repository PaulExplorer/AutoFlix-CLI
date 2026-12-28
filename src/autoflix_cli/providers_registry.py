"""Legacy shim over :mod:`autoflix_cli.providers`.

Kept so existing ``from .providers_registry import registry`` imports
keep working. New code should use ``autoflix_cli.providers`` directly.
"""

from .providers import Provider, all_providers, register_provider


class ProviderRegistry:
    """Old dict-shaped view of the provider list, for compatibility."""

    def register(self, name, handler=None, supported_languages=None, key=None):
        register_provider(
            Provider(
                key=key or name,
                display_name=name,
                languages=tuple(supported_languages) if supported_languages else None,
                handler=handler,
            )
        )

    def get_providers(self, target_language=None) -> list:
        return [
            {
                "name": p.display_name,
                "handler": p.handler_fn,
                "supported_languages": list(p.languages) if p.languages else None,
                "key": p.key,
            }
            for p in all_providers()
            if p.supports_language(target_language)
        ]


# Global singleton instance (legacy)
registry = ProviderRegistry()
