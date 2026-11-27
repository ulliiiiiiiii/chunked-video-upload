import hashlib
import io
import json
import threading
from wsgiref.simple_server import WSGIRequestHandler, make_server
from wsgiref.util import setup_testing_defaults

from chunked_upload.app import make_app
from chunked_upload.client import Client, upload
from chunked_upload.store import Store

VIDEO = {"duration": 1.0, "width": 320, "height": 180, "codec": "h264", "audio": False}


def app_for(tmp_path, token=""):
    return make_app(Store(tmp_path, chunk_size=8, max_size=1000, probe=lambda path: dict(VIDEO)), token)


def call(app, method, path, body=b"", headers=None):
    environ = {"REQUEST_METHOD": method, "PATH_INFO": path, "CONTENT_LENGTH": str(len(body)),
               "wsgi.input": io.BytesIO(body)} | (headers or {})
    setup_testing_defaults(environ)
    seen = {}
    data = b"".join(app(environ, lambda status, hdrs: seen.update(status=int(status.split()[0]), headers=hdrs)))
    ctype = dict(seen["headers"])["Content-Type"]
    return seen["status"], json.loads(data) if ctype == "application/json" else data


def test_the_three_steps_over_http(tmp_path):
    app = app_for(tmp_path)
    body = b"0123456789abcdefXYZ"
    status, started = call(app, "POST", "/uploads", json.dumps({"size": len(body), "name": "x.mp4"}).encode())
    assert status == 201 and started["chunk_size"] == 8
    uid = started["id"]
    assert call(app, "PUT", f"/uploads/{uid}/chunks/1", body[8:16])[1] == {
        "error": "Piece out of order.", "expected": 0, "received": 0}
    for i in range(3):
        assert call(app, "PUT", f"/uploads/{uid}/chunks/{i}", body[i * 8:(i + 1) * 8])[0] == 200
    assert call(app, "GET", f"/uploads/{uid}")[1]["next_index"] == 3
    status, done = call(app, "POST", f"/uploads/{uid}/finish")
    assert status == 200 and done["state"] == "ready" and done["meta"]["sha256"] == hashlib.sha256(body).hexdigest()
    assert "sha256_expected" not in done


def test_errors_and_the_token(tmp_path):
    app = app_for(tmp_path, token="letmein")
    assert call(app, "POST", "/uploads", b'{"size": 5}')[0] == 401
    auth = {"HTTP_AUTHORIZATION": "Bearer letmein"}
    assert call(app, "POST", "/uploads", b"not json", auth)[0] == 400
    assert call(app, "POST", "/uploads", b"[1]", auth)[0] == 400
    assert call(app, "GET", "/uploads", b"", auth)[0] == 405
    assert call(app, "GET", "/uploads/../../etc", b"", auth)[0] == 404
    assert call(app, "GET", "/uploads/" + "a" * 32 + "\n", b"", auth)[0] == 404
    status, _ = call(app, "POST", "/uploads", b"", auth | {"CONTENT_LENGTH": "-1"})
    assert status == 400
    assert call(app, "GET", "/", b"")[0] == 200  # the demo page needs no token
    assert b"uploadFile" in call(app, "GET", "/upload.js")[1]


def test_client_resumes_an_upload_that_broke_off(tmp_path):
    source = tmp_path / "clip.mp4"
    source.write_bytes(bytes(range(256)) * 3)
    WSGIRequestHandler.log_message = lambda *args: None
    server = make_server("localhost", 0, app_for(tmp_path / "server"))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        client = Client(f"http://localhost:{server.server_port}")
        size = source.stat().st_size
        _, started = client.call("POST", "/uploads", json.dumps({"size": size, "name": "clip.mp4"}).encode())
        client.call("PUT", f"/uploads/{started['id']}/chunks/0", source.read_bytes()[:8], "application/octet-stream")
        result = upload(source, client, started["id"], progress=lambda line: None)
        assert result["state"] == "ready" and result["received"] == size
        assert (tmp_path / "server" / result["file"]).read_bytes() == source.read_bytes()
        whole = upload(source, client, progress=lambda line: None)  # a fresh upload announces the checksum
        assert whole["meta"]["sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()
    finally:
        server.shutdown()
        server.server_close()
