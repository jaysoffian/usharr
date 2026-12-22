"""Detail and MediaInfo pages: extras and their features."""

import asyncio
import json
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from usharr import app as web
from usharr import database, mediainfo, queries
from usharr.config import Config
from usharr.models import VideoFile

ROOT = "/media/Movies"
ALPHA = f"{ROOT}/Alpha (2001)/Alpha (2001).mkv"
BRAVO = f"{ROOT}/Bravo (2002)/Bravo (2002).mkv"
BRAVO_CUT = f"{ROOT}/Bravo (2002)/Bravo (2002) {{edition-Cut}}.mkv"
BRAVO_MAKING = f"{ROOT}/Bravo (2002)/Extras/Making Of.mkv"
BRAVO_NESTED = f"{ROOT}/Bravo (2002)/Extras/Trailers/Teaser.mkv"
BRAVO_OTHER = f"{ROOT}/Bravo (2002)/Other/Gallery.mkv"
CHARLIE = f"{ROOT}/Charlie (2003)/Charlie (2003).mkv"
ORPHAN = f"{ROOT}/Delta (2004)/Trailers/Trailer.mkv"
LIBRARY = web.Library("movies", "Movies", [ROOT])


def with_files[T](
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    body: Callable[[], Awaitable[T]],
) -> T:
    """Run ``body`` against a database holding the fixture library."""
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "usharr.db")
    config = Config(library={"Movies": [ROOT]})
    monkeypatch.setattr(web, "get_config", lambda: config)
    monkeypatch.setattr(web, "ordered_rows_cache", {})
    web.libraries.cache_clear()

    async def run() -> T:
        await database.connect()
        try:
            for path in (
                ALPHA,
                BRAVO,
                BRAVO_CUT,
                BRAVO_MAKING,
                BRAVO_NESTED,
                BRAVO_OTHER,
                CHARLIE,
                ORPHAN,
            ):
                await VideoFile.objects.create(path=path, size_bytes=1, mtime_ns=1)
            return await body()
        finally:
            await database.close()

    try:
        return asyncio.run(run())
    finally:
        web.libraries.cache_clear()


@pytest.mark.parametrize(
    ("fields", "rate", "label"),
    [
        (
            {"FrameRate_Mode": "VFR", "FrameRate_Original": "23.976"},
            23.976,
            "23.976 fps (VFR)",
        ),
        (
            {"FrameRate_Mode": "VFR", "FrameRate": "25", "FrameRate_Original": "24"},
            25,
            "25.0 fps (VFR)",
        ),
        ({"FrameRate_Mode": "CFR", "FrameRate": "24"}, 24, "24.0 fps"),
        ({"FrameRate_Mode": "VFR"}, None, "VFR"),
        ({}, None, "—"),
    ],
)
def test_frame_rate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fields: dict[str, str],
    rate: float | None,
    label: str,
):
    client = TestClient(web.app)
    report = json.dumps({"media": {"track": [{"@type": "Video", **fields}]}})
    with patch.object(mediainfo, "run_mediainfo", return_value=report.encode()):
        info = mediainfo.parse_sync(Path(ALPHA))

    async def body() -> None:
        await queries.upsert_mediainfo(
            mediainfo.to_mediainfo_row(Path(ALPHA), info), audio=[], internal_subs=[]
        )
        detail = await asyncio.to_thread(client.get, "/item", params={"path": ALPHA})
        assert f"Frame rate</th><td>{label}</td>" in detail.text
        response = await asyncio.to_thread(client.get, f"/api/info{ALPHA}")
        video = response.json()["video"]
        assert video["frame_rate"] == rate
        assert video["frame_rate_mode"] == fields.get("FrameRate_Mode")

    with_files(tmp_path, monkeypatch, body)


def test_application_menu(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    client = TestClient(web.app)

    async def body() -> tuple[str, str]:
        library = await asyncio.to_thread(client.get, "/library/movies")
        detail = await asyncio.to_thread(
            client.get, "/item", params={"path": BRAVO_CUT}
        )
        assert library.status_code == detail.status_code == 200
        return library.text, detail.text

    library, detail = with_files(tmp_path, monkeypatch, body)
    for page in (library, detail):
        menu = page.split('<ul class="menu-items" hidden>', 1)[1].split("</ul>", 1)[0]
        groups = menu.split('class="menu-sep"')
        assert [re.findall(r">([^<]+)</button>", group) for group in groups] == [
            ["Scan Library", "Refresh Library", "Analyze Library…"],
            ["Refresh Item", "Analyze Item"],
            ["Status…"],
        ]
        assert '<button id="status-item" disabled>Status…</button>' in menu
    for action in ("Refresh", "Analyze"):
        assert f"<button disabled>{action} Item</button>" in library
        url = f"/api/task/{action.lower()}{quote(BRAVO_CUT)}"
        assert f'<button data-trigger="{url}">{action} Item</button>' in detail


def test_feature_of_an_extra(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    async def body() -> list[str | None]:
        return [
            await web.feature_path(extra)
            for extra in (BRAVO_MAKING, BRAVO_NESTED, BRAVO_OTHER, ORPHAN)
        ]

    # Of the two files in the folder, the first in path order is the feature.
    assert with_files(tmp_path, monkeypatch, body) == [
        BRAVO_CUT,
        BRAVO_CUT,
        BRAVO_CUT,
        None,
    ]


def test_feature_steps_skip_extras(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    async def body() -> web.DetailNav:
        return await web.detail_nav(LIBRARY, BRAVO)

    nav = with_files(tmp_path, monkeypatch, body)
    assert (nav.prev_path, nav.next_path) == (BRAVO_CUT, CHARLIE)


def test_extra_page(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    client = TestClient(web.app)

    async def body() -> dict[str, str]:
        pages: dict[str, str] = {}
        for path in (BRAVO_NESTED, ORPHAN):
            response = await asyncio.to_thread(
                client.get, "/item", params={"path": path}
            )
            assert response.status_code == 200
            pages[path] = response.text
        return pages

    pages = with_files(tmp_path, monkeypatch, body)
    page = pages[BRAVO_NESTED]
    assert (
        f'<a href="/item?path={quote(BRAVO_CUT)}">Bravo (2002)/</a>Extras/Trailers/</div>'
        in page
    )
    assert f'<a class="detail-poster" href="/item?path={quote(BRAVO_CUT)}"' in page
    assert f'<a class="feature-link" href="/item?path={quote(BRAVO_CUT)}"' in page
    assert f'<a href="/item?path={quote(BRAVO_NESTED)}" aria-current="page">' in page
    assert f'href="/item?path={quote(ALPHA)}" title="Previous (←)"' in page
    assert f'href="/item?path={quote(BRAVO)}" title="Next (→)"' in page
    assert "<h2>Extras</h2>" not in page

    page = pages[ORPHAN]
    assert '<div class="folder">Delta (2004)/Trailers/</div>' in page
    assert page.count('class="nav-step disabled"') == 2
    assert 'class="menu menu-left file-menu"' not in page
    assert "/item/poster" not in page


def test_mediainfo_page_reports_one_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    report = AsyncMock(return_value={"sections": [("General", [("Format", "MKV")])]})
    monkeypatch.setattr(web, "mediainfo_report", report)
    client = TestClient(web.app)

    async def body() -> str:
        response = await asyncio.to_thread(
            client.get, "/item/mediainfo", params={"path": BRAVO}
        )
        assert response.status_code == 200
        return response.text

    page = with_files(tmp_path, monkeypatch, body)
    report.assert_awaited_once_with(BRAVO)
    assert page.count('<table class="mediainfo">') == 1
    assert "Making Of" not in page
