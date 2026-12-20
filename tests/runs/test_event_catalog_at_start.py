"""A process has the event catalog its run stores write against before it builds the first of them.

A process starts without a catalog. ``tests/conftest.py`` sets one for every test, which would hide a
composition that sets it only after its stores, so each test here starts without one, as a process does.
`create_async_engine` opens nothing until it is used, so the real compositions are built here with an
unreachable address.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from inqtrix.runs import shared
from inqtrix.runs.postgres_store import PostgresRunStore
from inqtrix.server import create_app
from inqtrix.settings import Settings
from inqtrix.worker.__main__ import _compose_worker
from tests.test_one_engine_per_process import _everything_on, _providers


def _settings() -> Settings:
    settings = _everything_on()
    settings.knowledge.qdrant_api_key = ""  # no key over plain HTTP, so the Qdrant client does not warn
    return settings


def _api() -> None:
    create_app(settings=_settings(), providers=_providers())


def _worker() -> None:
    _compose_worker(_settings(), SimpleNamespace(check=lambda: None))


@pytest.mark.parametrize("compose", [_api, _worker], ids=["api", "worker"])
def test_the_first_run_store_finds_the_event_catalog_set(monkeypatch: pytest.MonkeyPatch, compose: Any) -> None:
    monkeypatch.setattr(shared, "_event_catalog", None)
    found: list[Any] = []
    construct = PostgresRunStore.__init__

    def finding_the_catalog(self: PostgresRunStore, *args: Any, **kwargs: Any) -> None:
        found.append(shared._event_catalog)
        construct(self, *args, **kwargs)

    monkeypatch.setattr(PostgresRunStore, "__init__", finding_the_catalog)

    compose()

    assert len(found) == 1
    assert found[0] is not None, "the run store was built before the process had its event catalog"
    # The types the store found are the ones the process keeps.
    assert found[0].manifest() == shared.event_catalog().manifest()


def test_the_catalog_set_before_the_stores_is_the_one_the_composed_tools_declare(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The early catalog comes from the plugins' declarations over stand-in ports; the composed tool
    # catalog from the plugins as the process built them. A type that depended on a real port would
    # be missing early.
    monkeypatch.setattr(shared, "_event_catalog", None)
    app = create_app(settings=_settings(), providers=_providers())

    assert shared.event_catalog().manifest() == app.state.container.tool_catalog.event_catalog().manifest()
