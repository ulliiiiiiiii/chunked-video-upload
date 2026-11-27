"""chunked-upload serve | send"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from socketserver import ThreadingMixIn
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from . import __version__
from .app import make_app
from .client import Client, ClientError, upload
from .store import MIB, Store


class ThreadingWSGIServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True


class QuietHandler(WSGIRequestHandler):
    timeout = 60  # a client that stops sending mid-piece frees its upload again after a minute

    def log_message(self, format, *args):  # signature of BaseHTTPRequestHandler
        sys.stderr.write(f"{self.command} {self.path}\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="chunked-upload", description="Large video uploads in pieces.")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="run the upload server with a small demo page")
    serve.add_argument("--root", type=Path, default=Path("uploads"), help="folder for uploads (default: uploads)")
    serve.add_argument("--host", default="localhost")
    serve.add_argument("--port", type=int, default=8793)
    serve.add_argument("--chunk-mb", type=int, default=50, help="piece size in MB (default: 50)")
    serve.add_argument("--max-mb", type=int, default=4096, help="largest file in MB (default: 4096)")
    clean = sub.add_parser("cleanup", help="remove unfinished or failed uploads that saw no activity")
    clean.add_argument("--root", type=Path, default=Path("uploads"))
    clean.add_argument("--hours", type=float, default=48, help="idle for longer than this (default: 48)")
    send = sub.add_parser("send", help="upload a file")
    send.add_argument("file", type=Path)
    send.add_argument("--url", default="http://localhost:8793")
    send.add_argument("--resume", metavar="ID", default="", help="continue the upload with this id")
    args = parser.parse_args(argv)
    token = os.environ.get("UPLOAD_TOKEN", "")
    if args.command == "serve":
        store = Store(args.root, chunk_size=args.chunk_mb * MIB, max_size=args.max_mb * MIB)
        server = make_server(args.host, args.port, make_app(store, token), ThreadingWSGIServer, QuietHandler)
        print(f"chunked-upload: http://{args.host}:{server.server_port}/ storing in {args.root}"
              + (" (token required)" if token else ""), flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        return 0
    if args.command == "cleanup":
        removed = Store(args.root).cleanup(args.hours * 3600)
        print(f"{len(removed)} unfinished upload(s) removed")
        return 0
    try:
        result = upload(args.file, Client(args.url, token), args.resume)
    except (ClientError, OSError) as exc:
        print(f"chunked-upload: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
