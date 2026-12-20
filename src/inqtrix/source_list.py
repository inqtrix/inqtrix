"""Number the citations of one finished text without changing its stored evidence."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlsplit

from inqtrix.citation_labels import DELEGATED_FAMILIES, citation_spans
from inqtrix.i18n import t
from inqtrix.urls import safe_public_url_identity

Reference = Mapping[str, Any]
_HEADING = re.compile(r"^## (?:References|Referenzen)[ \t]*\r?\n(?:[ \t]*\r?\n)*", re.M)
_ENTRY = re.compile(r"[-*] \[([KWE][0-9]+)\]\((https?://\S+?)\)(?:[ \t]+[—–-][ \t]+([^\r\n]*))?[ \t]*(?:\r?\n|$)")
_DESTINATION = re.compile(r"\(([^()\s]*(?:\([^()\s]*\)[^()\s]*)*)\)")
_LABEL = re.compile(r"[KWE][0-9]+")


def _public_link(raw: str) -> str:
    try:
        parts = urlsplit(raw)
        if "/v1/sources/" in parts.path:
            return ""
        identity = safe_public_url_identity(raw)
    except ValueError:
        return ""
    return identity.url + ("#" + parts.fragment if parts.fragment else "")


def _address(ref: Reference) -> str:
    return "" if ref.get("document_id") else _public_link(str(ref.get("url") or ""))


def _reference_block(text: str, refs: Mapping[str, Reference], positions: set[int]) -> tuple[int, int] | None:
    """Recognize the report writer's linked list, never a heading alone."""
    for heading in _HEADING.finditer(text):
        end = heading.end()
        while row := _ENTRY.match(text, end):
            ref = refs.get(row[1])
            if not ref or row.start(1) - 1 not in positions or _address(ref) != row[2]:
                break
            host = (urlsplit(row[2]).hostname or "").removeprefix("www.")
            if row[3] and row[3].strip() not in {host, str(ref.get("title") or "")}:
                break
            end = row.end()
        if (end > heading.end() and not text.startswith(("- ", "* "), end)
                and not any(pos >= end for pos in positions)):
            return heading.start(), end
    return None


@dataclass(frozen=True)
class SourceList:
    groups: tuple[tuple[Reference, ...], ...]
    citations: tuple[tuple[int, int, str], ...]
    block: tuple[int, int] | None


def source_list(text: str, references: Sequence[Reference]) -> SourceList:
    refs: dict[str, Reference] = {}
    ambiguous: set[str] = set()
    for ref in references:
        label = str(ref.get("label") or "")
        if not _LABEL.fullmatch(label) or ref.get("cited") is False:
            continue
        if label in refs and refs[label] != ref:
            ambiguous.add(label)
        refs[label] = ref
    for label in ambiguous:
        del refs[label]
    spans = citation_spans(text, DELEGATED_FAMILIES)
    # A math atom in brackets can be opaque to the renderer even if the
    # writer's currency heuristic classified the delimiters as prose.
    if "$" in text:
        formulas = re.finditer(r"(?<!\\)\$(?![\s\d$])[^$\n]+(?<!\s)\$", text)
        current = next(formulas, None)
        visible = []
        for span in spans:
            while current and current.end() <= span[0]:
                current = next(formulas, None)
            if not current or span[0] < current.start():
                visible.append(span)
        spans = visible
    # Older reports use multiple E labels for one listed page. Resolve
    # only a label that itself links to that page, never a bare number.
    if spans:
        targets = {_address(ref): label for label, ref in reversed(refs.items()) if _address(ref)}
        def canonical(label: str, end: int) -> str:
            if label.startswith("E") and label not in refs and (link := _DESTINATION.match(text, end)):
                return targets.get(_public_link(link[1]), label)
            return label
        spans = [(start, end, canonical(label, end)) for start, end, label in spans]
    elif re.search(r"^## (?:Sources(?: consulted)?|Quellen|Herangezogene Quellen)\r?\n\s*[-*] \[1\] ", text, re.M):
        return SourceList((), (), None)
    block = _reference_block(text, refs, {start for start, _, _ in spans})
    citations = tuple(span for span in spans if not block or not block[0] <= span[0] < block[1])
    order = dict.fromkeys(label for _, _, label in citations)
    if block:
        order.update(dict.fromkeys(label for _, _, label in spans))
    groups: dict[tuple, list[Reference]] = defaultdict(list)
    for label in order or refs:
        ref = refs.get(label)
        if ref is None:
            continue
        document = ref.get("document_id")
        if document:
            key = ("document", document, ref.get("revision_id") or ref.get("version") or "")
        else:
            key = ("web", _address(ref) or label)
        groups[key].append(ref)
    return SourceList(tuple(tuple(group) for group in groups.values()), citations, block)


def _escape(text: str) -> str:
    return re.sub(r"([\\\[\]*_<>|$~#])", r"\\\1", " ".join(text.split()))


def _location(ref: Reference, locale: dict[str, str]) -> tuple[str, int] | None:
    page = ref.get("page_number")
    if type(page) is int and page > 0:
        return (t(locale, "source_page_short"), page)
    section = ref.get("chunk_index")
    if type(section) is int and section >= 0:
        return (t(locale, "source_section"), section + 1)
    return None


def source_markdown(text: str, sources: SourceList, *, allowed: set[str], language: str) -> str:
    """Render a portable reading copy, keeping the source text outside citations."""
    locale = {"language": language}
    unavailable = t(locale, "source_unavailable")
    numbers: dict[str, str] = {}
    links: dict[str, str] = {}
    rows = []
    for n, group in enumerate(sources.groups, 1):
        first = group[0]
        document = first.get("document_id")
        title = str(first.get("title") or "").strip()
        address = _address(first)
        places: dict[str, list[int]] = defaultdict(list)
        for ref in group:
            label = str(ref["label"])
            if not document:
                links[label] = address
            place = _location(ref, locale) if document and label in allowed else None
            if place and place[1] not in places[place[0]]:
                places[place[0]].append(place[1])
            numbers[label] = f"[{n}, {place[0]} {place[1]}]" if place else f"[{n}]"
        source = unavailable
        if document and all(str(ref["label"]) in allowed for ref in group):
            if title in (str(document), first.get("url")) or "://" in title:
                title = ""
            title = title or t(locale, "source_document")
            where = " ".join(f"{word} {', '.join(map(str, values))}." for word, values in places.items())
            source = " ".join(part for part in (
                f"*{_escape(title)}*.", where, t(locale, "source_project_file"),
            ) if part)
        elif address:
            link = quote(address, safe=":/?#%&=;~!$@+,-._*")
            source = f"[{_escape(title or urlsplit(address).hostname or address)}]({link})"
        rows.append(f"- [{n}] {source}.")

    result: list[str] = []
    cursor = 0
    for start, end, label in sources.citations:
        if start < cursor:
            result.append(" ")
        else:
            result.append(text[cursor:start])
        if label not in numbers and (ordinary := _DESTINATION.match(text, end)) and _public_link(ordinary[1]):
            result.append(text[start:ordinary.end()])
            cursor = ordinary.end()
            continue
        result.append(numbers.get(label, f"[{label}, {unavailable}]"))
        cursor = end
        if target := _DESTINATION.match(text, end):
            if label in links and target[1] != links[label] and not target[1].startswith("#kref-"):
                result.append(" (" + t(locale, "source_link_conflict") + ")")
            cursor = target.end()
    if not rows:
        return "".join(result) + text[cursor:]
    heading = t(locale, "sources_heading") if sources.citations or sources.block else t(locale, "sources_consulted_heading")
    left, right = sources.block or (len(text), len(text))
    result.append(text[cursor:left])
    footer = text[right:].lstrip("\r\n")
    return "\n\n".join(part for part in (
        "".join(result).rstrip(), "## " + heading, "\n".join(rows), footer,
    ) if part)


def same_source_version(ref: Reference, other: Reference) -> bool:
    """An old label cannot identify material of a different version."""
    return all(ref.get(key) == other.get(key) for key in ("revision_id", "version", "generation_id"))


def displayed_sources(groups: Sequence[Sequence[Reference]], mapping: Mapping[str, str]) -> str:
    """Only a complete mapping for a source can identify it in a different label space."""
    lines = []
    for n, group in enumerate(groups, 1):
        labels = [mapping.get(str(ref["label"]), "") for ref in group]
        if labels and all(_LABEL.fullmatch(label) for label in labels):
            lines.append(f"Displayed source {n}: {', '.join(dict.fromkeys(labels))}")
    return "\n".join(lines)
