"""Holds every TV, picks the right protocol for each action, and runs signage."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from datetime import datetime
from urllib.parse import urlsplit

import aiohttp

from . import discovery
from .drivers import DRIVERS, Driver, DriverError
from .drivers.base import Context, MediaRef
from .drivers.mdc import WEB_BROWSER
from .media import Library
from .netutil import normalise_mac, port_open, source_ip_for, wake
from .store import Store, new_code, new_id

log = logging.getLogger("screeninfo.manager")

STEP_SETTLE = 6.0  # seconds for a display to open its browser before repeated steps begin
STEP_PACE = 1.15  # repeat a little slower than recorded
PAGE_ALIVE = 14  # seconds since the on-TV page last checked in
URL_OPENERS = ("lg", "samsung", "adb")  # can open any web address
PAGE_OPENERS = (*URL_OPENERS, "mdc")  # can bring up the ScreenInfo page
PORTS = {"mdc": 1515, "lg": 3001, "samsung": 8002, "cast": 8009, "roku": 8060, "androidtv": 6466, "adb": 5555}
# Who to believe first, per fact.
TRUST = {
    "power": ("mdc", "lg", "samsung", "roku", "adb", "androidtv", "cast", "dlna"),
    "app": ("lg", "roku", "adb", "samsung", "mdc", "androidtv", "cast"),
    "volume": ("mdc", "lg", "androidtv", "dlna", "cast"),
    "play": ("cast", "roku", "dlna", "lg"),
    "mac": ("lg", "samsung", "roku"),
}


class TV:
    def __init__(self, rec: dict, ctx: Context):
        self.rec = rec
        self.ctx = ctx
        self.drivers: dict[str, Driver] = {}
        self.status: dict = {"online": False, "power": False}
        self.checked = 0.0
        self.now: dict | None = None  # last thing sent: {media, name, via, at}
        self.override: dict | None = None  # shown on the page instead of the playlist
        self.page_seen = 0.0
        self.page_covered = False  # still running, but the display is on another source
        self.page_item: str | None = None
        self.page_opened = 0.0
        self.page_lock = asyncio.Lock()  # one attempt to open the page at a time
        self.old_source: int | None = None  # what a commercial display showed before the takeover
        self.looked_for_mdc = False
        self.task: asyncio.Task | None = None  # direct-mode signage loop
        self.hold = 0.0  # direct signage waits until this time
        self.direct_item: str | None = None
        self.note = ""  # last signage problem, shown in the dashboard
        self.lock = asyncio.Lock()  # one status check at a time
        self.play_lock = asyncio.Lock()  # signage and people take turns starting or stopping media
        self.build()

    def build(self) -> None:
        self.drivers = {k: DRIVERS[k](self.rec["ip"], cfg, self.ctx)
                        for k, cfg in self.rec["protocols"].items() if k in DRIVERS}

    @property
    def id(self) -> str:
        return self.rec["id"]

    @property
    def page_alive(self) -> bool:
        return time.time() - self.page_seen < PAGE_ALIVE and not self.page_covered

    def caps(self) -> set[str]:
        return set().union(*(d.caps for d in self.drivers.values())) if self.drivers else set()

    def having(self, cap: str, order: tuple[str, ...] = ()) -> list[Driver]:
        ds = [d for d in self.drivers.values() if cap in d.caps]
        return sorted(ds, key=lambda d: order.index(d.kind) if d.kind in order else 99)


class Manager:
    def __init__(self, store: Store, library: Library, session: aiohttp.ClientSession, port: int):
        self.store, self.library, self.session, self.port = store, library, session, port
        self.ctx = Context(session, store.dir, store.save)
        self.tvs = {tid: TV(rec, self.ctx) for tid, rec in store["tvs"].items()}
        self.scan = {"running": False, "found": [], "progress": "", "error": ""}
        self.job = {"running": False, "title": "", "rows": {}}  # setting up several displays at once
        self.listeners = 0
        self.on_change = lambda: None
        self._bg: set[asyncio.Task] = set()
        self._ran: dict[str, str] = {}

    # ---------- lifecycle ----------
    def spawn(self, coro) -> asyncio.Task:
        t = asyncio.ensure_future(coro)
        self._bg.add(t)
        t.add_done_callback(self._bg.discard)
        return t

    def start(self) -> None:
        self.spawn(self._poll_loop())
        self.spawn(self._schedule_loop())
        for tv in self.tvs.values():
            if tv.rec.get("signage"):
                self._start_signage(tv)

    async def stop(self) -> None:
        for t in [*self._bg, *(tv.task for tv in self.tvs.values() if tv.task)]:
            t.cancel()
        await asyncio.gather(*(d.close() for tv in self.tvs.values() for d in tv.drivers.values()), return_exceptions=True)

    def get(self, tid: str) -> TV:
        if tid not in self.tvs:
            raise DriverError("That TV is no longer in the list.")
        return self.tvs[tid]

    # ---------- finding and adding ----------
    async def run_scan(self, ips: list[str] | None = None) -> None:
        if self.scan["running"]:
            return
        self.scan = {"running": True, "found": [], "progress": "", "error": ""}
        self.on_change()

        def progress(done: int, total: int) -> None:
            if done % 16 == 0 or done == total:
                self.scan["progress"] = f"{done} of {total} addresses"
                self.on_change()

        try:
            found = await (discovery.scan_ips(self.session, ips, progress) if ips else discovery.scan_local(self.session))
            self.scan["found"] = [f for f in found if not self._match(f)]
            if not found:
                self.scan["error"] = "Nothing answered."
        except Exception:
            log.exception("scan failed")
            self.scan["error"] = "The search stopped because of an error. Details are in the ScreenInfo window."
        finally:
            self.scan["running"] = False
            self.on_change()

    def _match(self, f: dict) -> TV | None:
        """Recognise a TV we already have, and follow it if its address changed."""
        def ids(p: dict, mac) -> set:
            return {x for x in (mac, (p.get("cast") or {}).get("uuid"), (p.get("dlna") or {}).get("udn")) if x}

        for tv in self.tvs.values():
            same_ip = tv.rec["ip"] == f["ip"]
            if not same_ip and not ids(tv.rec["protocols"], tv.rec.get("mac")) & ids(f["protocols"], f["mac"]):
                continue
            changed = not same_ip
            tv.rec["ip"] = f["ip"]
            tv.rec["mac"] = tv.rec.get("mac") or f["mac"]
            for k, cfg in f["protocols"].items():
                old = tv.rec["protocols"].get(k)
                if old is None:
                    tv.rec["protocols"][k], changed = cfg, True
                elif any(old.get(a) != b for a, b in cfg.items()):
                    old.update(cfg)
                    changed = True
            if changed:
                self._rebuild(tv)
            return tv
        return None

    def _rebuild(self, tv: TV) -> None:
        for d in tv.drivers.values():
            self.spawn(d.close())
        tv.build()
        self.store.save()

    def add(self, f: dict) -> TV:
        rec = {"id": new_id(), "code": new_code(), "name": f["name"], "brand": f["brand"], "model": f["model"], "ip": f["ip"],
               "mac": f["mac"], "group": f.get("group", ""), "protocols": f["protocols"], "signage": None}
        self.store["tvs"][rec["id"]] = rec
        self.tvs[rec["id"]] = tv = TV(rec, self.ctx)
        self.scan["found"] = [x for x in self.scan["found"] if x["ip"] != f["ip"]]
        self.store.save()
        self.spawn(self.refresh(tv))
        return tv

    def add_blank(self, name: str, ip: str = "") -> TV:
        """A screen with no remote control: the on-TV page is opened by hand."""
        return self.add({"name": name or "Screen", "brand": "Web browser", "model": "", "ip": ip, "mac": None, "protocols": {}})

    def update(self, tv: TV, data: dict) -> None:
        for k, n in (("name", 80), ("group", 60)):
            if k in data:
                tv.rec[k] = str(data[k]).strip()[:n] or (tv.rec[k] if k == "name" else "")
        if "mac" in data:
            mac = normalise_mac(str(data["mac"]))
            if data["mac"] and not mac:
                raise DriverError("A MAC address looks like a1:b2:c3:d4:e5:f6.")
            tv.rec["mac"] = mac
        if "keep" in data and tv.rec.get("signage"):
            tv.rec["signage"]["keep"] = bool(data["keep"])
        self.store.save()

    async def remove(self, tv: TV) -> None:
        self._stop_task(tv)
        self.tvs.pop(tv.id, None)
        self.store["tvs"].pop(tv.id, None)
        for s in self.store["schedules"].values():
            s["targets"] = [t for t in s["targets"] if t != tv.id]
        self.store.save()
        await asyncio.gather(*(d.close() for d in tv.drivers.values()), return_exceptions=True)

    # ---------- status ----------
    async def _poll_loop(self) -> None:
        while True:
            await asyncio.gather(*(self.refresh(tv) for tv in list(self.tvs.values())), return_exceptions=True)
            await asyncio.sleep(6 if self.listeners else 20)

    async def refresh(self, tv: TV) -> None:
        if tv.lock.locked():
            return
        async with tv.lock:
            async def one(d: Driver) -> dict:
                try:
                    return await asyncio.wait_for(d.status(), 14)
                except (DriverError, asyncio.TimeoutError):
                    return {}
                except Exception as e:
                    log.debug("%s %s status: %r", tv.rec["name"], d.kind, e)
                    return {}

            kinds = list(tv.drivers)
            got = dict(zip(kinds, await asyncio.gather(*(one(d) for d in tv.drivers.values()))))
            st: dict = {"online": any(s.get("online") for s in got.values())}
            if not st["online"] and tv.rec["ip"]:
                # Not paired yet, perhaps: see whether anything at all answers.
                st["online"] = any(await asyncio.gather(*(port_open(tv.rec["ip"], PORTS[k]) for k in kinds if k in PORTS)))
            first = lambda fact, key: next((got[k][key] for k in TRUST[fact] if got.get(k, {}).get(key) is not None), None)
            st["power"] = first("power", "power")
            if st["power"] is None:
                st["power"] = st["online"]
            st["app"], st["volume"], st["muted"] = first("app", "app"), first("volume", "volume"), first("volume", "muted")
            src = next((got[k] for k in TRUST["play"] if got.get(k, {}).get("state")), {})
            for k in ("state", "title", "position", "duration", "thumb", "url"):
                st[k] = src.get(k)
            if tv.page_alive:
                st["online"] = st["power"] = True
            mac = normalise_mac(first("mac", "mac"))
            if mac and not tv.rec.get("mac"):
                tv.rec["mac"] = mac
                self.store.save()
            model = next((x["model"] for x in got.values() if x.get("model")), None)
            if model and not tv.rec.get("model"):
                tv.rec["model"] = str(model)[:60]
                self.store.save()
            if tv.rec.get("page_way") == "mdc" and not tv.page_lock.locked():
                tv.page_covered = got.get("mdc", {}).get("app_id", WEB_BROWSER) != WEB_BROWSER
            if "samsung" in tv.rec["protocols"] and "mdc" not in tv.rec["protocols"] and st["online"] and not tv.looked_for_mdc:
                tv.looked_for_mdc = True
                if await port_open(tv.rec["ip"], 1515):  # a commercial display added before ScreenInfo knew about them
                    tv.rec["protocols"]["mdc"] = cfg = {"port": 1515}
                    tv.drivers["mdc"] = DRIVERS["mdc"](tv.rec["ip"], cfg, self.ctx)
                    self.store.save()
            changed = {**st, "position": 0} != {**tv.status, "position": 0}
            tv.status, tv.checked = st, time.time()
        if self._page_missing(tv):
            self.spawn(self._reopen_page(tv))
        if changed or st.get("state") == "playing":
            self.on_change()

    def view(self, tv: TV) -> dict:
        """What is on the screen, as best we know."""
        media = self.store["media"]
        st = tv.status

        def item(mid, label, how):
            m = media.get(mid) or {}
            return {"label": m.get("name", label), "thumb": f"/m/{mid}/thumb.jpg" if m else None, "how": how}

        if tv.page_alive:
            if tv.page_item in media:
                return item(tv.page_item, "", "page")
            return {"label": tv.page_item or "Ready for content", "thumb": None, "how": "page"}
        if not st.get("online") or not st.get("power"):
            return {"label": "", "thumb": None, "how": "off"}
        if st.get("state"):
            if m := re.search(r"/m/([0-9a-f]{32})/", st.get("url") or ""):
                return item(m[1], st.get("title") or "", "sent")
            return {"label": st.get("title") or st.get("app") or "Playing", "thumb": st.get("thumb"), "how": "app"}
        if tv.now and time.time() - tv.now["at"] < max(15, tv.now.get("duration") or 0) and tv.now.get("media"):
            return item(tv.now["media"], tv.now["name"], "sent")
        return {"label": st.get("app") or "", "thumb": None, "how": "app"}

    def public(self, tv: TV) -> dict:
        r = tv.rec
        caps = tv.caps()
        if caps & {"key", "set_volume"}:
            caps.add("volume")
        if r.get("mac") or caps & {"power_on", "power_on_key"}:
            caps.add("power_on")
        if tv.page_alive or caps & {"play_image", "play_video"} or self._openers(tv):
            caps.add("cast")
        if self._openers(tv):
            caps.add("takeover")
        s = r.get("signage")
        return {
            "id": r["id"], "name": r["name"], "brand": r["brand"], "model": r["model"], "ip": r["ip"], "mac": r.get("mac"),
            "group": r.get("group", ""), "caps": sorted(caps), "page_url": self.page_url(tv),
            "home_url": self.home_url(tv), "page_alive": tv.page_alive,
            "status": {k: tv.status.get(k) for k in ("online", "power", "app", "title", "state", "position", "duration",
                                                     "volume", "muted")},
            "checked": tv.checked, "view": self.view(tv), "holding": bool(tv.override) or tv.hold > time.time(),
            "signage": {**s, "note": tv.note, "mode_now": self.resolve_mode(tv)} if s else None,
            "connections": [{"kind": k, "label": d.label, "pairing": d.pairing, "paired": d.paired}
                            for k, d in tv.drivers.items()],
        }

    # ---------- actions ----------
    async def _try(self, drivers: list[Driver], fn, nothing: str):
        """Run fn on each driver until one works; report the most useful error."""
        if not drivers:
            raise DriverError(nothing)
        errors = []
        for d in drivers:
            try:
                return await asyncio.wait_for(fn(d), 40)
            except DriverError as e:
                errors.append(str(e))
            except asyncio.TimeoutError:
                errors.append("The TV took too long to answer.")
            except Exception as e:
                log.exception("%s failed", d.kind)
                errors.append(f"{d.label} failed unexpectedly: {type(e).__name__}")
        raise DriverError(errors[0])

    def _unpaired_hint(self, tv: TV, default: str) -> str:
        if any(not d.paired for d in tv.drivers.values()):
            return "Connect to this TV first: open it and press Connect."
        return default

    async def act(self, tv: TV, action: str, p: dict) -> str:
        fn = getattr(self, f"do_{action}", None)
        if not fn:
            raise DriverError("Unknown action.")
        msg = await fn(tv, p)
        self.spawn(self._refresh_soon(tv))
        return msg or ""

    async def _refresh_soon(self, tv: TV) -> None:
        await asyncio.sleep(1.2)
        await self.refresh(tv)

    async def do_key(self, tv: TV, p: dict) -> None:
        key = str(p.get("key", ""))
        order = ("lg", "samsung", "roku", "androidtv", "adb")
        ds = tv.having("key", order)
        if not ds and key in ("volup", "voldown") and tv.having("set_volume"):
            vol = tv.status.get("volume") or 0
            tv.status["volume"] = max(0, min(100, vol + (5 if key == "volup" else -5)))
            return await self.do_volume(tv, {"level": tv.status["volume"]})
        if not ds and key == "mute":
            return await self.do_mute(tv, {"muted": not tv.status.get("muted")})
        await self._try(ds, lambda d: d.key(key), self._unpaired_hint(tv, "This TV does not take remote buttons."))

    async def do_volume(self, tv: TV, p: dict) -> None:
        level = max(0, min(100, int(p.get("level", 0))))
        await self._try(tv.having("set_volume", TRUST["volume"]), lambda d: d.set_volume(level),
                        self._unpaired_hint(tv, "This TV only has volume up and down."))
        tv.status["volume"] = level

    async def do_mute(self, tv: TV, p: dict) -> None:
        ds = tv.having("set_mute", TRUST["volume"])
        if ds and "muted" in p:
            await self._try(ds, lambda d: d.set_mute(bool(p["muted"])), "")
            tv.status["muted"] = bool(p["muted"])
        else:
            await self._try(tv.having("mute_toggle"), lambda d: d.key("mute"), self._unpaired_hint(tv, "This TV cannot be muted remotely."))

    async def do_power_on(self, tv: TV, p: dict) -> str:
        sent = False
        if tv.rec.get("mac"):
            await asyncio.to_thread(wake, tv.rec["mac"], tv.rec["ip"])
            sent = True
        err = None
        for d in tv.having("power_on") + tv.having("power_on_key"):
            try:
                await asyncio.wait_for(d.power_on() if "power_on" in d.caps else d.power_on_key(), 10)
                sent = True
                break
            except (DriverError, asyncio.TimeoutError) as e:
                err = e
        if not sent:
            raise DriverError(str(err or "") or "To turn this TV on, ScreenInfo needs its MAC address. Add it under Details.")
        return "Wake signal sent"

    async def do_power_off(self, tv: TV, p: dict) -> None:
        await self._try(tv.having("power_off", TRUST["power"]), lambda d: d.power_off(),
                        self._unpaired_hint(tv, "This TV cannot be turned off remotely."))
        tv.page_seen = 0
        tv.page_opened = time.time()  # give it time to shut down before signage may reopen

    async def do_media(self, tv: TV, p: dict) -> None:
        cmd = p.get("cmd")
        if cmd not in ("play", "pause", "stop"):
            raise DriverError("Unknown command.")
        if cmd == "stop" and tv.override:
            tv.override = None  # the page goes back to its playlist
            if tv.page_alive:
                return
        holding = tv.hold > time.time()
        if cmd == "stop":
            tv.hold = time.time() + 60  # keeps signage from starting its next item mid-stop
        try:
            async with tv.play_lock:
                await self._try(tv.having("media_control", ("cast", "dlna", "lg", "roku", "adb", "androidtv", "samsung")),
                                lambda d: d.media_control(cmd), self._unpaired_hint(tv, "Nothing to control on this TV."))
        except DriverError:
            if not (cmd == "stop" and holding):
                raise
        finally:
            if cmd == "stop":
                tv.hold, tv.now = 0.0, None

    async def do_seek(self, tv: TV, p: dict) -> None:
        await self._try(tv.having("seek"), lambda d: d.seek(float(p["position"])), "This TV cannot skip to a position.")

    async def do_launch(self, tv: TV, p: dict) -> None:
        await self._try(tv.having("launch", TRUST["app"]), lambda d: d.launch(str(p["id"])), "This TV cannot open apps remotely.")

    async def do_input(self, tv: TV, p: dict) -> None:
        await self._try(tv.having("inputs", ("mdc", "lg", "samsung", "roku", "adb", "androidtv")), lambda d: d.set_input(str(p["id"])), "This TV cannot switch input remotely.")

    async def do_text(self, tv: TV, p: dict) -> None:
        await self._try(tv.having("send_text", ("lg", "samsung", "roku", "androidtv", "adb")),
                        lambda d: d.send_text(str(p["text"])[:500]), "This TV does not accept typed text.")

    async def do_toast(self, tv: TV, p: dict) -> None:
        await self._try(tv.having("toast"), lambda d: d.toast(str(p["text"])[:200]), "Only LG TVs show pop-up messages.")

    async def do_open_url(self, tv: TV, p: dict) -> None:
        url = self._clean_url(p.get("url"))
        ds = [tv.drivers[k] for k in self._openers(tv) if k in URL_OPENERS] + tv.having("open_link")
        if ds:
            tv.page_seen = 0
            return await self._try(ds, lambda d: d.open_url(url), "")
        raise DriverError(self._unpaired_hint(tv, "This TV has no web browser ScreenInfo can open."))

    @staticmethod
    def _clean_url(url) -> str:
        url = str(url or "").strip()
        if url and "://" not in url:
            url = "https://" + url
        u = urlsplit(url)
        if u.scheme not in ("http", "https") or not u.hostname or len(url) > 2000:
            raise DriverError("Enter a web address, such as https://example.com.")
        return url

    async def lists(self, tv: TV, what: str) -> list[dict]:
        cap = {"apps": "apps", "inputs": "inputs"}[what]
        res = await self._try(tv.having(cap, ("mdc", "lg", "samsung", "roku", "adb", "androidtv")),
                              lambda d: getattr(d, what)(), "Not available on this TV.")
        return sorted(res, key=lambda a: a["name"].lower()) if what == "apps" else res

    async def screenshot(self, tv: TV) -> tuple[bytes, str]:
        return await self._try(tv.having("screenshot", ("lg", "adb")), lambda d: d.screenshot(), "This TV does not share its picture.")

    # ---------- casting ----------
    def base(self, tv: TV) -> str:
        return f"http://{source_ip_for(tv.rec['ip'] or '8.8.8.8')}:{self.port}"

    def ref(self, tv: TV, mid: str, clip: bool = False) -> MediaRef:
        m = self.store["media"].get(mid)
        if not m or m["status"] != "ready":
            raise DriverError("That file is not ready yet." if m else "That file is no longer in the library.")
        root = f"{self.base(tv)}/m/{mid}/"
        if clip:
            return MediaRef(root + "clip.mp4", "video", "video/mp4", m["name"], 600, 0, root + "thumb.jpg")
        ext, mime = (".jpg", "image/jpeg") if m["kind"] == "image" else (".mp4", "video/mp4")
        return MediaRef(root + "file" + ext, m["kind"], mime, m["name"], m["duration"], m["size"], root + "thumb.jpg")

    async def send(self, tv: TV, mid: str) -> str:
        """Play a library item using whichever protocol works on this TV."""
        m = self.store["media"].get(mid)
        self.ref(tv, mid)  # checks it is ready
        need = "play_image" if m["kind"] == "image" else "play_video"

        async def via(d: Driver) -> str:
            if d.kind == "roku" and m["kind"] == "image":
                if not await self.library.clip(mid):
                    raise DriverError("This picture could not be prepared for Roku.")
                await d.play(self.ref(tv, mid, clip=True))
            else:
                await d.play(self.ref(tv, mid))
            return d.label

        label = await self._try(tv.having(need, ("cast", "dlna", "roku", "adb")), via,
                                self._unpaired_hint(tv, "ScreenInfo has no way to send media to this TV."))
        tv.now = {"media": mid, "name": m["name"], "via": label, "at": time.time(), "duration": m["duration"] or 600}
        return label

    async def do_cast(self, tv: TV, p: dict) -> str:
        mid = p.get("media", "")
        self.ref(tv, mid)
        m = self.store["media"][mid]
        if tv.page_alive:
            tv.override = {"media": mid, "at": time.time()}
            return "Showing on the ScreenInfo page"
        tv.hold = time.time() + 365 * 86400
        try:
            async with tv.play_lock:
                label = await self.send(tv, mid)
            if m["duration"]:  # signage carries on when the video ends
                tv.hold = time.time() + m["duration"] + 2
            return "Sent with " + label
        except DriverError:
            if not self._openers(tv):
                tv.hold = 0.0
                raise
        tv.hold, tv.override = 0.0, {"media": mid, "at": time.time()}
        try:
            await self.open_page(tv)
        except DriverError:
            tv.override = None
            raise
        return "Showing on the TV"

    async def do_cast_url(self, tv: TV, p: dict) -> str:
        url = self._clean_url(p.get("url"))
        ext = urlsplit(url).path.lower().rsplit(".", 1)[-1]
        mime = {"mp4": "video/mp4", "m3u8": "application/x-mpegurl", "webm": "video/webm", "mkv": "video/x-matroska",
                "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png"}.get(ext)
        if not mime:
            await self.do_open_url(tv, {"url": url})
            return "Opened on the TV's browser"
        kind = "image" if mime.startswith("image") else "video"
        ref = MediaRef(url, kind, mime, url.rsplit("/", 1)[-1][:80])
        ds = [d for d in tv.having(f"play_{kind}", ("cast", "dlna", "roku", "adb")) if not (d.kind == "roku" and kind == "image")]
        tv.hold = time.time() + 365 * 86400
        try:
            await self._try(ds, lambda d: d.play(ref), self._unpaired_hint(tv, "ScreenInfo has no way to send media to this TV."))
        except DriverError:
            tv.hold = 0.0
            raise
        return "Sent"

    # ---------- the on-TV page ----------
    def page_url(self, tv: TV) -> str:
        return f"{self.base(tv)}/s/{tv.rec['code']}"

    def home_url(self, tv: TV) -> str:
        """What to store as a display's browser home page. /tv is the same for every display:
        the server tells them apart by IP address, which only works if no two share one."""
        ip = tv.rec["ip"]
        if ip and sum(t.rec["ip"] == ip for t in self.tvs.values()) == 1:
            return f"{self.base(tv)}/tv"
        return self.page_url(tv)

    def by_ip(self, ip: str) -> TV | None:
        hits = [t for t in self.tvs.values() if t.rec["ip"] == ip]
        return hits[0] if len(hits) == 1 else None

    def _openers(self, tv: TV) -> list[str]:
        ks = [k for k in PAGE_OPENERS if k in tv.drivers and tv.drivers[k].paired]
        return ks

    async def open_page(self, tv: TV) -> None:
        """Bring up the ScreenInfo page and wait until it checks in, trying each way this TV allows."""
        async with tv.page_lock:
            if tv.page_alive:
                return
            tv.page_covered = False
            ks = sorted(self._openers(tv), key=lambda k: k != "mdc")
            if not ks:
                raise DriverError(self._unpaired_hint(
                    tv, f"ScreenInfo cannot open this TV's browser by itself. Open {self.page_url(tv)} on the TV."))
            if tv.rec.get("page_way") in ks:  # start with what worked last time
                ks.sort(key=lambda k: k != tv.rec["page_way"])
            refused = []
            for k in ks:
                tv.page_opened = time.time()
                try:
                    if k == "mdc":
                        await self._open_by_source(tv)
                    else:
                        await asyncio.wait_for(tv.drivers[k].open_url(self.page_url(tv)), 20)
                except (DriverError, asyncio.TimeoutError) as e:
                    refused.append(str(e))
                    continue
                if await self._page_arrives(tv, 25 if k == "mdc" else 15):
                    if tv.rec.get("page_way") != k:
                        tv.rec["page_way"] = k
                        self.store.save()
                    tv.note = ""
                    return
            if "mdc" in ks and tv.old_source is not None:
                await self._restore_source(tv)
            if len(refused) == len(ks) and refused[0]:
                raise DriverError(refused[0])
            if "mdc" in tv.drivers:
                raise DriverError(
                    "The display did not open the ScreenInfo page. " +
                    ("Set it as the display's web browser home page once: the steps are in the Signage tab."
                     if tv.drivers["mdc"].paired else "Connect Samsung display control in the Details tab, then try again."))
            raise DriverError("The TV was told to open the ScreenInfo page, but the page never loaded. Either its browser did "
                              f"not start, or the TV cannot reach this PC (run allow-firewall.bat). To test, open {self.page_url(tv)} "
                              "in the TV's browser.")

    async def _page_arrives(self, tv: TV, seconds: float) -> bool:
        end = time.time() + seconds
        while time.time() < end:
            if tv.page_seen > tv.page_opened:
                return True
            await asyncio.sleep(0.3)
        return False

    async def _open_by_source(self, tv: TV) -> None:
        d = tv.drivers["mdc"]
        if not (await d.status()).get("power"):
            await d.power_on()
            await asyncio.sleep(8)
        now = await d.source()
        if now != WEB_BROWSER:
            tv.old_source = now
        await d.show_browser()
        tv.page_opened = time.time()

    async def _restore_source(self, tv: TV) -> None:
        src, tv.old_source = tv.old_source, None
        try:
            await tv.drivers["mdc"].set_input(f"mdc{src}")
        except DriverError as e:
            log.info("could not restore the source on %s: %s", tv.rec["name"], e)

    async def do_takeover(self, tv: TV, p: dict) -> str:
        if tv.page_alive:
            return "ScreenInfo already has this screen"
        await self.open_page(tv)
        return "ScreenInfo has the screen"

    async def do_release(self, tv: TV, p: dict) -> str:
        """Hand the screen back: end signage and return to what was showing before."""
        await self.do_signage_stop(tv, p)
        if tv.old_source is not None:
            await self._restore_source(tv)
        else:
            await self.do_key(tv, {"key": "home"})
        tv.page_seen = 0.0
        return "Screen handed back"

    async def do_open_page(self, tv: TV, p: dict) -> str:
        return await self.do_takeover(tv, p)

    def by_code(self, code: str) -> TV | None:
        return next((t for t in self.tvs.values() if t.rec["code"] == code), None)

    def page_state(self, tv: TV, item: str | None, done: str | None, hidden: bool = False) -> dict:
        was = (tv.page_alive, tv.page_item)
        if not hidden:  # a page in the background is not on screen
            tv.page_seen = time.time()
        tv.page_item = (item or "")[:120] or None
        if not was[0] and tv.page_alive:
            tv.status.update(online=True, power=True)
        if done and tv.override and done == f"{tv.override['media']}-{int(tv.override['at'])}":
            tv.override = None
        s = tv.rec.get("signage")
        pl = self.store["playlists"].get(s["playlist"]) if s else None
        out = {"name": tv.rec["name"], "items": [], "ticker": "", "clock": False, "shuffle": False, "override": None}
        if pl:
            out.update(items=[i for i in map(self._page_item, pl["items"]) if i], ticker=pl.get("ticker", ""),
                       clock=bool(pl.get("clock")), shuffle=bool(pl.get("shuffle")))
        if tv.override and tv.override["media"] in self.store["media"]:
            o = self._page_item({"type": "media", "media": tv.override["media"], "duration": 0})
            if o:
                out["override"] = {**o, "key": f"{o['id']}-{int(tv.override['at'])}"}
        out["rev"] = hashlib.sha1(json.dumps(out, sort_keys=True).encode()).hexdigest()[:12]
        if was != (tv.page_alive, tv.page_item):
            self.on_change()
        return out

    def _page_item(self, it: dict) -> dict | None:
        if it["type"] == "web":
            return {"id": it["url"], "type": "web", "url": it["url"], "duration": it["duration"]}
        m = self.store["media"].get(it.get("media"))
        if not m or m["status"] != "ready":
            return None
        return {"id": m["id"], "type": m["kind"], "duration": it["duration"],
                "url": f"/m/{m['id']}/file{'.jpg' if m['kind'] == 'image' else '.mp4'}"}

    def _page_missing(self, tv: TV) -> bool:
        """Has the signage page gone, because the TV restarted or someone closed it?"""
        s = tv.rec.get("signage")
        if (not s or not s.get("keep", True) or tv.page_alive or not tv.status.get("power") or not self._openers(tv)
                or self.resolve_mode(tv) != "page" or tv.hold > time.time() or tv.page_lock.locked()):
            return False
        return time.time() - tv.page_seen > 40 and time.time() - tv.page_opened > 90

    async def _reopen_page(self, tv: TV) -> None:
        try:
            await self.open_page(tv)
        except DriverError as e:
            tv.note = str(e)
        self.on_change()

    # ---------- setting up many Samsung commercial displays ----------
    def _display(self, tv: TV) -> None:
        for k, name in (("mdc", "Samsung display control"), ("samsung", "Samsung remote")):
            if k not in tv.drivers:
                raise DriverError("This is not a Samsung commercial display.")
            if not tv.drivers[k].paired:
                raise DriverError(f"Connect {name} first.")

    async def do_browser_start(self, tv: TV, p: dict) -> str:
        """Put the display at the same starting point every time: its web browser, freshly opened."""
        self._display(tv)
        tv.hold = time.time() + 300  # keeps signage from reopening its page during the steps
        async with tv.page_lock:
            await self._open_by_source(tv)
        return "The display's web browser is opening"

    async def do_type_home(self, tv: TV, p: dict) -> str:
        self._display(tv)
        await tv.drivers["samsung"].send_text(self.home_url(tv))
        return "Address typed"

    async def do_check_home(self, tv: TV, p: dict) -> str:
        self._display(tv)
        if not await self._home_works(tv):
            raise DriverError("The display's browser did not open the ScreenInfo page. Check the home page address on the display, "
                              "and that it can reach this PC on TCP 8770.")
        return "The home page works"

    async def _home_works(self, tv: TV) -> bool:
        async with tv.page_lock:
            tv.page_seen, tv.page_covered, tv.hold = 0.0, False, 0.0
            await self._open_by_source(tv)
            if not await self._page_arrives(tv, 25):
                return False
        tv.rec["page_way"], tv.note = "mdc", ""
        self.store.save()
        return True

    @staticmethod
    def clean_steps(steps) -> list[dict]:
        keys = {"up", "down", "left", "right", "ok", "back", "home", "menu", *"0123456789"}
        out = []
        for s in steps if isinstance(steps, list) else []:
            gap = max(0.6, min(8.0, float(s.get("gap", 1))))
            if s.get("address"):
                out.append({"address": True, "gap": gap})
            elif s.get("key") in keys:
                out.append({"key": s["key"], "gap": gap})
            else:
                raise DriverError("Those steps could not be read. Record them again.")
        if not 1 <= len(out) <= 150 or not any("address" in s for s in out):
            raise DriverError("The steps must include typing the address. Record them again.")
        return out

    def run_job(self, title: str, tvs: list[TV], work) -> None:
        if self.job["running"]:
            raise DriverError("Another setup is still running.")
        self.job = job = {"running": True, "title": title, "rows": {t.id: {"state": "waiting", "text": "Waiting"} for t in tvs}}
        few = asyncio.Semaphore(6)

        async def one(tv: TV) -> None:
            def say(text: str, state: str = "working") -> None:
                job["rows"][tv.id] = {"state": state, "text": text}
                self.on_change()

            async with few:
                try:
                    say("Starting")
                    say(await work(tv, say), "done")
                except DriverError as e:
                    say(str(e), "failed")
                except Exception as e:
                    log.exception("setup of %s failed", tv.rec["name"])
                    say(f"Stopped by an unexpected error: {type(e).__name__}", "failed")
            self.spawn(self.refresh(tv))

        async def go() -> None:
            try:
                await asyncio.gather(*(one(t) for t in tvs))
            finally:
                job["running"] = False
                self.on_change()

        self.spawn(go())
        self.on_change()

    def connect_displays(self, tvs: list[TV], pin: str) -> None:
        async def work(tv: TV, say) -> str:
            if "mdc" not in tv.drivers:
                raise DriverError("Not a Samsung commercial display.")
            mdc, remote = tv.drivers["mdc"], tv.drivers.get("samsung")
            if not mdc.paired:
                say("Connecting display control")
                if (await mdc.pair_start()).get("ask") == "pin":
                    if not pin:
                        raise DriverError("This display needs its PIN. Enter it and connect again.")
                    await mdc.pair_finish(pin)  # one try only: wrong PINs lock the display
            if remote and not remote.paired:
                say("Choose Allow on this display")
                await remote.pair_start()
            return "Connected"

        self.run_job("Connecting", tvs, work)

    def copy_home_page(self, tvs: list[TV], steps: list[dict]) -> None:
        async def work(tv: TV, say) -> str:
            self._display(tv)
            remote = tv.drivers["samsung"]
            before = await tv.drivers["mdc"].source()
            say("Opening the web browser")
            await self.do_browser_start(tv, {})
            await asyncio.sleep(STEP_SETTLE)
            for n, s in enumerate(steps, 1):
                say(f"Step {n} of {len(steps)}")
                await asyncio.sleep(s["gap"] * STEP_PACE)
                await (remote.send_text(self.home_url(tv)) if "address" in s else remote.key(s["key"]))
            say("Checking")
            await asyncio.sleep(2 * STEP_PACE)
            if await self._home_works(tv):
                return "Ready"
            tv.old_source = None
            await tv.drivers["mdc"].set_input(f"mdc{before}")
            raise DriverError("The steps ran, but the ScreenInfo page did not open. This display may be a different model, or its "
                              "menus may have started somewhere else.")

        self.run_job("Copying the home page", tvs, work)

    # ---------- signage ----------
    def resolve_mode(self, tv: TV) -> str:
        """page: the TV's browser runs the playlist. direct: this PC sends each item in turn."""
        s = tv.rec.get("signage") or {}
        if s.get("mode") in ("page", "direct"):
            return s["mode"]
        if tv.page_alive:
            return "page"
        ks = self._openers(tv)
        can_send = tv.caps() & {"play_image", "play_video"}
        if set(ks) & {"lg", "samsung", "mdc"} or (ks and not (can_send and set(tv.drivers) & {"cast", "dlna"})):
            return "page"
        return "direct" if can_send else "page"

    async def do_signage(self, tv: TV, p: dict) -> str:
        pid = p.get("playlist")
        if not pid:
            return await self.do_signage_stop(tv, p)
        if pid not in self.store["playlists"]:
            raise DriverError("That playlist no longer exists.")
        mode = p.get("mode") if p.get("mode") in ("page", "direct", "auto") else "auto"
        old = tv.rec.get("signage") or {}
        tv.rec["signage"] = {"playlist": pid, "mode": mode, "keep": old.get("keep", True)}
        tv.override, tv.hold, tv.note = None, 0.0, ""
        self.store.save()
        self._start_signage(tv)
        if self.resolve_mode(tv) == "page" and not tv.page_alive:
            try:
                await self.open_page(tv)
            except DriverError as e:
                tv.note = str(e)
                raise
        return "Signage started"

    async def do_signage_stop(self, tv: TV, p: dict) -> str:
        had = tv.rec.get("signage")
        direct = tv.task is not None
        self._stop_task(tv)
        tv.rec["signage"], tv.override, tv.note, tv.hold = None, None, "", 0.0
        self.store.save()
        if had and direct:
            try:
                await self.do_media(tv, {"cmd": "stop"})
            except DriverError:
                pass
        return "Signage stopped"

    def _stop_task(self, tv: TV) -> None:
        if tv.task:
            tv.task.cancel()
        tv.task, tv.direct_item = None, None

    def _start_signage(self, tv: TV) -> None:
        self._stop_task(tv)
        if self.resolve_mode(tv) == "direct":
            tv.task = asyncio.ensure_future(self._direct_loop(tv))

    async def _direct_loop(self, tv: TV) -> None:
        pos = fails = 0
        while True:
            s = tv.rec.get("signage")
            pl = self.store["playlists"].get(s["playlist"]) if s else None
            if not pl:
                return
            if tv.hold > time.time() or (tv.checked and not tv.status.get("power")):
                await asyncio.sleep(2)
                continue
            items = [i for i in pl["items"] if i["type"] == "web" or
                     (self.store["media"].get(i.get("media")) or {}).get("status") == "ready"]
            if not tv.caps() & {"open_url", "open_link"}:
                items = [i for i in items if i["type"] != "web"]
            if not items:
                tv.note = "This playlist has nothing this TV can show."
                await asyncio.sleep(5)
                continue
            it = items[pos % len(items)]
            pos += 1
            try:
                if it["type"] == "web":
                    await self.do_open_url(tv, {"url": it["url"]})
                    wait = it["duration"]
                else:
                    async with tv.play_lock:
                        if tv.hold > time.time():  # someone cast while we waited
                            pos -= 1
                            continue
                        await self.send(tv, it["media"])
                    m = self.store["media"][it["media"]]
                    wait = m["duration"] + 1 if m["kind"] == "video" else it["duration"]
                    if len(items) == 1 and m["kind"] == "image":
                        wait = max(wait, 240)  # nothing to change to; refresh so the TV does not go idle
                tv.direct_item, tv.note, fails = it.get("media") or it["url"], "", 0
            except asyncio.CancelledError:
                raise
            except Exception as e:
                tv.note = str(e) if isinstance(e, DriverError) else "Something went wrong sending to this TV."
                log.info("signage on %s: %s", tv.rec["name"], e)
                fails += 1
                wait = min(60, 4 * fails)
            self.on_change()
            end = time.time() + max(3, wait)
            while time.time() < end and tv.hold < time.time():
                await asyncio.sleep(0.5)

    # ---------- schedules ----------
    def schedule_targets(self, s: dict) -> list[TV]:
        t = s["targets"]
        return [tv for tv in self.tvs.values()
                if "all" in t or tv.id in t or (tv.rec.get("group") and "group:" + tv.rec["group"] in t)]

    async def _schedule_loop(self) -> None:
        while True:
            now = datetime.now()
            for s in list(self.store["schedules"].values()):
                if not s["enabled"] or now.weekday() not in s["days"]:
                    continue
                h, m = map(int, s["time"].split(":"))
                late = (now - now.replace(hour=h, minute=m, second=0, microsecond=0)).total_seconds()
                stamp = now.strftime("%Y-%m-%d ") + s["time"]
                if 0 <= late < 120 and self._ran.get(s["id"]) != stamp:
                    self._ran[s["id"]] = stamp
                    for tv in self.schedule_targets(s):
                        self.spawn(self._run_schedule(tv, s))
            await asyncio.sleep(5)

    async def _run_schedule(self, tv: TV, s: dict) -> None:
        try:
            if s["action"] == "play":
                if not tv.status.get("power"):
                    try:
                        await self.do_power_on(tv, {})
                    except DriverError:
                        pass
                    for _ in range(12):
                        await asyncio.sleep(5)
                        await self.refresh(tv)
                        if tv.status.get("power"):
                            await asyncio.sleep(5)  # let the TV finish starting
                            break
                await self.do_signage(tv, {"playlist": s["playlist"]})
            else:
                await self.act(tv, {"stop": "signage_stop", "on": "power_on", "off": "power_off"}[s["action"]], {})
        except DriverError as e:
            tv.note = f"Schedule “{s['name']}”: {e}"
            log.warning("schedule %s on %s: %s", s["name"], tv.rec["name"], e)
        self.on_change()
