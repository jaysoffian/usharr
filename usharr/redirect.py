"""Rank indexed videos for a stale browser link within one collection."""

import re
from difflib import SequenceMatcher
from pathlib import Path

from usharr.queries import LibraryRow

EPISODE = re.compile(r"s\d{1,3}e\d+(?:(?:-?e|-)\d+)*", re.IGNORECASE)
TMDB = re.compile(r"\btmdb[- =:]+(\d+)\b", re.IGNORECASE)


def folder_key(name: str) -> str:
    name = re.sub(r"\{edition-[^}]*\}", "", name, flags=re.IGNORECASE)
    return "".join(c for c in name.casefold() if c.isalnum())


def show_folder(path: Path) -> str:
    folder = path.parent
    if re.fullmatch(r"season[ ._-]*\d+|specials", folder.name, re.IGNORECASE):
        folder = folder.parent
    return folder_key(folder.name)


def name_rank(query: str, name: str) -> int:
    key = folder_key(name)
    if len(query) >= 3 and key.startswith(query):
        return 0
    # A bare title commonly omits the year suffix of a library folder.
    title = folder_key(re.sub(r"\s*\(\d{4}\)$", "", name))
    if (
        len(query) >= 6
        and abs(len(query) - len(title)) <= 2
        and SequenceMatcher(None, query, title, autojunk=False).ratio() >= 0.88
    ):
        return -1
    return -2


def candidates(
    old: Path,
    rows: list[LibraryRow],
    roots: list[str],
    *,
    folder_link: bool,
    verify_disk: bool,
) -> list[LibraryRow]:
    root_dirs = {Path(root) for root in roots}
    episode = EPISODE.search(old.name)
    movie_id = TMDB.search(old.name) or (
        not folder_link and TMDB.search(old.parent.name)
    )
    query = folder_key(old.name if folder_link else old.stem)
    ranked = []
    for row in rows:
        path = Path(row.path)
        if path == old:
            # The caller already failed to serve this path.
            continue
        candidate_ids: set[str] = set()
        if movie_id and not episode:
            if row.series or row.kind == "episode" or EPISODE.search(path.stem):
                continue
            candidate_ids.update(TMDB.findall(path.parent.name + " " + path.stem))
            if row.movie and row.movie.tmdb_id is not None:
                candidate_ids.add(str(row.movie.tmdb_id))
            if candidate_ids and candidate_ids != {movie_id[1]}:
                continue
        if candidate_ids:
            rank = 5
        elif folder_link:
            if path.parent == old:
                rank = 4
            elif path.parent.parent == old.parent:
                rank = name_rank(query, path.parent.name)
            elif path.parent == old.parent:
                rank = name_rank(query, path.stem)
            else:
                continue
        elif episode:
            other = EPISODE.search(path.stem)
            if not other or other[0].lower() != episode[0].lower():
                continue
            if old.parent in root_dirs or path.parent in root_dirs:
                old_show = folder_key(old.name[: episode.start()])
                if not old_show or old_show != folder_key(path.stem[: other.start()]):
                    continue
            if show_folder(old) != show_folder(path):
                continue
            rank = 2 if path.parent == old.parent else 1
        else:
            if row.series or row.kind == "episode" or EPISODE.search(path.stem):
                continue
            if path.parent == old.parent and old.parent not in root_dirs:
                rank = 4
            elif old.parent not in root_dirs and folder_key(
                path.parent.name
            ) == folder_key(old.parent.name):
                rank = 1
            elif path.parent == old.parent:
                rank = name_rank(query, path.stem)
            else:
                continue
        if rank == -2:
            continue
        if not verify_disk or path.is_file():
            ranked.append(
                (
                    rank,
                    bool(row.movie) if rank == 4 else False,
                    row.video.mtime_ns,
                    row.path,
                    row,
                )
            )
    ranked.sort(key=lambda entry: entry[:4], reverse=True)
    return [entry[4] for entry in ranked if entry[:2] == ranked[0][:2]]
