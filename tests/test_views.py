"""Detail-page season navigation."""

from types import SimpleNamespace
from typing import Any

import pytest

from usharr import views

# (show, season) per row, in library order; each row's path is its index.
ROWS: Any = [
    SimpleNamespace(plex_show_title=show, plex_season_number=season, path=str(i))
    for i, (show, season) in enumerate(
        [("A", 1), ("A", 1), ("A", 2), ("A", 2), ("B", 1), ("B", 1), ("B", 2)]
    )
]


@pytest.mark.parametrize(
    ("i", "prev", "following"),
    [
        (0, None, "2"),  # library's first season
        (3, "0", "4"),  # A's last season: next is B's first
        (5, "2", "6"),  # B's first season: previous is A's last
        (6, "4", None),  # library's last season
    ],
)
def test_season_steps_cross_shows(i: int, prev: str | None, following: str | None):
    assert views.find_prev_season_path(ROWS, i) == prev
    assert views.find_next_season_path(ROWS, i) == following
