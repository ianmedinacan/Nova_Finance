"""
services/api_server.py
----------------------
API privada y pequeña para que el orbe de tu PC se conecte al servidor.

  GET  /api/health                 -> {"ok": true}            (sin token)
  GET  /api/mood                   -> ánimo de tu lista
  GET  /api/events?since=<id>      -> alertas nuevas desde <id> (since=-1: solo el último id)
  POST /api/command {"text": "/lista"} -> {"reply": "..."}

Todas (menos health) piden el encabezado  Authorization: Bearer <API_TOKEN>.
Recomendado: no abrir el puerto a internet y usar Tailscale (ver DEPLOY.md).
"""

import hmac
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from config import settings


def make_handler(core, token: str):
    class Handler(BaseHTTPRequestHandler):
        server_version = "Nova/3"

        def log_message(self, fmt, *args):     # silencio en consola
            pass

        def _json(self, code: int, payload: dict):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _authorized(self) -> bool:
            got = self.headers.get("Authorization", "")
            return bool(token) and hmac.compare_digest(got, f"Bearer {token}")

        def do_GET(self):
            url = urlparse(self.path)
            if url.path == "/api/health":
                return self._json(200, {"ok": True})
            if not self._authorized():
                return self._json(401, {"error": "unauthorized"})
            if url.path == "/api/mood":
                return self._json(200, core.mood_state())
            if url.path == "/api/events":
                try:
                    since = int(parse_qs(url.query).get("since", ["0"])[0])
                except ValueError:
                    since = 0
                events = core.events_since(max(since, 0)) if since >= 0 else []
                last = core.events[-1]["id"] if core.events else 0
                return self._json(200, {"events": events, "last_id": last})
            return self._json(404, {"error": "not found"})

        def do_POST(self):
            url = urlparse(self.path)
            if not self._authorized():
                return self._json(401, {"error": "unauthorized"})
            if url.path != "/api/command":
                return self._json(404, {"error": "not found"})
            try:
                n = int(self.headers.get("Content-Length", "0"))
                data = json.loads(self.rfile.read(min(n, 20000)) or b"{}")
                text = str(data.get("text", "")).strip()
            except Exception:
                return self._json(400, {"error": "bad request"})
            if not text.startswith("/"):
                return self._json(400, {"error": "solo comandos /"})
            reply = core.command(text, origin="api")
            if reply is None:
                return self._json(200, {"unknown": True})
            return self._json(200, {"reply": reply})

    return Handler


class ApiServer:
    def __init__(self, core):
        self.core = core
        self._httpd = None

    def start(self) -> bool:
        if not settings.API_TOKEN:
            return False
        if len(settings.API_TOKEN) < 24:
            print("[API] API_TOKEN muy corto (mín. 24 caracteres). API desactivada.")
            return False
        self._httpd = ThreadingHTTPServer((settings.API_BIND, settings.API_PORT),
                                          make_handler(self.core, settings.API_TOKEN))
        threading.Thread(target=self._httpd.serve_forever, daemon=True, name="api").start()
        print(f"[API] escuchando en {settings.API_BIND}:{settings.API_PORT}")
        return True

    def stop(self):
        if self._httpd:
            self._httpd.shutdown()
