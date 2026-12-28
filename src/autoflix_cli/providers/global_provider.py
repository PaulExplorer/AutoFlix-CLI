from .base import Provider

PROVIDER = Provider(
    key="global",
    display_name="🌐 Global (All providers)",
    kind="virtual",
    handler=("autoflix_cli.handlers.global_search", "handle_global_search"),
)
