import importlib.metadata
import json
import re
import threading
import urllib.request

from rich.console import Console
from rich.panel import Panel
from rich.text import Text

console = Console()


def _version_tuple(version: str) -> tuple:
    """Convert a version string into a comparable tuple of integers."""
    parts = re.split(r"[^\d]+", version)
    return tuple(int(p) for p in parts if p)


def get_latest_version(package_name: str) -> str:
    """
    Get the latest version of a package from PyPI.
    """
    try:
        url = f"https://pypi.org/pypi/{package_name}/json"
        with urllib.request.urlopen(url, timeout=2) as response:
            data = json.loads(response.read().decode())
            return data["info"]["version"]
    except Exception:
        return None


def _installed_version(package_name: str) -> str | None:
    try:
        return importlib.metadata.version(package_name) or None
    except importlib.metadata.PackageNotFoundError:
        return None


def _print_update_panel(package_name: str, current_version: str, latest_version: str) -> None:
    panel_content = Text()
    panel_content.append(
        f"\nA new version of {package_name} is available!\n",
        style="bold yellow",
    )
    panel_content.append(f"Installed: {current_version}\n", style="red")
    panel_content.append(f"Latest:    {latest_version}\n\n", style="green")
    panel_content.append(
        f"Run 'pip install --upgrade {package_name}' to update.\n",
        style="bold white",
    )
    panel_content.append(
        f"Or run 'uv tool update {package_name}' to update with uv.\n",
        style="bold white",
    )

    console.print(
        Panel(
            panel_content,
            title="[bold yellow]Update Available[/bold yellow]",
            border_style="yellow",
            expand=False,
        )
    )


def check_update(package_name: str = "autoflix-cli"):
    """
    Check if a new version of the package is available and notify the user.
    """
    current_version = _installed_version(package_name)
    if not current_version:
        # Package not installed (e.g., dev mode), skip check
        return

    latest_version = get_latest_version(package_name)

    if latest_version and _version_tuple(latest_version) > _version_tuple(current_version):
        _print_update_panel(package_name, current_version, latest_version)
        return True

    return False


class UpdateCheck:
    """Background PyPI update check that surfaces its notice only when safe to print."""

    def __init__(self, package_name: str = "autoflix-cli") -> None:
        self.package_name = package_name
        self._done = threading.Event()
        self._shown = False
        self._result: tuple[str, str] | None = None

        current_version = _installed_version(package_name)
        if not current_version:
            self._done.set()
            return

        thread = threading.Thread(
            target=self._run,
            args=(current_version,),
            name="update-checker",
            daemon=True,
        )
        thread.start()

    def _run(self, current_version: str) -> None:
        try:
            latest_version = get_latest_version(self.package_name)
            if (
                latest_version
                and _version_tuple(latest_version) > _version_tuple(current_version)
            ):
                self._result = (current_version, latest_version)
        finally:
            self._done.set()

    def show_if_ready(self) -> bool:
        """Print the update panel once if the background check found a newer release."""
        if self._shown or not self._done.is_set() or self._result is None:
            return False
        self._shown = True
        current_version, latest_version = self._result
        _print_update_panel(self.package_name, current_version, latest_version)
        return True


def start_update_check(package_name: str = "autoflix-cli") -> UpdateCheck:
    """Start checking PyPI for updates in a background daemon thread."""
    return UpdateCheck(package_name)
