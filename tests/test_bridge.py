import http.client
import threading
import unittest
from http.server import ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import Mock

from hub import bridge


class BridgeTest(unittest.TestCase):
    def test_browser_session_isolated_and_forwarded(self):
        with ThreadingHTTPServer(("127.0.0.1", 0), bridge.Handler) as server:
            server.key = "example-only"
            server.remote_port = 8765
            server.guest = Mock()
            server.guest.python.return_value = SimpleNamespace(stdout=b"HTTP/1.0 200 OK\r\n\r\nready")
            server.host = bridge.browser_host(server.server_port)
            self.assertNotEqual(server.host, bridge.browser_host(server.server_port))
            self.assertIn(".localhost:", server.host)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                def send(path, host=server.host, method="GET", **headers):
                    conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
                    conn.request(method, path, headers={"Host": host, **headers})
                    r = conn.getresponse()
                    r.read()
                    conn.close()
                    return r
                self.assertEqual(send("/").status, 403)
                self.assertEqual(send("/access/" + server.key, "127.0.0.1").status, 403)
                first = send("/access/" + server.key)
                self.assertEqual(first.status, 303)
                auth = first.getheader("Set-Cookie")
                self.assertNotIn("Domain", auth)
                self.assertIn("HttpOnly", auth)
                cookie = auth.split(";")[0]
                self.assertEqual(send("/", method="POST", Cookie=cookie, Origin="http://localhost").status, 403)
                self.assertEqual(send("/", method="POST", Cookie=cookie, Origin="http://" + server.host).status, 200)
                raw = server.guest.python.call_args.kwargs["input"]
                self.assertIn(b"Origin: http://127.0.0.1:8765\r\n", raw)
                self.assertNotIn(server.key.encode(), raw)
            finally:
                server.shutdown()
