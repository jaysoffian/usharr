"""Pure format helpers for UI rendering — video/audio/sub summary strings + ARs."""

import os
import re
from collections.abc import Sequence
from pathlib import Path
from urllib.parse import urlsplit

from usharr import models
from usharr.langs import to_english_name

# Subtitle view code treats internal + external tracks uniformly.
SubtitleTrack = models.SubtitleTrackInternal | models.SubtitleTrackExternal

YEAR_RE = re.compile(r"\((\d{4})\)")
EDITION_RE = re.compile(r"\{edition-([^}]+)\}")


def year_from_path(path: str) -> int | None:
    """Parse `(YYYY)` from filename or folder; return the first plausible year."""
    for m in YEAR_RE.finditer(path):
        y = int(m.group(1))
        if 1900 <= y <= 2099:
            return y
    return None


def edition_from_path(path: str) -> str | None:
    """Parse `{edition-NAME}` (Plex/Jellyfin convention) from the path."""
    m = EDITION_RE.search(path)
    return m.group(1).strip() if m else None


def format_video(
    video_width: int | None,
    video_height: int | None,
    video_hdr: str | None,
) -> str:
    """e.g. '4K DV(7)/HDR10' or '1080p SDR'.

    Codec and profile live on the detail page. When we have a resolution
    bucket, always label the HDR state so SDR files show 'SDR'
    explicitly rather than an unlabelled gap.
    """
    parts: list[str] = []
    bucket = resolution_bucket(video_width, video_height)
    if bucket:
        parts.append(bucket)
    if video_hdr:
        parts.append(video_hdr)
    elif bucket:
        parts.append("SDR")
    return " ".join(parts)


# (width_cap, height_cap, label) — ordered; first match wins. Caps get a
# 1% tolerance via blur so encoders that shave a few rows (e.g. 1916x1076
# WEB-DL) still land in the right bucket. Order matters: PAL 776x592 must
# be checked before 960x544, etc. Ported from tinyMediaManager's
# MediaFileHelper.getVideoFormat (itself an XBMC/Kodi port), with PAL
# buckets labeled 576p to match Radarr.
RESOLUTION_LADDER: tuple[tuple[int, int, str], ...] = (
    (128, 96, "SD"),
    (160, 120, "SD"),
    (176, 144, "SD"),
    (256, 144, "SD"),
    (320, 240, "SD"),
    (352, 240, "SD"),
    (426, 240, "SD"),
    (480, 272, "SD"),
    (480, 360, "SD"),
    (640, 360, "SD"),
    (640, 480, "480p"),
    (720, 480, "480p"),
    (800, 480, "480p"),
    (853, 480, "480p"),
    (776, 592, "576p"),  # 720x576 PAL (handbrake up to 776x592)
    (960, 544, "480p"),  # PSVita 540p
    (912, 384, "480p"),  # cropped 540p
    (1024, 576, "576p"),
    (1332, 720, "720p"),  # 1.85:1 upper bound
    (1998, 1080, "1080p"),  # 1.85:1 upper bound
    (2664, 1440, "1440p"),  # 1.85:1 upper bound
    (3840, 2160, "4K"),
    (3840, 1600, "4K"),  # 4K ultra-wide
    (4096, 2160, "4K"),  # DCI 4K
    (4096, 1716, "4K"),  # DCI 4K CinemaScope
    (3996, 2160, "4K"),  # DCI 4K flat
)


def blur(value: int) -> int:
    return value + value // 100


def resolution_bucket(w: int | None, h: int | None) -> str | None:
    if not h or not w:
        return None
    for w_cap, h_cap, label in RESOLUTION_LADDER:
        if w <= blur(w_cap) and h <= blur(h_cap):
            return label
    return "8K"


def lang_name(code: str | None) -> str:
    """English display name for a language code; empty when missing."""
    if not code:
        return ""
    return to_english_name(code)


def subtitle_file_exts(media_path: str, subs: list[SubtitleTrack]) -> list[str]:
    """Per-track filename suffix after the longest base shared by the
    media file and any external subtitle files.

    For an internal track the row's file is the media file itself, so
    the suffix reduces to the container ext (e.g. ``.mkv``). External
    subs typically show the varying part (``.en.srt``). If the paths
    don't share a useful base, the suffix falls back to the basename.
    """
    paths = [media_path]
    paths.extend(sp for t in subs if (sp := getattr(t, "subtitle_path", None)))
    cp = os.path.commonprefix(paths)  # noqa: RUF071 -- character-wise on purpose
    dot = cp.rfind(".")
    if dot != -1:
        base = cp[:dot]
    else:
        slash = cp.rfind("/")
        base = cp[: slash + 1] if slash != -1 else ""
    out: list[str] = []
    for t in subs:
        p = getattr(t, "subtitle_path", None) or media_path
        out.append(p[len(base) :] if base and p.startswith(base) else p)
    return out


def mediainfo_badges(
    mi: models.Mediainfo | None,
    audio_tracks: list[models.AudioTrack],
) -> list[dict]:
    """Pick brand-mark badges (DV / HDR10+ / Atmos / DD+ / ...) for the nav.

    HDR badges are driven by the ``video_hdr`` token list. Audio badges
    look at the primary track: immersive formats (Atmos, DTS:X) render
    next to the base codec (DD+, TrueHD, DTS-HD MA, ...). Basic lossy
    codecs (AAC, MP3, Opus) and uncompressed (PCM, FLAC) don't get a
    badge — the kv tables already cover them.

    Returns ``[{"src": "/static/mediainfo/...svg", "alt": "..."}]``.
    Returns ``[]`` when no mediainfo row exists yet (file is a stub).
    """
    badges: list[dict] = []
    if mi is None:
        return badges
    if resolution_bucket(mi.video_width, mi.video_height) == "4K":
        badges.append(badge("video/4k.svg", "4K"))
    hdr = (mi.video_hdr or "").upper()
    if "DV" in hdr:
        badges.append(badge("video/dolby_vision.svg", "Dolby Vision"))
    if "HDR10+" in hdr:
        badges.append(badge("video/hdr10+.svg", "HDR10+"))
    elif "HDR10" in hdr:
        badges.append(badge("video/hdr10.svg", "HDR10"))

    primary = pick_primary_audio(audio_tracks)
    if primary:
        codec = (primary.codec or "").upper()
        # Base codec first (DD+ / TrueHD / DTS-HD MA / ...), then the
        # immersive-format badge to its right — reads as "the underlying
        # codec, plus the object layer on top".
        base = audio_base_badge(codec)
        if base:
            badges.append(base)
        if "ATMOS" in codec:
            badges.append(badge("audio/codec/atmos.svg", "Dolby Atmos"))
        if "DTS:X" in codec:
            badges.append(badge("audio/codec/dts-x.svg", "DTS:X"))
    return badges


def badge(rel: str, alt: str) -> dict:
    return {"src": f"/static/mediainfo/{rel}", "alt": alt}


def audio_base_badge(codec: str) -> dict | None:
    # codec is the upper-cased output of norm_audio_codec (mediainfo.py);
    # the tokens matched below must stay in sync with that vocabulary.
    if "EAC3" in codec:
        return badge("audio/codec/eac3.svg", "Dolby Digital Plus")
    if codec.startswith("TRUEHD"):
        return badge("audio/codec/truehd.svg", "Dolby TrueHD")
    if codec == "AC3":
        return badge("audio/codec/ac3.svg", "Dolby Digital")
    if "DTS-HD MA" in codec:
        return badge("audio/codec/dtshd-ma.svg", "DTS-HD MA")
    if "DTS-HD HRA" in codec:
        return badge("audio/codec/dtshd-hra.svg", "DTS-HD HRA")
    if "DTS-ES" in codec:
        return badge("audio/codec/dts-es.svg", "DTS-ES")
    # DTS:X already rendered above; plain DTS gets its own badge
    if codec.startswith("DTS") and "DTS:X" not in codec:
        return badge("audio/codec/dts.svg", "DTS")
    if codec == "AAC":
        return badge("audio/codec/aac.svg", "AAC")
    if codec == "FLAC":
        return badge("audio/codec/flac.svg", "FLAC")
    if codec == "PCM":
        return badge("audio/codec/pcm.svg", "PCM")
    if codec == "MP3":
        return badge("audio/codec/mp3.svg", "MP3")
    if codec == "OPUS":
        return badge("audio/codec/opus.svg", "Opus")
    return None


def format_audio_details(t: models.AudioTrack) -> str:
    """Compact per-track technical line: codec / layout / rate / bitrate / depth.

    Compression mode is intentionally omitted — it's redundant with the
    codec (TrueHD/DTS-HD MA/FLAC are lossless by definition, etc.).
    """
    parts: list[str] = []
    if t.codec:
        codec = t.codec
        if "Atmos" in codec and t.dynamic_objects is not None:
            codec += f" ({t.dynamic_objects})"
        parts.append(codec)
    if t.layout:
        parts.append(t.layout)
    if t.sample_rate:
        parts.append(f"{t.sample_rate // 1000} kHz")
    if t.bit_rate:
        parts.append(f"{t.bit_rate // 1000} kbps")
    if t.bit_depth:
        parts.append(f"{t.bit_depth}-bit")
    return " / ".join(parts)


def format_audio(audio_tracks: list[models.AudioTrack]) -> str:
    """Primary track summary, e.g. 'English (EAC3 5.1)' or just '(EAC3 5.1)'."""
    primary = pick_primary_audio(audio_tracks)
    if primary is None:
        return ""
    codec = primary.codec or "?"
    layout = primary.layout
    inner = f"{codec} {layout}" if layout else codec
    lang_code = primary.language
    if lang_code:
        return f"{to_english_name(lang_code)} ({inner})"
    return f"({inner})"


def pick_primary_audio(tracks: list[models.AudioTrack]) -> models.AudioTrack | None:
    if not tracks:
        return None
    for t in tracks:
        if t.is_default:
            return t
    return tracks[0]


TEXT_SUB_FORMATS = frozenset({"SRT", "ASS", "SSA", "WEBVTT", "TX3G", "TELETEXT"})
RASTER_SUB_FORMATS = frozenset({"PGS", "VOBSUB", "DVB"})
# Within a tier, prefer the common/readable format so the chip label
# matches what the user expects to see.
SUB_FORMAT_PREF = {
    "SRT": 0,
    "WEBVTT": 1,
    "ASS": 2,
    "SSA": 3,
    "TX3G": 4,
    "TELETEXT": 5,
    "PGS": 0,
    "VOBSUB": 1,
    "DVB": 2,
}


def format_sub_chip(subtitle_tracks: Sequence[SubtitleTrack]) -> dict | None:
    """The single best English-sub chip, or None if no English subs.

    Tier priority: text-based non-SDH > text-based SDH > raster
    non-SDH > raster SDH. Within a tier, SRT wins among text formats
    and PGS among raster; anything else falls back alphabetically.
    Shape: ``{"fmt": "SRT", "sdh": False}``.
    """

    def tier(t: SubtitleTrack) -> int:
        fmt = (t.codec or "").upper()
        if fmt in TEXT_SUB_FORMATS:
            return 1 if t.is_sdh else 0
        if fmt in RASTER_SUB_FORMATS:
            return 3 if t.is_sdh else 2
        return 4

    def within_tier(t: SubtitleTrack) -> tuple[int, str]:
        fmt = (t.codec or "").upper()
        return SUB_FORMAT_PREF.get(fmt, 99), fmt

    english = [t for t in subtitle_tracks if t.language == "eng" and t.codec]
    if not english:
        return None
    english.sort(key=lambda t: (tier(t), within_tier(t)))
    best = english[0]
    return {"fmt": best.codec, "sdh": best.is_sdh}


def format_aspects(aspect_set: list[dict] | None, primary: float | None) -> list[dict]:
    """Return [{ratio, is_primary}] sorted widest→narrowest."""
    if not aspect_set:
        if primary is None:
            return []
        return [{"ratio": primary, "is_primary": True}]
    out: list[dict] = []
    seen: set[float] = set()
    for entry in aspect_set:
        ar = entry.get("aspect")
        if ar is None or ar in seen:
            continue
        seen.add(ar)
        out.append({"ratio": ar, "is_primary": ar == primary})
    out.sort(key=lambda e: -e["ratio"])
    return out


def format_aspects_for_row(
    aspect_set: list[dict] | None,
    primary: float | None,
    max_items: int = 3,
) -> tuple[list[dict], bool]:
    """For library rows: keep widest + primary (deduped) + '…' when >max_items.

    Detail page still shows every AR in full via the ars-table.
    """
    full = format_aspects(aspect_set, primary)
    if len(full) <= max_items:
        return full, False
    widest = full[0]
    primary_entry = next((e for e in full if e["is_primary"]), None)
    items = [widest]
    if primary_entry is not None and primary_entry["ratio"] != widest["ratio"]:
        items.append(primary_entry)
    return items, True


def format_ratio(r: float) -> str:
    """'2.39' / '1.78'."""
    return f"{r:.2f}"


def format_color(color_pct: float | None) -> str:
    """Render aspect_ratio color_pct as a Video-table value, paired with
    the "Color" row label. The parenthetical pct always refers to the
    dominant class. 5/95 buffer at the extremes absorbs detector noise.
      * color_pct <= 5%  → "Monochrome"
      * color_pct < 50%  → "Monochrome (Y%) w/color scenes"   (Y = mono pct)
      * color_pct < 95%  → "Color (X%) w/monochrome scenes"   (X = color pct)
      * color_pct >= 95% → "Color"
    """
    if color_pct is None:
        return "—"
    if color_pct <= 0.05:
        return "Monochrome"
    if color_pct >= 0.95:
        return "Color"
    if color_pct >= 0.5:
        return f"Color ({int(color_pct * 100)}%) w/monochrome scenes"
    return f"Monochrome ({int((1 - color_pct) * 100)}%) w/color scenes"


def format_duration(seconds: float | None) -> str:
    if seconds is None or seconds <= 0:
        return ""
    total = round(seconds)
    h = total // 3600
    m = (total % 3600) // 60
    s = total % 60
    if h:
        return f"{h}h {m:02d}m"
    return f"{m}m {s:02d}s"


def format_timestamp(seconds: int) -> str:
    """A position in the file: 'h:mm:ss', or 'm:ss' under an hour."""
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def format_season_episode(season: int | None, episode: int | None) -> str:
    if season is None and episode is None:
        return ""
    s = f"S{season:02d}" if season is not None else ""
    e = f"E{episode:02d}" if episode is not None else ""
    return f"{s}{e}"


SORT_ARTICLES = ("the ", "a ", "an ")

DIGIT_RUN_RE = re.compile(r"(\d+)")


def sort_normalize(s: str) -> str:
    """Casefold and strip a leading English article for library sorting."""
    t = s.strip().casefold()
    for prefix in SORT_ARTICLES:
        if t.startswith(prefix):
            return t[len(prefix) :]
    return t


def natural_sort_key(s: str) -> tuple:
    """Sort key whose digit runs compare numerically, after sort_normalize."""
    return tuple(
        (0, int(p)) if p.isdigit() else (1, p)
        for p in DIGIT_RUN_RE.split(sort_normalize(s))
        if p
    )


def format_display_title(
    media_file_path: str,
    plex_title: str | None,
    show_title: str | None,
) -> str:
    """Prefer Plex title (with show prefix for episodes); fall back to filename.

    Filename fallback strips `(YYYY)` and `{edition-...}` tags so those
    don't appear inline alongside the title — year and edition are
    rendered separately (year in its own column, edition as a badge).
    """
    if plex_title:
        if show_title:
            return f"{show_title} — {plex_title}"
        return plex_title
    stem = Path(media_file_path).stem
    stem = EDITION_RE.sub("", stem)
    stem = YEAR_RE.sub("", stem)
    return " ".join(stem.split()).strip(" -_.")


def is_http_url(text: str) -> bool:
    """True when the whole of ``text`` is an http(s) URL with a host."""
    if " " in text or not text.isprintable():
        return False
    try:
        parts = urlsplit(text)
    except ValueError:
        return False
    return parts.scheme.lower() in ("http", "https") and bool(parts.netloc)


def url_without_scheme(url: str) -> str:
    return url.partition("://")[2]


def plex_deeplink(
    server_url: str | None,
    machine_id: str | None,
    rating_key: str | None,
) -> str | None:
    """Deep-link into Plex web. Prefers the local server URL so the user's
    existing cookies carry over; app.plex.tv always forces a fresh login.
    """
    if not machine_id or not rating_key:
        return None
    if server_url:
        base = server_url.rstrip("/")
        return (
            f"{base}/web/index.html#!/server/{machine_id}"
            f"/details?key=%2Flibrary%2Fmetadata%2F{rating_key}"
        )
    return (
        f"https://app.plex.tv/desktop#!/server/{machine_id}"
        f"/details?key=%2Flibrary%2Fmetadata%2F{rating_key}"
    )


def tautulli_deeplink(base_url: str | None, rating_key: str | None) -> str | None:
    if not base_url or not rating_key:
        return None
    return f"{base_url.rstrip('/')}/info?rating_key={rating_key}"


def bazarr_movie_deeplink(base_url: str | None, radarr_id: int | None) -> str | None:
    if not base_url or radarr_id is None:
        return None
    return f"{base_url.rstrip('/')}/movies/{radarr_id}"


def bazarr_series_deeplink(base_url: str | None, sonarr_id: int | None) -> str | None:
    if not base_url or sonarr_id is None:
        return None
    return f"{base_url.rstrip('/')}/episodes/{sonarr_id}"


def radarr_deeplink(base_url: str | None, tmdb_id: int | None) -> str | None:
    if not base_url or tmdb_id is None:
        return None
    return f"{base_url.rstrip('/')}/movie/{tmdb_id}"


def sonarr_deeplink(base_url: str | None, title_slug: str | None) -> str | None:
    if not base_url or not title_slug:
        return None
    return f"{base_url.rstrip('/')}/series/{title_slug}"
