from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from usharr import app as web


def test_missing_item_recovery(monkeypatch, tmp_path):
    lib = web.Library("movies", "Movies", [str(tmp_path)])
    monkeypatch.setattr(web, "libraries", lambda: [lib])
    monkeypatch.setattr(web.queries, "get", AsyncMock(return_value=None))
    monkeypatch.setattr(web.scanner, "tasks", (object(),))
    scan = AsyncMock()
    monkeypatch.setattr(web.scanner, "reconcile_once", scan)
    rows = []
    monkeypatch.setattr(web, "ordered_library_rows", AsyncMock(return_value=rows))
    client = TestClient(web.app, follow_redirects=False)
    folder = tmp_path / "Star Wars - Episode IV (1977)"
    folder.mkdir()

    def add(name):
        path = folder / name
        path.touch()
        rows.append(
            SimpleNamespace(
                path=str(path),
                series=None,
                movie=None,
                plex_title=None,
                plex_show_title=None,
                plex=None,
                kind="movie",
                video=SimpleNamespace(mtime_ns=len(rows)),
            )
        )

    def visit(old):
        return client.get("/item/mediainfo", params={"path": str(old)})

    old = folder / "Old.mkv"
    response = visit(old)
    assert response.status_code == 404
    assert 'http-equiv="refresh"' not in response.text
    assert "Go to Movies" not in response.text
    scan.assert_awaited_once()
    add("New & improved.mkv")
    for missing in (old, tmp_path / folder.name.replace(" - ", "- ") / old.name):
        response = visit(missing)
        assert response.status_code == 302
        assert response.headers["location"].endswith("/New%20%26%20improved.mkv")
        assert response.headers["location"].startswith("/item/mediainfo?path=")
    add("Second edition.mkv")
    rows[-1].plex_title = "Second cut"
    response = visit(old)
    assert response.status_code == 200
    assert "<h1>File not found</h1>" in response.text
    assert "<strong>Second cut</strong>" in response.text
    assert f"<code>{folder.name}/Second edition.mkv</code>" in response.text
    assert "Did you mean…" in response.text
    assert 'http-equiv="refresh"' not in response.text
    assert response.text.index("<strong>Second") < response.text.index("<strong>New")
    response = visit(tmp_path.parent / "unknown.mkv")
    assert response.status_code == 404
    assert "Page not found" in response.text
    scan.assert_awaited_once()


def test_episode_discovered_during_scan(monkeypatch, tmp_path):
    lib = web.Library("series", "Series", [str(tmp_path)])
    monkeypatch.setattr(web, "libraries", lambda: [lib])
    monkeypatch.setattr(web.queries, "load_path_media", AsyncMock(return_value=None))
    monkeypatch.setattr(web.scanner, "tasks", (object(),))

    def episode(show, name):
        path = tmp_path / show / "Season 01" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        return SimpleNamespace(
            path=str(path),
            series=True,
            kind="episode",
            movie=None,
            plex_title=None,
            plex_show_title=None,
            plex=None,
            video=SimpleNamespace(mtime_ns=1),
        )

    rows = [episode("Other Show", "S01E01.mkv"), episode("Example", "S01E02.mkv")]
    monkeypatch.setattr(web, "ordered_library_rows", AsyncMock(return_value=rows))

    async def scan():
        rows.append(episode("Example", "S01E01 1080p.mkv"))

    monkeypatch.setattr(web.scanner, "reconcile_once", scan)
    old = tmp_path / "Example" / "Season 01" / "Example - S01E01 - Original title"
    response = TestClient(web.app, follow_redirects=False).get(
        "/item", params={"path": str(old)}
    )
    assert response.status_code == 302
    assert response.headers["location"].endswith(
        "/Example/Season%2001/S01E01%201080p.mkv"
    )


def test_documentary_folder_link(monkeypatch):
    root = "/media/Documentaries"
    lib = web.Library("documentaries", "Documentaries", [root])
    monkeypatch.setattr(web, "libraries", lambda: [lib])
    monkeypatch.setattr(web.queries, "load_path_media", AsyncMock(return_value=None))
    folder = f"{root}/20 Days in Mariupol (2023)"
    video = SimpleNamespace(
        path=f"{folder}/Film.mkv",
        movie=None,
        plex_title=None,
        plex_show_title=None,
        plex=None,
        video=SimpleNamespace(mtime_ns=1),
    )
    rows = [video]
    monkeypatch.setattr(web, "ordered_library_rows", AsyncMock(return_value=rows))
    client = TestClient(web.app, follow_redirects=False)
    url = "/item?path=/media/Documentaries/20%20Days%20in%20Mariupol%20%282023%29/"
    assert client.get(url).headers["location"] == url + "Film.mkv"
    rows.clear()
    response = client.get(url)
    assert response.status_code == 404
    assert 'href="/library/documentaries">Documentaries</a>' in response.text


def test_partial_documentary_titles(monkeypatch):
    root = "/media/Documentaries"
    lib = web.Library("documentaries", "Documentaries", [root])
    monkeypatch.setattr(web, "libraries", lambda: [lib])
    monkeypatch.setattr(web.queries, "load_path_media", AsyncMock(return_value=None))

    def movie(folder):
        return SimpleNamespace(
            path=f"{root}/{folder}/Feature.mp4",
            movie=None,
            plex_title=None,
            plex_show_title=None,
            plex=None,
            video=SimpleNamespace(mtime_ns=1),
        )

    rows = [movie("AKA Jane Roe (2020)")]
    monkeypatch.setattr(web, "ordered_library_rows", AsyncMock(return_value=rows))
    client = TestClient(web.app, follow_redirects=False)

    def visit(title):
        return client.get("/item", params={"path": f"{root}/{title}"})

    for title in ("AKA Jane Roe", "AKA Jnae Roe"):
        result = visit(title)
        assert result.status_code == 302
        assert result.headers["location"].endswith(
            "/AKA%20Jane%20Roe%20%282020%29/Feature.mp4"
        )
    assert visit("AKA John Doe").status_code == 404
    rows.append(movie("AKA Jane Roe (2024)"))
    for title in ("AKA Jane Roe", "AKA Jnae Roe"):
        assert "Did you mean…" in visit(title).text


def test_indexed_path_without_record(monkeypatch, tmp_path):
    lib = web.Library("movies", "Movies", [str(tmp_path)])
    monkeypatch.setattr(web, "libraries", lambda: [lib])
    monkeypatch.setattr(web.queries, "get", AsyncMock(return_value=None))
    monkeypatch.setattr(web.scanner, "tasks", (object(),))
    monkeypatch.setattr(web.scanner, "reconcile_once", AsyncMock())
    path = tmp_path / "Example (2020)" / "Example.mkv"
    path.parent.mkdir()
    path.touch()
    row = SimpleNamespace(
        path=str(path),
        series=None,
        movie=None,
        plex_title=None,
        plex_show_title=None,
        plex=None,
        kind="movie",
        video=SimpleNamespace(mtime_ns=1),
    )
    monkeypatch.setattr(web, "ordered_library_rows", AsyncMock(return_value=[row]))
    response = TestClient(web.app, follow_redirects=False).get(
        "/item/mediainfo", params={"path": str(path)}
    )
    assert response.status_code == 404


def test_scan_restores_exact_path(monkeypatch, tmp_path):
    path = tmp_path / "Example.mkv"
    lib = web.Library("movies", "Movies", [str(tmp_path)])
    monkeypatch.setattr(web, "libraries", lambda: [lib])
    monkeypatch.setattr(web.scanner, "tasks", (object(),))
    record = SimpleNamespace(path=str(path))
    load = AsyncMock(side_effect=[None, record])
    monkeypatch.setattr(web.queries, "get", load)
    scan = AsyncMock(side_effect=path.touch)
    monkeypatch.setattr(web.scanner, "reconcile_once", scan)
    monkeypatch.setattr(web, "ordered_library_rows", AsyncMock(return_value=[]))
    monkeypatch.setattr(web, "extra_paths", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        web, "mediainfo_report", AsyncMock(return_value={"sections": []})
    )
    monkeypatch.setattr(
        web.queries, "get_plex_item_by_local_path", AsyncMock(return_value=None)
    )
    response = TestClient(web.app, follow_redirects=False).get(
        "/item/mediainfo", params={"path": str(path)}
    )
    assert response.status_code == 200
    assert "<h1>Example</h1>" in response.text
    scan.assert_awaited_once()


def test_tmdb_id_outweighs_folder(monkeypatch, tmp_path):
    lib = web.Library("movies", "Movies", [str(tmp_path)])
    monkeypatch.setattr(web, "libraries", lambda: [lib])
    monkeypatch.setattr(web.queries, "get", AsyncMock(return_value=None))

    def movie(folder, name, tmdb_id=None):
        return SimpleNamespace(
            path=str(tmp_path / folder / name),
            kind="movie",
            series=None,
            movie=SimpleNamespace(tmdb_id=tmdb_id) if tmdb_id else None,
            video=SimpleNamespace(mtime_ns=1),
        )

    rows = [movie("Box", "Other {tmdb-2}.mkv"), movie("Box", "Other.mkv", 3)]
    monkeypatch.setattr(web, "ordered_library_rows", AsyncMock(return_value=rows))
    client = TestClient(web.app, follow_redirects=False)
    params = {"path": str(tmp_path / "Box" / "Film {tmdb-1}.mkv")}
    assert client.get("/item/mediainfo", params=params).status_code == 404
    rows.append(movie("Moved", "Film.mkv", 1))
    rows.append(movie("Box", "Unknown.mkv"))
    response = client.get("/item/mediainfo", params=params)
    assert response.status_code == 302
    assert response.headers["location"].endswith("/Moved/Film.mkv")


def test_flat_episode_requires_show_name(monkeypatch, tmp_path):
    lib = web.Library("series", "Series", [str(tmp_path)])
    monkeypatch.setattr(web, "libraries", lambda: [lib])
    monkeypatch.setattr(web.queries, "get", AsyncMock(return_value=None))
    row = SimpleNamespace(
        path=str(tmp_path / "Show B S01E01.mkv"),
        movie=None,
        video=SimpleNamespace(mtime_ns=1),
    )
    monkeypatch.setattr(web, "ordered_library_rows", AsyncMock(return_value=[row]))
    client = TestClient(web.app, follow_redirects=False)
    for name in ("Show A S01E01.mkv", "S01E01.mkv"):
        assert (
            client.get(
                "/item/mediainfo", params={"path": str(tmp_path / name)}
            ).status_code
            == 404
        )
    response = client.get(
        "/item/mediainfo", params={"path": str(tmp_path / "Show B S01E01 old.mkv")}
    )
    assert response.status_code == 302


def test_collection_root_link(monkeypatch):
    lib = web.Library("docs", "Documentaries", ["/media/Docs/"])
    monkeypatch.setattr(web, "libraries", lambda: [lib])
    monkeypatch.setattr(web.queries, "get", AsyncMock(return_value=None))
    client = TestClient(web.app, follow_redirects=False)
    for path in ("/media/Docs", "/media/Docs/"):
        response = client.get("/item/mediainfo", params={"path": path})
        assert response.headers["location"] == "/library/docs"
    assert (
        client.get("/item/mediainfo", params={"path": "/media/Docs2"}).status_code
        == 404
    )
