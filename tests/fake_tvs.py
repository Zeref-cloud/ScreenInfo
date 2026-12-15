"""Pretend TVs for testing without hardware. Each runs on its own loopback
address, so the real drivers talk to them over real sockets.

    python tests/fake_tvs.py        keeps them running to try the dashboard
"""
from __future__ import annotations

import asyncio
import io
import json
import re
import ssl
import struct
import sys
from pathlib import Path

import aiohttp
from aiohttp import web
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

IPS = {"samsung": "127.0.1.1", "lg": "127.0.1.2", "roku": "127.0.1.3", "cast": "127.0.1.4", "dlna": "127.0.1.5", "android": "127.0.1.6", "qmc": "127.0.1.7", "qmc2": "127.0.1.8"}


class Tls(ssl.SSLContext):
    cert_dir = ""


def self_signed() -> ssl.SSLContext:
    import tempfile

    from androidtvremote2.certificate_generator import generate_selfsigned_cert

    cert, key = generate_selfsigned_cert("fake")
    d = Path(tempfile.mkdtemp())
    (d / "c").write_bytes(cert)
    (d / "k").write_bytes(key)
    ctx = Tls(ssl.PROTOCOL_TLS_SERVER)
    ctx.cert_dir = str(d)
    ctx.load_cert_chain(d / "c", d / "k")
    return ctx


async def serve(app: web.Application, ip: str, *ports: int, tls=None) -> web.AppRunner:
    r = web.AppRunner(app, access_log=None)
    await r.setup()
    for p in ports:
        await web.TCPSite(r, ip, p, ssl_context=tls if p in (8002, 3001) else None).start()
    return r


async def fetch(url: str) -> tuple[int, str, int]:
    """What a real TV does on being told to play: get the file."""
    async with aiohttp.ClientSession() as s, s.get(url, headers={"Range": "bytes=0-"}) as r:
        return r.status, r.content_type, len(await r.read())


class Fake:
    has_browser = True

    def __init__(self):
        self.log: list = []
        self.fetched: list = []
        self.page: asyncio.Task | None = None

    def browse(self, url: str) -> None:
        """Open the ScreenInfo page the way a TV browser would, and keep it running."""
        if self.page:
            self.page.cancel()
        self.page = None
        if self.has_browser and "/s/" in url:
            self.page = asyncio.ensure_future(self._page(url))

    @staticmethod
    async def _page(url: str) -> None:
        async with aiohttp.ClientSession() as s:
            while True:
                async with s.get(url + "/state") as r:
                    await r.read()
                await asyncio.sleep(1)


class FakeSamsung(Fake):
    allow, power, visible, lists_apps = True, "on", None, True
    ip, model = IPS["samsung"], "QE55Q60D"

    async def start(self, tls):
        app = web.Application()
        app.router.add_get("/api/v2/", self.info)
        app.router.add_route("*", "/api/v2/applications/{id}", self.app)
        app.router.add_get("/api/v2/channels/samsung.remote.control", self.ws)
        return await serve(app, self.ip, 8001, 8002, tls=tls)

    def remote(self, p: dict) -> None:
        pass

    async def info(self, req):
        return web.json_response({"device": {"name": "[TV] Lobby Samsung", "modelName": self.model, "wifiMac": "a0:b1:c2:d3:e4:f5", "PowerState": self.power, "type": "Samsung SmartTV"}, "type": "Samsung SmartTV"})

    async def app(self, req):
        i = req.match_info["id"]
        if i not in ("111299001912", "3201907018807", "org.tizen.browser"):
            return web.json_response({"code": 404}, status=404)
        if req.method == "POST":
            self.visible = i
            self.log.append(("run", i))
            return web.json_response({"ok": True})
        return web.json_response({"id": i, "visible": self.visible == i})

    async def ws(self, req):
        ws = web.WebSocketResponse()
        await ws.prepare(req)
        if not self.allow:
            await ws.send_json({"event": "ms.channel.unauthorized"})
            return ws
        self.log.append(("connect", req.query.get("token")))
        await ws.send_json({"event": "ms.channel.connect", "data": {} if req.query.get("token") else {"token": "12345678"}})
        async for m in ws:
            d = json.loads(m.data)
            p = d["params"]
            self.log.append((p.get("TypeOfRemote") or p.get("event"), p.get("DataOfCmd") or p.get("data")))
            self.remote(p)
            if p.get("event") == "ed.apps.launch":
                self.browse(p["data"]["metaTag"])
            if p.get("DataOfCmd") == "KEY_POWER":
                self.power = "standby" if self.power == "on" else "on"
            if p.get("event") == "ed.installedApp.get" and self.lists_apps:
                await ws.send_json({"event": "ed.installedApp.get", "data": {"data": [{"appId": "111299001912", "name": "YouTube", "app_type": 2}]}})
        return ws


class FakeQmc(FakeSamsung):
    """Commercial display: takes remote keys, ignores "open the browser", obeys MDC on port 1515."""
    ip, model, has_browser = IPS["qmc"], "QM55C", False
    on, volume, muted, source, home, pin, device_id, tries = 1, 15, 0, 0x21, None, None, 1, 0

    async def start(self, tls):
        self.tls = tls
        self.mdc_server = await asyncio.start_server(self.mdc, self.ip, 1515)
        return await super().start(tls)

    FIELD = ["KEY_DOWN", "KEY_RIGHT", "KEY_ENTER"]  # browser > settings > address field

    def remote(self, p):
        import base64
        if p.get("TypeOfRemote") == "SendInputString":
            self.typed = base64.b64decode(p["Cmd"]).decode() if self.presses == self.FIELD else None
        elif p.get("TypeOfRemote") == "SendRemoteKey":
            self.presses.append(p["DataOfCmd"])
            if p["DataOfCmd"] == "KEY_ENTER" and self.typed:
                self.home, self.typed = self.typed, None

    def __init__(self, ip=IPS["qmc"]):
        super().__init__()
        self.ip, self.presses, self.typed = ip, [], None

    async def _page(self, url):
        """Calls from the display's own address, which is how /tv tells displays apart."""
        async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(local_addr=(self.ip, 0))) as s:
            async with s.get(url) as r:
                at = str(r.url)
            while "/s/" in at:
                async with s.get(at + "/state") as r:
                    await r.read()
                await asyncio.sleep(1)

    async def mdc(self, r, w):
        try:
            if self.pin:
                w.write(b"MDCSTART<<TLS>>")
                await w.drain()
                await w.start_tls(self.tls)
                if await r.read(16) != self.pin.encode():
                    self.tries += 1
                    w.write(b"MDCAUTH<<FAIL:0x01>>")
                    await w.drain()
                    return
                w.write(b"MDCAUTH<<PASS>>")
            while True:
                head = await r.readexactly(4)
                rest = await r.readexactly(head[3] + 1)
                assert head[0] == 0xAA and (sum(head[1:]) + sum(rest[:-1])) % 256 == rest[-1]
                cmd, data = head[1], rest[:-1]
                if head[2] != self.device_id:
                    continue  # stays silent, like the real thing
                self.log.append((cmd, data))
                if cmd == 0x11 and data:
                    self.on = data[0]
                elif cmd == 0x12 and data:
                    self.volume = data[0]
                elif cmd == 0x13 and data:
                    self.muted = data[0]
                elif cmd == 0x14 and data:
                    self.source, self.presses, self.typed = data[0], [], None
                    if self.page:
                        self.page.cancel()
                        self.page = None
                    if self.source == 0x65 and self.home:
                        self.page = asyncio.ensure_future(self._page(self.home))
                out = {0x00: bytes([self.on, self.volume, self.muted, self.source, 0x10, 0, 0]), 0x11: bytes([self.on]),
                       0x12: bytes([self.volume]), 0x13: bytes([self.muted]), 0x14: bytes([self.source])}[cmd]
                body = bytes([0xFF, self.device_id, len(out) + 2, 0x41, cmd]) + out
                w.write(b"\xaa" + body + bytes([sum(body) % 256]))
                await w.drain()
        except (asyncio.IncompleteReadError, ConnectionError, ssl.SSLError):
            pass
        finally:
            w.close()


class FakeLg(Fake):
    """webOS. With modern=True it refuses the signed request, like 2026 sets."""
    modern, prompt, volume, muted, app_id = False, True, 12, False, "com.webos.app.hdmi1"

    async def start(self, tls):
        app = web.Application()
        app.router.add_get("/", self.root)
        app.router.add_get("/input", self.pointer)
        app.router.add_get("/capture.jpg", self.capture)
        return await serve(app, IPS["lg"], 3000, 3001, tls=tls)

    async def capture(self, _):
        buf = io.BytesIO()
        Image.linear_gradient("L").resize((960, 540)).convert("RGB").save(buf, "JPEG")
        return web.Response(body=buf.getvalue(), content_type="image/jpeg")

    async def pointer(self, req):
        ws = web.WebSocketResponse()
        await ws.prepare(req)
        async for m in ws:
            self.log.append(("button", re.search(r"name:(\w+)", m.data)[1]))
        return ws

    async def root(self, req):
        if req.headers.get("Upgrade", "").lower() != "websocket":
            return web.Response(text="Hello world\n")
        ws = web.WebSocketResponse()
        await ws.prepare(req)
        async for m in ws:
            d = json.loads(m.data)
            out = {"id": d.get("id")}
            if d["type"] == "hello":
                out.update(type="hello", payload={"protocolVersion": 1, "deviceType": "tv", "deviceOS": "webOS", "deviceOSVersion": "8.0.0", "deviceUUID": "lg-uuid"})
            elif d["type"] == "register":
                signed = "signatures" in d["payload"]["manifest"]
                if self.modern and signed:
                    out.update(type="error", error="403 insufficient permissions")
                elif d["payload"].get("client-key"):
                    out.update(type="registered", payload={"client-key": d["payload"]["client-key"]})
                else:
                    await ws.send_json({**out, "type": "response", "payload": {"pairingType": "PROMPT", "returnValue": True}})
                    await asyncio.sleep(0.3)
                    out.update(type="registered", payload={"client-key": "lg-key"})
            else:
                out.update(type="response", payload={"returnValue": True, **self.answer(d["uri"].removeprefix("ssap://"), d.get("payload") or {}, req)})
            await ws.send_json(out)
        return ws

    def answer(self, uri, p, req):
        if d := {
            "com.webos.service.tvpower/power/getPowerState": {"state": "Active"},
            "com.webos.applicationManager/getForegroundAppInfo": {"appId": self.app_id},
            "com.webos.applicationManager/listLaunchPoints": {"launchPoints": [{"id": "netflix", "title": "Netflix"}, {"id": "com.webos.app.browser", "title": "Web Browser"}]},
            "com.webos.applicationManager/listApps": {"apps": [{"id": "netflix", "title": "Netflix"}]},
            "tv/getExternalInputList": {"devices": [{"id": "HDMI_1", "label": "Set-top box", "appId": "com.webos.app.hdmi1"}]},
            "audio/getVolume": {"volume": self.volume, "muted": self.muted, "volumeStatus": {"volume": self.volume, "muteStatus": self.muted, "soundOutput": "tv_speaker"}},
            "audio/getStatus": {"volume": self.volume, "mute": self.muted},
            "com.webos.service.apiadapter/audio/getSoundOutput": {"soundOutput": "tv_speaker"},
            "system/getSystemInfo": {"modelName": "OLED55C4"},
            "com.webos.service.update/getCurrentSWInformation": {"product_name": "webOSTV 8.0", "major_ver": "05", "minor_ver": "10", "device_id": "a1:a1:a1:a1:a1:a1"},
            "com.webos.service.connectionmanager/getinfo": {"wiredInfo": {"macAddress": "a1:b2:c3:d4:e5:01"}},
            "com.webos.media/getForegroundAppInfo": {"foregroundAppInfo": []},
            "com.webos.service.networkinput/getPointerInputSocket": {"socketPath": f"wss://{IPS['lg']}:3001/input"},
            "tv/executeOneShot": {"imageUri": f"http://{IPS['lg']}:3000/capture.jpg"},
        }.get(uri):
            return d
        self.log.append((uri, p))
        if uri == "system.launcher/open":
            self.browse(p["target"])
        if uri == "audio/setVolume":
            self.volume = p["volume"]
        return {}


class FakeRoku(Fake):
    limited, has_player, app, state = False, True, ("", "Home"), "close"

    async def start(self, _):
        app = web.Application()
        app.router.add_get("/query/{q}", self.query)
        app.router.add_post("/{verb:keypress|launch}/{arg}", self.post)
        return await serve(app, IPS["roku"], 8060)

    async def query(self, req):
        q = req.match_info["q"]
        player = '<app id="782875" type="appl">Media Assistant</app>' if self.has_player else ""
        body = {
            "device-info": "<device-info><user-device-name>Break room Roku</user-device-name><vendor-name>TCL</vendor-name><model-name>55S455</model-name><is-tv>true</is-tv><wifi-mac>b0:b1:b2:b3:b4:b5</wifi-mac><power-mode>PowerOn</power-mode></device-info>",
            "active-app": f'<active-app><app id="{self.app[0]}">{self.app[1]}</app></active-app>',
            "media-player": f'<player error="false" state="{self.state}"><position>4000 ms</position><duration>60000 ms</duration></player>',
            "apps": f'<apps><app id="12" type="appl">Netflix</app>{player}<app id="tvinput.hdmi1" type="tvin">Cable box</app></apps>',
        }[q]
        return web.Response(text=body, content_type="text/xml")

    async def post(self, req):
        if self.limited and req.match_info["verb"] == "keypress":
            return web.Response(status=403, text="ECP command not allowed in Limited mode")
        self.log.append((req.match_info["verb"], req.match_info["arg"], dict(req.query)))
        if "u" in req.query:
            self.app, self.state = ("782875", "Media Assistant"), "play"
            self.fetched.append(await fetch(req.query["u"]))
        return web.Response()


DESC = """<?xml version="1.0"?><root xmlns="urn:schemas-upnp-org:device-1-0"><device><deviceType>urn:schemas-upnp-org:device:MediaRenderer:1</deviceType>
<friendlyName>Meeting room Bravia</friendlyName><manufacturer>Sony</manufacturer><modelName>KD-55X80</modelName><UDN>uuid:sony-1</UDN><serviceList>
<service><serviceType>urn:schemas-upnp-org:service:AVTransport:1</serviceType><controlURL>/avt</controlURL></service>
<service><serviceType>urn:schemas-upnp-org:service:RenderingControl:1</serviceType><controlURL>/rc</controlURL></service></serviceList></device></root>"""


class FakeDlna(Fake):
    uri, state, volume, picky = "", "NO_MEDIA_PRESENT", 20, False

    async def start(self, _):
        app = web.Application()
        app.router.add_get("/desc.xml", lambda r: web.Response(text=DESC, content_type="text/xml"))
        app.router.add_post("/{svc}", self.soap)
        loop = asyncio.get_running_loop()
        outer = self

        class Ssdp(asyncio.DatagramProtocol):
            def connection_made(self, t):
                self.t = t

            def datagram_received(self, data, addr):
                self.t.sendto(f"HTTP/1.1 200 OK\r\nST: urn:schemas-upnp-org:device:MediaRenderer:1\r\nLOCATION: http://{IPS['dlna']}:7676/desc.xml\r\n\r\n".encode(), addr)

        outer.udp, _ = await loop.create_datagram_endpoint(Ssdp, local_addr=(IPS["dlna"], 1900))
        return await serve(app, IPS["dlna"], 7676)

    async def soap(self, req):
        import html

        action = req.headers["SOAPACTION"].strip('"').split("#")[1]
        body = await req.text()
        out = ""
        self.log.append(action)
        if action == "SetAVTransportURI":
            if self.picky and "DIDL" in body:
                return web.Response(status=500, text="<e><errorCode>714</errorCode><errorDescription>Illegal MIME</errorDescription></e>")
            self.uri = html.unescape(re.search(r"<CurrentURI>(.*?)</CurrentURI>", body)[1])
            self.state = "STOPPED"
        elif action == "Play":
            self.state = "PLAYING"
            self.fetched.append(await fetch(self.uri))
        elif action in ("Pause", "Stop"):
            self.state = "PAUSED_PLAYBACK" if action == "Pause" else "STOPPED"
        elif action == "SetVolume":
            self.volume = int(re.search(r"<DesiredVolume>(\d+)", body)[1])
        elif action == "GetTransportInfo":
            out = f"<CurrentTransportState>{self.state}</CurrentTransportState>"
        elif action == "GetPositionInfo":
            out = f"<RelTime>0:00:03</RelTime><TrackDuration>0:00:10</TrackDuration><TrackURI>{html.escape(self.uri)}</TrackURI>"
        elif action == "GetVolume":
            out = f"<CurrentVolume>{self.volume}</CurrentVolume>"
        elif action == "GetMute":
            out = "<CurrentMute>0</CurrentMute>"
        return web.Response(text=f'<s:Envelope xmlns:s="x"><s:Body><u:R xmlns:u="y">{out}</u:R></s:Body></s:Envelope>', content_type="text/xml")


class FakeCast(Fake):
    """Enough of the Cast v2 protocol for launch, load, pause, volume and stop."""
    app, volume, muted, media, fail = None, 0.3, False, None, False

    async def start(self, tls):
        app = web.Application()
        app.router.add_get("/setup/eureka_info", lambda r: web.json_response({"name": "Boardroom Google TV", "device_info": {"model_name": "Chromecast", "manufacturer": "Google", "ssdp_udn": "11111111-2222-3333-4444-555555555555", "mac_address": "c0:c1:c2:c3:c4:c5"}}))
        self.server = await asyncio.start_server(self.client, IPS["cast"], 8009, ssl=tls)
        return await serve(app, IPS["cast"], 8008)

    def status(self):
        s = {"volume": {"level": self.volume, "muted": self.muted, "controlType": "attenuation"}, "isStandBy": False, "isActiveInput": True}
        if self.app:
            s["applications"] = [{"appId": self.app, "displayName": "Default Media Receiver", "sessionId": "s1", "transportId": "t1", "statusText": "", "namespaces": [{"name": "urn:x-cast:com.google.cast.media"}]}]
        return {"type": "RECEIVER_STATUS", "status": s}

    async def client(self, r, w):
        from pychromecast.generated import cast_channel_pb2 as pb

        def send(ns, data, src="receiver-0"):
            m = pb.CastMessage()
            m.protocol_version, m.source_id, m.destination_id, m.namespace, m.payload_type = 0, src, "*", ns, 0
            m.payload_utf8 = json.dumps(data)
            b = m.SerializeToString()
            w.write(struct.pack(">I", len(b)) + b)

        M = "urn:x-cast:com.google.cast.media"
        R = "urn:x-cast:com.google.cast.receiver"
        try:
            while True:
                n = struct.unpack(">I", await r.readexactly(4))[0]
                m = pb.CastMessage()
                m.ParseFromString(await r.readexactly(n))
                d = json.loads(m.payload_utf8)
                t, rid = d.get("type"), d.get("requestId", 0)
                if t == "PING":
                    send(m.namespace, {"type": "PONG"})
                elif m.namespace == R:
                    self.log.append((t, d.get("appId") or d.get("volume")))
                    if t == "LAUNCH":
                        self.app = d["appId"]
                    elif t == "STOP":
                        self.app = self.media = None
                    elif t == "SET_VOLUME":
                        self.volume, self.muted = d["volume"].get("level", self.volume), d["volume"].get("muted", self.muted)
                    send(R, {**self.status(), "requestId": rid})
                elif m.namespace == M:
                    self.log.append((t, None))
                    if t == "LOAD":
                        got = await fetch(d["media"]["contentId"])
                        self.fetched.append(got)
                        self.media = {"mediaSessionId": 1, "playbackRate": 1, "playerState": "IDLE" if self.fail else "PLAYING", "currentTime": 0, "supportedMediaCommands": 15, "media": {**d["media"], "duration": 10}, "volume": {"level": 1, "muted": False}}
                        if self.fail:
                            self.media["idleReason"] = "ERROR"
                    elif t in ("PAUSE", "PLAY") and self.media:
                        self.media["playerState"] = "PAUSED" if t == "PAUSE" else "PLAYING"
                    send(M, {"type": "MEDIA_STATUS", "status": [self.media] if self.media else [], "requestId": rid}, "t1")
                await w.drain()
        except (asyncio.IncompleteReadError, ConnectionError, ssl.SSLError):
            w.close()


class FakeAndroid(Fake):
    """Google TV remote protocol with real pairing arithmetic, plus Android debugging."""
    power, app, debugging, data_dir = True, "com.netflix.ninja", True, None

    async def start(self, tls):
        ip = IPS["android"]
        self.tls = tls
        self.paired = self.known_key = False
        self.servers = [await asyncio.start_server(self.pairing, ip, 6467, ssl=tls),
                        await asyncio.start_server(self.remote, ip, 6466, ssl=tls),
                        await asyncio.start_server(self.adb, ip, 5555)]
        return await serve(web.Application(), ip)

    @staticmethod
    async def read(r, cls):
        n = shift = 0
        while True:
            b = (await r.readexactly(1))[0]
            n |= (b & 127) << shift
            shift += 7
            if b < 128:
                break
        m = cls()
        m.ParseFromString(await r.readexactly(n))
        return m

    @staticmethod
    def send(w, m):
        from google.protobuf.internal.encoder import _EncodeVarint
        _EncodeVarint(w.write, m.ByteSize())
        w.write(m.SerializeToString())

    async def pairing(self, r, w):
        from androidtvremote2.polo_pb2 import OuterMessage

        def msg():
            m = OuterMessage()
            m.protocol_version, m.status = 2, OuterMessage.STATUS_OK
            return m
        try:
            while True:
                got = await self.read(r, OuterMessage)
                m = msg()
                if got.HasField("pairing_request"):
                    self.log.append(("pairing", got.pairing_request.client_name))
                    m.pairing_request_ack.SetInParent()
                elif got.HasField("options"):
                    m.options.SetInParent()
                elif got.HasField("configuration"):
                    m.configuration_ack.SetInParent()
                    self.code, self.secret = self.make_code(w)
                elif got.HasField("secret"):
                    if got.secret.secret != self.secret:
                        m.status = OuterMessage.STATUS_BAD_SECRET
                    else:
                        self.paired = True
                        m.secret_ack.secret = self.secret
                self.send(w, m)
        except (asyncio.IncompleteReadError, ConnectionError, ssl.SSLError):
            w.close()

    def make_code(self, w):
        import hashlib

        from cryptography import x509

        mine = next(Path(self.cert_dir).glob("c")).read_bytes()
        theirs = (Path(self.data_dir) / "androidtv_cert.pem").read_bytes()
        h = hashlib.sha256()
        for pem in (theirs, mine):
            n = x509.load_pem_x509_certificate(pem).public_key().public_numbers()
            for v in (n.n, n.e):
                h.update(v.to_bytes((v.bit_length() + 7) // 8, "big"))
        h.update(b"\xab\xcd")
        return f"{h.digest()[0]:02x}abcd", h.digest()

    async def remote(self, r, w):
        from androidtvremote2.remotemessage_pb2 import RemoteMessage

        if not self.paired:
            w.transport.abort()
            return
        m = RemoteMessage()
        m.remote_configure.code1 = 622
        m.remote_configure.device_info.model = "BRAVIA 4K"
        self.send(w, m)
        try:
            while True:
                got = await self.read(r, RemoteMessage)
                if got.HasField("remote_configure"):
                    m = RemoteMessage()
                    m.remote_set_active.active = 622
                    self.send(w, m)
                elif got.HasField("remote_set_active"):
                    m = RemoteMessage()
                    m.remote_ime_key_inject.app_info.app_package = self.app
                    self.send(w, m)
                    m = RemoteMessage()
                    m.remote_set_volume_level.volume_level, m.remote_set_volume_level.volume_max = 25, 100
                    self.send(w, m)
                    m = RemoteMessage()
                    m.remote_start.started = self.power
                    self.send(w, m)
                elif got.HasField("remote_key_inject"):
                    self.log.append(("key", got.remote_key_inject.key_code))
                    if got.remote_key_inject.key_code == 26:
                        self.power = not self.power
                        m = RemoteMessage()
                        m.remote_start.started = self.power
                        self.send(w, m)
                elif got.HasField("remote_app_link_launch_request"):
                    self.log.append(("link", got.remote_app_link_launch_request.app_link))
        except (asyncio.IncompleteReadError, ConnectionError, ssl.SSLError):
            w.close()

    async def adb(self, r, w):
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding, utils

        def send(cmd, a0, a1, data=b""):
            c = int.from_bytes(cmd, "little")
            w.write(struct.pack("<6I", c, a0, a1, len(data), sum(data) & 0xFFFFFFFF, c ^ 0xFFFFFFFF) + data)

        async def recv():
            c, a0, a1, n, _, _ = struct.unpack("<6I", await r.readexactly(24))
            return c.to_bytes(4, "little"), a0, a1, await r.readexactly(n) if n else b""

        token, rid = b"T" * 20, 0
        try:
            while True:
                cmd, a0, a1, data = await recv()
                if cmd == b"CNXN":
                    send(b"AUTH", 1, 0, token)
                elif cmd == b"AUTH" and a0 == 2:
                    key = serialization.load_pem_private_key((Path(self.data_dir) / "adbkey").read_bytes(), None).public_key()
                    key.verify(data, token, padding.PKCS1v15(), utils.Prehashed(hashes.SHA1()))
                    send(b"CNXN", 0x01000000, 4096, b"device::\0") if self.known_key else send(b"AUTH", 1, 0, token)
                elif cmd == b"AUTH" and a0 == 3:
                    self.known_key = True  # somebody pressed Allow
                    send(b"CNXN", 0x01000000, 4096, b"device::\0")
                elif cmd == b"OPEN":
                    rid += 1
                    send(b"OKAY", rid, a0)
                    kind, _, line = data.rstrip(b"\0").decode().partition(":")
                    self.log.append((kind, line))
                    out = self.shell(line)
                    for i in range(0, len(out), 4096):
                        send(b"WRTE", rid, a0, out[i:i + 4096])
                        await w.drain()
                        while (await recv())[0] != b"OKAY":
                            pass
                    send(b"CLSE", rid, a0)
                await w.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            w.close()

    def shell(self, line: str) -> bytes:
        if line.startswith("screencap"):
            buf = io.BytesIO()
            Image.effect_noise((1920, 1080), 40).convert("RGB").save(buf, "PNG")
            return buf.getvalue()
        if "dumpsys" in line:
            return b"  mWakefulness=Awake\n  mCurrentFocus=Window{1a2 u0 com.amazon.tv.launcher/com.amazon.tv.launcher.ui.Home}\n"
        if "query-activities" in line:
            return b"2 activities found:\n  priority=0 x\n    com.netflix.ninja/.MainActivity\n    org.videolan.vlc/.StartActivity\n"
        return b"Starting: Intent\n"


async def start_all() -> dict[str, Fake]:
    tls = self_signed()
    tvs = {"samsung": FakeSamsung(), "lg": FakeLg(), "roku": FakeRoku(), "cast": FakeCast(), "dlna": FakeDlna(), "android": FakeAndroid(), "qmc": FakeQmc(), "qmc2": FakeQmc(IPS["qmc2"])}
    tvs["android"].cert_dir = tls.cert_dir
    for f in tvs.values():
        f.runner = await f.start(tls)
    return tvs


if __name__ == "__main__":
    async def run():
        await start_all()
        print("Pretend TVs are running. In ScreenInfo, they can be added by a test script only.")
        await asyncio.Event().wait()

    asyncio.run(run())
