"""Async data access over the Oxyde models.

Returns model instances directly — they double as the presentation/API layer,
so there's no separate row-dataclass copy. Connection lifecycle and migrations
live in ``usharr.database``; the models themselves in ``usharr.models``.

Referential integrity is DB-enforced (FK CASCADE — sqlx enables
``PRAGMA foreign_keys`` per connection by default), so deleting a ``video_file``
row reaps its mediainfo/aspect_ratio/tracks; deleting a ``subtitle_file`` reaps
its external tracks.
"""

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from oxyde import Model
from oxyde.db import transaction

from usharr.models import (
    AspectRatio,
    AudioTrack,
    Mediainfo,
    Movie,
    PlexItem,
    PlexPoster,
    Series,
    SubtitleFile,
    SubtitleTrackExternal,
    SubtitleTrackInternal,
    VideoFile,
)

logger = logging.getLogger(__name__)

DELETE_CHUNK_SIZE = 500


async def chunked_delete(model: type[Model], field: str, values: list) -> int:
    """Delete rows where ``field`` is in ``values``, in chunks, returning the
    total number of rows deleted."""
    total = 0
    for i in range(0, len(values), DELETE_CHUNK_SIZE):
        chunk = values[i : i + DELETE_CHUNK_SIZE]
        total += await model.objects.filter(**{f"{field}__in": chunk}).delete()
    return total


async def column(model: type[Model], field: str) -> list:
    """Fetch one column as plain scalars, via ``values_list(field, flat=True)``."""
    return cast(list, await model.objects.values_list(field, flat=True).all())


# --- path mapping ---------------------------------------------------------


def map_remote_path(remote: str, path_map: dict[str, str]) -> str:
    """Rewrite a remote path to local using a {local: remote} prefix map.

    Returns the input unchanged when no prefix matches — fine for setups where
    the container sees the same tree under the same paths as the remote service.
    """
    for local, r in path_map.items():
        r2 = r.rstrip("/")
        if remote == r2 or remote.startswith(r2 + "/"):
            return local.rstrip("/") + remote[len(r2) :]
    return remote


def ancestor_folders(paths: Iterable[str]) -> set[str]:
    """Every directory holding at least one of ``paths``, at any depth."""
    folders: set[str] = set()
    for path in paths:
        for parent in Path(path).parents:
            folder = str(parent)
            if folder in folders:
                break
            folders.add(folder)
    return folders


def resolve_local_file(
    remote: str | None, path_map: dict[str, str], known: set[str]
) -> str | None:
    """Map a remote file path to local; None if it isn't a known video_file path."""
    if not remote:
        return None
    mapped = map_remote_path(remote, path_map)
    return mapped if mapped in known else None


def resolve_local_folder(
    remote: str | None, path_map: dict[str, str], folders: set[str]
) -> str | None:
    """Map a remote folder path to local; None if no video_file sits under it."""
    if not remote:
        return None
    mapped = map_remote_path(remote, path_map).rstrip("/")
    return mapped if mapped in folders else None


# --- video_file -----------------------------------------------------------


async def get(path: Path | str) -> VideoFile | None:
    return await VideoFile.objects.get_or_none(path=str(path))


async def get_by_remote_path(remote: str, path_map: dict[str, str]) -> VideoFile | None:
    return await get(map_remote_path(remote, path_map))


async def upsert_video_file(*, path: Path, size_bytes: int, mtime_ns: int) -> None:
    """Insert a video_file row, or refresh stat fields if it already exists."""
    await VideoFile.objects.update_or_create(
        path=str(path),
        defaults={"size_bytes": size_bytes, "mtime_ns": mtime_ns},
    )


async def list_paths() -> set[str]:
    return set(await column(VideoFile, "path"))


async def paths_under(prefix: str) -> list[str]:
    """video_file paths starting with ``prefix``, ordered by path."""
    rows = (
        await VideoFile.objects.filter(path__startswith=prefix).order_by("path").all()
    )
    return [v.path for v in rows]


async def video_file_stats() -> dict[str, tuple[int, int]]:
    """Every video_file row as {path: (size_bytes, mtime_ns)}."""
    return {v.path: (v.size_bytes, v.mtime_ns) for v in await VideoFile.objects.all()}


async def video_file_sources() -> dict[str, str | None]:
    """Every video_file row as {path: source}."""
    rows = await VideoFile.objects.values_list("path", "source").all()
    return dict(cast(list[tuple[str, str | None]], rows))


async def set_video_file_source(path: Path | str, source: str | None) -> None:
    await VideoFile.objects.filter(path=str(path)).update(source=source)


async def rename_video_files(renames: dict[str, str]) -> None:
    """Move video_file rows from each old path to its new one. FK cascade
    carries the probe rows along; sidecar and Plex/Radarr rows are dropped
    for the scan and sync to rebuild from the new path."""
    if not renames:
        return
    async with transaction.atomic():
        for model in (SubtitleFile, PlexItem, Movie):
            await chunked_delete(model, "video_path", list(renames))
        for old, new in renames.items():
            await VideoFile.objects.filter(path=old).update(path=new)
    logger.info("Renamed %d row(s) in DB", len(renames))


async def delete_orphans(present: Iterable[Path | str]) -> None:
    """Delete video_file rows whose path is not in ``present`` (FK cascade reaps
    the dependent mediainfo/aspect_ratio/track rows)."""
    orphans = sorted(await list_paths() - {str(p) for p in present})
    if not orphans:
        return
    total = await chunked_delete(VideoFile, "path", orphans)
    logger.info("Removed %d stale row(s) from DB", total)


# --- mediainfo ------------------------------------------------------------


async def get_mediainfo(path: Path | str) -> Mediainfo | None:
    return await Mediainfo.objects.get_or_none(video_path=str(path))


async def mediainfo_paths() -> set[str]:
    """Every video_path that has a mediainfo row."""
    return set(await column(Mediainfo, "video_path"))


async def upsert_mediainfo(
    row: Mediainfo,
    *,
    audio: Iterable[AudioTrack],
    internal_subs: Iterable[SubtitleTrackInternal],
) -> None:
    """Upsert the mediainfo row and replace the file's audio + internal subtitle
    tracks. External subtitles aren't touched (see ``replace_external_subtitles``).
    """
    path = row.video_path
    async with transaction.atomic():
        await Mediainfo.objects.update_or_create(
            video_path=path,
            defaults=row.model_dump(exclude={"id", "video", "video_path"}),
        )
        # Tracks are a variable-length set, so replace them wholesale.
        await AudioTrack.objects.filter(video_path=path).delete()
        await AudioTrack.objects.bulk_create(list(audio))
        await SubtitleTrackInternal.objects.filter(video_path=path).delete()
        await SubtitleTrackInternal.objects.bulk_create(list(internal_subs))


async def delete_mediainfo(path: Path | str) -> None:
    await Mediainfo.objects.filter(video_path=str(path)).delete()


async def set_mediainfo_error(path: Path | str, error: str) -> None:
    """Record an error on the mediainfo row, preserving any cached track
    metadata; inserts a near-blank row if none exists."""
    await Mediainfo.objects.update_or_create(
        video_path=str(path), defaults={"error": error}
    )


async def set_mediainfo_duration(path: Path | str, duration: float) -> None:
    """Backfill mediainfo.duration from the aspect_ratio pass when mediainfo didn't
    get one. No-op if no mediainfo row exists or duration is already set."""
    await Mediainfo.objects.filter(video_path=str(path), duration__isnull=True).update(
        duration=duration
    )


# --- aspect_ratio -----------------------------------------------------------


async def get_aspect_ratio(path: Path | str) -> AspectRatio | None:
    return await AspectRatio.objects.get_or_none(video_path=str(path))


async def aspect_ratio_paths() -> set[str]:
    """Every video_path that has an aspect_ratio row."""
    return set(await column(AspectRatio, "video_path"))


async def delete_aspect_ratio(path: Path | str) -> None:
    await AspectRatio.objects.filter(video_path=str(path)).delete()


async def upsert_aspect_ratio(row: AspectRatio) -> None:
    await AspectRatio.objects.update_or_create(
        video_path=row.video_path,
        defaults=row.model_dump(exclude={"id", "video", "video_path"}),
    )


# --- tracks ---------------------------------------------------------------


async def get_audio_tracks(path: str) -> list[AudioTrack]:
    return await AudioTrack.objects.filter(video_path=path).order_by("idx").all()


async def get_subtitle_tracks(
    path: str,
) -> tuple[list[SubtitleTrackInternal], list[SubtitleTrackExternal]]:
    """Internal tracks (by idx), then external tracks grouped by sidecar file."""
    internal = (
        await SubtitleTrackInternal.objects.filter(video_path=path)
        .order_by("idx")
        .all()
    )
    sub_paths = [
        f.path for f in await SubtitleFile.objects.filter(video_path=path).all()
    ]
    external: list[SubtitleTrackExternal] = []
    if sub_paths:
        external = (
            await SubtitleTrackExternal.objects.filter(subtitle_path__in=sub_paths)
            .order_by("subtitle_path", "idx")
            .all()
        )
    return internal, external


@dataclass
class PathMedia:
    mf: VideoFile
    mediainfo: Mediainfo | None
    aspect_ratio: AspectRatio | None
    audio: list[AudioTrack]
    subtitles: list[SubtitleTrackInternal | SubtitleTrackExternal]


async def load_path_media(path: str) -> PathMedia | None:
    mf = await get(path)
    if mf is None:
        return None
    internal, external = await get_subtitle_tracks(path)
    return PathMedia(
        mf=mf,
        mediainfo=await get_mediainfo(path),
        aspect_ratio=await get_aspect_ratio(path),
        audio=await get_audio_tracks(path),
        subtitles=[*internal, *external],
    )


async def subtitle_files_by_video() -> dict[str, dict[str, tuple[int, int]]]:
    """Every sidecar row as {video_path: {subtitle_path: (size_bytes, mtime_ns)}}."""
    out: dict[str, dict[str, tuple[int, int]]] = {}
    for r in await SubtitleFile.objects.all():
        if r.video_path:
            out.setdefault(r.video_path, {})[r.path] = (r.size_bytes, r.mtime_ns)
    return out


async def replace_external_subtitles(
    *,
    video_path: Path,
    files: Iterable[tuple[str, int, int, list[SubtitleTrackExternal]]],
) -> None:
    """Replace every external sidecar (and its tracks) for one video. Deleting the
    subtitle_file rows cascades the external subtitle_track rows; internal tracks
    are untouched."""
    video_str = str(video_path)
    files = list(files)
    sub_files = [
        SubtitleFile.model_validate(
            {
                "path": path,
                "size_bytes": size_bytes,
                "mtime_ns": mtime_ns,
                "video_path": video_str,
            }
        )
        for path, size_bytes, mtime_ns, _ in files
    ]
    tracks = [t for *_, file_tracks in files for t in file_tracks]
    async with transaction.atomic():
        await SubtitleFile.objects.filter(video_path=video_str).delete()
        # Files before tracks: the external-track FK targets subtitle_file.path.
        await SubtitleFile.objects.bulk_create(sub_files)
        await SubtitleTrackExternal.objects.bulk_create(tracks)


# --- library listing ------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LibraryRow:
    """One library-grid file: its video_file plus the optional mediainfo /
    aspect_ratio / plex_item / movie overlays, the audio + internal-subtitle
    tracks, and the Series whose folder contains it. Holds the source models;
    the accessors expose only the identity + plex show/season/episode ordering
    keys that sorting and prev/next navigation need. Presentation (the grid's
    formatted columns + deep-links) is built from the models in ``usharr.views``.
    """

    video: VideoFile
    mediainfo: Mediainfo | None
    aspect_ratio: AspectRatio | None
    plex: PlexItem | None
    series: Series | None
    movie: Movie | None
    audio: list[AudioTrack]
    subtitles: list[SubtitleTrackInternal]

    @property
    def path(self) -> str:
        return self.video.path

    @property
    def plex_title(self) -> str | None:
        return self.plex.title if self.plex else None

    @property
    def plex_show_title(self) -> str | None:
        return self.plex.show_title if self.plex else None

    @property
    def plex_season_number(self) -> int | None:
        return self.plex.season_number if self.plex else None

    @property
    def plex_episode_number(self) -> int | None:
        return self.plex.episode_number if self.plex else None

    @property
    def kind(self) -> str:
        return "episode" if self.plex_season_number is not None else "movie"


def series_for(path: str, by_folder: dict[str, Series]) -> Series | None:
    """The Series whose video_folder is the deepest ancestor of ``path`` —
    the read-time, structure-agnostic file→series link."""
    p = Path(path).parent
    while True:
        if (s := by_folder.get(str(p))) is not None:
            return s
        parent = p.parent
        if parent == p:
            return None
        p = parent


# Plex's standard "extras" subdirectory names. A file under any of these (at
# any depth) is a bonus feature of the parent title, not a title of its own, so
# it never appears as a library-grid row.
EXTRAS_DIRS = frozenset(
    {
        "behindthescenes",
        "behind the scenes",
        "deleted",
        "deleted scenes",
        "extra",
        "extras",
        "featurette",
        "featurettes",
        "interview",
        "interviews",
        "other",
        "sample",
        "samples",
        "scenes",
        "short",
        "shorts",
        "trailer",
        "trailers",
    },
)


def is_extra(path: str) -> bool:
    """True if any ancestor directory marks ``path`` as a Plex 'extras' file."""
    return any(part.lower() in EXTRAS_DIRS for part in Path(path).parent.parts)


async def library_rows(
    paths: list[str], *, key: Callable[[LibraryRow], tuple]
) -> list[LibraryRow]:
    """The library-grid rows under any of ``paths``: every non-extra file fully
    populated and sorted by ``key``.

    Pulls the video_file rows plus their mediainfo / aspect_ratio / plex_item /
    movie overlays and audio + internal-subtitle tracks, keyed by video_path,
    and resolves each file's Series by folder prefix. Bonus-feature files
    (``is_extra``) are excluded. ``key`` is the display ordering — injected so
    the data layer stays unaware of view policy (the grid passes
    ``views.library_sort_key``).
    """
    series_by_folder = {s.video_folder: s for s in await Series.objects.all()}
    rows: list[LibraryRow] = []
    for prefix in paths:
        prefix = prefix.rstrip("/") + "/"
        videos = (
            await VideoFile.objects.filter(path__startswith=prefix)
            .order_by("path")
            .all()
        )
        mi = {
            m.video_path: m
            for m in await Mediainfo.objects.filter(video_path__startswith=prefix).all()
            if m.video_path
        }
        ar = {
            a.video_path: a
            for a in await AspectRatio.objects.filter(
                video_path__startswith=prefix
            ).all()
            if a.video_path
        }
        plex = {
            p.video_path: p
            for p in await PlexItem.objects.filter(video_path__startswith=prefix).all()
            if p.video_path
        }
        movies = {
            m.video_path: m
            for m in await Movie.objects.filter(video_path__startswith=prefix).all()
            if m.video_path
        }
        audio_by: dict[str, list[AudioTrack]] = {}
        for a in (
            await AudioTrack.objects.filter(video_path__startswith=prefix)
            .order_by("video_path", "idx")
            .all()
        ):
            if a.video_path:
                audio_by.setdefault(a.video_path, []).append(a)
        sub_by: dict[str, list[SubtitleTrackInternal]] = {}
        for s in (
            await SubtitleTrackInternal.objects.filter(video_path__startswith=prefix)
            .order_by("video_path", "idx")
            .all()
        ):
            if s.video_path:
                sub_by.setdefault(s.video_path, []).append(s)
        rows.extend(
            LibraryRow(
                video=v,
                mediainfo=mi.get(v.path),
                aspect_ratio=ar.get(v.path),
                plex=plex.get(v.path),
                series=series_for(v.path, series_by_folder),
                movie=movies.get(v.path),
                audio=audio_by.get(v.path, []),
                subtitles=sub_by.get(v.path, []),
            )
            for v in videos
            if not is_extra(v.path)
        )
    rows.sort(key=key)
    return rows


# --- plex_item ------------------------------------------------------------


async def upsert_plex_item(
    *,
    rating_key: str,
    item_type: str,
    local_path: str,
    title: str | None = None,
    year: int | None = None,
    show_rating_key: str | None = None,
    show_title: str | None = None,
    season_number: int | None = None,
    episode_number: int | None = None,
    edition: str | None = None,
) -> None:
    await PlexItem.objects.update_or_create(
        rating_key=rating_key,
        defaults={
            "type": item_type,
            "title": title,
            "year": year,
            "show_rating_key": show_rating_key,
            "show_title": show_title,
            "season_number": season_number,
            "episode_number": episode_number,
            "edition": edition,
            "video_path": local_path,
        },
    )


async def get_plex_item_by_local_path(local_path: str) -> PlexItem | None:
    return (
        await PlexItem.objects.filter(video_path=local_path)
        .order_by("rating_key")
        .first()
    )


async def get_plex_item(rating_key: str) -> PlexItem | None:
    return await PlexItem.objects.get_or_none(rating_key=rating_key)


async def list_plex_rating_keys() -> set[str]:
    return set(await column(PlexItem, "rating_key"))


async def delete_plex_rating_keys(keys: list[str]) -> int:
    return await chunked_delete(PlexItem, "rating_key", keys)


async def list_movies_with_edition() -> list[PlexItem]:
    rows = await PlexItem.objects.filter(type="movie", edition__isnull=False).all()
    return [row for row in rows if row.edition]


# --- plex_poster ----------------------------------------------------------


async def plex_posters_by_rating_key() -> dict[str, PlexPoster]:
    rows = await PlexPoster.objects.all()
    return {row.item_rating_key: row for row in rows if row.item_rating_key}


async def upsert_plex_poster(
    *, rating_key: str, edition: str, thumb: str, style: str | None
) -> None:
    await PlexPoster.objects.update_or_create(
        item_rating_key=rating_key,
        defaults={
            "edition": edition,
            "thumb": thumb,
            "style": style,
            "applied_at": datetime.now(UTC),
        },
    )


# --- radarr (Movie overlay) -----------------------------------------------


async def upsert_radarr_movie(
    *, movie_id: int, local_path: str, tmdb_id: int | None = None
) -> None:
    await Movie.objects.update_or_create(
        id=movie_id,
        defaults={"tmdb_id": tmdb_id, "video_path": local_path},
    )


async def list_radarr_movie_ids() -> set[int]:
    return set(await column(Movie, "id"))


async def delete_radarr_movies(ids: list[int]) -> int:
    return await chunked_delete(Movie, "id", ids)


async def all_radarr_movies_by_local_path() -> dict[str, int]:
    rows = await Movie.objects.filter(tmdb_id__isnull=False).all()
    return {
        m.video_path: m.tmdb_id for m in rows if m.video_path and m.tmdb_id is not None
    }


async def movie_for_local_path(local_path: str) -> Movie | None:
    return await Movie.objects.filter(video_path=local_path).order_by("id").first()


# --- sonarr (Series) ------------------------------------------------------


async def upsert_sonarr_series(
    *, series_id: int, local_folder: str, title_slug: str | None = None
) -> None:
    await Series.objects.update_or_create(
        id=series_id,
        defaults={"title_slug": title_slug, "video_folder": local_folder},
    )


async def list_sonarr_series_ids() -> set[int]:
    return set(await column(Series, "id"))


async def delete_sonarr_series(ids: list[int]) -> int:
    return await chunked_delete(Series, "id", ids)


async def series_for_local_path(local_path: str) -> Series | None:
    """The Series whose video_folder is the deepest ancestor of ``local_path``."""
    by_folder = {s.video_folder: s for s in await Series.objects.all()}
    return series_for(local_path, by_folder)
