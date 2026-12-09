"""Shared *arr (Radarr/Sonarr) HTTP requests."""

import logging
from pathlib import Path

from pydantic import TypeAdapter, ValidationError

from usharr import http, queries
from usharr.config import get_config

logger = logging.getLogger(__name__)


async def get_arr[T](
    adapter: TypeAdapter[list[T]],
    base: str,
    api_key: str,
    resource: str,
) -> list[T]:
    url = f"{base.rstrip('/')}/api/v3/{resource}"
    resp = await http.client().get(
        url,
        headers={"X-Api-Key": api_key},
        timeout=30.0,
        follow_redirects=True,
    )
    if resp.status_code != 200:
        msg = f"GET {url} → {resp.status_code}"
        raise RuntimeError(msg)
    try:
        return adapter.validate_json(resp.content)
    except ValidationError as exc:
        msg = f"bad {resource} response: {exc}"
        raise RuntimeError(msg) from exc


async def rescan_for_note(path: Path) -> None:
    cfg = get_config()
    for service, lookup, command, id_field in (
        (cfg.radarr, queries.movie_for_local_path, "RescanMovie", "movieId"),
        (cfg.sonarr, queries.series_for_local_path, "RescanSeries", "seriesId"),
    ):
        if not service.url or not service.api_key:
            continue
        try:
            item = await lookup(str(path))
            if item is None:
                continue
            response = await http.client().post(
                f"{service.url.rstrip('/')}/api/v3/command",
                headers={"X-Api-Key": service.api_key},
                json={"name": command, id_field: item.id},
                timeout=30.0,
            )
            response.raise_for_status()
        except Exception:
            logger.exception(
                "Could not request %s for new note beside %s", command, path
            )
