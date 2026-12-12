"""What the kernel still does after ``web.search.instant``: the sources registered as evidence, the text the model reads."""

from __future__ import annotations

from typing import Any

from inqtrix.agents.kernel.deps import kernel_deps
from inqtrix.agents.kernel.projections.common import _offload_bulky_result, _ref_note
from inqtrix.markdown_text import normalize_agent_markdown
from inqtrix.untrusted_content import (
    neutralize_fence_delimiters as _neutralize,
    untrusted_fence as _untrusted_fence,
)
from inqtrix.urls import normalize_url


async def web_instant_text(output: Any) -> str:
    """What the model reads of one instant web search, and what the run counts of it.

    The kernel still does this for the tool generated from ``web.search.instant``: it
    books the provider's usage, registers the delivered sources as evidence and lists
    them with their labels, counts the search and the use of the web, and leads with a
    note when the provider took no answer form.
    """
    deps = kernel_deps()
    deps.record_source_tool_use("web")
    deps.web_searches += 1
    deps.book_usage(output.prompt_tokens, output.completion_tokens)
    registered_rows = await deps.register_instant_web_search(output)
    registered = {
        normalize_url(str(ref.get("url") or "")): ref
        for ref in registered_rows
    }
    sources = "\n".join(
        f"- {_neutralize(source.title or source.url)} ({_neutralize(source.url)}) — "
        f"{_ref_note(registered.get(normalize_url(source.url), {}))}"
        for source in output.sources
    )
    ledger_note = (
        "\n\nWeb search ledger: "
        f"{len(registered_rows)} sources delivered by the search provider "
        "fully registered."
    )
    # A form the provider was not handed: the model reads an answer in
    # another form than it chose and must not take that for a miss of
    # its own. The note leads the result, where no projection of a long
    # result drops it.
    form_note = (
        "Note: the search provider takes no answer form, so the answer "
        f"below comes in its usual form, not as the {output.parameters.get('answer_form')} that was "
        "asked for.\n\n"
        if output.parameters.get("answer_form_sent") is False
        else ""
    )
    answer = normalize_agent_markdown(
        output.answer or "(no answer text)"
    )
    return await _offload_bulky_result(
        f"{form_note}{_untrusted_fence(answer, 'web')}"
        f"\n\nSources:\n{sources or '- none'}{ledger_note}",
        tool="web_instant",
        reference_lines=sources,
    )
