"""Forward real HTTP traffic or refuse it. Only the drill can change a gate."""
from contextlib import ExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Barrier, Thread
from urllib.parse import urlsplit

from sandbox import AWS, AZURE, GATES, GCP, request

HOP = {'connection', 'content-length', 'transfer-encoding', 'keep-alive', 'proxy-connection', 'expect'}


class Forward(BaseHTTPRequestHandler):
    def forward(self):
        gate = self.server
        if not gate.available:
            self.send_error(503, 'path unavailable')
            gate.trace.append((self.command, self.path, 503))
            return
        if not self.path.startswith('/') or self.path.startswith('//') or 'Transfer-Encoding' in self.headers:
            self.send_error(400)
            return
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP}
        length = int(self.headers.get('Content-Length', '0'))
        payload = self.rfile.read(length) if length else None
        # Hold both real conditional writes until both readers have verified the standby.
        if gate.race and self.command == 'POST' and self.path.startswith('/upload/storage/'):
            gate.race.wait(timeout=10)
        code, raw, returned = request(self.command, gate.upstream + self.path, payload, headers)
        gate.trace.append((self.command, self.path, code))
        self.send_response_only(code)
        for name, value in returned.items():
            if name not in HOP:
                self.send_header(name, value)
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    do_GET = do_POST = do_PUT = do_DELETE = forward

    def log_message(self, *args):
        pass


class Gate(ThreadingHTTPServer):
    def __init__(self, name, upstream):
        self.upstream = upstream
        self.available = True
        self.trace = []
        self.race = None
        super().__init__(('127.0.0.1', urlsplit(GATES[name]).port), Forward)

    @contextmanager
    def outage(self):
        self.available = False
        try:
            yield
        finally:
            self.available = True

    @contextmanager
    def competing_writes(self):
        self.race = Barrier(2)
        try:
            yield
        finally:
            self.race = None


@contextmanager
def gates():
    with ExitStack() as stack:
        active = {}
        for name, target in [('aws', AWS), ('azure', AZURE), ('gcp', GCP)]:
            gate = stack.enter_context(Gate(name, target))
            thread = Thread(target=gate.serve_forever, args=(0.05,))
            thread.start()
            stack.callback(thread.join)
            stack.callback(gate.shutdown)
            active[name] = gate
        yield active
