"""The large storage files do not grow unseen, and no new one appears without a decision.

Whether and how a storage file is cut is decided on its content, never by its line count:
a module holds one coherent task, such as an aggregate with its tables and queries, or one
lifecycle like claims and fences, and a long file with one task stays whole. Size is only a
tripwire for that decision. Each listed file may grow a little, visibly, so that code which
belongs there is not scattered into makeshift modules. Growth beyond the band, or a new file
above the alarm size, fails until its content is judged: it is cut by responsibility, or its
number is raised with that decision. A file that shrank lowers its number.
"""

from __future__ import annotations

import warnings
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[2] / "src" / "inqtrix"
STORAGE_PACKAGES = ("runs", "storage", "knowledge/stores")
ALARM_LINES = 2500
"""Above this a storage module is a large file: an alarm, not a target size."""
GROWTH_BAND = 0.10
"""How much a large file may grow, visibly, before it has to be cut by responsibility first."""

LARGE_STORAGE_MODULES: dict[str, int] = {
    "runs/postgres_store.py": 6080,
    "storage/editor_collaboration_postgres.py": 4539,
    "knowledge/stores/postgres_store.py": 4321,
    "runs/indexing_postgres.py": 3575,
    "knowledge/stores/qdrant_store.py": 3412,
    "runs/memory_store.py": 2504,
    "runs/deletion_postgres.py": 2810,
}
"""The storage files above the alarm size, each with the line count at which its content was last judged."""


class StorageModuleGrowth(UserWarning):
    """A large storage file grew inside its band."""


def _line_count(path: Path) -> int:
    return path.read_text(encoding="utf-8").count("\n")


def _storage_modules() -> dict[str, int]:
    """Every module of the storage packages with its line count; migrations are history and stay out."""
    modules: dict[str, int] = {}
    for package in STORAGE_PACKAGES:
        for path in sorted((PACKAGE_ROOT / package).rglob("*.py")):
            relative = path.relative_to(PACKAGE_ROOT).as_posix()
            if "/migrations/" in f"/{relative}":
                continue
            modules[relative] = _line_count(path)
    return modules


def _growth(modules: dict[str, int], limits: dict[str, int]) -> tuple[list[str], list[str]]:
    """The large files that grew beyond their band, and those that grew within it."""
    beyond: list[str] = []
    within: list[str] = []
    for name, limit in limits.items():
        lines = modules.get(name, 0)
        if lines > limit * (1 + GROWTH_BAND):
            beyond.append(f"{name} {limit} -> {lines}")
        elif lines > limit:
            within.append(f"{name} {limit} -> {lines}")
    return beyond, within


def test_growth_inside_the_band_is_seen_and_growth_beyond_it_is_refused():
    beyond, within = _growth({"a.py": 1050, "b.py": 1200, "c.py": 900}, {"a.py": 1000, "b.py": 1000, "c.py": 1000})

    assert within == ["a.py 1000 -> 1050"]
    assert beyond == ["b.py 1000 -> 1200"]


def test_a_large_storage_module_grows_at_most_within_its_band():
    beyond, within = _growth(_storage_modules(), LARGE_STORAGE_MODULES)

    for entry in within:
        warnings.warn(StorageModuleGrowth(f"Large storage module grew: {entry}"), stacklevel=1)
    assert not beyond, (
        "Large storage modules grew beyond their band; judge their content: cut them by responsibility, or raise "
        "their number with that decision: " + ", ".join(beyond)
    )


def test_a_large_storage_module_that_shrank_lowers_its_number():
    modules = _storage_modules()
    shrunk = [
        f"{name} {limit} -> {modules[name]}"
        for name, limit in LARGE_STORAGE_MODULES.items()
        if name in modules and modules[name] < limit
    ]

    assert not shrunk, "Lower the number of these modules in LARGE_STORAGE_MODULES: " + ", ".join(shrunk)


def test_no_other_storage_module_exceeds_the_alarm_size():
    too_large = [
        f"{name} ({lines} lines)"
        for name, lines in _storage_modules().items()
        if name not in LARGE_STORAGE_MODULES and lines > ALARM_LINES
    ]

    assert not too_large, (
        f"Storage modules above {ALARM_LINES} lines; judge their content: cut them by responsibility, or list them "
        "with that decision: " + ", ".join(too_large)
    )


def test_the_list_names_only_present_modules_above_the_alarm():
    modules = _storage_modules()

    gone = [name for name in LARGE_STORAGE_MODULES if name not in modules]
    small = [name for name, limit in LARGE_STORAGE_MODULES.items() if limit <= ALARM_LINES]
    assert not gone, "Remove modules that no longer exist from LARGE_STORAGE_MODULES: " + ", ".join(gone)
    assert not small, "Remove modules at or below the alarm from LARGE_STORAGE_MODULES: " + ", ".join(small)
