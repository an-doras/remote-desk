"""Web server: web page + login + WebSocket (stream frames, receive mouse/keyboard commands)."""
import asyncio
import json
import os
import queue
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from aiohttp import WSMsgType, web

import capture
import diff
from diff import FrameDiffer
from config import resource_dir
from input_ctl import InputController

WEB_DIR = os.path.join(resource_dir(), "web")
TOKEN_TTL = 12 * 3600
MAX_FAILS = 5
LOCK_SECONDS = 300


def _clamp01(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return 0.0
    return 0.0 if v < 0 else 1.0 if v > 1 else v


class RemoteServer:
    def __init__(self, settings):
        self.s = settings
        self.loop = None
        self.thread = None
        self.running = False
        self._stop_event = None
        self.tokens = {}   # token -> expiry
        self.fails = {}    # ip -> [fail count, locked-until]
        self.clients = {}  # cid -> state
        self.logs = queue.Queue()
        self.input = InputController()
        # dxcam/mss are thread-bound -> every capture runs on exactly one thread
        self.cap_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="capture")

    # ---------------- called from the GUI (another thread) ----------------
    def log(self, msg):
        self.logs.put(time.strftime("%H:%M:%S  ") + msg)

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def stop(self):
        if self.loop and self._stop_event:
            self.loop.call_soon_threadsafe(self._stop_event.set)
        if self.thread:
            self.thread.join(timeout=5)

    def kick(self, cid):
        st = self.clients.get(cid)
        if st and self.loop:
            asyncio.run_coroutine_threadsafe(st["ws"].close(message=b"kicked"), self.loop)

    def revoke_all(self):
        """Call when the password changes: revoke all sessions + disconnect."""
        self.tokens.clear()
        for cid in list(self.clients):
            self.kick(cid)

    def clients_snapshot(self):
        return [(cid, st["ip"], st["since"]) for cid, st in list(self.clients.items())]

    # ---------------- server lifecycle ----------------
    def _run(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        try:
            self.loop.run_until_complete(self._serve())
        except Exception as e:
            self.log(f"Server error: {e}")
        finally:
            self.running = False
            self.loop.close()
            self.loop = None

    async def _serve(self):
        app = web.Application()
        app.router.add_get("/", self._index)
        app.router.add_post("/api/login", self._login)
        app.router.add_get("/api/check", self._check)
        app.router.add_get("/ws", self._ws)
        app.router.add_static("/static", WEB_DIR)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        host, port = self.s.get("host"), int(self.s.get("port"))
        site = web.TCPSite(runner, host, port)
        await site.start()
        self._stop_event = asyncio.Event()
        self.running = True
        self.log(f"Server running on port {port}")
        self.log("Accelerators: " + diff.backends())
        await self._stop_event.wait()
        for st in list(self.clients.values()):
            await st["ws"].close(message=b"server stopped")
        await runner.cleanup()
        self.log("Server stopped")

    # ---------------- HTTP ----------------
    def _ip(self, request):
        ip = request.remote or "?"
        if ip in ("127.0.0.1", "::1"):  # behind Cloudflare Tunnel / reverse proxy
            ip = (request.headers.get("CF-Connecting-IP")
                  or request.headers.get("X-Forwarded-For", ip).split(",")[0].strip())
        return ip

    async def _index(self, request):
        return web.FileResponse(os.path.join(WEB_DIR, "index.html"),
                                headers={"Cache-Control": "no-store"})

    def _token_ok(self, token):
        exp = self.tokens.get(token or "")
        if not exp:
            return False
        if exp < time.time():
            self.tokens.pop(token, None)
            return False
        return True

    async def _check(self, request):
        return web.json_response({"ok": self._token_ok(request.query.get("token"))})

    async def _login(self, request):
        ip = self._ip(request)
        now = time.time()
        f = self.fails.get(ip)
        if f and f[1] > now:
            return web.json_response(
                {"ok": False, "error": f"Too many attempts. Try again in {int(f[1] - now)}s."},
                status=429)
        if not self.s.has_password():
            return web.json_response({"ok": False, "error": "The host has not set a password."}, status=403)
        try:
            data = await request.json()
        except Exception:
            data = {}
        pw = str(data.get("password", ""))[:256]
        ok = await asyncio.to_thread(self.s.check_password, pw)
        if not ok:
            await asyncio.sleep(1)  # slow down brute-force
            cnt = (f[0] if f else 0) + 1
            if cnt >= MAX_FAILS:
                self.fails[ip] = [0, now + LOCK_SECONDS]
                self.log(f"[WARNING] {ip} failed {cnt} times -> locked {LOCK_SECONDS}s")
            else:
                self.fails[ip] = [cnt, 0]
                self.log(f"{ip} wrong password ({cnt}/{MAX_FAILS})")
            return web.json_response({"ok": False, "error": "Wrong password."}, status=401)
        self.fails.pop(ip, None)
        token = secrets.token_urlsafe(32)
        self.tokens[token] = now + TOKEN_TTL
        self.log(f"{ip} logged in")
        return web.json_response({"ok": True, "token": token})

    # ---------------- WebSocket ----------------
    def _perms(self):
        s = self.s
        return {"mouse": bool(s.get("perm_mouse")), "keyboard": bool(s.get("perm_keyboard")),
                "text": bool(s.get("perm_text")), "switch": bool(s.get("perm_switch_source"))}

    def _source_for(self, st):
        if self.s.get("perm_switch_source") and st.get("source"):
            return st["source"]
        return self.s.get("source")

    async def _send_hello(self, ws, st):
        perms = self._perms()
        st["perms_sent"] = perms
        sources = []
        if perms["switch"]:
            sources = await asyncio.to_thread(lambda: capture.list_monitors() + capture.list_windows())
        await ws.send_json({"t": "hello", "perms": perms, "sources": sources,
                            "source": self._source_for(st)})

    async def _ws(self, request):
        ip = self._ip(request)
        if not self._token_ok(request.query.get("token")):
            return web.Response(status=401, text="unauthorized")
        if len(self.clients) >= int(self.s.get("max_clients")):
            return web.Response(status=503, text="busy")

        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=1 << 20, compress=False)  # JPEG is already compressed, extra compression just wastes CPU
        await ws.prepare(request)
        cid = secrets.token_hex(3)
        st = {"ws": ws, "ip": ip, "since": time.time(), "source": None, "region": None}
        self.clients[cid] = st
        self.log(f"{ip} connected (#{cid})")
        sender = None
        try:
            await self._send_hello(ws, st)
            sender = asyncio.create_task(self._sender(ws, st))
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    try:
                        await self._handle(ws, st, json.loads(msg.data))
                    except Exception as e:
                        self.log(f"Command handling error: {e}")
                elif msg.type == WSMsgType.ERROR:
                    break
        finally:
            if sender:
                sender.cancel()
            self.input.release_all()  # avoid stuck Ctrl/Shift on disconnect
            self.clients.pop(cid, None)
            self.log(f"{ip} disconnected (#{cid})")
        return ws

    def _fps(self):
        return max(1, min(60, int(self.s.get("fps"))))

    def _grab_frame(self, source, differ, force_key):
        t0 = time.perf_counter()
        arr, region = capture.grab(source)
        cap_ms = (time.perf_counter() - t0) * 1000
        data = differ.encode(arr, self.s.get("quality"), int(self.s.get("max_width") or 0),
                             self._fps(), force_key)
        return data, region, cap_ms

    async def _sender(self, ws, st):
        """Capture+encode the next frame IN PARALLEL with sending the current one over the network."""
        loop = asyncio.get_running_loop()
        differ = FrameDiffer()
        last_err = None
        stat = {"t": time.time(), "cap": 0.0, "enc": 0.0, "n": 0, "sent": 0, "send": 0.0}

        def start_grab():
            force = st.pop("force_key", False)
            return loop.run_in_executor(self.cap_pool, self._grab_frame,
                                        self._source_for(st), differ, force)

        fut = start_grab()
        next_t = loop.time()
        try:
            while not ws.closed:
                if self._perms() != st.get("perms_sent"):
                    await self._send_hello(ws, st)
                try:
                    data, region, cap_ms = await fut
                except capture.CaptureError as e:
                    st["region"] = None
                    differ.reset()
                    if str(e) != last_err:
                        last_err = str(e)
                        await ws.send_json({"t": "status", "msg": last_err})
                    await asyncio.sleep(1)
                    fut = start_grab()
                    continue
                st["region"] = region
                stat["cap"] += cap_ms
                stat["enc"] += differ.enc_ms
                stat["n"] += 1
                if last_err:
                    last_err = None
                    await ws.send_json({"t": "status", "msg": ""})

                fut = start_grab()  # start capturing the next frame now, don't wait for the network
                if data:
                    ts = loop.time()
                    await ws.send_bytes(data)  # wait for the network -> never queue up old frames
                    stat["send"] += (loop.time() - ts) * 1000
                    stat["sent"] += 1

                if time.time() - stat["t"] >= 1 and stat["n"]:
                    await ws.send_json({"t": "stats", "cap": round(stat["cap"] / stat["n"], 1),
                                        "enc": round(stat["enc"] / stat["n"], 1),
                                        "send": round(stat["send"] / max(1, stat["sent"]), 1),
                                        "loops": stat["n"], "sent": stat["sent"],
                                        "backend": region.get("via", "?"),
                                        "dxerr": capture.dx_error()})
                    stat = {"t": time.time(), "cap": 0.0, "enc": 0.0, "n": 0, "sent": 0, "send": 0.0}
                # pace by absolute deadline: error does not accumulate; if late, catch up instead of sleeping
                next_t += 1.0 / self._fps()
                now = loop.time()
                if next_t > now:
                    await asyncio.sleep(next_t - now)
                else:
                    next_t = now
        except (ConnectionResetError, RuntimeError):
            pass
        finally:
            fut.cancel()

    async def _handle(self, ws, st, m):
        t = m.get("t")
        s = self.s
        region = st.get("region")
        hwnd = region.get("hwnd") if region else None  # single-window mode

        if t in ("mm", "md", "mu"):
            if not s.get("perm_mouse") or not region:
                return
            x = region["left"] + _clamp01(m.get("x")) * (region["width"] - 1)
            y = region["top"] + _clamp01(m.get("y")) * (region["height"] - 1)
            self.input.move(x, y)
            if t == "md":
                if hwnd:
                    capture.focus_window(hwnd)
                self.input.button(m.get("b", 0), True)
            elif t == "mu":
                self.input.button(m.get("b", 0), False)

        elif t == "wh":
            if s.get("perm_mouse") and region:
                self.input.scroll(int(m.get("dx", 0)), int(m.get("dy", 0)))

        elif t in ("kd", "ku"):
            if not s.get("perm_keyboard"):
                return
            if hwnd and t == "kd":
                capture.focus_window(hwnd)
            self.input.key(str(m.get("code", "")), t == "kd", restricted=bool(hwnd))

        elif t == "combo":
            if not s.get("perm_keyboard"):
                return
            codes = [str(c) for c in m.get("codes", [])][:5]
            if hwnd:
                capture.focus_window(hwnd)
            self.input.combo(codes, restricted=bool(hwnd))

        elif t == "text":
            if not s.get("perm_text"):
                return
            if hwnd:
                capture.focus_window(hwnd)
            self.input.type_text(str(m.get("s", ""))[:2000])

        elif t == "release":
            self.input.release_all()

        elif t == "src":
            if not s.get("perm_switch_source"):
                return
            src = m.get("source") or {}
            if src.get("type") == "monitor":
                st["source"] = {"type": "monitor", "index": int(src.get("index", 1))}
            elif src.get("type") == "window":
                st["source"] = {"type": "window", "hwnd": int(src.get("hwnd", 0)),
                                "title": str(src.get("title", ""))[:300]}

        elif t == "ping":
            await ws.send_json({"t": "pong", "ts": m.get("ts")})

        elif t == "key":
            st["force_key"] = True

        elif t == "refresh_sources":
            await self._send_hello(ws, st)
