"""Both app factories serve through one lifespan and tear down alike.

The multi-stack server carried a copy of the lifespan that had drifted: no
usage ledger, no engine disposal, no checkpointer close, unguarded closes. At
shutdown the provider adapters close the HTTP clients they built on the loop.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from inqtrix.providers.anthropic import AnthropicLLM
from inqtrix.providers.azure import AzureOpenAILLM
from inqtrix.providers.base import ProviderContext
from inqtrix.server.app import create_app
from inqtrix.server.stacks import StackBundle, create_multi_stack_app
from inqtrix.settings import AgentSettings, ServerSettings, Settings
from tests.test_server_multi_stack import _StubLLM, _StubSearch


def _settings() -> Settings:
    return Settings(agent=AgentSettings(), server=ServerSettings())


def _single_stack():
    return create_app(
        settings=_settings(), providers=ProviderContext(llm=_StubLLM(), search=_StubSearch())
    )


def _multi_stack():
    return create_multi_stack_app(
        settings=_settings(),
        stacks={
            "stack_a": StackBundle(providers=ProviderContext(llm=_StubLLM(), search=_StubSearch()))
        },
        default_stack="stack_a",
    )


@pytest.mark.parametrize("factory", [_single_stack, _multi_stack], ids=["single", "multi"])
def test_both_factories_tear_down_through_the_same_lifespan(factory) -> None:
    events: list[str] = []

    class Closing:
        def __init__(self, name: str) -> None:
            self.name = name

        async def aclose(self) -> None:
            events.append(f"{self.name}.close")

    class Engine:
        async def dispose(self) -> None:
            events.append("engine.dispose")

    class Checkpointer:
        max_connections = 0

        async def aopen(self, *, set_up: bool = True) -> None:
            pass

        async def aclose(self) -> None:
            events.append("checkpointer.close")

    class Lanes:
        def close(self) -> None:
            events.append("lanes.close")

    # The same adapters serve the default stack and the stack table: closed once.
    providers = ProviderContext(llm=Closing("llm"), search=Closing("search"))
    app = factory()
    container = app.state.container
    app.state.container = replace(
        container,
        run_store=Closing("store"),
        editor_collaboration_service=Closing("collaboration"),
        auth_provider=SimpleNamespace(mode=container.auth_provider.mode, aclose=Closing("auth").aclose),
        providers=providers,
        stacks={"stack_a": StackBundle(providers=providers)} if container.stacks else None,
        database_engine=Engine(),
        agent_checkpointer=Checkpointer(),
        execution_lanes=Lanes(),
    )

    with TestClient(app):
        events.clear()

    assert events == [
        "store.close",
        "collaboration.close",
        "auth.close",
        "llm.close",
        "search.close",
        "engine.dispose",
        "checkpointer.close",
        "lanes.close",
    ]


@pytest.mark.parametrize(
    "build",
    [
        lambda: AzureOpenAILLM(azure_endpoint="https://t.openai.azure.com/", api_key="k", default_model="m"),
        lambda: AnthropicLLM(api_key="k", default_model="claude-opus-5-5"),
    ],
    ids=["sdk-client", "httpx-client"],
)
def test_an_adapter_closes_the_client_it_built_on_the_running_loop(build) -> None:
    async def close_and_rebuild() -> tuple[bool, bool]:
        adapter = build()
        client = adapter._async_client()
        await adapter.aclose()
        state = client.is_closed
        closed = state() if callable(state) else state
        rebuilt = adapter._async_client()
        await adapter.aclose()
        return closed, rebuilt is not client

    assert asyncio.run(close_and_rebuild()) == (True, True)
