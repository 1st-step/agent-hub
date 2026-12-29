"""An HTTP bridge to guest loopback, available only while this command runs."""
import http.client
import io
import secrets
import subprocess
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http.cookies import SimpleCookie


def browser_host(port):
    # Cookies are scoped by host, not port. Give every browser session a
    # different loopback hostname, even when several workspaces are open.
    return f"hub-{secrets.token_hex(16)}.localhost:{port}"


class Buffer:
    def __init__(self, data):
        self.data = data

    def makefile(self, *args):
        return io.BytesIO(self.data)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # Do not log the browser access key or thread identifiers.

    def setup(self):
        self.request.settimeout(20)
        super().setup()

    def handle_request(self):
        host = self.server.host
        if self.headers.get("Host") != host or not self.path.startswith("/") or self.path.startswith("//"):
            return self.send_error(403)
        if self.command == "GET" and secrets.compare_digest(self.path.encode(), ("/access/" + self.server.key).encode()):
            self.send_response(303)
            self.send_header("Location", "/")
            self.send_header("Set-Cookie", "HubAccess=" + self.server.key + "; HttpOnly; SameSite=Strict; Path=/")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        cookie = SimpleCookie()
        cookie.load(self.headers.get("Cookie", ""))
        if "HubAccess" not in cookie or not secrets.compare_digest(cookie["HubAccess"].value.encode(), self.server.key.encode()):
            return self.send_error(403, "Open the private link printed by hubctl")
        if self.command == "POST" and self.headers.get("Origin") != "http://" + host:
            return self.send_error(403)
        size = self.headers.get("Content-Length", "0")
        if not size.isascii() or not size.isdigit() or len(size) > 8 or int(size) > 8_388_608 or self.headers.get("Transfer-Encoding"):
            return self.send_error(413)
        backend = f"127.0.0.1:{self.server.remote_port}"
        headers = [f"{self.command} {self.path} HTTP/1.0", f"Host: {backend}", f"Content-Length: {size}"]
        for name in ("Content-Type", "Origin", "X-Hub-Token", "X-Hub-Local", "Accept", "Sec-Fetch-Dest"):
            val = self.headers.get(name)
            if name == "Origin" and val == "http://" + host:
                val = "http://" + backend
            if val and "\n" not in val and "\r" not in val:
                headers.append(f"{name}: {val}")
        raw = ("\r\n".join(headers) + "\r\n\r\n").encode("latin1") + self.rfile.read(int(size))
        try:
            guest = self.server.guest
            guest.check()
            data = guest.python("relay", str(self.server.remote_port), input=raw,
                                capture_output=True, timeout=310).stdout
            response = http.client.HTTPResponse(Buffer(data))
            response.begin()
            body = response.read()
        except (OSError, ValueError, http.client.HTTPException, subprocess.SubprocessError):
            return self.send_error(502, "Guest unavailable. Check status before retrying.")
        self.send_response(response.status)
        for key in ("Content-Type", "Content-Security-Policy", "X-Content-Type-Options"):
            if response.getheader(key):
                self.send_header(key, response.getheader(key))
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = handle_request


def serve(guest, port, no_browser, remote=8765):
    guest.check()
    guest.health(remote)
    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        server.guest, server.key, server.remote_port = guest, secrets.token_urlsafe(32), remote
        server.host = browser_host(server.server_port)
        link = f"http://{server.host}/access/{server.key}"
        print("Личная ссылка на время работы команды. Не пересылайте её. Ctrl+C закрывает доступ.", flush=True)
        print(link, flush=True)
        if not no_browser:
            webbrowser.open(link)
        server.serve_forever()
