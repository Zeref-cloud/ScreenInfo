"""Web server: the dashboard, its API, the media files, and the page TVs open."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import hmac
import ipaddress
import json
import logging
import re
import secrets
import socket
import sys
import time
import warnings
import webbrowser
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp
from aiohttp import web

from . import __version__
from .drivers import DriverError
from .drivers.dlna import dlna_features
from .manager import Manager
from .media import IMAGE_EXT, VIDEO_EXT, Library
from .netutil import local_ipv4, parse_range
from .store import Store, new_id

log = logging.getLogger("screeninfo")
warnings.filterwarnings("ignore", category=web.NotAppKeyWarning)
WEB = Path(__file__).parent / "web"
COOKIE = "screeninfo"
SESSION_DAYS = 30
MAX_UPLOAD = 8 * 1024**3
routes = web.RouteTableDef()


# ---------- login ----------
def hash_password(pw: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    return salt.hex() + ":" + hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1).hex()


def check_password(pw: str, stored: str) -> bool:
    return hmac.compare_digest(hash_password(pw, bytes.fromhex(stored.split(":")[0])), stored)


def make_session(store: Store) -> str:
    exp = str(int(time.time()) + SESSION_DAYS * 86400)
    return exp + "." + _sign(store, exp)


def _sign(store: Store, exp: str) -> str:
    # The password hash is part of the key, so changing the password signs everyone out.
    key = (store["settings"]["secret"] + (store["settings"]["password"] or "")).encode()
    return hmac.new(key, exp.encode(), "sha256").hexdigest()


def logged_in(req: web.Request) -> bool:
    store = req.app["store"]
    exp, _, sig = req.cookies.get(COOKIE, "").partition(".")
    return bool(store["settings"]["password"] and exp.isdigit() and int(exp) > time.time()
                and hmac.compare_digest(sig, _sign(store, exp)))


def is_this_pc(req: web.Request) -> bool:
    try:
        if not ipaddress.ip_address(req.remote or "").is_loopback:
            return False
    except ValueError:
        return False
    return urlsplit("//" + req.host).hostname in ("localhost", "127.0.0.1", "::1")


PUBLIC = ("/login", "/static/", "/m/", "/s/", "/tv", "/api/login", "/api/setup", "/favicon.ico")


@web.middleware
async def guard(req: web.Request, handler):
    public = req.path.startswith(PUBLIC)
    if not public and not logged_in(req):
        if req.path.startswith("/api/"):
            return web.json_response({"error": "Please sign in."}, status=401)
        raise web.HTTPFound("/login")
    if req.method not in ("GET", "HEAD") or req.path == "/api/ws":
        origin = req.headers.get("Origin")
        if origin and urlsplit(origin).netloc != req.host:
            return web.json_response({"error": "Request came from another site."}, status=403)
    try:
        resp = await handler(req)
    except DriverError as e:
        resp = web.json_response({"error": str(e)}, status=409)
    except (KeyError, ValueError, TypeError) as e:
        if not req.path.startswith("/api/"):
            raise
        log.info("bad request %s: %r", req.path, e)
        msg = str(e) if isinstance(e, ValueError) and not isinstance(e, json.JSONDecodeError) else "Something in that request was not right."
        resp = web.json_response({"error": msg}, status=400)
    if not resp.prepared:
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        if not req.path.startswith(("/m/", "/s/")):
            resp.headers.setdefault("X-Frame-Options", "DENY")
            resp.headers.setdefault("Referrer-Policy", "no-referrer")
    return resp


@routes.get("/")
async def index(req):
    return web.FileResponse(WEB / "index.html", headers={"Cache-Control": "no-cache"})


@routes.get("/login")
async def login_page(req):
    if logged_in(req):
        raise web.HTTPFound("/")
    store = req.app["store"]
    mode = "login" if store["settings"]["password"] else ("setup" if is_this_pc(req) else "wait")
    html = (WEB / "login.html").read_text("utf-8").replace("{{mode}}", mode)
    return web.Response(text=html, content_type="text/html", headers={"Cache-Control": "no-store"})


def _signed_in(store: Store) -> web.Response:
    r = web.json_response({"ok": True})
    r.set_cookie(COOKIE, make_session(store), max_age=SESSION_DAYS * 86400, httponly=True, samesite="Strict")
    return r


@routes.post("/api/setup")
async def setup(req):
    store = req.app["store"]
    if store["settings"]["password"] or not is_this_pc(req):
        return web.json_response({"error": "The password can only be created on the PC running ScreenInfo."}, status=403)
    pw = str((await req.json()).get("password", ""))
    if len(pw) < 8:
        raise ValueError("Use at least 8 characters.")
    store["settings"]["password"] = await asyncio.to_thread(hash_password, pw)
    store.save()
    return _signed_in(store)


@routes.post("/api/login")
async def login(req):
    store, fails = req.app["store"], req.app["fails"]
    recent = [t for t in fails.get(req.remote, []) if time.time() - t < 300]
    if len(recent) >= 8:
        return web.json_response({"error": "Too many attempts. Wait five minutes."}, status=429)
    pw = str((await req.json()).get("password", ""))
    stored = store["settings"]["password"]
    if not stored or not await asyncio.to_thread(check_password, pw, stored):
        fails[req.remote] = [*recent, time.time()]
        return web.json_response({"error": "That password is not right."}, status=403)
    fails.pop(req.remote, None)
    return _signed_in(store)


@routes.post("/api/logout")
async def logout(req):
    r = web.json_response({"ok": True})
    r.del_cookie(COOKIE)
    return r


@routes.post("/api/password")
async def change_password(req):
    store, d = req.app["store"], await req.json()
    if not await asyncio.to_thread(check_password, str(d.get("current", "")), store["settings"]["password"]):
        raise ValueError("The current password is not right.")
    if len(str(d.get("password", ""))) < 8:
        raise ValueError("Use at least 8 characters.")
    store["settings"]["password"] = await asyncio.to_thread(hash_password, str(d["password"]))
    store.save()
    return _signed_in(store)


# ---------- live state ----------
def state(app) -> dict:
    store, mgr = app["store"], app["mgr"]
    return {
        "version": __version__, "time": time.time(),
        "tvs": [mgr.public(t) for t in mgr.tvs.values()],
        "media": sorted(store["media"].values(), key=lambda m: -m["added"]),
        "playlists": list(store["playlists"].values()),
        "schedules": sorted(store["schedules"].values(), key=lambda s: s["time"]),
        "scan": mgr.scan, "job": mgr.job, "taught": store["settings"].get("browser_steps"),
        "addresses": [f"http://{ip}:{app['port']}" for ip, _ in local_ipv4()],
    }


@routes.get("/api/state")
async def get_state(req):
    return web.json_response(state(req.app))


@routes.get("/api/ws")
async def ws(req):
    sock = web.WebSocketResponse(heartbeat=25)
    await sock.prepare(req)
    app = req.app
    app["socks"].add(sock)
    app["mgr"].listeners = len(app["socks"])
    try:
        await sock.send_json(state(app))
        async for _ in sock:
            pass
    finally:
        app["socks"].discard(sock)
        app["mgr"].listeners = len(app["socks"])
    return sock


async def broadcaster(app) -> None:
    """Send changes to every open dashboard, at most three times a second."""
    while True:
        await app["dirty"].wait()
        await asyncio.sleep(0.3)
        app["dirty"].clear()
        if not app["socks"]:
            continue
        try:
            text = json.dumps(state(app))
        except Exception:
            log.exception("could not build state")
            continue
        for s in list(app["socks"]):
            try:
                await asyncio.wait_for(s.send_str(text), 5)
            except (ConnectionError, RuntimeError, asyncio.TimeoutError):
                app["socks"].discard(s)


def ok(app, **extra) -> web.Response:
    app["dirty"].set()
    return web.json_response({"ok": True, **extra})


# ---------- TVs ----------
@routes.post("/api/scan")
async def scan(req):
    text = str((await req.json()).get("range") or "").strip()
    req.app["mgr"].spawn(req.app["mgr"].run_scan(parse_range(text) if text else None))
    return ok(req.app)


@routes.post("/api/tvs")
async def add_tv(req):
    d, mgr = await req.json(), req.app["mgr"]
    if d.get("blank"):
        ip = str(d.get("ip") or "").strip()
        tv = mgr.add_blank(str(d.get("name", "")).strip()[:80], parse_range(ip)[0] if ip else "")
        return ok(req.app, id=tv.id)
    f = next((x for x in mgr.scan["found"] if x["ip"] == d.get("ip")), None)
    if not f:
        raise ValueError("Search again, that TV is no longer in the results.")
    tv = mgr.add({**f, "name": str(d.get("name") or f["name"])[:80], "group": str(d.get("group", ""))[:60]})
    return ok(req.app, id=tv.id)


@routes.patch("/api/tvs/{id}")
async def edit_tv(req):
    mgr = req.app["mgr"]
    mgr.update(mgr.get(req.match_info["id"]), await req.json())
    return ok(req.app)


@routes.delete("/api/tvs/{id}")
async def del_tv(req):
    mgr = req.app["mgr"]
    await mgr.remove(mgr.get(req.match_info["id"]))
    return ok(req.app)


@routes.post("/api/tvs/{id}/pair")
async def pair(req):
    mgr, d = req.app["mgr"], await req.json()
    tv = mgr.get(req.match_info["id"])
    drv = tv.drivers.get(d.get("kind"))
    if not drv:
        raise ValueError("This TV does not use that connection.")
    if d.get("code"):
        await drv.pair_finish(str(d["code"]))
        res = {"done": True}
    else:
        res = await drv.pair_start()
    if res.get("done"):
        mgr.spawn(mgr.refresh(tv))
    return ok(req.app, **res)


@routes.get("/api/tvs/{id}/{what:apps|inputs}")
async def tv_lists(req):
    mgr = req.app["mgr"]
    return web.json_response(await mgr.lists(mgr.get(req.match_info["id"]), req.match_info["what"]))


@routes.get("/api/tvs/{id}/screen.jpg")
async def screen(req):
    mgr = req.app["mgr"]
    data, mime = await mgr.screenshot(mgr.get(req.match_info["id"]))
    return web.Response(body=data, content_type=mime, headers={"Cache-Control": "no-store"})


@routes.post("/api/do")
async def do(req):
    d, mgr = await req.json(), req.app["mgr"]
    tvs = [mgr.get(t) for t in d["tvs"]]

    async def one(tv):
        try:
            return {"tv": tv.id, "ok": True, "message": await mgr.act(tv, str(d["action"]), d)}
        except DriverError as e:
            return {"tv": tv.id, "ok": False, "message": str(e)}

    res = await asyncio.gather(*(one(t) for t in tvs))
    return ok(req.app, results=res)


@routes.post("/api/displays/{what:connect|copy}")
async def displays(req):
    """Set up several Samsung commercial displays in one go."""
    d, mgr, store = await req.json(), req.app["mgr"], req.app["store"]
    tvs = [mgr.get(t) for t in d["tvs"]]
    if not tvs:
        raise ValueError("Choose at least one display.")
    if req.match_info["what"] == "connect":
        mgr.connect_displays(tvs, str(d.get("pin") or "").strip())
    else:
        taught = store["settings"].get("browser_steps")
        if not taught:
            raise ValueError("Set up one display first.")
        mgr.copy_home_page(tvs, taught["steps"])
    return ok(req.app)


@routes.post("/api/displays/taught")
async def taught(req):
    d, mgr, store = await req.json(), req.app["mgr"], req.app["store"]
    tv = mgr.get(d["tv"])
    store["settings"]["browser_steps"] = {"model": tv.rec.get("model") or "", "steps": mgr.clean_steps(d.get("steps"))}
    store.save()
    return ok(req.app)


# ---------- media ----------
@routes.post("/api/media")
async def upload(req):
    store, lib = req.app["store"], req.app["lib"]
    added = []
    async for part in await req.multipart():
        if not part.filename:
            continue
        ext = Path(part.filename).suffix.lower()
        if ext not in IMAGE_EXT | VIDEO_EXT:
            raise ValueError(f"{part.filename}: this type of file is not supported.")
        dest = store.media_dir / f"{new_id(16)}.src{ext}"
        size = 0
        try:
            with dest.open("wb") as fh:
                while chunk := await part.read_chunk(1 << 20):
                    size += len(chunk)
                    if size > MAX_UPLOAD:
                        raise ValueError("Files can be up to 8 GB.")
                    await asyncio.to_thread(fh.write, chunk)
        except BaseException:  # also when the browser gives up half way
            dest.unlink(missing_ok=True)
            raise
        added.append(lib.add(dest, part.filename)["id"])
    return ok(req.app, ids=added)


COLOR = re.compile(r"#[0-9a-fA-F]{6}")


@routes.post("/api/messages")
async def message(req):
    d = await req.json()
    title, text = str(d.get("title", "")).strip()[:200], str(d.get("text", "")).strip()[:1500]
    if not title and not text:
        raise ValueError("Write a headline or some text.")
    bg, fg = str(d.get("bg", "")), str(d.get("fg", ""))
    if not COLOR.fullmatch(bg) or not COLOR.fullmatch(fg):
        raise ValueError("Pick valid colours.")
    m = req.app["lib"].add_message("", title, text, bg, fg, d.get("id"))
    return ok(req.app, id=m["id"])


@routes.patch("/api/media/{id}")
async def rename(req):
    store = req.app["store"]
    m = store["media"][req.match_info["id"]]
    m["name"] = str((await req.json())["name"]).strip()[:120] or m["name"]
    store.save()
    return ok(req.app)


@routes.delete("/api/media/{id}")
async def del_media(req):
    req.app["lib"].delete(req.match_info["id"])
    return ok(req.app)


@routes.get("/m/{id}/{name}")
async def media_file(req):
    """Open to the network because TVs cannot sign in. Ids are 128-bit random."""
    name = req.match_info["name"]
    variant = {"thumb.jpg": "thumb", "clip.mp4": "clip"}.get(name, "")
    p = req.app["lib"].file(req.match_info["id"], variant)
    if not p:
        raise web.HTTPNotFound()
    mime = "image/jpeg" if p.suffix == ".jpg" else "video/mp4"
    kind = mime.split("/")[0]
    return web.FileResponse(p, chunk_size=1 << 18, headers={
        "Content-Type": mime, "Access-Control-Allow-Origin": "*", "Cache-Control": "public, max-age=86400",
        "transferMode.dlna.org": "Interactive" if kind == "image" else "Streaming",
        "contentFeatures.dlna.org": dlna_features(kind)})


# ---------- playlists and schedules ----------
def clean_playlist(store: Store, d: dict, pid: str) -> dict:
    items = []
    for it in d.get("items", [])[:500]:
        dur = max(3, min(86400, int(it.get("duration") or 10)))
        if it.get("type") == "web":
            url = Manager._clean_url(it.get("url"))
            items.append({"type": "web", "url": url, "duration": dur})
        elif it.get("media") in store["media"]:
            items.append({"type": "media", "media": it["media"], "duration": dur})
    return {"id": pid, "name": str(d.get("name", "")).strip()[:80] or "Untitled playlist", "items": items,
            "ticker": str(d.get("ticker", "")).strip()[:500], "clock": bool(d.get("clock")), "shuffle": bool(d.get("shuffle"))}


@routes.post("/api/playlists")
@routes.put("/api/playlists/{id}")
async def save_playlist(req):
    store = req.app["store"]
    pid = req.match_info.get("id") or new_id()
    if "id" in req.match_info and pid not in store["playlists"]:
        raise ValueError("That playlist no longer exists.")
    store["playlists"][pid] = clean_playlist(store, await req.json(), pid)
    store.save()
    return ok(req.app, id=pid)


@routes.delete("/api/playlists/{id}")
async def del_playlist(req):
    store, mgr, pid = req.app["store"], req.app["mgr"], req.match_info["id"]
    for tv in mgr.tvs.values():
        if (tv.rec.get("signage") or {}).get("playlist") == pid:
            await mgr.do_signage_stop(tv, {})
    for k in [k for k, s in store["schedules"].items() if s.get("playlist") == pid]:
        del store["schedules"][k]
    store["playlists"].pop(pid, None)
    store.save()
    return ok(req.app)


@routes.post("/api/schedules")
@routes.put("/api/schedules/{id}")
async def save_schedule(req):
    store, d = req.app["store"], await req.json()
    sid = req.match_info.get("id") or new_id()
    m = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)", str(d.get("time", "")))
    days = sorted({int(x) for x in d.get("days", []) if 0 <= int(x) <= 6})
    targets = [str(t) for t in d.get("targets", [])]
    if not m:
        raise ValueError("Choose a time.")
    if not days:
        raise ValueError("Choose at least one day.")
    if not targets:
        raise ValueError("Choose at least one TV.")
    if d.get("action") not in ("play", "stop", "on", "off"):
        raise ValueError("Choose what should happen.")
    if d["action"] == "play" and d.get("playlist") not in store["playlists"]:
        raise ValueError("Choose a playlist.")
    store["schedules"][sid] = {"id": sid, "name": str(d.get("name", "")).strip()[:80] or "Schedule", "time": m[0], "days": days,
                               "targets": targets, "action": d["action"], "enabled": bool(d.get("enabled", True)),
                               "playlist": d.get("playlist") if d["action"] == "play" else None}
    store.save()
    return ok(req.app, id=sid)


@routes.delete("/api/schedules/{id}")
async def del_schedule(req):
    req.app["store"]["schedules"].pop(req.match_info["id"], None)
    req.app["store"].save()
    return ok(req.app)


# ---------- the page TVs open ----------
@routes.get("/s/{code}")
async def player(req):
    if not req.app["mgr"].by_code(req.match_info["code"].lower()):
        return web.Response(status=404, text="This screen code is not in use. Check the address in ScreenInfo.")
    return web.FileResponse(WEB / "player.html", headers={"Cache-Control": "no-store", "Content-Type": "text/html; charset=utf-8"})


@routes.get("/tv")
async def shared_page(req):
    """One address for every display. Each is recognised by the IP address it calls from."""
    tv = req.app["mgr"].by_ip(req.remote or "")
    if tv:
        raise web.HTTPFound(f"/s/{tv.rec['code']}", headers={"Cache-Control": "no-store"})
    return web.Response(content_type="text/html", headers={"Cache-Control": "no-store"}, text=(
        '<!doctype html><meta charset="utf-8"><meta http-equiv="refresh" content="15"><title>ScreenInfo</title>'
        '<body style="margin:0;height:100vh;display:table;width:100%;background:#000;color:#fff;font:4vh Arial,sans-serif;text-align:center">'
        f'<div style="display:table-cell;vertical-align:middle">This screen is not in ScreenInfo yet.<br>Add the TV at {req.remote}.</div>'))


@routes.get("/s/{code}/state")
async def player_state(req):
    tv = req.app["mgr"].by_code(req.match_info["code"].lower())
    if not tv:
        raise web.HTTPNotFound()
    if not tv.rec["ip"]:  # added by hand: now we know where it is
        tv.rec["ip"] = req.remote or ""
        req.app["store"].save()
    return web.json_response(req.app["mgr"].page_state(tv, req.query.get("i"), req.query.get("done"), req.query.get("hidden") == "1"),
                             headers={"Cache-Control": "no-store"})


# ---------- startup ----------
def build_app(data_dir: Path, port: int) -> web.Application:
    app = web.Application(middlewares=[guard], client_max_size=2 * 1024**2)
    app["store"], app["port"], app["fails"], app["socks"] = Store(data_dir), port, {}, set()
    app.add_routes(routes)
    app.router.add_static("/static/", WEB / "static")

    async def lifespan(app):
        app["dirty"] = asyncio.Event()
        app["lib"] = Library(app["store"], app["dirty"].set)
        session = aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=0, force_close=True), cookie_jar=aiohttp.DummyCookieJar())
        app["mgr"] = mgr = Manager(app["store"], app["lib"], session, port)
        mgr.on_change = app["dirty"].set
        mgr.start()
        task = asyncio.create_task(broadcaster(app))
        yield
        task.cancel()
        for s in list(app["socks"]):
            await s.close()
        await mgr.stop()
        await session.close()

    app.cleanup_ctx.append(lifespan)
    return app


def main() -> None:
    ap = argparse.ArgumentParser(prog="screeninfo")
    ap.add_argument("--port", type=int)
    ap.add_argument("--data", type=Path, default=Path(__file__).resolve().parent.parent / "data")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--reset-password", action="store_true", help="forget the dashboard password")
    ap.add_argument("--verbose", action="store_true")
    a = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO, format="%(asctime)s  %(message)s", datefmt="%H:%M:%S")
    for noisy in ("aiohttp.access", "adb_shell", "aiowebostv", "androidtvremote2", "zeroconf", "PIL"):
        logging.getLogger(noisy).setLevel(logging.ERROR)
    if a.reset_password:
        st = Store(a.data)
        st["settings"]["password"] = None
        st.save()
        print("Password removed. Start ScreenInfo and create a new one.")
        return
    port = a.port or Store(a.data)["settings"]["port"]
    with socket.socket() as s:
        if s.connect_ex(("127.0.0.1", port)) == 0:
            print(f"\n  Something is already running on port {port}. If it is ScreenInfo, open http://localhost:{port}\n")
            if not a.no_browser:
                webbrowser.open(f"http://localhost:{port}")
            sys.exit(0)
    app = build_app(a.data, port)
    print("\n  ScreenInfo is running. Keep this window open.\n")
    print(f"    On this PC:      http://localhost:{port}")
    for ip, _ in local_ipv4():
        print(f"    On the network:  http://{ip}:{port}")
    print()

    async def opened(_):
        if not a.no_browser:
            asyncio.get_running_loop().call_later(1, webbrowser.open, f"http://localhost:{port}")

    app.on_startup.append(opened)
    web.run_app(app, host="0.0.0.0", port=port, print=None, access_log=None, shutdown_timeout=2)
