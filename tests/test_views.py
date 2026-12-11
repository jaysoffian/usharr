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


def test_show_seasons_lists_each_first_episode():
    assert views.show_seasons(ROWS, 3) == [(1, "0"), (2, "2")]
    assert views.show_seasons(ROWS, 4) == [(1, "4"), (2, "6")]


def test_season_episodes_lists_the_current_season():
    rows: Any = [
        SimpleNamespace(
            plex_show_title="A",
            plex_season_number=season,
            plex_episode_number=episode,
            plex_title=f"Title {episode}",
            path=f"s{season}e{episode}",
        )
        for season, episode in [(1, 1), (1, 2), (2, 1), (2, 2), (2, 3)]
    ]
    assert views.season_episodes(rows, 3) == [
        (1, "Title 1", "s2e1"),
        (2, "Title 2", "s2e2"),
        (3, "Title 3", "s2e3"),
    ]


def test_library_order_puts_specials_last():
    rows: Any = [
        SimpleNamespace(
            plex_show_title=show,
            plex_title="Episode",
            plex_season_number=season,
            plex_episode_number=1,
            path=f"{show}{season}",
        )
        for show, season in [("A", 0), ("A", 1), ("A", 2), ("B", 0), ("B", 1)]
    ]
    ordered = sorted(rows, key=views.library_sort_key)
    assert [row.path for row in ordered] == ["A1", "A2", "A0", "B1", "B0"]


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
