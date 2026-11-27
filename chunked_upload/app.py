"""The HTTP side as a plain WSGI app, so it runs behind any WSGI server or inside an existing one.

    POST /uploads                         {"size": 123, "name": "clip.mp4", "sha256": "..."}  -> 201 {id, chunk_size}
    GET  /uploads/<id>                                                                      -> state, next_index
    PUT  /uploads/<id>/chunks/<index>     the raw bytes of one piece                        -> received, next_index
    POST /uploads/<id>/finish                                                               -> state, meta

Errors come as {"error": "..."} plus fields such as "expected" (the piece to send next) with a fitting status.
If a token is set (UPLOAD_TOKEN for the command line), every API call needs "Authorization: Bearer <token>"; the
demo page and its script are served without."""

from __future__ import annotations

import json
import re
import secrets
from importlib import resources

from .store import Store, UploadError

ROUTES = [
    ("POST", re.compile(r"/uploads"), "start"),
    ("GET", re.compile(r"/uploads/([0-9a-f]{32})"), "status"),
    ("PUT", re.compile(r"/uploads/([0-9a-f]{32})/chunks/([0-9]{1,7})"), "chunk"),
    ("POST", re.compile(r"/uploads/([0-9a-f]{32})/finish"), "finish"),
]
STATIC = {"/": ("index.html", "text/html; charset=utf-8"), "/upload.js": ("upload.js", "text/javascript; charset=utf-8")}
JSON_MAX = 16 * 1024
HEADERS = [("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff")]


def make_app(store: Store, token: str = ""):
    def respond(start_response, status: int, body: dict | bytes, ctype: str = "application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        reason = {200: "OK", 201: "Created", 400: "Bad Request", 401: "Unauthorized", 404: "Not Found",
                  405: "Method Not Allowed", 409: "Conflict", 411: "Length Required", 413: "Payload Too Large",
                  422: "Unprocessable Entity"}.get(status, "Error")
        start_response(f"{status} {reason}", [("Content-Type", ctype), ("Content-Length", str(len(data))), *HEADERS])
        return [data]

    def app(environ, start_response):
        method, path = environ["REQUEST_METHOD"], environ.get("PATH_INFO") or "/"
        if method == "GET" and path in STATIC:
            name, ctype = STATIC[path]
            data = resources.files("chunked_upload").joinpath("static", name).read_bytes()
            return respond(start_response, 200, data, ctype)
        if token:
            given = environ.get("HTTP_AUTHORIZATION", "").removeprefix("Bearer ").strip()
            if not secrets.compare_digest(given.encode(), token.encode()):
                return respond(start_response, 401, {"error": "Token missing or wrong."})
        for verb, pattern, action in ROUTES:
            match = pattern.fullmatch(path)
            if not match:
                continue
            if method != verb:
                return respond(start_response, 405, {"error": f"Use {verb} here."})
            try:
                status, body = handle(action, match.groups(), environ)
            except UploadError as exc:
                return respond(start_response, exc.status, {"error": exc.message, **exc.extra})
            return respond(start_response, status, body)
        return respond(start_response, 404, {"error": "Not found."})

    def handle(action: str, groups: tuple, environ) -> tuple[int, dict]:
        stream = environ["wsgi.input"]
        try:
            length = int(environ.get("CONTENT_LENGTH") or 0)
        except ValueError:
            raise UploadError(400, "Content-Length must be a number.") from None
        if length < 0:
            raise UploadError(400, "Content-Length must not be negative.")
        if action == "start":
            if length > JSON_MAX:
                raise UploadError(413, "Request too large.")
            try:
                data = json.loads(stream.read(length) or b"{}")
            except ValueError:
                raise UploadError(400, "The body must be JSON.") from None
            if not isinstance(data, dict):
                raise UploadError(400, "The body must be a JSON object.")
            upload = store.start(data.get("size"), str(data.get("name") or ""), str(data.get("sha256") or ""))
            return 201, {"id": upload.id, "chunk_size": upload.chunk_size, "next_index": 0}
        if action == "status":
            return 200, store.get(groups[0]).public()
        if action == "chunk":
            if environ.get("CONTENT_LENGTH") in (None, ""):
                raise UploadError(411, "Content-Length is required.")
            upload = store.put(groups[0], int(groups[1]), stream.read, length)
            return 200, {"received": upload.received, "next_index": upload.next_index}
        return 200, store.finish(groups[0]).public()

    return app
