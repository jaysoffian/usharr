"""JSON API: file media-info, prober status stream, Plex webhook, task triggers."""

import asyncio
import json
import unicodedata
from collections.abc import AsyncIterator
from pathlib import Path
from threading import Lock
from typing import Annotated, Any, overload
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, Body, File, HTTPException, Response
from fastapi.responses import StreamingResponse
from pydantic import (
    BaseModel,
    Field,
    StringConstraints,
    ValidationError,
    field_validator,
)

from usharr import arr, aspect_ratio, models, plex, probers, queries
from usharr.config import get_config
from usharr.scanner import SOURCE_SUFFIX, ScanRequest, scanner

api = APIRouter(prefix="/api")


# --- /api/info response models --------------------------------------------


class VideoInfo(BaseModel):
    # validation_alias lets this validate straight off a Mediainfo row
    # (`video_*` columns) while serializing under the public, unprefixed names.
    codec: str | None = Field(default=None, validation_alias="video_codec")
    profile: str | None = Field(default=None, validation_alias="video_profile")
    width: int | None = Field(default=None, validation_alias="video_width")
    height: int | None = Field(default=None, validation_alias="video_height")
    bit_depth: int | None = Field(default=None, validation_alias="video_bit_depth")
    hdr: str | None = Field(default=None, validation_alias="video_hdr")
    hdr_format: str | None = Field(default=None, validation_alias="video_hdr_format")
    frame_rate: float | None = Field(default=None, validation_alias="video_frame_rate")
    frame_rate_mode: str | None = Field(
        default=None, validation_alias="video_frame_rate_mode"
    )
    bit_rate: int | None = Field(default=None, validation_alias="video_bit_rate")
    max_bit_rate: int | None = Field(
        default=None, validation_alias="video_max_bit_rate"
    )


class AspectSample(BaseModel):
    aspect: float
    percentage: float
    # Absent on rows detected before they were recorded.
    measured: float | None = None
    width: int | None = None
    height: int | None = None


class TimelineSegment(BaseModel):
    start_sec: int
    end_sec: int
    duration_sec: int
    aspect: float
    measured: float
    width: int
    height: int
    inset: bool
    rejected: bool


class AspectInfo(BaseModel):
    primary: float | None = None
    widest: float | None = None
    samples: list[AspectSample] | None = None
    # Runtime-ordered segments rebuilt from the stored sample timeline;
    # absent on rows detected before the timeline was recorded.
    segments: list[TimelineSegment] | None = None


class InfoResponse(BaseModel):
    path: str
    mediainfo_error: str | None = None
    aspect_ratio_error: str | None = None
    container: str | None = None
    duration: float | None = None
    video: VideoInfo
    aspect: AspectInfo
    audio: list[models.AudioTrack]
    subtitles: list[models.SubtitleTrackInternal | models.SubtitleTrackExternal]


class InfoByContentIdResponse(InfoResponse):
    plex_content_id: str
    plex_files: list[str]


@overload
async def build_info(
    mf: models.VideoFile,
    response_cls: type[InfoByContentIdResponse],
    *,
    plex_content_id: str,
    plex_files: list[str],
) -> InfoByContentIdResponse: ...
@overload
async def build_info(
    mf: models.VideoFile, response_cls: type[InfoResponse]
) -> InfoResponse: ...
async def build_info(
    mf: models.VideoFile, response_cls: type[InfoResponse], **extra: Any
) -> InfoResponse:
    path = mf.path
    mi = await queries.get_mediainfo(path)
    ar = await queries.get_aspect_ratio(path)
    internal_subs, external_subs = await queries.get_subtitle_tracks(path)
    samples_raw = ar.aspect_samples_parsed if ar else None
    samples = [AspectSample(**s) for s in samples_raw] if samples_raw else None
    timeline = ar.timeline_parsed if ar else None
    segments = (
        [
            TimelineSegment.model_validate(seg, from_attributes=True)
            for seg in aspect_ratio.stored_segments(timeline)
        ]
        if timeline
        else None
    )
    return response_cls(
        path=path,
        mediainfo_error=mi.error if mi else None,
        aspect_ratio_error=ar.error if ar else None,
        container=mi.container if mi else None,
        duration=mi.duration if mi else None,
        video=VideoInfo.model_validate(mi, from_attributes=True) if mi else VideoInfo(),
        aspect=AspectInfo(
            primary=ar.aspect_primary if ar else None,
            widest=ar.aspect_widest if ar else None,
            samples=samples,
            segments=segments,
        ),
        audio=await queries.get_audio_tracks(path),
        subtitles=[*internal_subs, *external_subs],
        **extra,
    )


def status_snapshot() -> dict:
    """Live state of both probers, shaped for the topbar status UI."""
    mi = scanner.mediainfo
    ar = scanner.aspect_ratio
    return {
        "mediainfo": {
            "probing": str(mi.probing) if mi.probing else None,
            "pending": len(mi),
        },
        "aspect_ratio": {
            "probing": str(ar.probing) if ar.probing else None,
            "pending": len(ar),
        },
    }


@api.get("/status")
async def status_stream() -> StreamingResponse:
    """SSE stream of prober activity. One event per state change, plus a
    15s keepalive so idle proxies don't drop the connection."""

    async def gen() -> AsyncIterator[str]:
        ev = probers.events.subscribe()
        try:
            yield f"data: {json.dumps(status_snapshot())}\n\n"
            while True:
                try:
                    await asyncio.wait_for(ev.wait(), timeout=15.0)
                except TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                ev.clear()
                yield f"data: {json.dumps(status_snapshot())}\n\n"
        finally:
            probers.events.unsubscribe(ev)

    return StreamingResponse(gen(), media_type="text/event-stream")


@api.get("/info/by-content-id/{content_id}")
async def get_info_by_content_id(content_id: str) -> InfoByContentIdResponse:
    try:
        plex_files = await plex.resolve_rating_key(content_id)
    except plex.PlexNotLinkedError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except plex.PlexError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    if not plex_files:
        raise HTTPException(
            status_code=404,
            detail=f"no Media/Part for content_id={content_id}",
        )
    path_map = get_config().plex.path_map
    for f in plex_files:
        row = await queries.get_by_remote_path(f, path_map)
        if row is not None:
            return await build_info(
                row,
                InfoByContentIdResponse,
                plex_content_id=content_id,
                plex_files=plex_files,
            )
    raise HTTPException(
        status_code=404,
        detail=f"no DB path matches any of {plex_files}",
    )


@api.get("/info/{file_path:path}")
async def get_info(file_path: str) -> InfoResponse:
    path = "/" + file_path
    row = await queries.get(path)
    if row is None:
        raise HTTPException(status_code=404, detail=f"no record for {path}")
    return await build_info(row, InfoResponse)


@api.post("/webhook")
async def webhook(payload: Annotated[bytes, File()]) -> Response:
    """Queue a scan on library.new Plex webhook request."""
    try:
        event = plex.PlexWebhookPayload.model_validate_json(payload).event
    except ValidationError as exc:
        raise HTTPException(
            status_code=422, detail=exc.errors(include_input=False)
        ) from exc
    if event == "library.new":
        await scanner.enqueue(ScanRequest())
    return Response(status_code=204)


async def lookup_path(file_path: str) -> Path:
    path = Path("/" + file_path)
    if await queries.get(path) is None:
        raise HTTPException(status_code=404, detail=f"no record for {path}")
    return path


class SourceUpdate(BaseModel):
    text: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]

    @field_validator("text")
    @classmethod
    def single_line(cls, text: str) -> str:
        if any(unicodedata.category(char) in ("Cc", "Zl", "Zp") for char in text):
            raise ValueError("control characters are not allowed")
        return text


def write_sidecar(path: Path, text: str) -> None:
    """Replace the sidecar's text, or remove the file when ``text`` is empty."""
    if not text:
        path.unlink(missing_ok=True)
        return
    temporary = path.with_name(f".{uuid4().hex}.tmp")
    try:
        with temporary.open("x", encoding="utf-8") as f:
            f.write(text)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


@api.put("/source/{file_path:path}", status_code=204)
async def put_source(file_path: str, update: Annotated[SourceUpdate, Body()]) -> None:
    path = await lookup_path(file_path)
    await asyncio.to_thread(
        write_sidecar,
        path.with_suffix(SOURCE_SUFFIX),
        update.text + "\n" if update.text else "",
    )
    await queries.set_video_file_source(path, update.text or None)


class NoteUpdate(BaseModel):
    text: str


_note_write_lock = Lock()


def write_note(path: Path, text: str) -> bool:
    """Return whether the write created or removed the note."""
    with _note_write_lock:
        existed = path.exists()
        write_sidecar(path, text)
        return existed != bool(text)


@api.put("/note/{file_path:path}", status_code=204)
async def put_note(
    file_path: str, update: Annotated[NoteUpdate, Body()], background: BackgroundTasks
) -> None:
    path = await lookup_path(file_path)
    if not await asyncio.to_thread(path.is_file):
        raise HTTPException(status_code=404, detail="video file is missing")
    text = update.text if update.text.strip() else ""
    if await asyncio.to_thread(write_note, path.with_suffix(".note"), text):
        background.add_task(arr.rescan_for_note, path)


@api.post("/task/scan")
async def task_scan() -> Response:
    """Incremental library sweep: pick up new files, reprobe changed ones."""
    await scanner.enqueue(ScanRequest())
    return Response(status_code=202)


@api.post("/task/refresh")
async def task_refresh() -> Response:
    """Force-refresh mediainfo on every file. AR cache preserved."""
    await scanner.enqueue(ScanRequest(refresh=True))
    return Response(status_code=202)


@api.post("/task/refresh/{file_path:path}")
async def task_refresh_path(file_path: str) -> Response:
    await scanner.enqueue(ScanRequest(await lookup_path(file_path), refresh=True))
    return Response(status_code=202)


@api.post("/task/analyze")
async def task_analyze() -> Response:
    """Force-reprobe AR and mediainfo on every file. Slow."""
    await scanner.enqueue(ScanRequest(analyze=True))
    return Response(status_code=202)


@api.post("/task/analyze/{file_path:path}")
async def task_analyze_path(file_path: str) -> Response:
    await scanner.enqueue(ScanRequest(await lookup_path(file_path), analyze=True))
    return Response(status_code=202)
