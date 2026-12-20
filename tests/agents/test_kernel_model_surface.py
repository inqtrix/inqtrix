"""The fixed surface every model call of the kernel carries only shrinks: its system prompt and its tools.

Each call of the variant with every tool carries the system prompt and the schema of each tool as
the provider receives it. Each operation brings its own guidance into the prompt, so a new operation
grows the surface on its own. The sizes are pinned here: a cut that grows them raises the pin and
names why; a cut that shrinks them lowers the pin in the same cut.
"""

from __future__ import annotations

import json

import pytest

pytest.importorskip("langchain")

from langchain_core.utils.function_calling import convert_to_openai_tool  # noqa: E402

from tests._catalog import declared_catalog, kernel_system_prompt, kernel_tools  # noqa: E402

PROMPT_CHARS = 15738
"""Characters of the system prompt of the variant with every tool."""

TOOL_SCHEMA_CHARS = 24383
"""Characters of the schemas of its 18 tools, each as the provider receives it (sorted JSON)."""


def test_the_fixed_surface_of_a_model_call_is_pinned():
    prompt = kernel_system_prompt()
    schemas = [json.dumps(convert_to_openai_tool(tool), sort_keys=True, ensure_ascii=False) for tool in kernel_tools(declared_catalog())]

    measured = {"prompt": len(prompt), "tool schemas": sum(len(schema) for schema in schemas)}

    assert measured == {"prompt": PROMPT_CHARS, "tool schemas": TOOL_SCHEMA_CHARS}, (
        f"the fixed surface changed (now {measured}); lower the pin when it shrank, "
        "or raise it with the reason the cut names when it grew"
    )
