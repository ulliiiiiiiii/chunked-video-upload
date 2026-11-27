"""Is it a playable video? ffprobe reads the file; a video stream and a duration above zero make it one.

Phones store portrait videos as landscape frames with a rotation flag. Width and height are reported the way the
video is shown, so a portrait phone video comes out as 1080 x 1920, not 1920 x 1080."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path


def rotation(stream: dict) -> int:
    """The rotation of a video stream from the display matrix (newer ffprobe) or the rotate tag (older files)."""
    for side in stream.get("side_data_list") or []:
        if "rotation" in side:
            try:
                return int(float(side["rotation"]))
            except (TypeError, ValueError):
                return 0
    try:
        return int(float((stream.get("tags") or {}).get("rotate", 0)))
    except (TypeError, ValueError):
        return 0


def describe(data: dict) -> dict | None:
    """Duration, size and codec from ffprobe's JSON, or None if it is not a playable video."""
    video = next((s for s in data.get("streams") or [] if s.get("codec_type") == "video"
                  and not (s.get("disposition") or {}).get("attached_pic")), None)
    if video is None:
        return None
    try:
        duration = float((data.get("format") or {}).get("duration") or video.get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0
    if duration <= 0:
        return None
    width, height = int(video.get("width") or 0), int(video.get("height") or 0)
    if abs(rotation(video)) in (90, 270):
        width, height = height, width
    return {"duration": round(duration, 3), "width": width, "height": height, "codec": video.get("codec_name", ""),
            "audio": any(s.get("codec_type") == "audio" for s in data.get("streams") or [])}


def probe_video(path: Path, timeout: float = 60) -> dict | None:
    try:
        result = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams",
                                 str(path)], capture_output=True, timeout=timeout, check=False)
        data = json.loads(result.stdout) if result.returncode == 0 else {}
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    return describe(data)
