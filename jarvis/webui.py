"""The HUD, served only to this PC (http://127.0.0.1:8765).

Security: it listens on 127.0.0.1 only (not your network), rejects requests whose Host
isn't this PC (stops DNS-rebinding tricks), rejects other websites (Origin check), and
every action needs a random session key. Only a page opened with a one-time ticket gets a key,
so another program cannot get one by reading the page address."""
import json
import queue
import secrets
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import assistants, config, hud_access, images, secure, vision

UI_FILE = Path(__file__).with_name("ui.html")
CC_DIR = Path(__file__).with_name("static") / "cc"
REQUEST_BODY_TIMEOUT = 10
TICKET_SECONDS = 60


class SessionManager:
    """Short-lived, revocable per-HUD session token manager with expiration."""

    def __init__(self, ttl_seconds: int = 14400) -> None:
        self.ttl_seconds = max(60, min(int(ttl_seconds), 86400))
        self._lock = threading.Lock()
        self._sessions: dict[str, float] = {}
        self._revoked: set[str] = set()
        self._tickets: dict[str, float] = {}

    def issue(self, *, now: float | None = None) -> str:
        with self._lock:
            return self._add(time.monotonic() if now is None else float(now))

    def _add(self, ts: float) -> str:
        """Create a session. Call with the lock held."""
        tok = secrets.token_urlsafe(24)
        self._sessions = {t: exp for t, exp in self._sessions.items() if exp >= ts}
        self._sessions[tok] = ts + self.ttl_seconds
        return tok

    def ticket(self, *, now: float | None = None) -> str:
        """A short-lived code that signs in one page, once."""
        ts = time.monotonic() if now is None else float(now)
        code = secrets.token_urlsafe(24)
        with self._lock:
            self._tickets = {t: exp for t, exp in self._tickets.items() if exp >= ts}
            self._tickets[code] = ts + TICKET_SECONDS
        return code

    def redeem(self, code: str, *, now: float | None = None) -> str | None:
        """Swap a ticket for a session key. Returns None when the ticket is unknown, used or too old.

        Both happen under one lock. `revoke_all` therefore sees either the ticket or the session, never neither.
        """
        with self._lock:
            ts = time.monotonic() if now is None else float(now)
            expires = self._tickets.pop(code, None)
            return self._add(ts) if expires is not None and ts <= expires else None

    def validate(self, candidate: str, *, now: float | None = None) -> bool:
        if not candidate:
            return False
        ts = time.monotonic() if now is None else float(now)
        with self._lock:
            if candidate in self._revoked:
                return False
            for tok, exp in list(self._sessions.items()):
                if secrets.compare_digest(candidate, tok):
                    if ts > exp:
                        self._sessions.pop(tok, None)
                        return False
                    return True
        return False

    def revoke(self, token: str) -> bool:
        with self._lock:
            existed = token in self._sessions
            self._sessions.pop(token, None)
            self._revoked.add(token)
        if existed:
            secure.audit("sentinel_session_revoked", {"scope": "single"})
        return existed

    def revoke_all(self) -> int:
        with self._lock:
            count = len(self._sessions)
            self._revoked.update(self._sessions.keys())
            self._sessions.clear()
            self._tickets.clear()
        secure.audit("sentinel_session_revoked", {"scope": "all", "count": count})
        return count

    def active_count(self, *, now: float | None = None) -> int:
        ts = time.monotonic() if now is None else float(now)
        with self._lock:
            return sum(1 for t, exp in self._sessions.items() if t not in self._revoked and ts <= exp)


class EventBus:
    def __init__(self):
        self._subs = []
        self._lock = threading.Lock()

    def publish(self, kind, data):
        with self._lock:
            for q in list(self._subs):
                q.put({"kind": kind, "data": data})

    def subscribe(self):
        q = queue.Queue()
        with self._lock:
            self._subs.append(q)
        return q

    def unsubscribe(self, q):
        with self._lock:
            if q in self._subs:
                self._subs.remove(q)


def serve(app, port: int):
    bus = app.bus
    ttl = int((getattr(app, "cfg", {}) or {}).get("session_ttl_seconds", 14400))
    sessions = SessionManager(ttl_seconds=ttl)
    if hasattr(app, "attach_session_manager"):
        app.attach_session_manager(sessions)
    auth_limiter = secure.RateLimiter()
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    allowed_origins = {f"http://{h}" for h in allowed_hosts}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body: bytes, ctype):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            if code >= 400:
                self.send_header("Connection", "close")
            self.end_headers()
            try:
                self.wfile.write(body)
                self.wfile.flush()
                if code >= 400:
                    # Half-close write side first so Windows delivers 4xx responses cleanly instead of TCP RST.
                    self.close_connection = True
                    try:
                        self.connection.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

        def _json(self, obj, code=200):
            self._send(code, json.dumps(obj).encode(), "application/json")

        def _host_ok(self):
            return self.headers.get("Host", "") in allowed_hosts

        def _authed(self):
            origin = self.headers.get("Origin")
            if origin and origin not in allowed_origins:
                return False
            key = self.headers.get("X-Jarvis-Key", "")
            return sessions.validate(key)

        def _refuse(self):
            """Answer a request without a valid key. Valid keys are checked first, so this cannot lock out the owner."""
            if auth_limiter.allow("hud_auth_fail", 30, 60.0):
                return self._json({"error": "forbidden"}, 403)
            if auth_limiter.allow("hud_auth_report", 1, 600.0):
                secure.audit("hud_auth_failures", {"limit": 30, "window_s": 60})
            return self._json({"error": "forbidden"}, 429)

        def _drain_rejected_body(self):
            """Consume only bytes already arriving for a rejected POST before Windows closes it."""
            try:
                self.connection.settimeout(0.2)
                buffered = self.rfile.peek(4096)
                if buffered:
                    self.rfile.read(min(len(buffered), 4096))
            except (OSError, TimeoutError):
                pass

        def do_GET(self):
            if not self._host_ok():
                return self._json({"error": "forbidden"}, 403)
            if self.path == "/api/health":
                origin=self.headers.get("Origin")
                if origin and origin not in allowed_origins:
                    return self._json({"error":"forbidden"},403)
                return self._json({"ok":True,"service":"jarvis"})
            route, _, query = self.path.partition("?")
            if route in ("/", "/open"):
                # The plain address has no key. A page that was signed in keeps its key for a reload.
                key = ""
                if route == "/open":
                    key = sessions.redeem(query.partition("ticket=")[2]) or ""
                theme = app.cfg.get("theme")
                mode = app.cfg.get("mode")
                page = (UI_FILE.read_text(encoding="utf-8").replace("__JARVIS_KEY__", key)
                        .replace("__JARVIS_THEME__", theme if theme in config.THEMES else "hud")
                        .replace("__JARVIS_MODE__", mode if mode in config.MODES else "everyday")
                        .replace("__JARVIS_VIEW__", app.cfg.get("workspace_view") if app.cfg.get("workspace_view") in config.WORKSPACE_VIEWS else "classic")
                        .replace("__JARVIS_TUKI_NAME__", assistants.TUKI_NAME)
                        .replace("__JARVIS_TUKI_FULL_NAME__", assistants.TUKI_FULL_NAME))
                csp = ("default-src 'self'; script-src 'self' 'unsafe-inline'; "
                       "style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' data:")
                body = page.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Content-Security-Policy", csp)
                self.send_header("X-Frame-Options", "DENY")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path == "/command-center" or self.path == "/command-center/":
                cc_index = CC_DIR / "index.html"
                if not cc_index.is_file():
                    return self._json({"error": "Modern Command Center bundle not built yet."}, 503)
                page = (
                    cc_index.read_text(encoding="utf-8")
                    .replace("__JARVIS_THEME__", app.cfg.get("theme") if app.cfg.get("theme") in config.THEMES else "hud")
                )
                csp = ("default-src 'self'; script-src 'self' 'unsafe-inline'; "
                       "style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' data:")
                body = page.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Content-Security-Policy", csp)
                self.send_header("X-Frame-Options", "DENY")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path.startswith("/cc-assets/"):
                rel = self.path[len("/cc-assets/"):].split("?", 1)[0]
                assets = {
                    "cc-app.js": CC_DIR / "assets" / "cc-app.js",
                    "cc-index.css": CC_DIR / "assets" / "cc-index.css",
                }
                target = assets.get(rel)
                if target is None or not target.is_file():
                    return self._json({"error": "not found"}, 404)
                ctype = (
                    "application/javascript; charset=utf-8" if target.suffix == ".js"
                    else "text/css; charset=utf-8" if target.suffix == ".css"
                    else "image/svg+xml" if target.suffix == ".svg"
                    else "application/octet-stream"
                )
                return self._send(200, target.read_bytes(), ctype)
            if self.path.startswith("/api/events"):
                key = self.path.partition("key=")[2]
                if not sessions.validate(key):
                    return self._refuse()
                q = bus.subscribe()  # Before the headers, so a connected page misses no event.
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-cache")
                    self.end_headers()
                    while True:
                        try:
                            line = f"data: {json.dumps(q.get(timeout=15))}\n\n"
                        except queue.Empty:
                            line = ": ping\n\n"
                        if not sessions.validate(key):  # Signed out or expired since the page connected.
                            break
                        self.wfile.write(line.encode())
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass
                finally:
                    bus.unsubscribe(q)
                return
            if not self._authed():
                return self._refuse()
            if self.path in ("/api/scrooge","/api/session","/api/pc-health"):
                operation={"/api/scrooge":app.scrooge_operation,"/api/session":app.session_operation,"/api/pc-health":app.pc_health_operation}[self.path]
                try:self._json(operation())
                except (ValueError,PermissionError,TypeError) as error:self._json({"error":str(error)},403 if isinstance(error,PermissionError) else 400)
            elif self.path == "/api/state":
                self._json(app.state())
            elif self.path == "/api/voices":
                from .voice import installed_voice_names, is_british_voice
                names = installed_voice_names()
                self._json({"voices": names, "british": [v for v in names if is_british_voice(v)]})
            elif self.path == "/api/hardware":
                self._json(app.hardware_operation())
            elif self.path == "/api/audio-devices":
                self._json(app.audio_devices_operation())
            elif self.path == "/api/security":
                self._json(app.security_operation(live_port=port))
            elif self.path == "/api/agents":
                self._json(app.agents_operation())
            elif self.path == "/api/mcp":
                self._json(app.mcp_operation())
            elif self.path == "/api/conversations":
                self._json(app.conversations_operation())
            elif self.path == "/api/projects":
                self._json(app.projects_operation())
            elif self.path == "/api/feeds":
                self._json(app.feeds_operation())
            elif self.path == "/api/memory":
                self._json(app.memory_operation())
            elif self.path == "/api/watches":
                self._json(app.watches_operation())
            elif self.path == "/api/repository":
                self._json(app.repository_operation())
            elif self.path == "/api/recovery":
                self._json(app.recovery_operation())
            elif self.path == "/api/setup":
                self._json(app.settings_operation())
            elif self.path == "/api/wizard":
                self._json(app.wizard_operation())
            elif self.path == "/api/apps":
                self._json(app.apps_operation())
            elif self.path == "/api/extensions":
                self._json(app.extensions_operation())
            elif self.path == "/api/dashboard":
                self._json(app.dashboard())
            elif self.path == "/api/activity":
                self._json(app.activity_operation())
            elif self.path == "/api/workflows":
                self._json(app.workflows_operation())
            elif self.path == "/api/connections":
                self._json(app.connections_operation())
            elif self.path == "/api/models":
                self._json(app.models_operation())
            elif self.path == "/api/provider":
                self._json(app.provider_operation())
            elif self.path == "/api/vitals":
                self._json(app.vitals_operation())
            elif self.path == "/api/providers":
                self._json(app.providers_operation())
            elif self.path == "/api/tools/history":
                self._json(app.tool_history_operation())
            elif self.path == "/api/undo":
                self._json(app.undo_operation())
            elif self.path == "/api/bgtasks":
                self._json(app.bgtasks_operation())
            elif self.path == "/api/monitors":
                self._json(app.monitors_operation())
            elif self.path == "/api/macros":
                self._json(app.macros_operation())
            elif self.path == "/api/daily-summary":
                self._json(app.daily_summary_operation())
            elif self.path == "/api/pro":
                self._json(app.pro_operation())
            elif self.path == "/api/companion":
                self._json(app.companion_operation())
            elif self.path == "/api/geospatial":
                self._json(app.geospatial_operation())
            elif self.path == "/api/voice-studio":
                self._json(app.voice_studio_operation())
            elif self.path == "/api/uia":
                self._json(app.uia_operation())
            elif self.path == "/api/smarthome":
                self._json(app.smarthome_operation())
            elif self.path == "/api/sentinel-ops":
                self._json(app.sentinel_ops_operation())
            elif self.path == "/api/sentinel-shield":
                self._json(app.sentinel_shield_operation())
            elif self.path == "/api/notifications":
                self._json(app.notifications_operation())
            elif self.path == "/api/containers":
                self._json(app.containers_operation())
            elif self.path == "/api/coop-agents":
                self._json(app.coop_agents_operation())
            elif self.path == "/api/office":
                self._json(app.office_operation())
            elif self.path == "/api/catalogue":
                self._json(app.catalogue_operation())
            elif self.path == "/api/tools/catalogue":
                self._json(app.tools_catalogue_operation())
            elif self.path == "/api/arbiter":
                self._json(app.arbiter_operation())
            elif self.path == "/api/guardrail":
                self._json(app.guardrail_operation())
            elif self.path == "/api/bargein":
                self._json(app.bargein_operation())
            elif self.path == "/api/mesh":
                self._json(app.mesh_operation())
            else:
                self._json({"error": "not found"}, 404)

        def do_POST(self):
            if not self._host_ok():
                self._drain_rejected_body()
                return self._json({"error": "forbidden"}, 403)
            if self.path == "/api/open":
                # Only a program that can read this account's files has the key. Browsers always send an Origin here.
                offered = self.headers.get(hud_access.OPENER_HEADER, "")
                if self.headers.get("Origin") or not secrets.compare_digest(offered.encode(), opener_key.encode()):
                    self._drain_rejected_body()
                    return self._refuse()
                return self._json({"ticket": sessions.ticket()})
            if not self._authed():
                self._drain_rejected_body()
                return self._refuse()
            try:
                lengths = self.headers.get_all("Content-Length", [])
                if len(lengths) != 1 or self.headers.get("Transfer-Encoding"):
                    self._drain_rejected_body()
                    return self._json({"error": "one content length required; transfer encoding is unsupported"}, 400)
                length = int(lengths[0])
                limit = (vision.MAX_FRAME_JSON if self.path == "/api/vision/ocr" else
                         images.MAX_UPLOAD_JSON if self.path in ("/api/images/lookup", "/api/documents/preview") else 550_000 if self.path == "/api/scrooge" else 100_000)
                if not 0 <= length <= limit:
                    self._drain_rejected_body()
                    return self._json({"error": "invalid content length"}, 400)
                self.connection.settimeout(REQUEST_BODY_TIMEOUT)
                body = self.rfile.read(length)
                if len(body) != length:
                    return self._json({"error": "incomplete request body"}, 400)
                data = json.loads(body or b"{}")
                if not isinstance(data, dict):
                    return self._json({"error": "expected a JSON object"}, 400)
            except TimeoutError:
                return self._json({"error": "request body timed out"}, 408)
            except ValueError:
                return self._json({"error": "bad json"}, 400)
            if self.path in ("/api/scrooge","/api/session","/api/pc-health"):
                operation={"/api/scrooge":app.scrooge_operation,"/api/session":app.session_operation,"/api/pc-health":app.pc_health_operation}[self.path]
                try:self._json(operation(data))
                except (ValueError,PermissionError,TypeError) as error:self._json({"error":str(error)},403 if isinstance(error,PermissionError) else 400)
            elif self.path == "/api/wellbeing":
                try:
                    self._json(app.wellbeing_operation(data))
                except (ValueError, PermissionError, TypeError) as error:
                    self._json({"error": str(error)}, 403 if isinstance(error, PermissionError) else 400)
            elif self.path == "/api/chat":
                text = str(data.get("text", "")).strip()[:4000]
                if not text:
                    return self._json({"error": "empty"}, 400)
                if not app.submit_request(text):
                    return self._json({"error": "Jarvis is working. Use Stop before starting another request."}, 409)
                self._json({"ok": True})
            elif self.path == "/api/stop":
                self._json(app.stop())
            elif self.path == "/api/dictation":
                try:
                    self._json(app.dictation_operation(data))
                except ValueError as error:
                    self._json({"error": str(error)}, 400)
            elif self.path == "/api/toggle":
                try:
                    self._json(app.toggle(str(data.get("what", ""))))
                except PermissionError as error:
                    self._json({"error": str(error)}, 403)
            elif self.path == "/api/preferences":
                try:
                    state = app.set_preference(data.get("key"), data.get("value"))
                except (ValueError, TypeError) as error:
                    return self._json({"error": str(error)}, 400)
                except OSError:
                    return self._json({"error": "Could not save the setting."}, 500)
                self._json(state)
            elif self.path in ("/api/images/lookup", "/api/images/generate"):
                try:
                    output = app.image_operation(self.path.rsplit("/", 1)[1], data)
                except ValueError as error:
                    return self._json({"error": str(error)}, 400)
                except OSError:
                    return self._json({"error": "The local image backend failed or is unavailable. Check the setup."}, 502)
                self._json(output)
            elif self.path in ("/api/apps", "/api/extensions"):
                try:
                    operation = app.apps_operation if self.path == "/api/apps" else app.extensions_operation
                    result = operation(data)
                except (ValueError, TypeError, OSError) as error:
                    return self._json({"error": str(error)}, 400)
                self._json(result)
            elif self.path == "/api/workflows":
                try:
                    self._json(app.workflows_operation(data))
                except (ValueError, TypeError, OSError) as error:
                    self._json({"error": str(error)}, 400)
            elif self.path == "/api/provider":
                try:
                    self._json(app.provider_operation(data))
                except (ValueError, TypeError, OSError) as error:
                    self._json({"error": str(error)}, 400)
            elif self.path == "/api/connections":
                try:
                    result = app.connections_operation(data)
                except (ValueError, TypeError, OSError) as error:
                    return self._json({"error": str(error)}, 400)
                self._json(result)
            elif self.path == "/api/files":
                try:
                    result = app.files_operation(data)
                except (ValueError, TypeError, OSError) as error:
                    return self._json({"error": str(error)}, 400)
                self._json(result)
            elif self.path == "/api/wizard":
                try:
                    result = app.wizard_operation(data)
                except (ValueError, TypeError, OSError) as error:
                    return self._json({"error": str(error)}, 400)
                self._json(result)
            elif self.path in ("/api/setup", "/api/recovery"):
                try:
                    operation = app.settings_operation if self.path == "/api/setup" else app.recovery_operation
                    result = operation(data)
                except (ValueError, TypeError, OSError) as error:
                    return self._json({"error": str(error)}, 400)
                self._json(result)
            elif self.path == "/api/memory":
                try:
                    result = app.memory_operation(data)
                except (ValueError, TypeError) as error:
                    return self._json({"error": str(error)}, 400)
                self._json(result)
            elif self.path == "/api/watches":
                try:
                    result = app.watches_operation(data)
                except (ValueError, TypeError) as error:
                    return self._json({"error": str(error)}, 400)
                self._json(result)
            elif self.path == "/api/models":
                try:
                    result = app.models_operation(data)
                except (ValueError, TypeError, OSError) as error:
                    return self._json({"error": str(error)}, 400)
                self._json(result)
            elif self.path == "/api/repository":
                try:
                    result = app.repository_operation(data)
                except (ValueError, TypeError, OSError) as error:
                    return self._json({"error": str(error)}, 400)
                self._json(result)
            elif self.path in ("/api/mcp", "/api/conversations", "/api/projects", "/api/feeds", "/api/documents/preview",
                               "/api/providers", "/api/tools/dry-run", "/api/bgtasks", "/api/monitors", "/api/macros", "/api/daily-summary",
                               "/api/pro", "/api/companion", "/api/geospatial", "/api/voice-studio",
                               "/api/uia", "/api/smarthome", "/api/vision/ocr", "/api/sentinel-ops", "/api/sentinel-shield", "/api/notifications", "/api/containers",
                               "/api/coop-agents", "/api/office", "/api/catalogue", "/api/arbiter",
                               "/api/guardrail", "/api/bargein", "/api/mesh"):
                try:
                    ops = {
                        "/api/mcp": app.mcp_operation,
                        "/api/conversations": app.conversations_operation,
                        "/api/projects": app.projects_operation,
                        "/api/feeds": app.feeds_operation,
                        "/api/documents/preview": app.document_preview_operation,
                        "/api/providers": app.providers_operation,
                        "/api/tools/dry-run": app.dry_run_operation,
                        "/api/bgtasks": app.bgtasks_operation,
                        "/api/monitors": app.monitors_operation,
                        "/api/macros": app.macros_operation,
                        "/api/daily-summary": app.daily_summary_operation,
                        "/api/pro": app.pro_operation,
                        "/api/companion": app.companion_operation,
                        "/api/geospatial": app.geospatial_operation,
                        "/api/voice-studio": app.voice_studio_operation,
                        "/api/uia": app.uia_operation,
                        "/api/smarthome": app.smarthome_operation,
                        "/api/vision/ocr": app.vision_ocr_operation,
                        "/api/sentinel-ops": app.sentinel_ops_operation,
                        "/api/sentinel-shield": app.sentinel_shield_operation,
                        "/api/notifications": app.notifications_operation,
                        "/api/containers": app.containers_operation,
                        "/api/coop-agents": app.coop_agents_operation,
                        "/api/office": app.office_operation,
                        "/api/catalogue": app.catalogue_operation,
                        "/api/arbiter": app.arbiter_operation,
                        "/api/guardrail": app.guardrail_operation,
                        "/api/bargein": app.bargein_operation,
                        "/api/mesh": app.mesh_operation,
                    }
                    result = ops[self.path](data)
                except PermissionError as error:
                    return self._json({"error": str(error)}, 403)
                except (ValueError, TypeError, OSError) as error:
                    return self._json({"error": str(error)}, 400)
                self._json(result)
            elif self.path == "/api/voice-preview":
                self._json(app.preview_voice(str(data.get("assistant", "jarvis"))))
            elif self.path == "/api/confirm":
                if not isinstance(data.get("yes"), bool):
                    return self._json({"error": "expected a boolean confirmation"}, 400)
                if not isinstance(data.get("id"), str) or not data["id"]:
                    return self._json({"error": "expected a request identifier"}, 400)
                try:
                    self._json(app.confirm(data["yes"], data["id"]))
                except (ValueError, PermissionError, OSError, RuntimeError) as error:
                    self._json({"error": str(error)}, 400)
            else:
                self._json({"error": "not found"}, 404)

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    opener_key = hud_access.publish(port)  # Only after the port is ours, so a second start cannot replace the key.
    server.daemon_threads = True
    server.session_manager = sessions
    server.open_url = lambda: f"http://127.0.0.1:{port}/open?ticket={sessions.ticket()}"
    threading.Thread(target=server.serve_forever, daemon=True, name="web").start()
    return server
