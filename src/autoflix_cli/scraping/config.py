import os

from ..config_loader import load_config_async
from ..defaults import DEFAULT_SOURCE_PORTAL

# Paths
REMOTE_CONFIG_URL = "https://raw.githubusercontent.com/PaulExplorer/AutoFlix-CLI/refs/heads/main/data/source_portal.jsonc"
# src/autoflix_cli/scraping/config.py -> ../../../data/source_portal.jsonc
LOCAL_CONFIG_PATH = os.path.join(
    os.path.dirname(__file__), "..", "..", "..", "data", "source_portal.jsonc"
)

# Load Portals (Defaults + Local immediately, Remote refreshed in background)
portals: dict[str, str] = {}
_portals_loader = load_config_async(
    portals,
    REMOTE_CONFIG_URL,
    DEFAULT_SOURCE_PORTAL,
    LOCAL_CONFIG_PATH,
)


def wait_portals(timeout: float | None = None) -> dict[str, str]:
    """Wait for the background remote portals fetch to complete and return portals."""
    return _portals_loader.wait(timeout=timeout)


class PortalAttr:
    """Lazy descriptor reading a value from ``portals`` once remote config is ready."""

    def __init__(self, builder) -> None:
        self._builder = builder
        self._attr_name = ""

    def __set_name__(self, owner, name: str) -> None:
        self._attr_name = f"_{name}"

    def __get__(self, instance, owner=None):
        if instance is None:
            return self
        value = instance.__dict__.get(self._attr_name)
        if value is None:
            wait_portals()
            value = self._builder(portals)
            instance.__dict__[self._attr_name] = value
        return value

    def __set__(self, instance, value) -> None:
        instance.__dict__[self._attr_name] = value
