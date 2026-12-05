import importlib.metadata
import threading

from autoflix_cli import update_checker
from autoflix_cli.update_checker import _version_tuple, start_update_check


def test_version_tuple():
    assert _version_tuple("0.9.0") == (0, 9, 0)
    assert _version_tuple("1.10.2") == (1, 10, 2)


def test_version_tuple_ignores_suffixes():
    assert _version_tuple("1.0.0b1") == (1, 0, 0, 1)


def test_version_comparison():
    assert _version_tuple("0.9.0") < _version_tuple("0.10.0")
    assert _version_tuple("1.0.0") > _version_tuple("0.9.9")


def test_start_update_check_is_non_blocking_and_prints_once(monkeypatch):
    gate = threading.Event()
    printed = []

    monkeypatch.setattr(importlib.metadata, "version", lambda pkg: "1.0.0")
    monkeypatch.setattr(
        update_checker,
        "get_latest_version",
        lambda pkg: (gate.wait(timeout=2), "1.1.0")[1],
    )
    monkeypatch.setattr(
        update_checker,
        "_print_update_panel",
        lambda pkg, cur, lat: printed.append((pkg, cur, lat)),
    )

    check = start_update_check("autoflix-cli")
    assert check.show_if_ready() is False
    assert printed == []

    gate.set()
    check._done.wait(timeout=2)

    assert check.show_if_ready() is True
    assert printed == [("autoflix-cli", "1.0.0", "1.1.0")]
    assert check.show_if_ready() is False


def test_start_update_check_skips_when_not_installed(monkeypatch):
    def missing(pkg):
        raise importlib.metadata.PackageNotFoundError(pkg)

    monkeypatch.setattr(importlib.metadata, "version", missing)
    check = start_update_check("autoflix-cli")
    assert check._done.is_set()
    assert check.show_if_ready() is False
