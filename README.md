# chunked-video-upload

Upload large videos in pieces. Proxies and CDNs cap the size of one request body, on Cloudflare's free plan at
100 MB, and a phone on a train drops the connection anyway. This sends a file in pieces of 50 MB. When the
connection breaks, the upload continues where it stopped, and at the end the server checks that the file arrived
unchanged and is a playable video.

It comes as a small Python package without dependencies: the storage logic, a WSGI app you can mount in any
server, a command-line client, and a browser client in plain JavaScript. ffprobe (part of FFmpeg) does the video
check.

## How it works

```text
POST /uploads                      {"size": 1595515, "name": "clip.mp4", "sha256": "..."}  ->  201 {id, chunk_size}
PUT  /uploads/<id>/chunks/0        the first 50 MB, raw                                    ->  {received, next_index}
PUT  /uploads/<id>/chunks/1        ...
POST /uploads/<id>/finish          checks SHA-256 and the video                            ->  {state: "ready", meta}
GET  /uploads/<id>                 where an interrupted upload stands                      ->  {received, next_index}
```

- **Strict order.** Every piece except the last has exactly the agreed size, so the server always knows the next
  piece. A piece out of order gets `409` with `"expected": n`; the client continues there. This covers a dropped
  connection, a page reload and a piece sent twice.
- **No half pieces.** If a connection breaks inside a piece, the server cuts the file back to the last complete
  piece and answers `400` with `"expected"`. The same happens if writing fails, and each piece starts by cutting
  away anything behind the last confirmed byte. A client that stops sending is dropped after a minute.
- **Checked at the end.** If the client announced a SHA-256 at the start, the file must match it. Otherwise the
  upload fails and the data is removed. The server always stores the SHA-256 it computed.
- **A real video.** ffprobe has to find a video stream with a duration. Width and height are reported as the video
  is shown: phones store portrait videos as landscape frames with a rotation flag, and those come out as
  1080 x 1920, not 1920 x 1080. A cover image in an audio file does not count as video.
- **Files and state on disk.** Each upload is a data file plus a small JSON file, locked per upload, so several
  server processes can share the folder. No database.

## Quick start

```sh
pip install git+https://github.com/ulliiiiiiiii/chunked-video-upload

chunked-upload serve --root ./uploads                 # http://localhost:8793/ with a small upload page
chunked-upload send holiday.mp4                       # from another shell: SHA-256, pieces, check
chunked-upload send holiday.mp4 --resume <id>         # continue an upload that broke off
chunked-upload cleanup --root ./uploads --hours 48    # remove uploads nobody finished, e.g. from a daily timer
```

Set `UPLOAD_TOKEN` in the environment of both to require `Authorization: Bearer <token>` on every API call.

| `serve` option | Default | Meaning |
|---|---|---|
| `--root` | `uploads` | folder for uploads |
| `--host`, `--port` | `localhost`, `8793` | where to listen |
| `--chunk-mb` | `50` | piece size; keep it below your proxy's body limit |
| `--max-mb` | `4096` | largest accepted file |

## In your own app

```python
from chunked_upload.app import make_app
from chunked_upload.store import MIB, Store

store = Store("/srv/uploads", chunk_size=50 * MIB, max_size=4096 * MIB)
application = make_app(store, token="...")        # any WSGI server: gunicorn, uWSGI, mod_wsgi
```

`Store` works without HTTP too: `start(size, name, sha256)`, `put(id, index, read, length)`, `finish(id)`,
`get(id)`. Errors come as `UploadError` with an HTTP status and extra fields. Authentication and per-user limits
belong to your app; put them in front of `make_app` or call `Store` from your own views.

In the browser, `chunked_upload/static/upload.js` has `uploadFile(file, {base, token, onProgress})`. It sends the
pieces with `file.slice`, retries with a growing pause, and follows the server's `expected` index. It keeps the
upload id per file in `localStorage`, so choosing the same file again after a reload continues the upload.

## Tried with

A 1.6 MB landscape video with sound, a portrait video with a rotation flag and a text file named `.mp4`, through a
real server with 1 MB pieces. Both videos arrived byte for byte with the SHA-256 of the source; the portrait video
came out as 1080 x 1920; the text file was refused. A piece cut off after 300 KB of 1 MB left the upload at
0 bytes with `"expected": 0`, and `--resume` then completed it with the right checksum.

## Development

```sh
pip install -e ".[dev]"
pytest          # the ffprobe test runs where ffmpeg is installed, the rest uses recorded ffprobe output
ruff check .
```

## License

MIT
