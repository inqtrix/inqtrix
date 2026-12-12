"""The typed HTTP boundary of layer W: one input model per route, read after the route's checks.

A route with a body reads it in its own body, after sign-in, CSRF and its access checks, through
one :class:`JsonBody` object per route: ``body, refusal = await BODY.read(req)``. The object checks
the body against the route's input model, answers a bad body with the one error envelope of the
API (HTTP 400, ``invalid_request_error``) and describes the body in the OpenAPI document
(:attr:`JsonBody.openapi_extra`). FastAPI would read a body declared in the signature before any
dependency, so an anonymous request with a broken body would answer 400 instead of 401; reading it
in the route keeps the published order "sign-in before body".

The route declares ``response_model`` and ``responses=BAD_REQUEST``;
:func:`install_body_schemas` lifts the input models of the mounted routes into the document's
``components.schemas``, and both app factories call it.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, Generic, Literal, TypeVar

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, ValidationError

from inqtrix.services.request_parsing import (
    error_response,
    read_json_object,
    read_optional_json_object,
)

M = TypeVar("M", bound=BaseModel)

_SCHEMA_REF = "#/components/schemas/{model}"
_SCHEMA_PREFIX = _SCHEMA_REF.format(model="")
_BODIES: dict[str, type[BaseModel]] = {}
"""Every input model a :class:`JsonBody` reads, by its schema name; one name names one model."""


class ErrorBody(BaseModel):
    """The ``error`` object of the envelope; a route may add fields of its own."""

    model_config = ConfigDict(extra="allow")

    message: str
    type: str


class ErrorEnvelope(BaseModel):
    """The one envelope of a refused request: ``{"error": {"message", "type", ...}}``."""

    error: ErrorBody


BAD_REQUEST: dict[int | str, dict[str, Any]] = {400: {"model": ErrorEnvelope}}
"""The ``responses`` entry of every route that reads a typed body."""


class ResourceAccessOut(BaseModel):
    """How the caller reaches a shareable resource: its own, shared with it, or a deployment without owners."""

    mode: Literal["owner", "shared", "unscoped"]
    permission: Literal["view", "edit"] | None = None


def field_message(exc: ValidationError) -> str:
    """The message of the first field error: the field's path, and what is wrong with it.

    A strict boolean keeps the message every boolean field of the API gives; a value that must be an
    object says so without the name of the model behind it.
    """
    first = exc.errors(include_url=False)[0]
    path = ".".join(str(part) for part in first.get("loc", ())) or "body"
    if first.get("type") == "bool_type":
        return f"Field '{path}' must be true or false."
    if first.get("type") in {"model_type", "dict_type", "model_attributes_type"}:
        return f"Field '{path}' must be an object."
    return f"Field '{path}': {first.get('msg', 'invalid value')}"


class JsonBody(Generic[M]):
    """The body of one route: read as its input model, after the route's checks.

    Args:
        model: The route's input model.
        optional: Every field of the model is optional; an empty body is the empty object.

    Raises:
        ValueError: Another model already uses the schema name of *model*.
    """

    def __init__(self, model: type[M], *, optional: bool = False) -> None:
        known = _BODIES.get(model.__name__)
        if known is not None and known is not model:
            raise ValueError(f"Two input models are named {model.__name__}; a schema name names one model.")
        _BODIES[model.__name__] = model
        self.model = model
        self.optional = optional

    async def read(self, req: Request) -> tuple[M | None, JSONResponse | None]:
        """The checked model, or the finished 400 refusal."""
        reader = read_optional_json_object if self.optional else read_json_object
        raw, refusal = await reader(req)
        if refusal is not None:
            return None, refusal
        try:
            return self.model.model_validate(raw), None
        except ValidationError as exc:
            return None, error_response(400, field_message(exc), "invalid_request_error")

    @property
    def openapi_extra(self) -> dict[str, Any]:
        """The ``requestBody`` of the route: a reference to the lifted input model."""
        schema = {"$ref": _SCHEMA_REF.format(model=self.model.__name__)}
        return {
            "requestBody": {
                "required": not self.optional,
                "content": {"application/json": {"schema": schema}},
            }
        }


def body_model_names(app: FastAPI) -> Iterator[str]:
    """The schema names the mounted routes of *app* reference in their ``requestBody``."""
    from fastapi.routing import iter_route_contexts

    for context in iter_route_contexts(app.routes):
        extra = getattr(context, "openapi_extra", None) or {}
        content = ((extra.get("requestBody") or {}).get("content") or {}).get("application/json") or {}
        ref = str((content.get("schema") or {}).get("$ref") or "")
        if ref.startswith(_SCHEMA_PREFIX):
            yield ref[len(_SCHEMA_PREFIX):]


def install_body_schemas(app: FastAPI) -> None:
    """Lift the input models of *app*'s mounted routes into its OpenAPI ``components``.

    The document is built once, on its first request, as FastAPI builds it.

    Raises:
        ValueError: A referenced model is unknown, or one schema name would carry two shapes.
    """
    build = app.openapi

    def openapi() -> dict[str, Any]:
        if app.openapi_schema is not None:
            return app.openapi_schema
        document = build()
        try:
            schemas = document.setdefault("components", {}).setdefault("schemas", {})
            for name in sorted(set(body_model_names(app))):
                model = _BODIES.get(name)
                if model is None:
                    raise ValueError(f"No input model is registered for the schema {name}.")
                schema = model.model_json_schema(ref_template=_SCHEMA_REF)
                for def_name, definition in (schema.pop("$defs", None) or {}).items():
                    _lift(schemas, def_name, definition)
                _lift(schemas, name, schema)
        except ValueError:
            # FastAPI cached the document while it built it: drop that half-lifted one, so every
            # request fails as loudly as the first.
            app.openapi_schema = None
            raise
        app.openapi_schema = document
        return document

    app.openapi = openapi  # type: ignore[method-assign]


def _lift(schemas: dict[str, Any], name: str, schema: dict[str, Any]) -> None:
    present = schemas.get(name)
    if present is not None and present != schema:
        raise ValueError(f"The schema {name} would carry two different shapes.")
    schemas[name] = schema
