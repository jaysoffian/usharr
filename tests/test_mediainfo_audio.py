import json
from pathlib import Path
from unittest.mock import patch

from usharr import format as fmt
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


def test_atmos_objects_in_details_only():
    tracks = [
        {
            "@type": "Audio",
            "Format_Commercial": "Dolby Digital Plus with Dolby Atmos",
            "Channels": "6",
            "SamplingRate": "48000",
            "BitRate": "768000",
            "extra": {"NumberOfDynamicObjects": "15", "BedChannelCount": "1"},
        },
        {
            "@type": "Audio",
            "Format_Commercial": "Dolby TrueHD with Dolby Atmos",
            "Channels": "8",
            "extra": {"NumberOfDynamicObjects": "11"},
        },
    ]
    report = json.dumps({"media": {"track": tracks}}).encode()
    with patch.object(mediainfo, "run_mediainfo", return_value=report):
        audio = mediainfo.parse_sync(Path("movie.mkv")).audio
    ddp, truehd = [mediainfo.to_audio_row("/movie.mkv", t) for t in audio]
    assert fmt.format_audio_details(ddp) == "EAC3 Atmos (15) / 5.1 / 48 kHz / 768 kbps"
    assert fmt.format_audio_details(truehd) == "TrueHD Atmos (11) / 7.1"
    assert fmt.format_audio([ddp]) == "(EAC3 Atmos 5.1)"
    truehd.dynamic_objects = None
    assert fmt.format_audio_details(truehd) == "TrueHD Atmos / 7.1"
