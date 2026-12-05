import json
import os
import re
import threading

from curl_cffi import requests

from .log import log


def strip_json_comments(json_str: str) -> str:
    """
    Remove // and /* */ comments from JSON string.
    """
    # Remove // comments
    json_str = re.sub(r"(?<!:)\/\/.*$", "", json_str, flags=re.MULTILINE)
    # Remove /* */ comments
    json_str = re.sub(r"\/\*.*?\*\/", "", json_str, flags=re.DOTALL)
    return json_str


def strip_trailing_commas(json_str: str) -> str:
    """
    Remove trailing commas from JSON objects and arrays.
    """
    return re.sub(r",\s*([\]}])", r"\1", json_str)


def load_remote_jsonc(url: str, default: dict, *, quiet: bool = False) -> dict:
    """
    Fetch a remote JSONC file, strip comments, and parse it.
    Returns the default dictionary if fetching or parsing fails.
    """
    try:
        response = requests.get(url, impersonate="chrome", timeout=5)
        response.raise_for_status()

        clean_json = strip_json_comments(response.text)
        clean_json = strip_trailing_commas(clean_json)

        return json.loads(clean_json)
    except Exception as e:
        if quiet:
            log.debug("Failed to load remote config from %s: %s", url, e)
        else:
            log.warning("Failed to load remote config from %s: %s", url, e)
        return default


def load_local_jsonc(file_path: str, default: dict = None) -> dict:
    """
    Load a local JSONC file, strip comments, and parse it.
    Returns default if the file is missing or invalid.
    """
    if not os.path.exists(file_path):
        return default or {}

    try:
        with open(file_path, "r", encoding="utf-8") as f:
            content = f.read()

        clean_json = strip_json_comments(content)
        clean_json = strip_trailing_commas(clean_json)

        return json.loads(clean_json)
    except Exception as e:
        log.warning("Failed to load local config from %s: %s", file_path, e)
        return default or {}


def _merge_with_defaults(default: dict, override: dict) -> dict:
    """Merge ``override`` on top of ``default`` (shallow per nested dict)."""
    merged = {}
    for name in set(default) | set(override):
        if name not in override:
            val = default[name]
            merged[name] = dict(val) if isinstance(val, dict) else val
        elif isinstance(default.get(name), dict) and isinstance(override[name], dict):
            merged[name] = {**default[name], **override[name]}
        else:
            merged[name] = override[name]
    return merged


def load_config(remote_url: str, default: dict, local_path: str = None) -> dict:
    """
    Load a config with three sources, from lowest to highest priority:
    defaults -> remote -> local file.

    The local file only exists in a source checkout (data/ is not shipped
    in the package wheel), so it acts as a development override. In
    production it is a no-op and the remote config is used.
    """
    config = dict(load_remote_jsonc(remote_url, default))
    if local_path:
        config.update(load_local_jsonc(local_path))

    return _merge_with_defaults(default, config)


class AsyncConfig:
    """Populate a config dict immediately from defaults/local, refresh remotely in background.

    Callers that need the remote values before proceeding call :meth:`wait`
    (a zero-cost check once the background fetch finishes). Updating the target
    dict in-place preserves module-level references without clearing keys.
    """

    def __init__(
        self,
        target: dict,
        remote_url: str,
        default: dict,
        local_path: str | None = None,
    ) -> None:
        self.target = target
        self.remote_url = remote_url
        self.default = default
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._local = load_local_jsonc(local_path) if local_path else {}

        self._apply(_merge_with_defaults(default, self._local))

        thread = threading.Thread(
            target=self._refresh,
            name=f"config-loader:{remote_url.rsplit('/', 1)[-1]}",
            daemon=True,
        )
        thread.start()

    def _apply(self, merged: dict) -> None:
        with self._lock:
            for stale in set(self.target) - set(merged):
                self.target.pop(stale, None)
            self.target.update(merged)

    def _refresh(self) -> None:
        try:
            remote = load_remote_jsonc(self.remote_url, self.default, quiet=True)
            config = dict(remote) if isinstance(remote, dict) else dict(self.default)
            if self._local:
                config.update(self._local)
            self._apply(_merge_with_defaults(self.default, config))
        except Exception as e:
            log.debug("Async config refresh failed for %s: %s", self.remote_url, e)
        finally:
            self._ready.set()

    def is_ready(self) -> bool:
        """Return True once the remote config refresh has completed."""
        return self._ready.is_set()

    def wait(self, timeout: float | None = None) -> dict:
        """Block until the remote refresh finishes (or ``timeout``), then return target."""
        if not self._ready.is_set():
            self._ready.wait(timeout=timeout)
        return self.target


def load_config_async(
    target: dict,
    remote_url: str,
    default: dict,
    local_path: str | None = None,
) -> AsyncConfig:
    """Start loading ``remote_url`` into ``target`` in a background daemon thread."""
    return AsyncConfig(target, remote_url, default, local_path)
