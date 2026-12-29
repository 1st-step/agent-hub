"""HTTP interface for the loopback-only Agent Hub workspace."""
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import secrets
import sqlite3
from urllib.parse import parse_qs, urlsplit

from . import discipline


class Handler(BaseHTTPRequestHandler):
    server_version = "AgentHub"

    def log_message(self, fmt, *args):
        pass

    def reply(self, status, data, content_type="application/json"):
        body = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        self.end_headers()
        self.wfile.write(body)

    def handle_call(self, mutate):
        host = self.headers.get("Host", "")
        if not re.fullmatch(r"(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]{1,5})?", host):
            return self.reply(403, {"error": "Разрешён локальный адрес."})
        try:
            url = urlsplit(self.path)
            if mutate:
                if (self.headers.get("Origin") != "http://" + host
                        or not hmac.compare_digest(self.headers.get("X-Hub-Token", "").encode(), self.server.token.encode())):
                    return self.reply(403, {"error": "Обновите страницу и повторите."})
                if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                    return self.reply(415, {"error": "Требуется JSON."})
                length = int(self.headers.get("Content-Length", "0"))
                if not 1 <= length <= 100000:
                    return self.reply(413, {"error": "Слишком большой запрос."})
                data = json.loads(self.rfile.read(length))
                if not isinstance(data, dict) or not url.path.startswith("/api/"):
                    raise ValueError()
                return self.reply(200, self.server.store.mutate(url.path[5:], data))
            return self.read_route(url)
        except KeyError:
            self.reply(404, {"error": "Запись не найдена."})
        except (OSError, ValueError, RecursionError, sqlite3.Error) as exc:
            msg = str(exc) if isinstance(exc, ValueError) and type(exc) is ValueError else ""
            self.reply(400, {"error": msg or "Проверьте данные или выберите другое имя."})

    def read_route(self, url):
        store = self.server.store
        if url.path == "/api/health":
            return self.reply(200, {"ok": True})
        if url.path == "/api/discipline":
            return self.reply(200, {"instructions": discipline.instructions(), "sections": discipline.sections()})
        if url.path == "/api/monitor":
            return self.reply(200, discipline.monitor(store.root))
        if url.path == "/api/workspace":
            return self.reply(200, {**store.summary(), "token": self.server.token})
        args = parse_qs(url.query)
        if url.path == "/api/project":
            return self.reply(200, store.project(args["id"][0]))
        if url.path == "/api/thread":
            return self.reply(200, store.thread(args["id"][0]))
        assets = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
                  "/style.css": ("style.css", "text/css")}
        filename, mime = assets[url.path]
        return self.reply(200, (Path(__file__).parent / "web" / filename).read_bytes(), mime)

    def do_POST(self):
        self.handle_call(True)

    def do_GET(self):
        self.handle_call(False)


def create_server(store, port):
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.store = store
    server.token = secrets.token_urlsafe(32)
    return server
