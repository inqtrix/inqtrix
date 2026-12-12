"""The error contract writes every failure text the way the tools wrote it before.

A failed call is recognised by the start of its text alone (the checkpoint
rehydration, the tool span, the transcript), so the prefixes are pinned and
each kind of failure keeps its wording word for word.
"""

from __future__ import annotations

import pytest

from inqtrix.harness.contracts.errors import (
    SOURCE_TOOL_FAILURE_PREFIXES,
    ErrorCode,
    OperationError,
    restriction_text,
)


def test_the_failure_prefixes_are_pinned():
    assert SOURCE_TOOL_FAILURE_PREFIXES == ("Tool unavailable:", "Tool error", "Tool blocked:")


@pytest.mark.parametrize(
    ("error", "text"),
    [
        (
            OperationError(
                ErrorCode.INVALID_INPUT,
                "The assignment targets a different editor document.",
                detail_code="editor.wrong_target",
            ),
            "Tool error (editor.wrong_target): The assignment targets a different editor document. "
            "Mention this restriction in the answer.",
        ),
        (
            OperationError(ErrorCode.POLICY_DENIED, "web search is switched off for this run."),
            "Tool blocked: web search is switched off for this run. Mention this restriction in the answer.",
        ),
        (
            OperationError(
                ErrorCode.RESOURCE_UNAVAILABLE,
                "web.search.instant is not set up on this server. Name the gap in the answer.",
            ),
            "Tool unavailable: web.search.instant is not set up on this server. Name the gap in the answer.",
        ),
        (
            OperationError(ErrorCode.INVALID_RESULT, "the output did not match its model."),
            "Tool error (invalid_result): the output did not match its model. "
            "Mention this restriction in the answer.",
        ),
    ],
)
def test_each_failure_reads_as_the_tools_wrote_it(error, text):
    assert error.model_text() == text
    assert text.startswith(SOURCE_TOOL_FAILURE_PREFIXES)


def test_the_kernel_refuses_through_the_contract():
    pytest.importorskip("langchain")
    from inqtrix.agents.kernel.projections import editor

    # One source: the kernel's refusal text is the contract's, not a copy.
    assert editor.restriction_text is restriction_text
    assert restriction_text("editor.read_required", "Read the document first.") == (
        "Tool error (editor.read_required): Read the document first. Mention this restriction in the answer."
    )


def test_a_domain_failure_takes_its_category_and_keeps_its_code():
    error = OperationError.domain("context.version_changed", "The source changed.", http_status=409)

    assert (error.code, error.detail_code, error.http_status) == (
        ErrorCode.REVISION_CONFLICT,
        "context.version_changed",
        409,
    )
    assert error.model_text() == restriction_text("context.version_changed", "The source changed.")


def test_a_failure_without_a_domain_code_is_named_by_its_category():
    domain = OperationError.domain("context.version_changed", "The source changed.")
    path = OperationError(ErrorCode.INVALID_RESULT, "The output is not what the operation declares.")

    assert domain.failure_code == "context.version_changed"
    assert path.failure_code == "invalid_result"
