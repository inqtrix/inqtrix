"""``context.read`` and ``context.search``: the run's conversation sources, through the plugin's port."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from pydantic import BaseModel

from inqtrix.harness.contracts.context import ExecutionContext
from inqtrix.harness.contracts.operations import HandlerContext, InvocationStatus, OperationHandler, OperationResult
from inqtrix.plugins.context.ports import ContextReadInput, ContextSearchInput, ContextSourcesPort


def build_handlers(sources: ContextSourcesPort) -> dict[str, Callable[[Any, ExecutionContext], Awaitable[BaseModel]]]:
    """The plugin's handlers over the port *sources*, by operation."""

    async def read(payload: ContextReadInput, ctx: ExecutionContext) -> BaseModel:
        return await sources.read(payload, ctx)

    async def search(payload: ContextSearchInput, ctx: ExecutionContext) -> BaseModel:
        return await sources.search(payload, ctx)

    return {"context.read": read, "context.search": search}


def as_operation(handler: Callable[[Any, ExecutionContext], Awaitable[BaseModel]]) -> OperationHandler:
    """*handler* as an operation: it answers from the segment's context, and the tool renders its output for the model."""

    async def run(payload: BaseModel, call: HandlerContext) -> OperationResult:
        return OperationResult(status=InvocationStatus.COMPLETED, output=await handler(payload, call.ctx), model_text="")

    return run
