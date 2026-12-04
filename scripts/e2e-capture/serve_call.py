"""Serve the mock call audio (call.wav) with CORS for call_capture_flow.py: python serve_call.py <folder>"""
import functools, http.server, sys


class Handler(http.server.SimpleHTTPRequestHandler):
    def end_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        super().end_headers()


folder = sys.argv[1] if len(sys.argv) > 1 else "."
http.server.ThreadingHTTPServer(("127.0.0.1", 8200), functools.partial(Handler, directory=folder)).serve_forever()
