"""Forward Codex Responses traffic and explicitly select Standard API serving."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import http.client
import json
import sys
from urllib.parse import urlsplit

upstream = urlsplit(sys.argv[1])
port = int(sys.argv[2])
tier = sys.argv[3]


class Forwarder(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == '/ready':
            self.send_response(204)
            self.end_headers()
        elif self.path.startswith('/v1/models'):
            self.forward()
        else:
            self.send_error(404)

    def do_POST(self):
        if urlsplit(self.path).path not in ('/v1/responses', '/v1/responses/compact'):
            self.send_error(404)
            return
        raw = self.rfile.read(int(self.headers['Content-Length']))
        data = json.loads(raw)
        data['service_tier'] = tier
        self.forward(json.dumps(data).encode())

    def forward(self, data=None):
        headers = {name: value for name, value in self.headers.items()
                   if name.lower() not in {'connection','content-length','host','transfer-encoding','accept-encoding'}}
        headers['Accept-Encoding'] = 'identity'
        connection_type = http.client.HTTPSConnection if upstream.scheme == 'https' else http.client.HTTPConnection
        connection = connection_type(upstream.hostname, upstream.port, timeout=600)
        try:
            path = upstream.path.rstrip('/') + self.path.removeprefix('/v1')
            connection.request(self.command, path, body=data, headers=headers)
            response = connection.getresponse()
            self.send_response(response.status)
            for name, value in response.getheaders():
                if name.lower() not in {'connection','date','server','transfer-encoding'}:
                    self.send_header(name, value)
            self.end_headers()
            while chunk := response.read1(65536):
                self.wfile.write(chunk)
                self.wfile.flush()
        finally:
            connection.close()

    def log_message(self, format, *args):
        # Leave request headers and bodies out of infra logs.
        pass


ThreadingHTTPServer(('127.0.0.1',port),Forwarder).serve_forever()
