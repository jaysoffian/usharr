"""FastAPI app: HTML pages + background scan loop."""

import asyncio
import logging
import os
import re
import stat
import subprocess
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from functools import cache
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from oxyde_admin import FastAPIAdmin
from starlette.exceptions import HTTPException as StarletteHTTPException

from usharr import (
    database,
    http,
    mediainfo,
    plex,
    plex_posters,
    queries,
    redirect,
    views,
)
from usharr import format as fmt
from usharr.api import api
from usharr.config import get_config
from usharr.scanner import VIDEO_EXTENSIONS, scanner


def configure_logging() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(
        logging.Formatter("%(asctime)s [%(name)s %(levelname)s] %(message)s"),
    )
    for name, level in (
        ("usharr", logging.DEBUG),
        ("uvicorn", logging.INFO),
        ("uvicorn.access", logging.INFO),
        ("uvicorn.error", logging.INFO),
    ):
        log = logging.getLogger(name)
        log.setLevel(level)
        log.handlers = [handler]
        log.propagate = False


configure_logging()
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    await database.connect()
    get_config()
    # USHARR_DB_RO: serve the DB read-only without spawning the reconcile
    # / probe loops. Used by `make dev` to test UI changes against a
    # copied prod DB without trashing it (scan deletes any rows
    # whose paths it can't find on disk).
    if os.environ.get("USHARR_DB_RO"):
        logger.info("usharr started in no-bg mode; db=%s", database.DB_PATH)
    else:
        scanner.start()
        logger.info("usharr started; library=%s", get_config().library)
    yield
    await scanner.stop()
    await http.close()
    await database.close()
    logger.info("usharr shutdown complete")


app = FastAPI(title="usharr", lifespan=lifespan)

# Oxyde admin panel
admin = FastAPIAdmin(title="usharr admin")
admin.register_all()
assert admin.app is not None
app.mount("/admin", admin.app)

here = Path(__file__).parent
app.mount("/static", StaticFiles(directory=here / "static"), name="static")
templates = Jinja2Templates(directory=here / "templates")
templates.env.filters["pathencode"] = lambda s: quote(s or "", safe="/")
# jinja2 leaves Environment.globals' value type inferred from its defaults, so
# assign our helpers through a widened reference.
jinja_globals: dict[str, Any] = templates.env.globals
jinja_globals["resolution_bucket"] = fmt.resolution_bucket


def static_url(filename: str) -> str:
    """Cache-busting URL for a /static asset. Appends the file's mtime
    so an edit invalidates browser caches without a hard reload."""
    p = here / "static" / filename
    try:
        v = int(p.stat().st_mtime)
    except OSError:
        return f"/static/{filename}"
    return f"/static/{filename}?v={v}"


jinja_globals["static_url"] = static_url

# Grid + detail view helpers (the template calls these on the data models,
# the same pattern as resolution_bucket above).
jinja_globals["grid_title"] = views.grid_title
jinja_globals["grid_year"] = views.grid_year
jinja_globals["grid_edition"] = views.grid_edition
jinja_globals["video_summary"] = views.video_summary
jinja_globals["audio_summary"] = views.audio_summary
jinja_globals["sub_chip"] = views.sub_chip
jinja_globals["aspect_error"] = views.aspect_error
jinja_globals["aspects"] = views.aspects
jinja_globals["plex_deeplink"] = fmt.plex_deeplink
jinja_globals["tautulli_deeplink"] = fmt.tautulli_deeplink
jinja_globals["bazarr_url"] = views.bazarr_url
jinja_globals["radarr_url"] = views.radarr_url
jinja_globals["sonarr_url"] = views.sonarr_url
jinja_globals["color"] = views.color
jinja_globals["timeline_rows"] = views.timeline_rows
jinja_globals["display_frame"] = views.display_frame
jinja_globals["audio_lang"] = views.audio_lang
jinja_globals["audio_title"] = views.audio_title
jinja_globals["audio_details"] = views.audio_details
jinja_globals["sub_lang"] = views.sub_lang
jinja_globals["is_http_url"] = fmt.is_http_url
jinja_globals["url_without_scheme"] = fmt.url_without_scheme
templates.env.filters["dash"] = views.dash


def slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return s or "library"


@dataclass(frozen=True, slots=True)
class Library:
    slug: str
    label: str
    paths: list[str]


@cache
def libraries() -> list[Library]:
    return [
        Library(slug=slug(name), label=name, paths=list(paths))
        for name, paths in get_config().library.items()
    ]


@cache
def libraries_by_slug() -> dict[str, Library]:
    return {lib.slug: lib for lib in libraries()}


def library_by_slug(slug: str) -> Library | None:
    return libraries_by_slug().get(slug)


@app.get("/health")
async def health() -> dict:
    return {"status": "ok"}


@app.get("/", response_class=RedirectResponse, include_in_schema=False)
async def index() -> RedirectResponse:
    libs = libraries()
    if not libs:
        raise HTTPException(status_code=500, detail="no library configured")
    return RedirectResponse(url=f"/library/{libs[0].slug}", status_code=302)


@app.get("/library/{slug}", response_class=HTMLResponse, include_in_schema=False)
async def library_page(request: Request, slug: str) -> HTMLResponse:
    lib = library_by_slug(slug)
    if lib is None:
        raise HTTPException(status_code=404, detail=f"no library {slug!r}")

    rows_data = await queries.library_rows(lib.paths, key=views.library_sort_key)
    grid = views.build_grid(rows_data)

    config = get_config()
    machine_id = await plex.get_machine_identifier()
    server_url = config.plex.url or await plex.get_server_url()

    return templates.TemplateResponse(
        request,
        "library.html",
        {
            "label": lib.label,
            "rows": grid.rows,
            "jump_letters": grid.jump_letters,
            "titles": grid.titles,
            "episodes": grid.episodes,
            "is_tv": grid.is_tv,
            "libraries": libraries(),
            "current_slug": slug,
            "server_url": server_url,
            "machine_id": machine_id,
            "config": config,
            "jump_letters_alphabet": views.JUMP_LETTERS,
            "available_letters": grid.available_letters,
        },
    )


SEASON_FOLDER = re.compile(r"season|specials|^s\d+$", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class DetailNav:
    prev_path: str | None
    next_path: str | None
    prev_season_path: str | None
    next_season_path: str | None
    prev_show_path: str | None
    next_show_path: str | None
    is_episode: bool
    season_number: int | None = None
    seasons: tuple[tuple[int, str], ...] = ()
    episodes: tuple[tuple[int | None, str | None, str], ...] = ()


# Ordered rows per library slug, as (scanner generation, rows). The ordering
# depends only on the library's files and their plex items, which nothing but a
# scan / sync pass changes, so the scanner's generation is the whole invalidation.
ordered_rows_cache: dict[str, tuple[int, list[queries.LibraryRow]]] = {}


async def ordered_library_rows(lib: Library) -> list[queries.LibraryRow]:
    """The library's rows in display order, reloaded once per scan pass."""
    cached = ordered_rows_cache.get(lib.slug)
    if cached is not None and cached[0] == scanner.generation:
        return cached[1]
    # Read before the query: a pass that ends mid-query leaves these rows stale.
    generation = scanner.generation
    rows = await queries.library_rows(lib.paths, key=views.library_sort_key)
    ordered_rows_cache[lib.slug] = (generation, rows)
    return rows


async def detail_nav(lib: Library | None, path: str) -> DetailNav:
    """Prev/Next navigation for the detail page: file-order siblings plus, for
    episodes, the prev/next season and show jump targets."""
    if lib is None:
        return DetailNav(None, None, None, None, None, None, False)
    # Use the same sort as the library page so Prev/Next feels
    # consistent. Hops over bonus features (extras).
    ordered = await ordered_library_rows(lib)
    paths = [r.path for r in ordered]
    try:
        i = paths.index(path)
    except ValueError:
        i = -1
    is_episode = 0 <= i < len(paths) and ordered[i].plex_season_number is not None
    return DetailNav(
        prev_path=paths[i - 1] if i > 0 else None,
        next_path=paths[i + 1] if 0 <= i < len(paths) - 1 else None,
        prev_season_path=views.find_prev_season_path(ordered, i)
        if is_episode
        else None,
        next_season_path=views.find_next_season_path(ordered, i)
        if is_episode
        else None,
        prev_show_path=views.find_prev_show_path(ordered, i) if is_episode else None,
        next_show_path=views.find_next_show_path(ordered, i) if is_episode else None,
        is_episode=is_episode,
        season_number=ordered[i].plex_season_number if is_episode else None,
        seasons=tuple(views.show_seasons(ordered, i)) if is_episode else (),
        episodes=tuple(views.season_episodes(ordered, i)) if is_episode else (),
    )


async def extra_paths(path: str) -> list[str]:
    """Bonus features: siblings of the main movie that live in an Extras/
    Interviews/Featurettes/... subfolder. None when ``path`` is itself an
    extra — no nested grouping."""
    if queries.is_extra(path):
        return []
    parent_prefix = str(Path(path).parent) + "/"
    return [p for p in await queries.paths_under(parent_prefix) if queries.is_extra(p)]


async def feature_path(extra_path: str) -> str | None:
    """The feature an extra belongs to, if its folder holds one."""
    parts = Path(extra_path).parts
    marker = next(
        i for i, part in enumerate(parts[:-1]) if part.lower() in queries.EXTRAS_DIRS
    )
    folder = str(Path(*parts[:marker])) + "/"
    return next(
        (p for p in await queries.paths_under(folder) if "/" not in p[len(folder) :]),
        None,
    )


def read_note(video_path: str) -> str | None:
    """Return empty text for a missing note, or None if it cannot be displayed."""
    path = Path(video_path).with_suffix(".note")
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            return None
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""
    except OSError, UnicodeError:
        return None
    return text if text.strip() else ""


def read_nfo(video_path: str) -> str | None:
    preview_limit = 1024 * 1024
    path = Path(video_path).with_suffix(".nfo-orig")
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            return None
        with path.open("rb") as f:
            data = f.read(preview_limit + 1)
    except OSError:
        return None
    truncated = len(data) > preview_limit
    if truncated:
        data = data[:-1]
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp437")
    return text + "\n[Preview truncated]" if truncated else text


async def can_edit_sidecars(video_path: str) -> bool:
    # USHARR_DB_RO: show the edit controls with no media tree to write to.
    if os.environ.get("USHARR_DB_RO"):
        return True
    directory = Path(video_path).parent
    # The trailing /. also requires the parent to resolve to a directory.
    return await asyncio.to_thread(os.access, f"{directory}/.", os.W_OK | os.X_OK)


async def gather_extras(path: str) -> list[dict]:
    """The rows of a feature's Extras table."""
    folder = Path(path).parent
    extras: list[dict] = []
    for extra in await extra_paths(path):
        mf = await queries.get(extra)
        if mf is None:
            continue
        mi = await queries.get_mediainfo(extra)
        extras.append(
            {
                "path": extra,
                "title": fmt.format_display_title(extra, None, None),
                "relative_path": str(Path(extra).relative_to(folder)),
                "size_bytes": mf.size_bytes,
                "duration": fmt.format_duration(mi.duration if mi else None),
                "resolution": fmt.resolution_bucket(mi.video_width, mi.video_height)
                if mi
                else None,
                "audio": fmt.format_audio(await queries.get_audio_tracks(extra)),
            },
        )
    return extras


def library_for(path: str) -> Library | None:
    return next(
        (
            lib
            for lib in libraries()
            if any(Path(path).is_relative_to(root) for root in lib.paths)
        ),
        None,
    )


@app.exception_handler(404)
async def not_found(request: Request, exc: StarletteHTTPException) -> Response:
    if request.url.path.startswith(
        ("/api/", "/static/")
    ) or "text/html" not in request.headers.get("accept", ""):
        return await http_exception_handler(request, exc)
    return missing_page(request)


def missing_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request, "missing.html", {"libraries": libraries()}, status_code=404
    )


async def load_or_recover[T](
    request: Request, path: str, load: Callable[[str], Awaitable[T | None]]
) -> T | Response:
    item = await load(path)
    if item is not None and await file_available(path):
        return item

    old = Path(path)
    lib = library_for(path)
    if not lib or ".." in old.parts:
        return missing_page(request)

    folder_link = path.endswith("/") or (
        old.suffix.lower() not in VIDEO_EXTENSIONS
        and not redirect.EPISODE.search(old.name)
    )
    if old in map(Path, lib.paths):
        return RedirectResponse(f"/library/{lib.slug}", 302)

    async def matches() -> list[queries.LibraryRow]:
        rows = await ordered_library_rows(lib)
        return await asyncio.to_thread(
            redirect.candidates,
            old,
            rows,
            lib.paths,
            folder_link=folder_link,
            verify_disk=bool(scanner.tasks),
        )

    rows = await matches()
    if not rows and scanner.tasks:
        await scanner.reconcile_once()
        item = await load(path)
        if item is not None and await file_available(path):
            return item
        rows = await matches()
    if len(rows) == 1:
        return RedirectResponse(f"{request.url.path}?path={quote(rows[0].path)}", 302)
    return templates.TemplateResponse(
        request,
        "missing.html",
        {
            "libraries": libraries(),
            "current_slug": lib.slug,
            "lib": lib,
            "old": old.name,
            "candidates": [
                {
                    "path": row.path,
                    "file_path": views.display_path(row.path, {lib.label: lib.paths}),
                    "title": fmt.format_display_title(
                        row.path, row.plex_title, row.plex_show_title
                    ),
                    "edition": views.grid_edition(row),
                    "year": views.grid_year(row),
                }
                for row in rows
            ],
            "route": request.url.path,
        },
        status_code=200 if rows else 404,
    )


async def file_available(path: str) -> bool:
    return not scanner.tasks or await asyncio.to_thread(Path(path).is_file)


@app.get("/item", response_class=HTMLResponse, include_in_schema=False)
async def item_detail(request: Request, path: str) -> Response:
    pm = await load_or_recover(request, path, queries.load_path_media)
    if isinstance(pm, Response):
        return pm
    lib = library_for(path)
    is_extra = queries.is_extra(path)
    feature = await feature_path(path) if is_extra else path
    nav = await detail_nav(lib, feature or path)

    mf = pm.mf
    mi = pm.mediainfo
    ar = pm.aspect_ratio
    audio_rows = pm.audio
    subtitle_rows = pm.subtitles
    sub_exts = fmt.subtitle_file_exts(path, subtitle_rows)
    plex_item = await queries.get_plex_item_by_local_path(path)
    movie = await queries.movie_for_local_path(feature or path)
    series = await queries.series_for_local_path(feature or path)
    aspect_set = ar.aspect_samples_parsed if ar else None
    extras = await gather_extras(path)
    config = get_config()
    machine_id = await plex.get_machine_identifier()
    server_url = config.plex.url or await plex.get_server_url()
    folder, slash, file_name = views.display_path(path, config.library).rpartition("/")
    last_folder = folder.rpartition("/")[2]
    season_folder = (
        last_folder
        if len(nav.seasons) > 1 and not is_extra and SEASON_FOLDER.search(last_folder)
        else ""
    )
    feature_item = (
        await queries.get_plex_item_by_local_path(feature)
        if is_extra and feature
        else plex_item
    )
    feature_link = feature if is_extra else None
    feature_folder = (
        "".join(views.display_path(feature_link, config.library).rpartition("/")[:2])
        if feature_link
        else ""
    )
    extras_menu = [
        {"path": extra, "title": fmt.format_display_title(extra, None, None)}
        for extra in (await extra_paths(feature) if feature else [])
    ]

    rating_key = feature_item.rating_key if feature_item else None
    return templates.TemplateResponse(
        request,
        "detail.html",
        {
            "mf": mf,
            "folder": folder + slash,
            "season_folder": season_folder,
            "file_name": file_name,
            "has_poster": feature_item is not None,
            "feature_path": feature_link,
            "feature_folder": feature_folder,
            "extras_menu": extras_menu,
            "can_edit_sidecars": await can_edit_sidecars(path),
            "note": await asyncio.to_thread(read_note, path),
            "nfo": await asyncio.to_thread(read_nfo, path),
            "mi": mi,
            "ar": ar,
            "audio": audio_rows,
            "subtitle": subtitle_rows,
            "sub_exts": sub_exts,
            "plex_item": plex_item,
            "aspect_set": aspect_set,
            "duration_str": fmt.format_duration(mi.duration if mi else None),
            "year": (plex_item.year if plex_item else None) or fmt.year_from_path(path),
            "edition": fmt.edition_from_path(path),
            "display_title": fmt.format_display_title(
                path,
                plex_item.title if plex_item else None,
                plex_item.show_title if plex_item else None,
            ),
            "plex_url": fmt.plex_deeplink(server_url, machine_id, rating_key),
            "tautulli_url": fmt.tautulli_deeplink(config.tautulli.url, rating_key),
            "bazarr_url": views.bazarr_url(movie, series, config),
            "radarr_url": views.radarr_url(movie, config.radarr.url),
            "sonarr_url": views.sonarr_url(series, config.sonarr.url),
            "extras": extras,
            "libraries": libraries(),
            "current_slug": lib.slug if lib else "",
            "library_label": lib.label if lib else "Library",
            **asdict(nav),
            "mi_badges": fmt.mediainfo_badges(mi, audio_rows),
        },
    )


@app.get("/item/poster", include_in_schema=False)
async def item_poster(path: str) -> Response:
    """The Plex poster of a movie, of an episode's show, or of an extra's feature."""
    feature = await feature_path(path) if queries.is_extra(path) else path
    plex_item = await queries.get_plex_item_by_local_path(feature) if feature else None
    if plex_item is None:
        raise HTTPException(404)
    try:
        server = await plex_posters.Server.connect()
        data = await server.thumbnail(
            plex_item.show_rating_key or plex_item.rating_key, 300, 450
        )
    except (plex.PlexError, httpx.HTTPError) as e:
        logger.warning("poster for %s: %s", path, e)
        raise HTTPException(404) from e
    return Response(
        data,
        media_type="image/jpeg",
        headers={"Cache-Control": "private, max-age=3600"},
    )


async def mediainfo_report(path: str) -> dict:
    sections = error = None
    try:
        sections = mediainfo.parse_text_report(await mediainfo.text_report(Path(path)))
    except subprocess.CalledProcessError as e:
        error = f"mediainfo exited with status {e.returncode}\n{e.stderr.decode(errors='replace')}"
    except subprocess.TimeoutExpired:
        error = f"mediainfo timed out after {mediainfo.MEDIAINFO_TIMEOUT} s"
    except OSError as e:
        error = str(e)
    return {"sections": sections, "error": error}


@app.get("/item/mediainfo", response_class=HTMLResponse, include_in_schema=False)
async def item_mediainfo(request: Request, path: str) -> Response:
    mf = await load_or_recover(request, path, queries.get)
    if isinstance(mf, Response):
        return mf
    report = await mediainfo_report(mf.path)
    plex_item = await queries.get_plex_item_by_local_path(mf.path)
    lib = library_for(mf.path)
    return templates.TemplateResponse(
        request,
        "mediainfo.html",
        {
            "mf": mf,
            "report": report,
            "display_title": fmt.format_display_title(
                mf.path,
                plex_item.title if plex_item else None,
                plex_item.show_title if plex_item else None,
            ),
            "libraries": libraries(),
            "current_slug": lib.slug if lib else "",
        },
    )


app.include_router(api)
