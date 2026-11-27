import hashlib
import io

import pytest

from chunked_upload.store import Store, UploadError

DATA = bytes(range(25))
VIDEO = {"duration": 2.0, "width": 1080, "height": 1920, "codec": "h264", "audio": False}


def store(tmp_path, probe=lambda path: dict(VIDEO)):
    return Store(tmp_path, chunk_size=10, max_size=100, probe=probe)


def send(s, upload_id, index, data):
    return s.put(upload_id, index, io.BytesIO(data).read, len(data))


def error(call) -> UploadError:
    with pytest.raises(UploadError) as err:
        call()
    return err.value


def test_pieces_in_order_then_checked(tmp_path):
    s = store(tmp_path)
    up = s.start(len(DATA), "clip.MOV", hashlib.sha256(DATA).hexdigest())
    for i in range(3):
        up = send(s, up.id, i, DATA[i * 10:(i + 1) * 10])
    assert (up.received, up.next_index) == (25, 3)
    done = s.finish(up.id)
    assert done.state == "ready" and done.file == f"{up.id}.mov"
    assert (tmp_path / done.file).read_bytes() == DATA
    assert done.meta == {**VIDEO, "sha256": hashlib.sha256(DATA).hexdigest()}
    assert s.finish(up.id).public() == done.public()  # asking again is harmless


def test_wrong_order_tells_the_expected_piece(tmp_path):
    s = store(tmp_path)
    up = s.start(25, "a.mp4")
    send(s, up.id, 0, DATA[:10])
    e = error(lambda: send(s, up.id, 2, DATA[20:]))
    assert (e.status, e.extra["expected"]) == (409, 1)
    e = error(lambda: send(s, up.id, 0, DATA[:10]))  # sent twice: already there
    assert (e.status, e.extra["expected"]) == (409, 1)


def test_sizes_are_enforced(tmp_path):
    s = store(tmp_path)
    up = s.start(25, "a.mp4")
    assert error(lambda: send(s, up.id, 0, DATA[:11])).status == 413
    assert error(lambda: send(s, up.id, 0, DATA[:5])).status == 400  # only the last piece may be short
    send(s, up.id, 0, DATA[:10])
    send(s, up.id, 1, DATA[10:20])
    assert error(lambda: send(s, up.id, 2, DATA[20:] + b"extra")).status == 400  # more than announced
    assert error(lambda: s.start(0)).status == 400
    assert error(lambda: s.start(101)).status == 413
    assert error(lambda: s.start(10, sha256="nothex")).status == 400


def test_a_piece_that_breaks_off_is_cut_away(tmp_path):
    s = store(tmp_path)
    up = s.start(25, "a.mp4")
    send(s, up.id, 0, DATA[:10])
    broken = io.BytesIO(DATA[10:14])  # the connection ends after 4 of 10 bytes
    e = error(lambda: s.put(up.id, 1, broken.read, 10))
    assert (e.status, e.extra["expected"]) == (400, 1)
    assert (tmp_path / f"{up.id}.part").stat().st_size == 10
    send(s, up.id, 1, DATA[10:20])
    send(s, up.id, 2, DATA[20:])
    assert s.finish(up.id).state == "ready"


def test_finish_checks_completeness_checksum_and_video(tmp_path):
    s = store(tmp_path)
    up = s.start(25, "a.mp4")
    send(s, up.id, 0, DATA[:10])
    assert error(lambda: s.finish(up.id)).status == 409
    changed = s.start(10, "b.mp4", hashlib.sha256(b"something else").hexdigest())
    send(s, changed.id, 0, DATA[:10])
    assert error(lambda: s.finish(changed.id)).status == 422
    assert s.get(changed.id).state == "failed" and not (tmp_path / f"{changed.id}.part").exists()
    assert error(lambda: send(s, changed.id, 1, DATA[:10])).status == 409
    not_video = store(tmp_path, probe=lambda path: None)
    up = not_video.start(10, "c.mp4")
    send(not_video, up.id, 0, DATA[:10])
    assert error(lambda: not_video.finish(up.id)).message == "This is not a playable video."
    assert not_video.get(up.id).state == "failed"


def test_ids_from_outside_are_checked(tmp_path):
    s = store(tmp_path)
    for bad in ("../../etc/passwd", "x" * 32, "", "0" * 31):
        assert error(lambda bad=bad: s.get(bad)).status == 404
    assert error(lambda: s.get("0" * 32)).status == 404


def test_names_lose_their_folders(tmp_path):
    s = store(tmp_path)
    assert s.start(5, "../../evil/clip.webm").name == "clip.webm"
    assert s.start(5, "C:\\Users\\x\\clip.mp4").name == "clip.mp4"
    assert s.start(5, "").name == "video.mp4"


def test_a_crash_mid_piece_leaves_no_stray_bytes(tmp_path):
    s = store(tmp_path)
    up = s.start(25, "a.mp4")
    send(s, up.id, 0, DATA[:10])

    def failing(n, chunks=[DATA[10:13]]):  # noqa: B006 - a reader that delivers 3 bytes, then the disk "fails"
        if chunks:
            return chunks.pop()
        raise OSError("disk full")

    with pytest.raises(OSError):
        s.put(up.id, 1, failing, 10)
    assert (tmp_path / f"{up.id}.part").stat().st_size == 10
    (tmp_path / f"{up.id}.part").open("ab").write(b"junk")  # bytes a killed process left behind
    send(s, up.id, 1, DATA[10:20])
    send(s, up.id, 2, DATA[20:])
    assert (tmp_path / s.finish(up.id).file).read_bytes() == DATA


def test_cleanup_removes_only_stale_unfinished_uploads(tmp_path):
    s = store(tmp_path)
    done = s.start(10, "a.mp4")
    send(s, done.id, 0, DATA[:10])
    s.finish(done.id)
    stale = s.start(25, "b.mp4")
    assert s.cleanup(3600) == []
    assert s.cleanup(3600, now=__import__("time").time() + 7200) == [stale.id]
    assert s.get(done.id).state == "ready"
