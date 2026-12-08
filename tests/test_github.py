import http.server
import socketserver
import threading
import unittest

from yesb.github import GitHub


def serve(test, handle):
    """A local HTTP server answering GET with handle(request); returns its port."""

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            handle(self)

        def log_message(self, *args):
            pass

    server = socketserver.TCPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    test.addCleanup(server.server_close)
    test.addCleanup(server.shutdown)
    return server.server_address[1]


class GitHubTests(unittest.TestCase):
    def test_the_token_stays_off_the_host_an_asset_redirects_to(self):
        received = {}

        def asset(request):
            received["asset"] = request.headers.get("Authorization")
            request.send_response(200)
            request.end_headers()
            request.wfile.write(b"content")

        asset_port = serve(self, asset)

        def api(request):
            received["api"] = request.headers.get("Authorization")
            request.send_response(302)
            request.send_header("Location", f"http://localhost:{asset_port}/asset")
            request.end_headers()

        api_port = serve(self, api)
        body = GitHub("o/r", "token")._request("GET", f"http://127.0.0.1:{api_port}/asset")

        self.assertEqual(body, b"content")
        self.assertEqual(received, {"api": "Bearer token", "asset": None})
