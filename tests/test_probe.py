import shutil
import subprocess

import pytest

from chunked_upload.probe import describe, probe_video


def stream(**extra):
    return {"codec_type": "video", "codec_name": "h264", "width": 1920, "height": 1080, **extra}


def test_landscape_portrait_and_both_rotation_styles():
    fmt = {"format": {"duration": "2.5"}}
    assert describe({"streams": [stream()], **fmt}) == {"duration": 2.5, "width": 1920, "height": 1080,
                                                       "codec": "h264", "audio": False}
    turned = stream(side_data_list=[{"side_data_type": "Display Matrix", "rotation": -90}])
    info = describe({"streams": [turned], **fmt})
    assert (info["width"], info["height"]) == (1080, 1920)  # a portrait phone video
    old_style = stream(tags={"rotate": "270"})
    info = describe({"streams": [old_style, {"codec_type": "audio"}], **fmt})
    assert (info["width"], info["height"], info["audio"]) == (1080, 1920, True)


def test_not_a_video():
    assert describe({}) is None
    assert describe({"streams": [{"codec_type": "audio"}], "format": {"duration": "3"}}) is None
    assert describe({"streams": [stream()], "format": {"duration": "0"}}) is None
    cover_only = stream(disposition={"attached_pic": 1})
    assert describe({"streams": [cover_only], "format": {"duration": "200"}}) is None


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="needs ffmpeg and ffprobe")
def test_real_files(tmp_path):
    clip = tmp_path / "clip.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=10", "-t", "1",
                    "-pix_fmt", "yuv420p", str(clip)], check=True)
    info = probe_video(clip)
    assert (info["width"], info["height"], info["codec"]) == (320, 180, "h264") and 0.9 < info["duration"] < 1.2
    text = tmp_path / "notes.mp4"
    text.write_text("not a video")
    assert probe_video(text) is None
