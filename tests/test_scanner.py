"""Rename matching between the recorded library and a fresh walk."""

from pathlib import Path

from usharr.scanner import VideoEntry, match_renames


def entry(path: str, size_bytes: int, mtime_ns: int) -> VideoEntry:
    return VideoEntry(Path(path), size_bytes, mtime_ns, [])


def test_renamed_file_is_matched_by_stat():
    recorded = {"/movies/Old (1999)/old.mkv": (100, 5), "/movies/Kept/kept.mkv": (7, 7)}
    videos = [
        entry("/documentaries/New (1999)/new.mkv", 100, 5),
        entry("/movies/Kept/kept.mkv", 7, 7),
    ]
    assert match_renames(recorded, videos) == {
        "/movies/Old (1999)/old.mkv": "/documentaries/New (1999)/new.mkv"
    }


def test_touched_or_resized_file_is_not_matched():
    recorded = {"/movies/a.mkv": (100, 5), "/movies/b.mkv": (200, 5)}
    videos = [entry("/movies/a2.mkv", 100, 6), entry("/movies/b2.mkv", 201, 5)]
    assert match_renames(recorded, videos) == {}


def test_copy_of_a_present_file_is_not_matched():
    recorded = {"/movies/a.mkv": (100, 5)}
    videos = [entry("/movies/a.mkv", 100, 5), entry("/movies/copy.mkv", 100, 5)]
    assert match_renames(recorded, videos) == {}


def test_identical_stats_pair_one_to_one():
    recorded = {"/movies/a.mkv": (100, 5), "/movies/b.mkv": (100, 5)}
    videos = [
        entry("/movies/x.mkv", 100, 5),
        entry("/movies/y.mkv", 100, 5),
        entry("/movies/z.mkv", 100, 5),
    ]
    assert match_renames(recorded, videos) == {
        "/movies/a.mkv": "/movies/x.mkv",
        "/movies/b.mkv": "/movies/y.mkv",
    }
