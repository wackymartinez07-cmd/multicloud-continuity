import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

from src.controller import Controller, Corrupt, Unavailable


class Reader(BaseHTTPRequestHandler):
    def do_GET(self):
        # Serialize the failure streak in this reader. Other readers have their own.
        if self.path == '/ready':
            self.send_response_only(204)
            self.end_headers()
            return
        if self.path != '/current':
            self.send_error(404)
            return
        try:
            pointer, data, outcome, corrupt = self.server.controller.current()
        except Unavailable as exc:
            data = b''
            corrupt = isinstance(exc, Corrupt)
            self.send_response_only(503)
            self.send_header('X-Outcome', 'corrupt' if corrupt else 'unavailable')
        else:
            self.send_response_only(200)
            self.send_header('X-Active', pointer.active)
            self.send_header('X-Epoch', str(pointer.epoch))
            self.send_header('X-Outcome', outcome)
        self.send_header('X-Checksum-Failures', str(int(corrupt)))
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class LocalServer(HTTPServer):
    allow_reuse_address = True


if __name__ == '__main__':
    port = int(sys.argv[1])
    if port not in (8200, 8101):
        sys.exit('unexpected reader port')
    with LocalServer(('127.0.0.1', port), Reader) as server:
        server.controller = Controller()
        server.serve_forever()
