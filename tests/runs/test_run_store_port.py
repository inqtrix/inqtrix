"""Both run stores take every operation of the port with the port's parameters.

A caller writes against the port: a store that takes other parameters fails that call with a
``TypeError``, and a new store written to a stale port reads what the port names. The port's
async names pass ``*args, **kwargs`` through and take the parameters of their sync name.
"""

from __future__ import annotations

import inspect
from typing import Any

import pytest

from inqtrix.runs.memory_store import RunStore
from inqtrix.runs.ports import RunStorePort
from inqtrix.runs.postgres_store import PostgresRunStore


def _shape(function: Any) -> list[tuple[str, str, bool]]:
    return [
        (parameter.name, parameter.kind.name, parameter.default is inspect.Parameter.empty)
        for parameter in inspect.signature(function).parameters.values()
    ]


def _passes_through(function: Any) -> bool:
    kinds = [parameter.kind for parameter in inspect.signature(function).parameters.values()]
    return kinds[-2:] == [inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD]


_OPERATIONS = sorted(
    name
    for name, member in vars(RunStorePort).items()
    if callable(member) and not name.startswith("_") and not _passes_through(member)
)


def test_the_port_declares_its_operations_with_their_parameters() -> None:
    assert len(_OPERATIONS) >= 30
    assert "attempt_markers" in _OPERATIONS


@pytest.mark.parametrize("store", [RunStore, PostgresRunStore], ids=lambda store: store.__name__)
def test_each_store_takes_every_operation_with_the_port_s_parameters(store: type) -> None:
    drifted = []
    for name in _OPERATIONS:
        expected = _shape(getattr(RunStorePort, name))
        names = [name, f"a{name}"] if f"a{name}" in vars(RunStorePort) else [name]
        drifted += [held for held in names if _shape(getattr(store, held)) != expected]

    assert drifted == []
