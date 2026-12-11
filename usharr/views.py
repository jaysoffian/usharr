"""View helpers for the library grid and detail templates, plus the library
ordering / navigation helpers. Pure view logic — no DB access and no request
handling (those live in usharr.queries / usharr.app).

The grid renders directly from the data models: ``LibraryRow`` file rows plus
the show/season header rows ``group_tv_rows`` inserts. The template branches on
``kind`` and calls these helpers (registered as Jinja globals) for the computed
display columns.
"""

from dataclasses import dataclass
from pathlib import Path

from usharr import aspect_ratio, models, queries
from usharr import format as fmt
from usharr.audio_title import clean_audio_title
from usharr.config import Config

JUMP_LETTERS: tuple[str, ...] = ("#", *(chr(c) for c in range(ord("A"), ord("Z") + 1)))


@dataclass
class ShowHeader:
    """A show banner spanning its seasons; counts filled after the episodes."""

    display_title: str
    show_title: str
    plex_year: int | None
    show_rating_key: str | None = None
    series: models.Series | None = None
    season_count: int = 0
    episode_count: int = 0
    size_bytes: int = 0
    kind: str = "show"


@dataclass
class SeasonHeader:
    display_title: str
    show_title: str
    season_number: int
    episode_count: int = 0
    size_bytes: int = 0
    kind: str = "season"


GridRow = queries.LibraryRow | ShowHeader | SeasonHeader


# --- grid column helpers ---------------------------------------------------


def grid_title(r: queries.LibraryRow) -> str:
    """Episodes are shown grouped, so prefix the number and drop the show name
    (the season header carries it); movies/standalone use the full title."""
    if r.plex_season_number is not None:
        ep = r.plex_title or fmt.format_display_title(r.path, None, None)
        return f"{r.plex_episode_number}. {ep}"
    return fmt.format_display_title(r.path, r.plex_title, r.plex_show_title)


def grid_year(r: queries.LibraryRow) -> int | None:
    return (r.plex.year if r.plex else None) or fmt.year_from_path(r.path)


def grid_edition(r: queries.LibraryRow) -> str | None:
    return fmt.edition_from_path(r.path)


def video_summary(r: queries.LibraryRow) -> str:
    mi = r.mediainfo
    return fmt.format_video(
        mi.video_width if mi else None,
        mi.video_height if mi else None,
        mi.video_hdr if mi else None,
    )


def audio_summary(r: queries.LibraryRow) -> str:
    return fmt.format_audio(r.audio)


def sub_chip(r: queries.LibraryRow) -> dict | None:
    return fmt.format_sub_chip(r.subtitles)


def aspect_error(ar: models.AspectRatio | None) -> str | None:
    if not ar or not ar.error:
        return None
    if ar.error.startswith("duration too short"):
        return "Clip too short to measure aspect ratio."
    return ar.error


def aspects(r: queries.LibraryRow) -> tuple[list[dict], bool]:
    ar = r.aspect_ratio
    aspect_set = ar.aspect_samples_parsed if ar else None
    return fmt.format_aspects_for_row(aspect_set, ar.aspect_primary if ar else None)


# --- grid link helpers (take the request context the page resolves) --------


def bazarr_url(
    movie: models.Movie | None, series: models.Series | None, config: Config
) -> str | None:
    """Bazarr deep-link off the Radarr movie id when present, else the Sonarr
    series id — gated by config."""
    bazarr = config.bazarr
    if not bazarr.url:
        return None
    if bazarr.link_movies and movie is not None:
        return fmt.bazarr_movie_deeplink(bazarr.url, movie.id)
    if bazarr.link_series and series is not None:
        return fmt.bazarr_series_deeplink(bazarr.url, series.id)
    return None


def radarr_url(movie: models.Movie | None, base: str | None) -> str | None:
    return fmt.radarr_deeplink(base, movie.tmdb_id if movie else None)


def sonarr_url(series: models.Series | None, base: str | None) -> str | None:
    return fmt.sonarr_deeplink(base, series.title_slug if series else None)


# --- TV grouping -----------------------------------------------------------


def group_tv_rows(episode_rows: list[queries.LibraryRow]) -> list[GridRow]:
    """Insert show + season header rows into a sorted episode list.

    Input rows are already ordered by show title → season → episode
    (see ``library_sort_key``). A show header is emitted when the show changes;
    a season header when the season changes within the show. Non-episode rows
    (mixed-in movies) pass through untouched.
    """
    out: list[GridRow] = []
    show_header: ShowHeader | None = None
    season_header: SeasonHeader | None = None
    for r in episode_rows:
        show = r.plex_show_title
        season = r.plex_season_number
        if not show or season is None:
            out.append(r)
            continue
        if show_header is None or show != show_header.show_title:
            show_header = ShowHeader(
                display_title=show, show_title=show, plex_year=grid_year(r)
            )
            out.append(show_header)
            season_header = None
        if season_header is None or season != season_header.season_number:
            season_header = SeasonHeader(
                display_title="Specials" if season == 0 else f"Season {season}",
                show_title=show,
                season_number=season,
            )
            out.append(season_header)
            show_header.season_count += 1
        if not show_header.show_rating_key and r.plex:
            show_header.show_rating_key = r.plex.show_rating_key
        if show_header.series is None and r.series and r.series.title_slug:
            show_header.series = r.series
        show_header.episode_count += 1
        show_header.size_bytes += r.video.size_bytes
        season_header.episode_count += 1
        season_header.size_bytes += r.video.size_bytes
        out.append(r)
    return out


# --- grid assembly ---------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Grid:
    rows: list[GridRow]
    jump_letters: list[str | None]
    titles: int
    episodes: int | None
    is_tv: bool
    available_letters: set[str]


def build_grid(rows_data: list[queries.LibraryRow]) -> Grid:
    """Turn fetched library rows into everything the grid template needs:
    the (optionally TV-grouped) rows, title/episode counts, and the jump rail."""
    is_tv = any(r.kind == "episode" for r in rows_data)
    # TV libraries: roll episodes up under show + season header rows.
    # Avoids a 1700-row wall for shows with many seasons. Grouping is
    # purely visual — no click-to-expand, no nesting — so Cmd-F still
    # works and the rail still jumps by show-title letter.
    rows: list[GridRow] = group_tv_rows(rows_data) if is_tv else list(rows_data)
    if is_tv:
        titles = sum(1 for r in rows if r.kind == "show")
        episodes: int | None = sum(1 for r in rows if r.kind == "episode")
    else:
        titles = sum(1 for r in rows if r.kind == "movie")
        episodes = None

    # Letter-jump rail: anchor on show headers (TV) / movie rows (films);
    # skip season + episode rows so the alphabet tracks shows, not
    # whatever happens to be the first-letter of an episode title. The
    # parallel jump_letters list carries the per-row anchor letter (or None).
    jump_letters: list[str | None] = []
    last_letter: str | None = None
    available: set[str] = set()
    for r in rows:
        if isinstance(r, ShowHeader):
            title = r.display_title
        elif isinstance(r, queries.LibraryRow) and r.kind == "movie":
            title = grid_title(r)
        else:
            jump_letters.append(None)
            continue
        letter = jump_letter(title)
        available.add(letter)
        jump_letters.append(letter if letter != last_letter else None)
        last_letter = letter

    return Grid(
        rows=rows,
        jump_letters=jump_letters,
        titles=titles,
        episodes=episodes,
        is_tv=is_tv,
        available_letters=available,
    )


# --- library ordering + jump rail -----------------------------------------


def library_sort_key(r: queries.LibraryRow) -> tuple:
    """Library sort: show/title normalized + article-stripped, then S/E.

    Episodes group by show (via plex_show_title) and sort by season then
    episode within, specials after the numbered seasons. Movies and
    standalone titles sort by title.
    """
    primary = (
        r.plex_show_title
        or r.plex_title
        or fmt.format_display_title(r.path, None, None)
    )
    return (
        fmt.natural_sort_key(primary),
        r.plex_season_number == 0,
        r.plex_season_number or 0,
        r.plex_episode_number or 0,
        r.path,
    )


def jump_letter(display_title: str) -> str:
    norm = fmt.sort_normalize(display_title)
    if not norm:
        return "#"
    c = norm[0]
    return c.upper() if c.isalpha() else "#"


# --- detail-page prev/next navigation -------------------------------------


def season_key(row: queries.LibraryRow) -> tuple[str | None, int | None]:
    return row.plex_show_title, row.plex_season_number


def find_prev_season_path(ordered: list[queries.LibraryRow], i: int) -> str | None:
    """First episode of the season before this one, in the previous show
    when this is a show's first season."""
    current = season_key(ordered[i])
    if None in current:
        return None
    j = i - 1
    while j >= 0 and season_key(ordered[j]) == current:
        j -= 1
    if j < 0:
        return None
    previous = season_key(ordered[j])
    while j > 0 and season_key(ordered[j - 1]) == previous:
        j -= 1
    return ordered[j].path


def find_next_season_path(ordered: list[queries.LibraryRow], i: int) -> str | None:
    """First episode of the season after this one, in the next show when
    this is a show's last season."""
    current = season_key(ordered[i])
    if None in current:
        return None
    j = i + 1
    while j < len(ordered) and season_key(ordered[j]) == current:
        j += 1
    if j >= len(ordered):
        return None
    return ordered[j].path


def show_seasons(ordered: list[queries.LibraryRow], i: int) -> list[tuple[int, str]]:
    """Each season of this episode's show with the path of its first episode."""
    show = ordered[i].plex_show_title
    start = i
    while start > 0 and ordered[start - 1].plex_show_title == show:
        start -= 1
    seasons: dict[int, str] = {}
    for row in ordered[start:]:
        if row.plex_show_title != show:
            break
        if row.plex_season_number is not None:
            seasons.setdefault(row.plex_season_number, row.path)
    return list(seasons.items())


def season_episodes(
    ordered: list[queries.LibraryRow], i: int
) -> list[tuple[int | None, str | None, str]]:
    """The number, title and path of each episode in this episode's season."""
    current = season_key(ordered[i])
    start = i
    while start > 0 and season_key(ordered[start - 1]) == current:
        start -= 1
    end = i
    while end < len(ordered) and season_key(ordered[end]) == current:
        end += 1
    return [
        (row.plex_episode_number, row.plex_title, row.path)
        for row in ordered[start:end]
    ]


def find_prev_show_path(ordered: list[queries.LibraryRow], i: int) -> str | None:
    """First episode of the previous show in the library."""
    cur_show = ordered[i].plex_show_title
    if cur_show is None:
        return None
    j = i - 1
    while j >= 0 and ordered[j].plex_show_title == cur_show:
        j -= 1
    if j < 0:
        return None
    prev_show = ordered[j].plex_show_title
    while j > 0 and ordered[j - 1].plex_show_title == prev_show:
        j -= 1
    return ordered[j].path


def find_next_show_path(ordered: list[queries.LibraryRow], i: int) -> str | None:
    """First episode of the next show in the library."""
    cur_show = ordered[i].plex_show_title
    if cur_show is None:
        return None
    j = i + 1
    while j < len(ordered) and ordered[j].plex_show_title == cur_show:
        j += 1
    if j >= len(ordered):
        return None
    return ordered[j].path


# --- detail-page helpers --------------------------------------------------


def dash(v: object) -> object:
    return v if v not in (None, "") else "—"


def display_path(path: str, library: dict[str, list[str]]) -> str:
    """``path`` as the detail page shows it, relative to its library root."""
    holding = [
        (Path(root), len(roots) > 1)
        for roots in library.values()
        for root in roots
        if Path(path).is_relative_to(root)
    ]
    if not holding:
        return path
    root_path, named = max(holding, key=lambda held: len(held[0].parts))
    relative = Path(path).relative_to(root_path)
    return str(root_path.name / relative if named else relative)


def color(ar: models.AspectRatio | None) -> str:
    return fmt.format_color(ar.color_pct if ar else None)


@dataclass(frozen=True, slots=True)
class TimelineRow:
    start: str
    end: str
    duration: str
    aspect: str
    measured: float
    width: int
    height: int
    inset: bool
    rejected: bool


# The crop icons draw every crop inside the 16:9 signal a player outputs.
ICON_WIDTH = 1920
ICON_HEIGHT = 1080


@dataclass(frozen=True, slots=True)
class DisplayFrame:
    sar: float
    # Scale from file pixels to the icon: the display frame (width * SAR by
    # height) fitted inside the 16:9 box the way a player fits it.
    scale: float

    def crop_rect(self, crop_width: int, crop_height: int) -> tuple[int, int, int, int]:
        """x, y, width, height of a crop centred in the icon, in icon units."""
        w = round(crop_width * self.sar * self.scale)
        h = round(crop_height * self.scale)
        return (ICON_WIDTH - w) // 2, (ICON_HEIGHT - h) // 2, w, h


def display_frame(ar: models.AspectRatio | None) -> DisplayFrame | None:
    """The file's display frame from the stored timeline, for the crop icons;
    None for a row without a timeline."""
    data = ar.timeline_parsed if ar else None
    if not data:
        return None
    sar = data["sar"]
    scale = min(ICON_WIDTH / (data["width"] * sar), ICON_HEIGHT / data["height"])
    return DisplayFrame(sar=sar, scale=scale)


def timeline_rows(ar: models.AspectRatio | None) -> list[TimelineRow]:
    """The stored sample timeline rebuilt into segments for the detail page,
    or nothing for a single-segment file or a row without a timeline."""
    data = ar.timeline_parsed if ar else None
    if not data:
        return []
    segments = aspect_ratio.stored_segments(data)
    if len(segments) < 2:
        return []
    return [
        TimelineRow(
            start=fmt.format_timestamp(seg.start_sec),
            end=fmt.format_timestamp(seg.end_sec),
            duration=fmt.format_timestamp(seg.duration_sec),
            aspect=fmt.format_ratio(seg.aspect),
            measured=seg.measured,
            width=seg.width,
            height=seg.height,
            inset=seg.inset,
            rejected=seg.rejected,
        )
        for seg in segments
    ]


def audio_lang(t: models.AudioTrack) -> str:
    return fmt.lang_name(t.language)


def audio_title(t: models.AudioTrack) -> str:
    return clean_audio_title(t.title, t.language)


def audio_details(t: models.AudioTrack) -> str:
    return fmt.format_audio_details(t)


def sub_lang(t: fmt.SubtitleTrack) -> str:
    return fmt.lang_name(t.language)
