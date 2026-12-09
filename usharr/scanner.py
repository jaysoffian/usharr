"""Media tree walker. Owns the per-pass probers it feeds."""

import asyncio
import contextlib
import logging
import time
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path
from typing import NamedTuple

from usharr import format as fmt
from usharr import (
    plex_posters,
    plex_sync,
    queries,
    radarr_sync,
    sonarr_sync,
    subtitles,
)
from usharr.config import get_config
from usharr.probers import AspectRatioProber, MediainfoProber

logger = logging.getLogger(__name__)

VIDEO_EXTENSIONS = frozenset(
    {".avi", ".iso", ".m2ts", ".m4v", ".mkv", ".mov", ".mp4", ".ts", ".webm"}
)

# How often scan_forever wakes up between scan + sync passes.
INTERVAL_SECONDS = 3600

SOURCE_SUFFIX = ".src"
# Covers the longest text the API accepts, in UTF-8.
SOURCE_READ_BYTES = 8192


class VideoEntry(NamedTuple):
    """One video file with its stat, subtitle sidecars and source text."""

    path: Path
    size_bytes: int
    mtime_ns: int
    sidecars: list[subtitles.Sidecar]
    source: str | None = None


def read_source(path: Path) -> str | None:
    """The text of a source file, or None when it is empty or unreadable."""
    try:
        with path.open("rb") as file:
            data = file.read(SOURCE_READ_BYTES)
    except OSError as exc:
        logger.warning("read failed for %s: %s", path, exc)
        return None
    return data.decode(errors="replace").strip() or None


def find_video_files(roots: Iterable[str]) -> list[VideoEntry]:
    """Walk every scan root, collecting each video's stat and its sidecars.

    Blocking: call it from a worker thread. Videos are ordered naturally by
    their path relative to their root, roots in the order given.
    """
    found: list[VideoEntry] = []
    for root in roots:
        root_path = Path(root)
        if not root_path.is_dir():
            logger.warning("scan root %s is missing or not a directory", root)
            continue
        entries: list[VideoEntry] = []
        for dirpath, _dirnames, filenames in root_path.walk():
            present = set(filenames)
            for name in filenames:
                if Path(name).suffix.lower() not in VIDEO_EXTENSIONS:
                    continue
                path = dirpath / name
                try:
                    st = path.stat()
                except OSError as exc:
                    logger.warning("stat failed for %s: %s", path, exc)
                    continue
                sidecars: list[subtitles.Sidecar] = []
                for sub_name in subtitles.sidecar_names(name, filenames):
                    sub_path = dirpath / sub_name
                    try:
                        sub_st = sub_path.stat()
                    except OSError:
                        continue
                    sidecars.append(
                        subtitles.Sidecar(sub_path, sub_st.st_size, sub_st.st_mtime_ns)
                    )
                source_name = Path(name).stem + SOURCE_SUFFIX
                source = (
                    read_source(dirpath / source_name)
                    if source_name in present
                    else None
                )
                entries.append(
                    VideoEntry(path, st.st_size, st.st_mtime_ns, sidecars, source)
                )
        entries.sort(
            key=lambda e: fmt.natural_sort_key(str(e.path.relative_to(root_path)))
        )
        found.extend(entries)
    return found


def match_renames(
    recorded: dict[str, tuple[int, int]], videos: Iterable[VideoEntry]
) -> dict[str, str]:
    """Pair each recorded path that left the disk with a new path of the same
    size and mtime, as {old: new}."""
    present = {str(v.path): (v.size_bytes, v.mtime_ns) for v in videos}
    gone: defaultdict[tuple[int, int], list[str]] = defaultdict(list)
    for path in sorted(recorded.keys() - present.keys()):
        gone[recorded[path]].append(path)
    renames: dict[str, str] = {}
    for path in sorted(present.keys() - recorded.keys()):
        candidates = gone.get(present[path])
        if candidates:
            renames[candidates.pop(0)] = path
    return renames


class ScanRequest(NamedTuple):
    path: Path | None = None
    refresh: bool = False
    analyze: bool = False

    @property
    def force_refresh(self) -> bool:
        return self.refresh or self.analyze

    @property
    def force_detect(self) -> bool:
        return self.analyze


class Scanner:
    """Library Scanner"""

    def __init__(self) -> None:
        self.mediainfo = MediainfoProber()
        self.aspect_ratio = AspectRatioProber()
        self.queue: asyncio.Queue[ScanRequest] = asyncio.Queue()
        self.tasks: tuple[asyncio.Task, ...] = ()
        # Bumped after each scan and each sync; readers cache derived
        # library state against it.
        self.generation = 0
        self.pass_finished = asyncio.Event()
        self.scanning = False

    async def enqueue(
        self,
        /,
        req: ScanRequest,
    ) -> None:
        """Add ScanRequest to queue."""
        if req.path is None:
            self.queue.put_nowait(req)
            return
        if req.force_refresh:
            await queries.delete_mediainfo(req.path)
            self.mediainfo.enqueue(req.path, priority=-time.monotonic())
        if req.force_detect:
            await queries.delete_aspect_ratio(req.path)
            self.aspect_ratio.enqueue(req.path, priority=-time.monotonic())

    def start(self) -> None:
        """Spawn every long-lived worker. Call once from lifespan / CLI."""
        self.tasks = (
            asyncio.create_task(self.mediainfo.process_queue_forever()),
            asyncio.create_task(self.aspect_ratio.process_queue_forever()),
            asyncio.create_task(self.process_queue_forever()),
            asyncio.create_task(self.scan_forever()),
        )

    async def stop(self) -> None:
        """Cancel every worker task and wait for it to exit."""
        for t in self.tasks:
            t.cancel()
        for t in self.tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await t
        self.tasks = ()

    async def scan_forever(self) -> None:
        """Periodic full reconcile: scan, then refresh Plex + *arr metadata."""
        while True:
            await self.enqueue(ScanRequest())
            await self.queue.join()
            await asyncio.sleep(INTERVAL_SECONDS)

    async def process_queue_forever(self) -> None:
        """Drain scan requests forever. Coalesces rapid re-triggers."""
        while True:
            req = await self.queue.get()
            # Coalesce queued requests to a single scan
            while not self.queue.empty():
                next_req = self.queue.get_nowait()
                req = ScanRequest(
                    analyze=req.analyze or next_req.analyze,
                    refresh=req.refresh or next_req.refresh,
                    # req.path is always None
                )
                self.queue.task_done()
            self.scanning = True
            try:
                try:
                    await self.scan(req)
                finally:
                    # Paths are current once the scan ends, so waiters
                    # don't sit through the sync. A failed scan still
                    # bumps: it may have changed rows.
                    self.scanning = False
                    self.generation += 1
                    self.pass_finished.set()
                    self.pass_finished = asyncio.Event()
                await self.sync()
            except Exception as exc:
                logger.exception("Exception while processing queue: %s", str(exc))
            finally:
                self.generation += 1
                self.queue.task_done()

    async def reconcile_once(self) -> None:
        """Share the next completed pass with other requests and webhook triggers."""
        if self.tasks:
            finished = self.pass_finished
            if not self.scanning and self.queue.empty():
                await self.enqueue(ScanRequest())
            await finished.wait()

    async def scan(self, /, req: ScanRequest) -> None:
        """Scan for new/updated media files and/or refresh/analyze existing files."""
        logger.info("scan started refresh=%s analyze=%s", req.refresh, req.analyze)
        start = time.monotonic()

        videos = await asyncio.to_thread(find_video_files, get_config().all_paths)
        recorded = await queries.video_file_stats()

        # A renamed or moved file keeps its rows, so it isn't probed again.
        renames = match_renames(recorded, videos)
        await queries.rename_video_files(renames)
        for old, new in renames.items():
            recorded[new] = recorded.pop(old)
        await queries.delete_orphans(v.path for v in videos)

        # Preload the per-file read side in one query each, so an unchanged
        # file costs no round trip at all.
        mediainfo_paths = await queries.mediainfo_paths()
        aspect_ratio_paths = await queries.aspect_ratio_paths()
        sidecars_by_video = await queries.subtitle_files_by_video()
        sources = await queries.video_file_sources()

        for video in videos:
            path = video.path
            key = str(path)
            changed = recorded.get(key) != (video.size_bytes, video.mtime_ns)

            if changed:
                await queries.upsert_video_file(
                    path=path,
                    size_bytes=video.size_bytes,
                    mtime_ns=video.mtime_ns,
                )

            if sources.get(key) != video.source:
                await queries.set_video_file_source(path, video.source)

            if changed or req.force_refresh:
                await queries.delete_mediainfo(path)
            if changed or req.force_detect:
                await queries.delete_aspect_ratio(path)

            if changed or req.force_refresh or key not in mediainfo_paths:
                self.mediainfo.enqueue(path)
            if changed or req.force_detect or key not in aspect_ratio_paths:
                self.aspect_ratio.enqueue(path)

            # Reconcile sidecars from disk every scan so adds/deletes/edits
            # are caught; cheap when nothing changed (compare only).
            # Guard so one bad sidecar can't abort the whole scan pass.
            try:
                await subtitles.sync_external_subs(
                    path, video.sidecars, sidecars_by_video.get(key, {})
                )
            except Exception as exc:
                logger.warning("subtitle sync failed for %s: %s", path, exc)

        logger.info("scan completed in %.1fs", time.monotonic() - start)

    async def sync(self) -> None:
        logger.info("sync started")
        start = time.monotonic()
        await asyncio.gather(
            plex_sync.sync(),
            radarr_sync.sync(),
            sonarr_sync.sync(),
        )
        # Reads the plex_item rows the Plex sync just wrote.
        await plex_posters.sync()
        logger.info("sync completed in %.1fs", time.monotonic() - start)


scanner = Scanner()
