"""Source files: the scan, the detail page and the edit endpoint."""

import asyncio
import os
import re
from collections.abc import Callable, Iterator
from pathlib import Path
from unittest import mock
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from usharr import api, arr, database, queries, scanner, views
from usharr import app as web
from usharr import format as fmt
from usharr.config import Config
from usharr.models import VideoFile
from usharr.scanner import Scanner, ScanRequest, find_video_files

# --- walk ------------------------------------------------------------------


def walked_source(tmp_path: Path, content: bytes | None) -> str | None:
    (tmp_path / "Film (2004) Bluray-1080p.mkv").write_bytes(b"x")
    if content is not None:
        (tmp_path / "Film (2004) Bluray-1080p.src").write_bytes(content)
    (entry,) = find_video_files([str(tmp_path)])
    return entry.source


def test_walk_reads_the_source_file(tmp_path: Path):
    assert (
        walked_source(tmp_path, b"Film.2004.1080p.BluRay.x264-GRP\n")
        == "Film.2004.1080p.BluRay.x264-GRP"
    )


def test_walk_without_a_source_file(tmp_path: Path):
    assert walked_source(tmp_path, None) is None


@pytest.mark.parametrize("content", [b"", b" \t\r\n\n"])
def test_walk_blank_source_file_is_none(tmp_path: Path, content: bytes):
    assert walked_source(tmp_path, content) is None


def test_walk_replaces_undecodable_bytes(tmp_path: Path):
    assert walked_source(tmp_path, b"caf\xe9 rip\n") == "caf\ufffd rip"


def test_walk_matches_the_source_file_by_stem(tmp_path: Path):
    (tmp_path / "a.mkv").write_bytes(b"x")
    (tmp_path / "b.mkv").write_bytes(b"x")
    (tmp_path / "b.src").write_text("for b\n")
    (tmp_path / "a.en.src").write_text("not a's\n")
    sources = {e.path.name: e.source for e in find_video_files([str(tmp_path)])}
    assert sources == {"a.mkv": None, "b.mkv": "for b"}


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a mode-0 file")
def test_walk_survives_an_unreadable_source_file(tmp_path: Path):
    (tmp_path / "a.mkv").write_bytes(b"x")
    source = tmp_path / "a.src"
    source.write_text("secret\n")
    source.chmod(0)
    with mock.patch.object(scanner, "read_source", wraps=scanner.read_source) as read:
        (entry,) = find_video_files([str(tmp_path)])
    read.assert_called_once_with(source)
    assert entry.path == tmp_path / "a.mkv"
    assert entry.source is None


# --- URL classification ----------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "http://archive.org/details/x",
        "https://archive.org/details/x?a=1&b=2#frag",
        "HTTPS://Example.com",
    ],
)
def test_http_urls(text: str):
    assert fmt.is_http_url(text)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Film.2004.1080p.BluRay.x264-GRP",
        "javascript:alert(1)",
        "JaVaScRiPt:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "ftp://example.com/file",
        "//example.com/x",
        "http:example.com",
        "http:///path",
        "https://",
        "see https://example.com",
        "https://example.com and more",
        "https://example.com/a b",
        " https://example.com",
        "\x01javascript:alert(1)",
        "\x01https://example.com",
        "java\tscript:alert(1)",
        "https://exa\nmple.com",
        "https://example.com\u00a0",
        "https://[bad",
    ],
)
def test_everything_else_is_plain_text(text: str):
    assert not fmt.is_http_url(text)


def test_url_without_scheme():
    assert (
        fmt.url_without_scheme("https://archive.org/details/x")
        == "archive.org/details/x"
    )


# --- File display path -----------------------------------------------------

VIDEO = "/media/Movies2/Film (2004)/Film (2004).mkv"


def test_display_path_single_root():
    library = {"Movies": ["/media/Movies2"], "TV": ["/media/TV"]}
    assert views.display_path(VIDEO, library) == "Film (2004)/Film (2004).mkv"


def test_display_path_several_roots_names_the_root():
    library = {"Movies": ["/media/Movies/", "/media/Movies2/"]}
    assert views.display_path(VIDEO, library) == "Movies2/Film (2004)/Film (2004).mkv"


@pytest.mark.parametrize(
    "roots", [["/media", "/media/Movies2"], ["/media/Movies2", "/media"]]
)
def test_display_path_prefers_the_deepest_root(roots: list[str]):
    in_one_library = {"Movies": roots}
    assert (
        views.display_path(VIDEO, in_one_library)
        == "Movies2/Film (2004)/Film (2004).mkv"
    )
    across_libraries = {str(i): [root] for i, root in enumerate(roots)}
    assert views.display_path(VIDEO, across_libraries) == "Film (2004)/Film (2004).mkv"


def test_display_path_outside_every_root():
    library = {"Movies": ["/media/Movies", "/media/Movies20"]}
    assert views.display_path(VIDEO, library) == VIDEO


# --- endpoint --------------------------------------------------------------


@pytest.fixture
def put(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[..., tuple[int, str | None]]]:
    """PUT a source, returning the status and the recorded video's source."""
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "usharr.db")
    video = tmp_path / "lib" / "Film (2004) Bluray-1080p.mkv"
    video.parent.mkdir()
    video.write_bytes(b"x")

    app = FastAPI()
    app.include_router(api.api)
    client = TestClient(app)

    async def call(body: object, path: Path, kind: str) -> tuple[int, str | None]:
        await database.connect()
        try:
            if await queries.get(video) is None:
                await VideoFile.objects.create(
                    path=str(video), size_bytes=1, mtime_ns=1
                )
            response = await asyncio.to_thread(
                client.put, f"/api/{kind}{path}", json=body
            )
            row = await queries.get(video)
            assert row is not None
            return response.status_code, row.source
        finally:
            await database.close()

    def run(
        body: object, path: Path = video, kind: str = "source"
    ) -> tuple[int, str | None]:
        return asyncio.run(call(body, path, kind))

    yield run


def lib_files(tmp_path: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in (tmp_path / "lib").iterdir()}


def test_put_writes_replaces_and_deletes(put, tmp_path: Path):
    video = "Film (2004) Bluray-1080p.mkv"
    source = "Film (2004) Bluray-1080p.src"

    assert put({"text": "  Film.2004-GRP \n"}) == (204, "Film.2004-GRP")
    assert lib_files(tmp_path) == {video: b"x", source: b"Film.2004-GRP\n"}

    url = "https://archive.org/details/caf\u00e9"
    assert put({"text": url}) == (204, url)
    assert lib_files(tmp_path) == {video: b"x", source: (url + "\n").encode()}

    assert put({"text": "   "}) == (204, None)
    assert lib_files(tmp_path) == {video: b"x"}

    assert put({"text": ""}) == (204, None)
    assert lib_files(tmp_path) == {video: b"x"}


@pytest.mark.parametrize(
    ("service", "lookup", "command", "id_field"),
    [
        ("radarr", "movie_for_local_path", "RescanMovie", "movieId"),
        ("sonarr", "series_for_local_path", "RescanSeries", "seriesId"),
    ],
)
def test_note_lifecycle(
    put, tmp_path: Path, monkeypatch, service, lookup, command, id_field
):
    config = Config.model_validate(
        {service: {"url": "http://arr/base/", "api_key": "key"}}
    )
    monkeypatch.setattr(arr, "get_config", lambda: config)
    match = mock.AsyncMock(return_value=mock.Mock(id=42))
    monkeypatch.setattr(queries, lookup, match)
    post = mock.AsyncMock(return_value=mock.Mock())
    monkeypatch.setattr(arr.http, "client", lambda: mock.Mock(post=post))
    video = tmp_path / "lib" / "Film (2004) Bluray-1080p.mkv"
    note = video.with_suffix(".note")
    text = "  Source — UHD\n\nCredits & subtitles.\n"
    assert put({"text": text}, kind="note") == (204, None)
    assert note.read_text() == text
    assert web.read_note(str(video)) == text
    match.assert_awaited_once_with(str(video))
    post.assert_awaited_once_with(
        "http://arr/base/api/v3/command",
        headers={"X-Api-Key": "key"},
        json={"name": command, id_field: 42},
        timeout=30.0,
    )
    assert put({"text": "Edited"}, kind="note") == (204, None)
    assert post.await_count == 1
    note.write_text("Externally edited")
    assert web.read_note(str(video)) == "Externally edited"
    assert put({"text": "\t\n "}, kind="note") == (204, None)
    assert not note.exists()
    assert web.read_note(str(video)) == ""
    assert post.await_count == 2
    assert put({"text": ""}, kind="note") == (204, None)
    assert post.await_count == 2
    assert put({"text": text}, kind="note") == (204, None)
    assert post.await_count == 3
    note.unlink()
    video.unlink()
    assert put({"text": text}, kind="note")[0] == 404
    assert not note.exists()


@pytest.mark.parametrize(
    "body",
    [
        {"text": "x" * 2001},
        {"text": "a\nb"},
        {"text": "a\tb"},
        {"text": "a\x00b"},
        {"text": "a\x7fb"},
        {"text": "a\u0085b"},
        {"text": "a\u2028b"},
        {"text": 5},
        {"text": None},
        {},
        "text",
    ],
)
def test_put_refuses_bad_text(put, tmp_path: Path, body: object):
    assert put({"text": "kept"}) == (204, "kept")
    assert put(body) == (422, "kept")
    assert lib_files(tmp_path)["Film (2004) Bluray-1080p.src"] == b"kept\n"


def test_put_accepts_the_longest_text(put):
    assert put({"text": "x" * 2000}) == (204, "x" * 2000)


def test_put_unknown_path_is_404(put, tmp_path: Path):
    other = tmp_path / "lib" / "Other.mkv"
    other.write_bytes(b"x")
    assert put({"text": "nope"}, other) == (404, None)
    assert lib_files(tmp_path) == {
        "Film (2004) Bluray-1080p.mkv": b"x",
        "Other.mkv": b"x",
    }


def test_failed_write_leaves_no_temporary_file(tmp_path: Path):
    target = tmp_path / "a.src"
    target.mkdir()
    with pytest.raises(OSError):
        api.write_sidecar(target, "text")
    assert [p.name for p in tmp_path.iterdir()] == ["a.src"]


# --- scan ------------------------------------------------------------------


def test_scan_reconciles_sources(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "usharr.db")
    root = tmp_path / "Movies"
    config = Config(library={"Movies": [str(root)]})
    monkeypatch.setattr(scanner, "get_config", lambda: config)
    kept = root / "Kept (2001)" / "Kept (2001).mkv"
    moved = root / "Moved (2002)" / "Moved (2002).mkv"
    for size, video in enumerate((kept, moved), start=1):
        video.parent.mkdir(parents=True)
        video.write_bytes(b"x" * size)
        video.with_suffix(".src").write_text(f"{video.stem}-GRP\n")

    async def scan() -> tuple[dict[str, str | None], int]:
        """One scan, returning {relative path: source} and the source writes made."""
        with mock.patch.object(
            queries,
            "set_video_file_source",
            mock.AsyncMock(wraps=queries.set_video_file_source),
        ) as write:
            await Scanner().scan(ScanRequest())
        sources = await queries.video_file_sources()
        recorded = {str(Path(p).relative_to(root)): s for p, s in sources.items()}
        return recorded, write.await_count

    async def run() -> None:
        await database.connect()
        try:
            kept_key = "Kept (2001)/Kept (2001).mkv"
            moved_key = "Moved (2002)/Moved (2002).mkv"
            assert await scan() == (
                {kept_key: "Kept (2001)-GRP", moved_key: "Moved (2002)-GRP"},
                2,
            )
            assert (await scan())[1] == 0

            kept.with_suffix(".src").write_text("edited\n")
            assert (await scan())[0][kept_key] == "edited"
            kept.with_suffix(".src").unlink()
            assert (await scan())[0][kept_key] is None
            kept.with_suffix(".src").write_text("added again\n")
            assert (await scan())[0][kept_key] == "added again"

            moved.parent.rename(root / "Renamed (2002)")
            moved_key = "Renamed (2002)/Moved (2002).mkv"
            recorded, writes = await scan()
            assert recorded == {kept_key: "added again", moved_key: "Moved (2002)-GRP"}
            assert writes == 0

            (root / "Alone (2002)").mkdir()
            (root / moved_key).rename(root / "Alone (2002)" / "Moved (2002).mkv")
            recorded, _ = await scan()
            assert recorded == {
                kept_key: "added again",
                "Alone (2002)/Moved (2002).mkv": None,
            }
        finally:
            await database.close()

    asyncio.run(run())


# --- detail page -----------------------------------------------------------

HOSTILE = """<script>alert("x")</script> 'quoted'"""


def test_detail_page_renders_sources(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "usharr.db")
    root = tmp_path / "Movies"
    config = Config(library={"Movies": [str(root)]})
    monkeypatch.setattr(web, "get_config", lambda: config)
    monkeypatch.setattr(web, "ordered_rows_cache", {})
    web.libraries.cache_clear()
    linked = root / "Linked (2001)" / "Linked (2001).mkv"
    hostile = root / "Hostile (2002)" / "Hostile (2002).mkv"
    extra = root / "Hostile (2002)" / "Extras" / "Making Of.mkv"
    bare = root / "Bare (2003)" / "Bare (2003).mkv"
    offline = root / "Offline (2004)" / "Offline (2004).mkv"
    for video in (linked, hostile, bare):
        video.parent.mkdir(parents=True)
    hostile.with_suffix(".note").write_text(HOSTILE)
    hostile.with_suffix(".nfo-orig").write_text(HOSTILE)
    linked.with_suffix(".nfo-orig").write_bytes("╔═╗".encode("cp437"))
    sources = {
        linked: "https://archive.org/details/x?a=1&b=2",
        hostile: HOSTILE,
        extra: 'javascript:alert("extra")',
        bare: None,
        offline: None,
    }
    client = TestClient(web.app)

    async def pages() -> dict[Path, str]:
        await database.connect()
        try:
            for video, source in sources.items():
                await VideoFile.objects.create(
                    path=str(video), size_bytes=1_500_000_000, mtime_ns=1, source=source
                )
            out: dict[Path, str] = {}
            for video in (linked, hostile, extra, bare, offline):
                response = await asyncio.to_thread(
                    client.get, "/item", params={"path": str(video)}
                )
                assert response.status_code == 200
                out[video] = response.text
            return out
        finally:
            await database.close()

    try:
        html = asyncio.run(pages())
    finally:
        web.libraries.cache_clear()

    def edit_targets(page: str) -> list[str]:
        return re.findall(r'class="source-edit subtle"[^>]* data-url="([^"]*)"', page)

    def api_url(video: Path) -> str:
        return "/api/source" + quote(str(video), safe="/")

    page = html[linked]
    assert '<div class="folder">Linked (2001)/</div>' in page
    assert (
        '<div class="file-name">Linked (2001).mkv <span class="subtle">(1.5 GB)</span>'
    ) in page
    assert (
        '<a href="https://archive.org/details/x?a=1&amp;b=2" target="_blank"'
        ' rel="noopener noreferrer">archive.org/details/x?a=1&amp;b=2</a>'
    ) in page
    assert 'data-source="https://archive.org/details/x?a=1&amp;b=2"' in page
    assert 'aria-label="Edit source" title="Edit source"' in page
    assert edit_targets(page) == [api_url(linked)]
    assert 'data-nfo="╔═╗"' in page

    page = html[hostile]
    escaped = "&lt;script&gt;alert(&#34;x&#34;)&lt;/script&gt; &#39;quoted&#39;"
    assert page.index(f'data-note="{escaped}"') < page.index(f'data-nfo="{escaped}"')
    assert "data-nfo=" not in html[bare]
    assert "M16 13H8" in page
    assert "M17 16v6" in html[bare]
    assert 'data-note=""' in html[bare]
    assert "M16 13H8" not in html[bare]
    assert f"\n    {escaped}\n" in page
    assert f'data-source="{escaped}"' in page
    assert "<script>alert(" not in page
    assert "javascript:alert" not in page
    assert f'<a href="/item?path={quote(str(extra))}">Making Of</a>' in page
    assert "<td>Extras/Making Of.mkv</td>" in page
    assert edit_targets(page) == [api_url(hostile)]
    assert page.count('id="source-dialog"') == 1

    page = html[extra]
    assert "\n    javascript:alert(&#34;extra&#34;)\n" in page
    assert 'data-source="javascript:alert(&#34;extra&#34;)"' not in page
    assert not re.search(r"href=[\"']?\s*javascript", page, re.IGNORECASE)
    assert (
        f'<div class="folder"><a href="/item?path={quote(str(hostile))}">'
        "Hostile (2002)/</a>Extras/</div>"
    ) in page

    page = html[bare]
    assert "<i>No source</i>" in page
    assert 'aria-label="Edit source" title="Edit source"' in page
    assert 'data-source=""' in page
    assert edit_targets(page) == [api_url(bare)]

    page = html[offline]
    assert "No source" not in page
    assert edit_targets(page) == []
