"""Global IntegrityError -> typed 4xx backstop (3.1).

The app-wide handler maps the two client-attributable SQLSTATEs
(unique-violation, foreign-key-violation) to 409/400 and RE-RAISES every
other IntegrityError so genuine faults still surface as a 500 with a
traceback (No Silent Fallbacks). Tested at two levels: the mapping
helper directly, and end-to-end through a FastAPI route that raises.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError

from inqtrix.providers.base import ProviderContext
from inqtrix.search_result import GroundedSearchResult
from inqtrix.server.app import (
    create_app,
    db_integrity_response,
    install_db_integrity_handler,
)
from inqtrix.server.stacks import StackBundle, create_multi_stack_app
from inqtrix.settings import Settings


class _FakeOrig(Exception):
    def __init__(self, sqlstate: str) -> None:
        super().__init__(sqlstate)
        self.sqlstate = sqlstate


def _integrity(sqlstate: str) -> IntegrityError:
    return IntegrityError("stmt", {}, _FakeOrig(sqlstate))


def _request() -> Request:
    return Request(
        {"type": "http", "method": "POST", "path": "/v1/x", "headers": []}
    )


def test_unique_violation_maps_to_409_conflict() -> None:
    response = db_integrity_response(_request(), _integrity("23505"))
    assert response.status_code == 409
    body = json.loads(response.body)
    assert body["error"]["type"] == "conflict"


def test_foreign_key_violation_maps_to_400() -> None:
    response = db_integrity_response(_request(), _integrity("23503"))
    assert response.status_code == 400
    body = json.loads(response.body)
    assert body["error"]["type"] == "invalid_request_error"


def test_other_sqlstate_is_reraised_not_masked() -> None:
    # A check-constraint (23514) or a null-violation (23502) is a real
    # fault and must NOT be swallowed into a polite 409.
    for sqlstate in ("23514", "23502", None):
        exc = _integrity(sqlstate) if sqlstate else IntegrityError("s", {}, None)
        with pytest.raises(IntegrityError):
            db_integrity_response(_request(), exc)


def test_end_to_end_route_raising_unique_violation_returns_409() -> None:
    app = FastAPI()
    install_db_integrity_handler(app)

    @app.post("/boom")
    async def boom():
        raise _integrity("23505")

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post("/boom")
    assert response.status_code == 409
    assert response.json()["error"]["type"] == "conflict"


class _LLM:
    def complete(self, *args: Any, **kwargs: Any) -> str:
        return "ok"

    def is_available(self) -> bool:
        return True


class _Search:
    def search(self, *args: Any, **kwargs: Any) -> GroundedSearchResult:
        return GroundedSearchResult()

    def is_available(self) -> bool:
        return True


def _single_stack_app() -> FastAPI:
    return create_app(
        settings=Settings(), providers=ProviderContext(llm=_LLM(), search=_Search())
    )


def _multi_stack_app() -> FastAPI:
    return create_multi_stack_app(
        settings=Settings(),
        stacks={"main": StackBundle(providers=ProviderContext(llm=_LLM(), search=_Search()))},
        default_stack="main",
    )


@pytest.mark.parametrize(
    "factory",
    [
        pytest.param(_single_stack_app, id="create_app"),
        pytest.param(_multi_stack_app, id="create_multi_stack_app"),
    ],
)
@pytest.mark.parametrize(
    ("sqlstate", "status", "error_type"),
    [
        pytest.param("23505", 409, "conflict", id="unique"),
        pytest.param("23503", 400, "invalid_request_error", id="foreign_key"),
    ],
)
def test_every_app_factory_maps_a_constraint_violation(
    factory: Callable[[], FastAPI], sqlstate: str, status: int, error_type: str
) -> None:
    """Both servers answer a write race on a unique or foreign key with the typed 4xx, not 500."""
    app = factory()

    async def boom():
        raise _integrity(sqlstate)

    app.add_api_route("/boom", boom, methods=["POST"])
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post("/boom")
    assert response.status_code == status
    assert response.json()["error"]["type"] == error_type
