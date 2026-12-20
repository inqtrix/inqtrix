"""A portable copy and its visible numbers keep the evidence of a single text."""

import json
from pathlib import Path

import pytest

CASES = json.loads((Path(__file__).parent / "fixtures/source_list.json").read_text())


@pytest.mark.parametrize("case", CASES, ids=[case["name"] for case in CASES])
def test_reading_copy(case):
    from inqtrix.source_list import source_list, source_markdown

    sources = source_list(case["body"], case["refs"])
    assert [[r["label"] for r in group] for group in sources.groups] == case["labels"]
    allowed = {ref["label"] for ref in case["refs"]}
    copied = source_markdown(case["body"], sources, allowed=allowed, language="en")
    assert copied == case["expected"]
    assert source_markdown(copied, source_list(copied, []), allowed=set(), language="en") == copied
    assert source_markdown(copied, source_list(copied, case["refs"]), allowed=allowed, language="en") == copied


def test_unavailable_document_is_not_a_public_link_or_a_title():
    from inqtrix.source_list import source_list, source_markdown

    text = "Fact [K2] and [W4](https://elsewhere.test/)."
    refs = [
        {"document_id": "doc-hidden", "label": "K2", "title": "Secret report", "page_number": 42,
         "url": "https://example.test/v1/sources/doc-hidden"},
        {"label": "W4", "title": "Public [link]", "url": "https://example.test/source"},
    ]
    copied = source_markdown(text, source_list(text, refs), allowed=set(), language="de")
    assert copied.startswith("Fact [1] and [2] (abweichendes Linkziel).")
    assert "[1] Quelle nicht verfügbar." in copied
    assert r"[Public \[link\]](https://example.test/source)" in copied
    for private in ("doc-hidden", "Secret report", "elsewhere", "42", "/v1/"):
        assert private not in copied


def test_display_numbers_never_infer_a_mapping_from_position_or_from_a_different_revision():
    from inqtrix.source_list import displayed_sources, source_list

    case = CASES[0]
    groups = source_list(case["body"], case["refs"]).groups
    labels = {"K2": "K7", "K3": "K1", "W1": "W9"}
    assert displayed_sources(groups, labels).splitlines() == [
        "Displayed source 1: K7, K1", "Displayed source 2: W9",
    ]
    del labels["K2"]
    assert displayed_sources(groups, labels) == "Displayed source 2: W9"
