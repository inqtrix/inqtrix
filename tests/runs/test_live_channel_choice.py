"""The live channel a process wakes viewers over: the Valkey of the job queue with the Valkey queue, its own otherwise.

The API publishes its commits and listens with the tails of runs and of indexing jobs; the worker only
publishes, it has no viewers. The API starts the channel with its lifespan and closes it after the stores,
before the engine. `create_async_engine` and the Valkey clients open nothing until they are used, so the
real compositions are built here with unreachable addresses.
"""

from __future__ import annotations

import dataclasses
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from inqtrix.runs import live_channel
from inqtrix.runs.live_channel import LocalLiveChannel
from inqtrix.runs.live_channel_valkey import ValkeyLiveChannel
from inqtrix.server import create_app
from inqtrix.settings import AuthSettings, ServerSettings, Settings, StorageSettings
from inqtrix.worker.__main__ import _compose_worker
from tests.test_one_engine_per_process import _everything_on, _providers, _RecordingEngine, _RecordingStore


@pytest.fixture(autouse=True)
def channel_of_the_test(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each composition makes its channel the one of the process; the test leaves the one it found."""
    monkeypatch.setattr(live_channel, "_active", None)


def _settings(queue_backend: str) -> Settings:
    settings = _everything_on(queue_backend=queue_backend)
    settings.knowledge.qdrant_api_key = ""  # no key over plain HTTP, so the Qdrant client does not warn
    return settings


def _api(queue_backend: str) -> Any:
    return create_app(settings=_settings(queue_backend), providers=_providers()).state.container


def _worker(queue_backend: str) -> Any:
    return _compose_worker(_settings(queue_backend), SimpleNamespace(check=lambda: None)).container


def test_with_the_valkey_queue_the_api_listens_and_the_worker_publishes_over_valkey() -> None:
    api = _api("valkey")

    assert isinstance(api.live_channel, ValkeyLiveChannel)
    assert live_channel.active_live_channel() is api.live_channel
    assert api.live_channel._listeners == [api.run_store.tail.wake, api.indexing_service.job_store.tail.wake]

    worker = _worker("valkey")

    assert isinstance(worker.live_channel, ValkeyLiveChannel)
    assert live_channel.active_live_channel() is worker.live_channel
    assert worker.live_channel._listeners == [], "the worker has no viewers to wake"


def test_with_the_in_process_queue_api_and_worker_keep_their_wakes_in_the_process() -> None:
    api = _api("memory")

    assert type(api.live_channel) is LocalLiveChannel
    assert live_channel.active_live_channel() is api.live_channel

    worker = _worker("memory")

    assert type(worker.live_channel) is LocalLiveChannel
    assert live_channel.active_live_channel() is worker.live_channel


class _RecordingChannel(LocalLiveChannel):
    """A channel that writes down when it starts reading and when it closes."""

    def __init__(self, order: list[str]) -> None:
        super().__init__()
        self._order = order

    def start(self) -> None:
        self._order.append("channel started")

    async def aclose(self) -> None:
        self._order.append("channel closed")


def test_the_api_starts_its_channel_and_closes_it_after_the_stores_and_before_the_engine() -> None:
    order: list[str] = []
    app = create_app(
        settings=Settings(
            server=ServerSettings(public_base_url=""),
            storage=StorageSettings(backend="memory", database_url=""),
            auth=AuthSettings(mode="none"),
        ),
        providers=_providers(),
    )
    app.state.container = dataclasses.replace(
        app.state.container,
        database_engine=_RecordingEngine(order),
        live_channel=_RecordingChannel(order),
        run_store=_RecordingStore(order),
    )

    with TestClient(app):
        assert order == ["channel started"]

    assert order == ["channel started", "store", "channel closed", "engine"]
