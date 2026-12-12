"""The arguments a model tool shows for an operation's input.

A reader's input checks its bounds when the call arrives; the model sees the same fields as
plain types with the same defaults, as it always did, so a default changes in one place: the
operation's input.
"""

from __future__ import annotations

from typing import Annotated, Any, get_args, get_origin

from pydantic import BaseModel, create_model


def _plain(annotation: Any) -> Any:
    """A type without its strictness marker: the model's arguments are read as leniently as before."""
    return get_args(annotation)[0] if get_origin(annotation) is Annotated else annotation


def plain_args_model(name: str, input_model: type[BaseModel], fields: tuple[str, ...]) -> type[BaseModel]:
    """The arguments named *fields* of *input_model*, in that order, with its defaults and without its bounds."""
    model_fields = input_model.model_fields
    arguments = {
        field: (
            _plain(model_fields[field].annotation),
            ... if model_fields[field].is_required() else model_fields[field].default,
        )
        for field in fields
    }
    return create_model(name, **arguments)
