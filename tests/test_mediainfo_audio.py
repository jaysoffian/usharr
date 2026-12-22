import json
from pathlib import Path
from unittest.mock import patch

from usharr import mediainfo


def test_dtsx_layout_from_speaker_positions():
    track = {
        "@type": "Audio",
        "Format": "DTS",
        "Format_Commercial": "DTS-HD MA + DTS:X",
        "Channels": "12",
        "ChannelLayout": "C L R LFE Lb Rb Lss Rss Tfl Tfr Tbl Tbr",
        "Title": "DTS:X 7.1",
    }
    report = json.dumps({"media": {"track": [track]}}).encode()
    with patch.object(mediainfo, "run_mediainfo", return_value=report):
        audio = mediainfo.parse_sync(Path("movie.mkv")).audio
    assert (audio[0].codec, audio[0].channels, audio[0].layout) == (
        "DTS:X",
        12,
        "7.1.4",
    )


def test_twelve_channels_without_matching_speakers():
    assert mediainfo.layout(12, None) == "12ch"
    assert mediainfo.layout(12, "C L R LFE Lb Rb Lss Rss Lw Rw Tfl Tfr") == "12ch"
