"""FE↔BE calendar mirror parity (2026-12-11 D-3).

`frontend_v2/src/utils/worldClock.js` hand-mirrors
`services/timeline_service.resolve_calendar` so a moment renders the same
string on both sides. The values matched when written, but nothing bound
the two files: a backend default change left the FE suite green with
stale literals (the D-22 macro test is the model for this pin).

This test binds the load-bearing constants and resolution bounds between
the two implementations. It reads the JS source (via tests/repo_paths)
rather than executing it: the JS resolver's numeric coercion semantics
(`Number.parseInt`) intentionally differ from Python's `int()` on exotic
inputs, but defaults, bounds, and phase vocabulary must agree exactly.
"""

import re

import pytest

from tests.repo_paths import repo_root
from services.timeline_service import DEFAULT_CALENDAR_PHASE_STARTS, DEFAULT_CALENDAR_PHASES, DEFAULT_DAY_NOUN


def _worldclock_source() -> str:
    root = repo_root()
    if root is None:
        pytest.skip("no repo root located; cannot read frontend worldClock.js")
    path = root / "frontend_v2" / "src" / "utils" / "worldClock.js"
    assert path.exists(), f"frontend worldClock.js missing at {path}"
    return path.read_text()


def _js_default_phases(source: str) -> list[str]:
    match = re.search(r"DEFAULT_PHASES\s*=\s*\[(.*?)\]", source, re.DOTALL)
    assert match, "DEFAULT_PHASES literal not found in worldClock.js"
    return re.findall(r"'([^']+)'", match.group(1))


def _js_default_day_noun(source: str) -> str:
    match = re.search(r"DEFAULT_DAY_NOUN\s*=\s*'([^']+)'", source)
    assert match, "DEFAULT_DAY_NOUN literal not found in worldClock.js"
    return match.group(1)


def _js_pos_int_bounds(source: str) -> dict[str, tuple[int, int, int]]:
    """Map field -> (fallback, min, max) from the posInt call sites."""
    bounds = {}
    for field in ("hours_per_day", "minutes_per_hour", "days_per_year", "epoch_day_index"):
        match = re.search(
            rf"{field}\s*=\s*posInt\(source\.{field},\s*(\d+),\s*(\d+),\s*(null|\d+)\)",
            source,
        )
        assert match, f"posInt call for {field} not found in worldClock.js"
        bounds[field] = (int(match.group(1)), int(match.group(2)), int(match.group(3)) if match.group(3) != "null" else 10**9)
    return bounds


def _js_default_phase_starts(source: str) -> list[int]:
    match = re.search(r"DEFAULT_PHASE_STARTS\s*=\s*\[(.*?)\]", source, re.DOTALL)
    assert match, "DEFAULT_PHASE_STARTS literal not found in worldClock.js"
    return [int(x.strip()) for x in match.group(1).split(",") if x.strip()]


class TestCalendarParity:
    def test_default_phases_match(self):
        source = _worldclock_source()
        assert _js_default_phases(source) == list(DEFAULT_CALENDAR_PHASES)

    def test_default_phase_starts_match(self):
        source = _worldclock_source()
        assert _js_default_phase_starts(source) == list(DEFAULT_CALENDAR_PHASE_STARTS)

    def test_default_day_noun_matches(self):
        source = _worldclock_source()
        assert _js_default_day_noun(source) == DEFAULT_DAY_NOUN

    def test_numeric_bounds_match(self):
        source = _worldclock_source()
        bounds = _js_pos_int_bounds(source)
        # Backend: hours (24, 1, 72), minutes (60, 1, 240),
        # days_per_year (360, 1, 3660), epoch_day_index (0, 0, unbounded).
        assert bounds["hours_per_day"] == (24, 1, 72)
        assert bounds["minutes_per_hour"] == (60, 1, 240)
        assert bounds["days_per_year"] == (360, 1, 3660)
        assert bounds["epoch_day_index"] == (0, 0, 10**9)
