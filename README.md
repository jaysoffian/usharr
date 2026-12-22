# Usharr

Usharr is a web application and API that complements Plex Media Server, Sonarr, Radarr, Bazarr and Tautulli. It scans your video files, extracting their metadata via `mediainfo` and determining their _actual_ aspect ratio(s) by sampling each video with `ffmpeg cropdetect`.

For each file, [the web UI](https://github.com/jaysoffian/usharr/wiki/Web-UI) presents its aspect ratio(s), video info (SDR, HDR, DV, color or monochrome, etc), audio info (language, codec, channels, surround sound type), and subtitle info (language, type).

It links from each file directly to its entry in your Plex Media Server, Sonarr, Radarr, Bazarr and Tautulli installations.

Usharr operates entirely offline, extracting the information already in your video files. It does *not* organize your files nor does it connect to any online service (TMDb, IMDb, etc). There are already better programs that fill those roles. Usharr's purpose is to capture and present both via web UI and API the technical details of your media files.

## Configuration

Copy [`usharr/config.yaml.example`](./usharr/config.yaml.example) to `config.yaml` and edit.

Paths are scanned recursively for files with a video extension (`.avi`, `.iso`, `.m2ts`, `.m4v`, `.mkv`, `.mov`, `.mp4`, `.ts`, `.webm`). A full scan runs at startup and once an hour thereafter. Files whose size + mtime haven't changed are skipped; `mediainfo` and `ffmpeg cropdetect` are re-run only when needed.

### Integrations and Path Matching

The Plex, Radarr, and Sonarr integrations require Usharr to match local paths against the paths reported to it by the integrations; if these paths are not the same for any given integration, you must configure `path_map` for that integration. e.g.

```yaml
plex:
  url: https://plex.example.com
  path_map:
    "/media/Movies": "/mnt/Movies"
```

This would allow Usharr to match `/media/Movies/Brazil (1985)/Brazil (1985).mkv` (as exposed to Usharr) to `/mnt/Movies/Brazil (1985)/Brazil (1985).mkv` (as exposed to Plex).

## Web UI

See https://github.com/jaysoffian/usharr/wiki/Web-UI for screenshots.

Press `?`, or click the question mark in the top bar, to list the keyboard shortcuts for the current page.

### Application menu

-  **Scan Library**: Scan for added/removed/changed files. Sync with integrations. Mediainfo and aspect-ratio detection are run on new or changed files.
-  **Refresh Library**: Re-run `mediainfo` on every file.
-  **Analyze Library…**: Re-run `mediainfo` and aspect-ration detecion on every file.

**Refresh Item** and **Analyze Item** follow the library commands. They're enabled only on detail pages and apply to that file alone.

**Status…** is last and becomes available while Usharr is processing files.

### Library pages

One page per entry in `library` with a table on each page with one row per media item and the following columns: Title, Year, AR, Video, Audio, Eng Subs, Integrations.

Title gets an edition badge when the filename carries an `{edition-NAME}` tag; year falls back to a parsed `(YYYY)` when Plex has no entry.

A warning icon beside a title indicates a MediaInfo scan failure. When aspect-ratio analysis fails, the AR column shows a muted “n/a” with the reason on hover or keyboard focus. The detail page shows the reason beside the affected information.

TV libraries roll episodes up under show + season header rows — click a show header to toggle all of its seasons, click a season header for just that one, or click the table header to flip the whole library. Show headers also link to the series in Plex, Tautulli, and Sonarr when available. Clicking an icon opens the series in a new tab. Clicking elsewhere on the row expands or collapses the show.

Files living under a Plex-style extras subfolder (`Extras`, `Interviews`, `Featurettes`, `Deleted Scenes`, `Trailers`, …) are hidden in the table but are listed on their parent media item's detail page.

### Detail pages

Each detail page covers one file. A band at the top holds the Plex poster at the left and, beside it, the step buttons and integration buttons, the title, the file's folder relative to its library folder, and badges for the file's video and audio formats. An episode shows its show's poster. A file with no Plex match shows a placeholder.

An episode's step buttons move by episode (←/→) and by show (⌃⇧←/⌃⇧→). An Episodes menu beside the integration buttons lists the season's episodes, when it has more than one. When the show has more than one season, the season folder in the folder line opens a menu of them and goes to the first episode of the one picked; ⇧←/⇧→ step to the previous and next season.

Below the band are the filename and size, the file's [source](#source), and sections for video, audio, subtitles and aspect ratio.

- Video: codec, profile, resolution, bit depth, HDR, Color (Color, % Color w/monochrome scenes, % Monochrome w/color scenes, or Monochrome), frame rate, bit rate, container, duration.
- Audio: track #, language, title, default, forced, technical details
- Subtitles: subtitle #, format, language, title, default, forced, SDH, filename extension.
- Aspect ratio: AR and runtime percentage.

Variable frame rates are marked `VFR`. When MediaInfo omits the frame rate, Usharr displays the original frame rate if available.

In the audio details, the number in parentheses after Atmos is the dynamic object count reported by MediaInfo. For example, `EAC3 Atmos (15) / 5.1` describes 15 objects in the Atmos presentation and a 5.1 mix for playback without Atmos.

#### Extras

A file with extras ends with an Extras table: one row per extra with its title, path relative to the file's folder, size, duration, resolution and primary audio track. The title links to the extra's own detail page.

An extra's page shows the poster of its feature, the video file in the folder that holds the extras subfolder. The poster, the feature's folder in the folder line and a Feature button link back to the feature, and the integration buttons and step buttons go where the feature's do. A feature with extras, and each of its extras, has an Extras menu beside the integration buttons that links to each extra's page.

#### Notes

Click the note icon after a file’s size to read or edit free-form text. A plus marks an empty note. Text lines indicate a saved note. Saving writes a UTF-8 sidecar beside the video (for example, `Movie.note` for `Movie.mkv`). Saving blank text removes it. Usharr reads notes from disk when the detail page opens. Read-only libraries display existing notes. When Usharr creates or deletes a note, it asks Radarr to rescan the matched movie or Sonarr to rescan the matched series. Editing an existing note skips the rescan.

#### Info

When a video has a matching imported NFO (for example, `Movie.nfo-orig` beside `Movie.mkv`), click the circled info icon to the right of the note icon to read it. Usharr checks when the detail page opens, including for read-only libraries.

#### Source

Under the filename, each file shows its source, for example `3-Iron.2004.1080p.BluRay.x264-PHOBOS`.

The source is read from a `.src` file next to the video file and may be edited in the UI by clicking the pencil icon after it. If it's a URL, it is shown as a link. (If this file is edited outside of Usharr, it should be kept to a single line.) This file is useful for recording the provenance of a media file. For example, to write this file using SABnzbd and have it automatically imported by Radarr and Sonarr:

In Radarr and Sonarr, under Settings → Media Management → Importing, enable **Import Extra Files** and add `src` to its list of extensions (e.g. `src,srt`). They then rename the `.src` file to match the imported video and keep it beside the video through later renames. Then configure SABnzbd to use the script which follows.

<details>
<summary>Click to review SABnzbd post-processing script.</summary>

```python
#!/usr/bin/env python3
"""SABnzbd post-processing script: note the job name beside each video.

Write a sidecar '.src' file next to every video file in a completed job whose
contents are the job's name. e.g.:

    Some.Movie.2025.2160p.REMUX-GROUP.mkv
    Some.Movie.2025.2160p.REMUX-GROUP.src   <- contains the job's name

Radarr and Sonarr import and rename the .src file as an extra file as long as
configured to do so.

Install:
  1. Put this in SABnzbd's scripts folder (Config > Folders), make it
     executable, and select it as the script for the categories Radarr and
     Sonarr use (Config > Categories).
  2. In Radarr and Sonarr: Settings > Media Management > Importing, enable
     "Import Extra Files" and add "src" to its list of extensions.
"""

import os
import sys
from pathlib import Path

VIDEO = {
    ".mkv",
    ".mp4",
    ".m4v",
    ".avi",
    ".mov",
    ".ts",
    ".m2ts",
    ".wmv",
    ".mpg",
    ".mpeg",
    ".webm",
    ".iso",
}


def main():
    if os.environ["SAB_PP_STATUS"] != "0":
        return
    srctxt = os.environ["SAB_FINAL_NAME"] + "\n"
    videos = (
        p
        for p in Path(os.environ["SAB_COMPLETE_DIR"]).glob("**/*.*")
        if p.suffix.lower() in VIDEO and p.is_file()
    )

    n = 0
    for n, video in enumerate(videos, 1):
        video.with_suffix(".src").write_text(srctxt, encoding="utf-8")
    print(f"sidecar: {n} written")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001
        print(f"sidecar: {e}")
    sys.exit(0)
```

</details>

### Integration buttons

Integration buttons link directly to the media item in any configured integrations: Plex, Tautulli, Radarr or Sonarr and Bazarr. This allows you to quickly jump from Usharr to one of the integrations to get additional details not already present in Usharr.

## HTTP API

- `/api` JSON API, documented at `/docs` (Swagger UI) and `/redoc` (ReDoc)
- `/health` for monitoring

### Scanning on library changes

Point Plex Server → Settings → Webhooks at `http://usharr:8555/api/webhook`. On `library.new`, Usharr does a library scan for changes.

Point a Radarr and/or Sonarr webhook at `http://usharr:8555/api/task/scan`, selecting any events which change the library.

(The library is scanned hourly for changes in any case.)

## Plex

Plex integration allows clients to query `/api/info/by-content-id/{id}` where `{id}` is Plex's `ratingKey`. Usharr must first be authenticated to Plex:

```bash
# From inside the container (or anywhere the DB is writable):
usharr auth

# Open the printed URL, click Allow, come back. usharr auto-discovers your
# owned server and stores the token in /config/usharr.db.
usharr auth --status   # show the link state
usharr auth --reset    # forget the stored token
```

### Posters

Usharr has limited support for customizing Plex movie posters in order to add the movie edition, if any, to each movie poster. This is similar to [Kometa overlays](https://kometa.wiki/en/latest/files/overlays/), but more limited in scope, supporting only the edition tag, and only supporting a text overlay, not an image overlay. See `config.yaml.example` for how to enable and configure this feature.

## Podman

```bash
# Build the image:
make build

# Build + export an OCI tarball to `usharr.tar` (for `docker load` on a remote host):
make image
```

The `/config` volume expects a directory containing `config.yaml`; `usharr.db` is created alongside it. Media tree mounts can be read-only, unless you want to [edit a file's source](#source) or [notes](#notes) from the web UI.

Sample compose file:

```yaml
services:
  usharr:
    container_name: usharr
    hostname: usharr
    image: localhost/usharr:latest
    pull_policy: never
    environment:
      TZ: UTC
    ports:
      - "8555:8555"
    read_only: true
    restart: unless-stopped
    security_opt:
      - no-new-privileges
    volumes:
      - /mnt/pool0/usharr/config:/config
      - /mnt/pool0/media/Movies:/media/Movies:ro
      - /mnt/pool0/media/Documentaries:/media/Documentaries:ro
      - /mnt/pool0/media/TV Shows:/media/TV Shows:ro
      - type: tmpfs
        target: /tmp
```

## Home Assistant

Sample automation:

```yaml
###
### configuration.yaml
###
rest_command:
  usharr_info_by_content_id:
    url: "https://usharr.example.com/api/info/by-content-id/{{ content_id }}"
    method: GET
    timeout: 10

automation: !include automations.yaml
script: !include scripts.yaml

###
### scripts.yaml
###
set_theater_curtains_for_aspect:
  alias: Set Theater Curtains for Aspect
  fields:
    aspect:
      description: Aspect ratio as a float (e.g. 2.39). Linearly mapped 1.33 -> 0, 2.40 -> 100, clamped.
      example: 2.39
      required: true
  variables:
    ar: '{{ aspect | float(0) }}'
    raw: '{{ ((ar - 1.33) / 1.07 * 100) | round | int }}'
    position: '{{ 0 if raw < 0 else (100 if raw > 100 else raw) }}'
  sequence:
    - action: cover.set_cover_position
      target:
        entity_id: cover.theater_curtains
      data:
        position: '{{ position | int }}'
###
### automations.yaml
###
- alias: Theater Curtains Match Plex
  triggers:
  - trigger: state
    entity_id:
    - media_player.theater_plex_kodi
    - media_player.theater_plex_infuse
    to: playing
    not_from: paused
  - trigger: state
    entity_id: input_boolean.theater_curtains_match_plex
    to: 'on'
  actions:
  - if:
    - condition: template
      value_template: '{{ trigger.entity_id == ''input_boolean.theater_curtains_match_plex' }}'
    then:
    - action: input_boolean.turn_off
      target:
        entity_id: input_boolean.theater_curtains_match_plex
    - variables:
        player: "{{ ['media_player.theater_plex_infuse', 'media_player.theater_plex_kodi'] | select('is_state', 'playing') | list | first | default('') }}"
    - condition: template
      value_template: '{{ player != "" }}'
    - variables:
        content_id: '{{ state_attr(player, "media_content_id") }}'
    else:
    - variables:
        player: '{{ trigger.entity_id }}'
        content_id: '{{ trigger.to_state.attributes.media_content_id }}'
    - delay:
        hours: 0
        minutes: 0
        seconds: 3
        milliseconds: 0
    - condition: template
      value_template: "{{ states(player) == 'playing'\n   and state_attr(player, 'media_content_id') == content_id }}"
  - condition: template
    value_template: '{{ content_id is not none }}'
  - action: rest_command.usharr_info_by_content_id
    data:
      content_id: '{{ content_id }}'
    response_variable: response
  - condition: template
    value_template: '{{ response.status == 200 }}'
  - variables:
      aspect_ratio: '{{ response["content"]["aspect"]["widest"] | float(0) }}'
  - action: lumagen.show_osd_message
    data:
      entity_id: remote.theater_lumagen
      line_one: Aspect {{ "%.2f" | format(aspect_ratio) }}
      duration: 1
  - action: script.set_theater_curtains_for_aspect
    data:
      aspect: '{{ aspect_ratio }}'
  mode: single

```

This automation looks up the aspect ratio of what's currently playing (as reported by the [Plex Media Server HA integration](https://www.home-assistant.io/integrations/plex/)) and then adjusts my theater screen curtains to match. It simultaneously displays the AR using my [Lumagen Radiance Pro HA integration](https://github.com/jaysoffian/ha-lumagen).

The automation runs either when one of my media players (Infuse on Apple TV or Kodi on Ugoos AM6B+) starts playing, or when I manually trigger it using the `theater_curtains_match_plex` input boolean (which is exposed to HomeKit via [HomeKit Bridge](https://www.home-assistant.io/integrations/homekit/) so I can activate it via Siri).

## Development

Requires [mise-en-place](https://mise.jdx.dev) and [Podman](https://podman.io).

```bash
mise install              # install pinned tools (uv, prek)
make serve                # uvicorn against a read-only copy of usharr.db
mise x -- prek -a         # run all pre-commit checks
```

Please follow https://cbea.ms/git-commit/ for commit messages.

## License

[MIT](./LICENSE)
