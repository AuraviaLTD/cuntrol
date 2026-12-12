"""Authenticated local origin for the embedded opencode interface.

The lane server binds to loopback and is protected by a password this process
generated. The browser never learns it: Cuntrol checks its own session cookie
and adds the lane credential upstream. opencode therefore needs no open port
of its own, and nothing is exposed to the tailnet by embedding it.

Why a sibling port instead of a path under the cockpit: opencode's interface
resolves its router, its `/api/...` calls and its assets from the origin root.
Mounted under a path it loads but renders nothing — the unmodified upstream
server behaves identically at any non-root path, so this is a property of that
application, not of the proxy. Each lane therefore gets its own loopback port,
which Cuntrol owns, authenticates and frames. Cookies are not port-scoped, so
the existing owner session still applies, and one Tailscale mapping per lane
makes the same interface reachable on a phone.

The proxy is a transport. It adds no route, rewrites no payload and grants no
authority the owner does not already have in the cockpit.
"""
import http.client
import hmac
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOP_BY_HOP = {'connection', 'keep-alive', 'proxy-authenticate', 'proxy-authorization',
              'te', 'trailers', 'transfer-encoding', 'upgrade', 'content-length'}
STREAM_CHUNK = 8 * 1024
MAX_BODY_BYTES = 64 * 1024 * 1024
UPSTREAM_TIMEOUT_SECONDS = 300
METHODS = ('GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS')


class LaneOrigin:
    """One authenticated loopback origin in front of one lane server."""

    def __init__(self, lane, session, port=0, frame_origins=()):
        self.lane = lane
        self.session = session
        self.frame_origins = tuple(frame_origins)
        self.server = ThreadingHTTPServer(('127.0.0.1', port), self._handler())
        self.server.daemon_threads = True
        self.port = self.server.server_port
        self._thread = None

    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
            self._thread.start()
        return self.port

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def origin(self):
        return f'http://127.0.0.1:{self.port}'

    def authorized(self, handler):
        cookies = handler.headers.get('Cookie', '').split(';')
        if callable(self.session):
            # The cockpit decides: an owner device session (cuntrol/devices.py) or the
            # owner's shared session from before. A member's session never opens a lane.
            return any(name.strip() in ('cuntrol', 'worksignal') and value and self.session(value.strip())
                       for name, _, value in (c.partition('=') for c in cookies))
        return any(hmac.compare_digest(c.strip(), name + '=' + self.session)
                   for c in cookies for name in ('cuntrol', 'worksignal'))

    def allowed_context(self, handler):
        """Reject a request driven by an unrelated site.

        The session cookie is sent to this port by any page that can reach it,
        so cookie possession alone is not evidence of owner intent. Only the
        cockpit's own frame and this origin itself may act here.
        """
        site = handler.headers.get('Sec-Fetch-Site')
        if site is None:
            # Pre-Fetch-Metadata clients: fall back to an explicit Origin check
            # and allow a plain top-level navigation, which carries no Origin.
            origin = handler.headers.get('Origin')
            return origin is None or origin == self.origin() or origin in self.frame_origins
        if site in ('same-origin', 'same-site'):
            return True
        return site == 'none' and handler.command == 'GET'

    def _handler(self):
        origin = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *_):
                pass  # Prompts and answers can contain private information.

            def json(self, status, body):
                data = json.dumps(body, ensure_ascii=False).encode()
                self.send_response(status)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.send_header('Content-Length', str(len(data)))
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                self.wfile.write(data)

            def dispatch(self):
                if self.path.split('?')[0] == '/site.webmanifest':
                    # The browser fetches a manifest without credentials, and an
                    # embedded frame must not advertise a second installable app
                    # beside the cockpit's own.
                    return self.json(404, {'error': 'Kein Manifest in der eingebetteten Ansicht.'})
                if not origin.authorized(self):
                    return self.json(401, {'error': 'Bitte zuerst im Cockpit anmelden.'})
                if not origin.allowed_context(self):
                    return self.json(403, {'error': 'Diese Anfrage kommt nicht aus dem Arbeitsraum.'})
                lane = origin.lane
                if not lane.running():
                    lane.health()
                if not lane.running():
                    return self.json(503, {'error': 'Diese Lane ist gerade nicht erreichbar.'})
                length = int(self.headers.get('Content-Length', '0') or 0)
                if length > MAX_BODY_BYTES:
                    return self.json(413, {'error': 'Die Anfrage ist zu groß.'})
                body = self.rfile.read(length) if length else None
                if self.headers.get('Upgrade', '').lower() == 'websocket':
                    return origin.tunnel(self, lane)
                return origin.forward(self, lane, body)

            for name in METHODS:
                locals()['do_' + name] = lambda self: self.dispatch()

        return Handler

    # ---- transport ---------------------------------------------------------

    def _upstream_headers(self, handler, body):
        headers = {}
        for name, value in handler.headers.items():
            lowered = name.lower()
            # The cockpit session cookie authenticates the owner here and has no
            # meaning upstream; forwarding it would hand it to another process.
            if lowered in HOP_BY_HOP or lowered in ('cookie', 'host', 'authorization'):
                continue
            headers[name] = value
        # An attached server the owner started may have no credential at all.
        authorization = self.lane.authorization()
        if authorization:
            headers['Authorization'] = authorization
        headers['Host'] = f'127.0.0.1:{self.lane.port}'
        if body is not None:
            headers['Content-Length'] = str(len(body))
        return headers

    def forward(self, handler, lane, body):
        connection = http.client.HTTPConnection('127.0.0.1', lane.port, timeout=UPSTREAM_TIMEOUT_SECONDS)
        try:
            connection.request(handler.command, handler.path, body=body,
                               headers=self._upstream_headers(handler, body))
            response = connection.getresponse()
            if 'text/event-stream' in response.getheader('Content-Type', ''):
                return self._stream(handler, response)
            payload = response.read(MAX_BODY_BYTES)
            handler.send_response(response.status)
            for name, value in response.getheaders():
                if name.lower() not in HOP_BY_HOP | {'content-security-policy'}:
                    handler.send_header(name, value)
            # Keep the embedded interface inside this cockpit. It is an owner
            # tool in a private frame, never a page other sites may embed.
            ancestors = ' '.join(("'self'",) + self.frame_origins)
            handler.send_header('Content-Security-Policy', f'frame-ancestors {ancestors}')
            handler.send_header('Content-Length', str(len(payload)))
            handler.end_headers()
            if handler.command != 'HEAD':
                handler.wfile.write(payload)
        except (http.client.HTTPException, OSError):
            try:
                handler.json(502, {'error': 'Die Lane hat die Anfrage nicht beantwortet.'})
            except OSError:
                pass
        finally:
            connection.close()

    def _stream(self, handler, response):
        """Pass a live event stream through without buffering it."""
        handler.send_response(response.status)
        handler.send_header('Content-Type', 'text/event-stream')
        handler.send_header('Cache-Control', 'no-store')
        handler.send_header('Connection', 'close')
        handler.end_headers()
        try:
            while True:
                chunk = response.read1(STREAM_CHUNK)
                if not chunk:
                    break
                handler.wfile.write(chunk)
                handler.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            handler.close_connection = True

    def tunnel(self, handler, lane):
        """Relay a WebSocket upgrade, used by the interface's terminal view."""
        try:
            upstream = socket.create_connection(('127.0.0.1', lane.port), timeout=30)
        except OSError:
            return handler.json(502, {'error': 'Die Lane hat die Verbindung abgelehnt.'})
        try:
            lines = [f'GET {handler.path} HTTP/1.1', f'Host: 127.0.0.1:{lane.port}']
            if lane.authorization():
                lines.append(f'Authorization: {lane.authorization()}')
            for name, value in handler.headers.items():
                if name.lower() not in ('host', 'authorization', 'cookie'):
                    lines.append(f'{name}: {value}')
            upstream.sendall(('\r\n'.join(lines) + '\r\n\r\n').encode())
            handler.close_connection = True
            downstream = handler.connection
            done = threading.Event()

            def pump(source, target):
                try:
                    while not done.is_set():
                        data = source.recv(STREAM_CHUNK)
                        if not data:
                            break
                        target.sendall(data)
                except OSError:
                    pass
                finally:
                    done.set()
                    for sock in (source, target):
                        try:
                            sock.shutdown(socket.SHUT_RDWR)
                        except OSError:
                            pass

            upward = threading.Thread(target=pump, args=(downstream, upstream), daemon=True)
            upward.start()
            pump(upstream, downstream)
            upward.join(timeout=5)
        except OSError:
            pass
        finally:
            upstream.close()


class LaneOrigins:
    """The authenticated origin of every configured opencode lane."""

    def __init__(self, pool, session, frame_origins=()):
        self.origins = {}
        self.pool = pool
        self.session = session
        self.frame_origins = tuple(o for o in frame_origins if o)

    def ensure(self, lane_id):
        lane = self.pool.get(lane_id) if self.pool else None
        if lane is None:
            return None
        if lane_id not in self.origins:
            origin = LaneOrigin(lane, self.session, frame_origins=self.frame_origins)
            origin.start()
            self.origins[lane_id] = origin
        return self.origins[lane_id]

    def snapshot(self):
        return {lane_id: origin.origin() for lane_id, origin in self.origins.items()}

    def close(self):
        for origin in self.origins.values():
            origin.close()
        self.origins.clear()
