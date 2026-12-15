"""End-to-end tests: the real server and drivers against pretend TVs.
Linux only, since it needs several loopback addresses.   pytest -q tests"""
from __future__ import annotations

import asyncio
import io
import json
import subprocess
import sys
import time
from pathlib import Path

import aiohttp
import pytest
from PIL import Image

sys.path[:0] = [str(Path(__file__).resolve().parent.parent), str(Path(__file__).resolve().parent)]
from fake_tvs import IPS, start_all  # noqa: E402

from screeninfo import discovery, netutil, server  # noqa: E402
from screeninfo.media import ffmpeg_path  # noqa: E402

PORT = 8799


class Env:
    async def call(self, method, path, body=None, expect=200):
        async with self.http.request(method, f"http://127.0.0.1:{PORT}{path}", json=body) as r:
            d = await r.json()
            assert r.status == expect, d
            return d

    async def do(self, tv, action, **kw):
        r = (await self.call("POST", "/api/do", {"tvs": [self.ids[tv]], "action": action, **kw}))["results"][0]
        return r

    async def tv(self, name):
        return next(t for t in (await self.call("GET", "/api/state"))["tvs"] if t["id"] == self.ids[name])

    async def until(self, fn, sec=12):
        end = time.time() + sec
        while time.time() < end:
            v = await fn()
            if v:
                return v
            await asyncio.sleep(0.2)
        raise AssertionError("timed out")

    async def ready(self, mid):
        async def f():
            m = next(x for x in (await self.call("GET", "/api/state"))["media"] if x["id"] == mid)
            assert m["status"] != "error", m
            return m if m["status"] == "ready" else None
        return await self.until(f, 60)

    async def upload(self, name, data):
        fd = aiohttp.FormData()
        fd.add_field("file", data, filename=name)
        async with self.http.post(f"http://127.0.0.1:{PORT}/api/media", data=fd) as r:
            assert r.status == 200, await r.text()
            return (await r.json())["ids"][0]


def run(test):
    """Start everything, sign in, add all the TVs, run the test."""
    def wrapper(tmp_path, monkeypatch):
        from aiohttp import web

        async def main():
            monkeypatch.setattr(netutil, "is_private", lambda ip: True)
            e = Env()
            e.fake = await start_all()
            e.fake["android"].data_dir = tmp_path
            e.app = server.build_app(tmp_path, PORT)
            r = web.AppRunner(e.app, access_log=None)
            await r.setup()
            await web.TCPSite(r, "0.0.0.0", PORT).start()
            e.http = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True))
            e.mgr = e.app["mgr"]
            try:
                await e.call("POST", "/api/setup", {"password": "correct horse"})
                await e.call("POST", "/api/scan", {"range": "127.0.1.1-8"})

                async def scanned():
                    s = (await e.call("GET", "/api/state"))["scan"]
                    return s["found"] if not s["running"] and s["found"] else None
                e.found = {f["ip"]: f for f in await e.until(scanned)}
                e.ids = {}
                for k, ip in IPS.items():
                    assert ip in e.found, f"{k} not found"
                    e.ids[k] = (await e.call("POST", "/api/tvs", {"ip": ip}))["id"]
                await test(e)
            finally:
                await e.http.close()
                await r.cleanup()
                for f in e.fake.values():
                    if f.page:
                        f.page.cancel()
                    await f.runner.cleanup()
                e.fake["qmc"].mdc_server.close()
                e.fake["qmc2"].mdc_server.close()
                e.fake["dlna"].udp.close()
                e.fake["cast"].server.close()
                for s in e.fake["android"].servers:
                    s.close()
        asyncio.run(main())
    wrapper.__name__ = test.__name__
    return wrapper


def picture(w=800, h=600):
    b = io.BytesIO()
    Image.new("RGB", (w, h), "teal").save(b, "PNG")
    return b.getvalue()


def movie(tmp, codec="mpeg4", ext="avi", sec=2):
    p = Path(tmp) / f"m.{ext}"
    subprocess.run([ffmpeg_path(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"testsrc=s=321x241:d={sec}", "-f", "lavfi", "-i",
                    f"sine=d={sec}", "-c:v", codec, "-shortest", str(p)], check=True)
    return p.read_bytes()


@run
async def test_discovery(e):
    f = e.found
    assert f[IPS["samsung"]]["brand"] == "Samsung" and f[IPS["samsung"]]["name"] == "Lobby Samsung"
    assert "lg" in f[IPS["lg"]]["protocols"] and "mdc" not in f[IPS["samsung"]]["protocols"]
    assert f[IPS["roku"]]["brand"] == "TCL Roku TV"
    assert f[IPS["cast"]]["protocols"]["cast"]["uuid"].startswith("1111")
    assert f[IPS["dlna"]]["brand"] == "Sony" and f[IPS["dlna"]]["protocols"]["dlna"]["avt"].endswith("/avt")


@run
async def test_samsung(e):
    s = e.fake["samsung"]
    assert "Connect" in (await e.do("samsung", "key", key="up"))["message"]
    s.allow = False
    assert "Device Connection Manager" in (await e.call("POST", f"/api/tvs/{e.ids['samsung']}/pair", {"kind": "samsung"}, 409))["error"]
    s.allow = True
    assert (await e.call("POST", f"/api/tvs/{e.ids['samsung']}/pair", {"kind": "samsung"}))["done"]
    assert (await e.do("samsung", "key", key="volup"))["ok"]
    assert (await e.do("samsung", "text", text="hé"))["ok"]
    assert (await e.call("GET", f"/api/tvs/{e.ids['samsung']}/apps"))[0]["name"] == "YouTube"
    assert (await e.do("samsung", "launch", id="111299001912"))["ok"]
    assert (await e.do("samsung", "open_url", url="example.com"))["ok"]
    await asyncio.sleep(0.2)
    assert ("SendRemoteKey", "KEY_VOLUP") in s.log and ("run", "111299001912") in s.log
    assert any(x[0] == "ed.apps.launch" and x[1]["metaTag"] == "https://example.com" for x in s.log)
    assert (await e.do("samsung", "power_off"))["ok"]
    await asyncio.sleep(0.2)
    assert s.power == "standby"
    assert (await e.do("samsung", "power_off"))["ok"]  # must not toggle it back on
    await asyncio.sleep(0.2)
    assert s.power == "standby"
    assert (await e.do("samsung", "power_on"))["ok"]
    await asyncio.sleep(0.2)
    assert s.power == "on"
    s.lists_apps = False  # newer models stay silent
    e.mgr.tvs[e.ids["samsung"]].drivers["samsung"]._apps = None
    assert {a["name"] for a in await e.call("GET", f"/api/tvs/{e.ids['samsung']}/apps")} == {"YouTube", "Netflix", "Internet"}
    await e.mgr.tvs[e.ids["samsung"]].drivers["samsung"].close()
    assert (await e.do("samsung", "key", key="home"))["ok"]
    assert ("connect", "12345678") in s.log  # saved token reused


@run
async def test_commercial_display(e):
    s, i = e.fake["qmc"], e.ids["qmc"]
    assert e.found[IPS["qmc"]]["model"] == "QM55C" and "mdc" in e.found[IPS["qmc"]]["protocols"]
    mid = await e.upload("a.png", picture())
    await e.ready(mid)
    await e.call("POST", f"/api/tvs/{i}/pair", {"kind": "samsung"})
    # what used to be reported as a success
    r = await e.do("qmc", "cast", media=mid)
    assert not r["ok"] and "Connect Samsung display control" in r["message"], r
    # PIN: asked for, wrong one tried once only, right one accepted
    s.pin = "123456"
    assert (await e.call("POST", f"/api/tvs/{i}/pair", {"kind": "mdc"}))["ask"] == "pin"
    assert "not right" in (await e.call("POST", f"/api/tvs/{i}/pair", {"kind": "mdc", "code": "0000"}, 409))["error"]
    assert s.tries == 1
    assert (await e.call("POST", f"/api/tvs/{i}/pair", {"kind": "mdc", "code": "123456"}))["done"]
    # home page not set yet: explains, and puts the old source back
    r = await e.do("qmc", "takeover")
    assert not r["ok"] and "home page" in r["message"], r
    assert s.source == 0x21
    s.home = (await e.tv("qmc"))["page_url"]
    r = await e.do("qmc", "cast", media=mid)
    assert r["ok"] and s.source == 0x65, r
    t = await e.tv("qmc")
    assert t["page_alive"] and "takeover" in t["caps"]
    assert e.mgr.tvs[i].override["media"] == mid
    assert (await e.do("qmc", "volume", level=22))["ok"] and s.volume == 22
    # somebody picks HDMI by hand: the page no longer counts as on screen
    s.source = 0x21
    await e.mgr.refresh(e.mgr.tvs[i])
    assert not (await e.tv("qmc"))["page_alive"]
    assert (await e.do("qmc", "cast", media=mid))["ok"] and s.source == 0x65
    assert (await e.do("qmc", "release"))["ok"] and s.source == 0x21
    # off: taking over turns it on first
    s.on = 0
    assert (await e.do("qmc", "takeover"))["ok"] and s.on == 1


@run
async def test_set_up_many_displays(e):
    from screeninfo import manager
    manager.STEP_SETTLE, manager.STEP_PACE = 0.2, 0.2
    a, b = e.fake["qmc"], e.fake["qmc2"]
    b.pin = "4321"
    ids = [e.ids["qmc"], e.ids["qmc2"]]

    async def finished():
        j = (await e.call("GET", "/api/state"))["job"]
        return j if not j["running"] else None
    await e.call("POST", "/api/displays/connect", {"tvs": ids})
    rows = (await e.until(finished, 30))["rows"]
    assert rows[ids[0]]["state"] == "done" and "PIN" in rows[ids[1]]["text"] and b.tries == 0
    await e.call("POST", "/api/displays/connect", {"tvs": ids[1:], "pin": "4321"})
    assert (await e.until(finished, 30))["rows"][ids[1]]["state"] == "done"
    # show it once
    await e.call("POST", "/api/displays/copy", {"tvs": ids}, 400)
    assert (await e.do("qmc", "browser_start"))["ok"]
    for k in ("down", "right", "ok"):
        assert (await e.do("qmc", "key", key=k))["ok"]
    assert (await e.do("qmc", "type_home"))["ok"]
    assert (await e.do("qmc", "key", key="ok"))["ok"]
    await asyncio.sleep(0.2)
    assert a.home.endswith(f":{PORT}/tv")
    assert (await e.do("qmc", "check_home"))["ok"]
    await e.call("POST", "/api/displays/taught", {"tv": ids[0], "steps": [{"key": "down"}]}, 409)
    steps = [{"key": "down", "gap": 1}, {"key": "right", "gap": 1}, {"key": "ok", "gap": 1}, {"address": True, "gap": 2}, {"key": "ok", "gap": 1}]
    await e.call("POST", "/api/displays/taught", {"tv": ids[0], "steps": steps})
    # repeat it
    await e.call("POST", "/api/displays/copy", {"tvs": ids[1:]})
    rows = (await e.until(finished, 60))["rows"]
    assert rows[ids[1]] == {"state": "done", "text": "Ready"}, rows
    assert b.home == a.home and (await e.tv("qmc2"))["page_alive"]
    # a display whose menu is laid out differently is reported, and gets its source back
    b.home, b.source, b.FIELD = None, 0x23, ["KEY_UP"]
    await e.call("POST", "/api/displays/copy", {"tvs": ids[1:]})
    rows = (await e.until(finished, 60))["rows"]
    assert rows[ids[1]]["state"] == "failed" and b.source == 0x23
    async with aiohttp.ClientSession() as s, s.get(f"http://127.0.0.1:{PORT}/tv") as r:
        assert "not in ScreenInfo yet" in await r.text()


async def lg_checks(e):
    s = e.fake["lg"]
    assert (await e.call("POST", f"/api/tvs/{e.ids['lg']}/pair", {"kind": "lg"}))["done"]
    assert (await e.do("lg", "key", key="left"))["ok"]
    assert (await e.do("lg", "volume", level=33))["ok"]
    assert (await e.do("lg", "open_url", url="https://example.com"))["ok"]
    assert (await e.do("lg", "toast", text="hi"))["ok"]
    await asyncio.sleep(0.2)
    assert ("button", "LEFT") in s.log and s.volume == 33
    assert ("system.launcher/open", {"target": "https://example.com"}) in s.log
    assert (await e.call("GET", f"/api/tvs/{e.ids['lg']}/inputs"))[0]["name"] == "Set-top box"
    assert "Netflix" in {a["name"] for a in await e.call("GET", f"/api/tvs/{e.ids['lg']}/apps")}
    async with e.http.get(f"http://127.0.0.1:{PORT}/api/tvs/{e.ids['lg']}/screen.jpg") as r:
        assert Image.open(io.BytesIO(await r.read())).size == (960, 540)
    t = await e.until(lambda: _app(e, "lg", "Set-top box"))
    assert t["status"]["power"] and t["mac"] == "a1:b2:c3:d4:e5:01"


async def _app(e, name, app):
    t = await e.tv(name)
    return t if t["status"]["app"] == app else None


@run
async def test_lg(e):
    await lg_checks(e)


@run
async def test_lg_2026(e):
    e.fake["lg"].modern = True
    await lg_checks(e)


@run
async def test_roku(e):
    s = e.fake["roku"]
    assert (await e.do("roku", "key", key="ok"))["ok"] and s.log[-1][1] == "Select"
    s.limited = True
    assert "Control by mobile apps" in (await e.do("roku", "key", key="ok"))["message"]
    s.limited = False
    assert (await e.call("GET", f"/api/tvs/{e.ids['roku']}/inputs")) == [{"id": "tvinput.hdmi1", "name": "Cable box"}]
    mid = await e.upload("photo.png", picture())
    await e.ready(mid)
    s.has_player = False
    assert "Media Assistant" in (await e.do("roku", "cast", media=mid))["message"]
    s.has_player = True
    r = await e.do("roku", "cast", media=mid)
    assert r["ok"], r
    assert s.fetched[-1][:2] == (206, "video/mp4")  # a picture arrives as video


@run
async def test_cast(e):
    s = e.fake["cast"]
    mid = await e.upload("photo.png", picture())
    await e.ready(mid)
    r = await e.do("cast", "cast", media=mid)
    assert r["ok"] and "Google Cast" in r["message"], r
    assert s.fetched[-1][1] == "image/jpeg"
    assert (await e.do("cast", "media", cmd="pause"))["ok"]
    assert (await e.do("cast", "volume", level=60))["ok"]
    await asyncio.sleep(0.3)
    assert s.media["playerState"] == "PAUSED" and s.volume == 0.6
    assert (await e.do("cast", "key", key="voldown"))["ok"]  # falls back to setting the level
    t = await e.tv("cast")
    await e.mgr.refresh(e.mgr.tvs[e.ids["cast"]])
    t = await e.tv("cast")
    assert t["view"]["how"] == "sent" and t["view"]["label"] == "photo"
    assert (await e.do("cast", "media", cmd="stop"))["ok"]
    await asyncio.sleep(0.3)
    assert s.app is None
    s.fail = True
    assert "allow-firewall" in (await e.do("cast", "cast", media=mid))["message"]
    s.fail = False
    assert (await e.do("cast", "cast", media=mid))["ok"]  # old error does not stick


@run
async def test_android_remote(e):
    s, i = e.fake["android"], e.ids["android"]
    assert (await e.call("POST", f"/api/tvs/{i}/pair", {"kind": "androidtv"})) == {"ok": True, "done": False, "ask": "code"}
    wrong = ("00" if s.code[:2] != "00" else "01") + s.code[2:]
    assert "not right" in (await e.call("POST", f"/api/tvs/{i}/pair", {"kind": "androidtv", "code": wrong}, 409))["error"]
    assert (await e.call("POST", f"/api/tvs/{i}/pair", {"kind": "androidtv", "code": s.code.upper()}))["done"]
    t = await e.until(lambda: _app(e, "android", "Netflix"))
    assert t["status"]["volume"] == 25 and t["status"]["power"]
    assert (await e.do("android", "key", key="up"))["ok"]
    assert (await e.do("android", "launch", id="https://www.youtube.com"))["ok"]
    assert (await e.do("android", "input", id="TV_INPUT_HDMI_2"))["ok"]
    assert (await e.do("android", "power_off"))["ok"]
    await asyncio.sleep(0.4)
    assert (await e.do("android", "power_off"))["ok"]  # already off: must not turn it on
    await asyncio.sleep(0.3)
    assert not s.power
    assert [x for x in s.log if x[0] != "pairing" and x[0] != "shell"] == [("key", 19), ("link", "https://www.youtube.com"), ("key", 244), ("key", 26)]


@run
async def test_android_debugging(e):
    s, i = e.fake["android"], e.ids["android"]
    assert (await e.call("POST", f"/api/tvs/{i}/pair", {"kind": "adb"}))["done"] and s.known_key
    assert (await e.do("android", "key", key="volup"))["ok"]
    assert (await e.do("android", "open_url", url="https://example.com/a?b=1&c='x'"))["ok"]
    assert {a["name"] for a in await e.call("GET", f"/api/tvs/{i}/apps")} == {"Netflix", "VLC"}
    async with e.http.get(f"http://127.0.0.1:{PORT}/api/tvs/{i}/screen.jpg") as r:
        assert Image.open(io.BytesIO(await r.read())).size == (1280, 720)
    lines = [x[1] for x in s.log]
    assert "input keyevent 24" in lines
    assert any("-d 'https://example.com/a?b=1&c=" in x for x in lines)  # quoted, so nothing runs in the TV's shell
    assert (await _app(e, "android", "Home")) or await e.until(lambda: _app(e, "android", "Home"))


@run
async def test_dlna_and_video(e):
    import tempfile
    s = e.fake["dlna"]
    with tempfile.TemporaryDirectory() as d:
        mid = await e.upload("clip.avi", movie(d))
        m = await e.ready(mid)
        assert 1.5 < m["duration"] < 2.6 and m["w"] % 2 == 0 and m["h"] % 2 == 0
        mid2 = await e.upload("safe.mp4", movie(d, "libx264", "mp4"))  # 4:4:4, must be converted
        await e.ready(mid2)
    for picky in (False, True):
        s.picky = picky
        assert (await e.do("dlna", "cast", media=mid))["ok"]
        assert s.fetched[-1][:2] == (206, "video/mp4")
    await e.mgr.refresh(e.mgr.tvs[e.ids["dlna"]])
    t = await e.tv("dlna")
    assert t["status"]["state"] == "playing" and t["view"]["label"] == "clip" and t["status"]["volume"] == 20
    assert (await e.do("dlna", "volume", level=44))["ok"] and s.volume == 44
    assert (await e.do("dlna", "seek", position=1))["ok"]
    assert (await e.do("dlna", "media", cmd="stop"))["ok"] and s.state == "STOPPED"
    assert not (await e.do("dlna", "power_off"))["ok"]


@run
async def test_signage(e):
    a, b = await e.upload("a.png", picture()), await e.upload("b.png", picture(300, 900))
    await e.ready(a), await e.ready(b)
    pid = (await e.call("POST", "/api/playlists", {"name": "Loop", "items": [{"type": "media", "media": a, "duration": 3}, {"type": "media", "media": b, "duration": 3}, {"type": "web", "url": "example.com", "duration": 5}], "ticker": "Hi"}))["id"]
    # sent item by item to a TV with no browser
    assert (await e.do("cast", "signage", playlist=pid))["ok"]
    await e.until(lambda: _n(e.fake["cast"].fetched, 3), 14)
    # casting something interrupts it, stop resumes it
    assert (await e.do("cast", "cast", media=b))["ok"]
    n = len(e.fake["cast"].fetched)
    await asyncio.sleep(4)
    assert len(e.fake["cast"].fetched) == n
    assert (await e.do("cast", "media", cmd="stop"))["ok"]
    await e.until(lambda: _n(e.fake["cast"].fetched, n + 1), 8)
    assert (await e.do("cast", "signage_stop"))["ok"]
    # opened in the browser on an LG
    await e.call("POST", f"/api/tvs/{e.ids['lg']}/pair", {"kind": "lg"})
    assert (await e.do("lg", "signage", playlist=pid))["ok"]
    url = next(x[1]["target"] for x in e.fake["lg"].log if x[0] == "system.launcher/open")
    async with aiohttp.ClientSession() as tvhttp:  # the TV is not signed in
        async with tvhttp.get(url) as r:
            assert r.status == 200
        async with tvhttp.get(url + "/state?i=" + a) as r:
            st = await r.json()
        assert len(st["items"]) == 3 and st["ticker"] == "Hi"
        assert (await e.tv("lg"))["page_alive"]
        assert (await e.do("lg", "cast", media=b))["ok"]
        async with tvhttp.get(url + "/state") as r:
            key = (await r.json())["override"]["key"]
        async with tvhttp.get(url + f"/state?done={key}") as r:
            assert (await r.json())["override"] is None
        async with tvhttp.get(f"http://127.0.0.1:{PORT}/api/state") as r:
            assert r.status == 401
    await e.call("DELETE", f"/api/playlists/{pid}")
    assert (await e.tv("lg"))["signage"] is None


async def _n(lst, n):
    return len(lst) >= n


@run
async def test_schedule(e):
    import datetime as dt
    await e.call("POST", f"/api/tvs/{e.ids['samsung']}/pair", {"kind": "samsung"})
    await e.call("PATCH", f"/api/tvs/{e.ids['samsung']}", {"group": "Lobby"})
    now = dt.datetime.now()
    await e.call("POST", "/api/schedules", {"time": now.strftime("%H:%M"), "days": [now.weekday()], "targets": ["group:Lobby"], "action": "off"})
    await e.until(lambda: _eq(e.fake["samsung"], "standby"), 12)
    await asyncio.sleep(6)
    assert e.fake["samsung"].power == "standby"  # ran once only


async def _eq(s, v):
    return s.power == v


@run
async def test_security(e):
    base = f"http://127.0.0.1:{PORT}"
    async with aiohttp.ClientSession() as s:
        for method, path in (("GET", "/api/state"), ("POST", "/api/do"), ("POST", "/api/media"), ("GET", "/api/ws")):
            async with s.request(method, base + path) as r:
                assert r.status == 401, path
        async with s.post(base + "/api/setup", json={"password": "another one"}) as r:
            assert r.status == 403
        for _ in range(8):
            async with s.post(base + "/api/login", json={"password": "nope"}) as r:
                assert r.status == 403
        async with s.post(base + "/api/login", json={"password": "correct horse"}) as r:
            assert r.status == 429
        async with s.get(base + "/m/../screeninfo.json") as r:
            assert r.status in (401, 404) or "login" in str(r.url)
        async with s.get(base + "/m/%2e%2e/screeninfo.json") as r:
            assert r.status == 404 or "login" in str(r.url)
    async with e.http.post(base + "/api/logout", headers={"Origin": "http://evil.example"}) as r:
        assert r.status == 403
    with pytest.raises(AssertionError):
        await e.upload("x.exe", b"MZ")
    bad = await e.do("cast", "open_url", url="file:///etc/passwd")
    assert not bad["ok"]


def test_ranges(monkeypatch):
    assert netutil.parse_range("192.168.1.0/30") == ["192.168.1.1", "192.168.1.2"]
    assert len(netutil.parse_range("10.0.0.10-60")) == 51
    for bad in ("8.8.8.8", "10.0.0.0/8", "hello", "1.2.3"):
        with pytest.raises(ValueError):
            netutil.parse_range(bad)


def test_store_survives_corruption(tmp_path):
    from screeninfo.store import Store
    s = Store(tmp_path)
    s["tvs"]["x"] = {"name": "é"}
    s.save()
    assert Store(tmp_path)["tvs"]["x"]["name"] == "é"
    (tmp_path / "screeninfo.json").write_text("{broken")
    assert Store(tmp_path)["tvs"] == {}
    assert (tmp_path / "screeninfo.broken.json").exists()
