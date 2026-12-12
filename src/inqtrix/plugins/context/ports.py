"""The port of the context plugin and the records it carries.

A service implements the run's conversation sources and builds these records; the
plugin's operations search and read through the port.
"""

from __future__ import annotations

from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator

from inqtrix.harness.contracts.context import ExecutionContext
from inqtrix.harness.contracts.sources import TextWindowInput
from inqtrix.urls import scrub_credential_urls

SOURCE_QUERY_CHARS = 512

ContextSourceKind = Literal["question", "result", "artifact", "archive", "transcript", "clarification", "approval"]
"""What a source of the conversation is."""


class ContextSearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(default="", max_length=SOURCE_QUERY_CHARS)
    source_id: str = ""
    cursor: str = ""
    case_sensitive: bool = False


class ContextReadInput(TextWindowInput):
    source_id: str = Field(min_length=1)


class ContextSource(BaseModel):
    source_id: str
    kind: ContextSourceKind
    title: str
    origin_run_id: str
    version: str
    available: bool = True
    unavailable_reason: str = ""

    @field_validator("title")
    @classmethod
    def credential_safe_title(cls, value: str) -> str:
        """Display metadata must not bypass the original reader's protection."""
        return scrub_credential_urls(value)


class ContextWindow(BaseModel):
    source: ContextSource
    text: str
    offset: int
    end: int
    total_chars: int
    content_hash: str
    representation: str
    is_full_source: bool
    next_read: dict[str, Any] | None
    _authorization_receipt: dict[str, Any] = PrivateAttr(default_factory=dict)


class ContextSearchOutput(BaseModel):
    """Coverage belongs to this response; a supplied cursor is not proof of prior reading."""
    sources: list[ContextSource]
    matches: list[dict[str, Any]] = Field(default_factory=list)
    scanned_ranges: list[dict[str, Any]] = Field(default_factory=list)
    unavailable_sources: list[ContextSource] = Field(default_factory=list)
    unscanned_sources: list[ContextSource] = Field(default_factory=list)
    unscanned_total: int = 0
    scan_complete: bool
    corpus_complete: bool
    next_cursor: str | None
    next_search: ContextSearchInput | None = None
    query: str
    _authorization_receipt: dict[str, Any] = PrivateAttr(default_factory=dict)


class ContextSourcesPort(Protocol):
    """The run's conversation sources as the host serves them to the plugin."""

    async def read(self, payload: ContextReadInput, ctx: ExecutionContext) -> ContextWindow:
        """One window of one source."""
        ...

    async def search(self, payload: ContextSearchInput, ctx: ExecutionContext) -> ContextSearchOutput:
        """The sources, or the matches of a literal phrase, with the coverage of this response."""
        ...
