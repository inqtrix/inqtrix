"""The way back to the run archive is named as the run's catalog names its reading tool.

A pointer the kernel writes into the model's view (a tool result's last line, a cleared
result, a compaction summary) names the tool that reads the archive. It is rendered from the
catalog of the run, so a renamed tool leaves no pointer to a name the model is not given, and
the kernel reads its own pointer back whatever the tool is called.
"""

from __future__ import annotations

import pytest

pytest.importorskip("langchain")

from inqtrix.agents.context_archive import runtime_texts  # noqa: E402
from inqtrix.harness.contracts.sources import archived_result_id, archived_result_pointer  # noqa: E402


def test_the_archive_pointer_names_the_reader_the_catalog_names():
    texts = runtime_texts({"canvas.read": "open_archive"}, {})

    assert texts.archive_reader == "open_archive"
    assert texts.archive_pointer("run1_ab") == "open_archive(artifact_id='run1_ab')"


def test_a_run_without_the_reading_tool_has_no_way_back():
    texts = runtime_texts({}, {})

    assert texts.archive_reader == ""


def test_the_kernel_reads_its_pointer_back_whatever_the_reader_is_called():
    texts = runtime_texts({"canvas.read": "open_archive"}, {})
    result = "Source data.\n\n" + archived_result_pointer(texts.archive_pointer("run1_part"))

    assert archived_result_id(result, "run1") == "run1_part"
    assert archived_result_id(result, "run2") is None
