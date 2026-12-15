"""Samsung Tizen TVs (2016 and later): WebSocket remote on 8002, status on 8001."""
from __future__ import annotations

import asyncio
import base64
import json

import aiohttp

from .base import Driver, DriverError, NeedsPairing

NAME = base64.b64encode(b"ScreenInfo").decode()
KEYS = {
    "up": "KEY_UP", "down": "KEY_DOWN", "left": "KEY_LEFT", "right": "KEY_RIGHT", "ok": "KEY_ENTER",
    "back": "KEY_RETURN", "home": "KEY_HOME", "menu": "KEY_MENU", "info": "KEY_INFO", "volup": "KEY_VOLUP",
    "voldown": "KEY_VOLDOWN", "mute": "KEY_MUTE", "play": "KEY_PLAY", "pause": "KEY_PAUSE", "stop": "KEY_STOP",
    "rewind": "KEY_REWIND", "forward": "KEY_FF", "chup": "KEY_CHUP", "chdown": "KEY_CHDOWN", "power": "KEY_POWER",
    "red": "KEY_RED", "green": "KEY_GREEN", "yellow": "KEY_YELLOW", "blue": "KEY_BLUE", "source": "KEY_SOURCE",
}
# Newer sets no longer list their apps, so known ids are probed instead.
KNOWN_APPS = {
    "111299001912": "YouTube", "3201907018807": "Netflix", "3201910019365": "Prime Video", "3201901017640": "Disney+",
    "3201606009684": "Spotify", "3201807016597": "Apple TV", "3201512006963": "Plex", "org.tizen.browser": "Internet",
    "3201601007625": "Hulu", "3202301029760": "Max",
}
BROWSER = "org.tizen.browser"
INPUTS = [("KEY_HDMI1", "HDMI 1"), ("KEY_HDMI2", "HDMI 2"), ("KEY_HDMI3", "HDMI 3"), ("KEY_HDMI4", "HDMI 4"),
          ("KEY_TV", "TV"), ("KEY_SOURCE", "Source menu")]


class SamsungDriver(Driver):
    kind = "samsung"
    label = "Samsung remote"
    pairing = "accept"
    static_caps = frozenset({"key", "power_off", "power_on_key", "apps", "launch", "inputs", "open_url", "send_text",
                             "volume_step", "mute_toggle", "media_control"})

    def __init__(self, ip, cfg, ctx):
        super().__init__(ip, cfg, ctx)
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._reader: asyncio.Task | None = None
        self._lock = asyncio.Lock()
        self._apps: list[dict] | None = None
        self._apps_event = asyncio.Event()

    async def _rest(self, method: str = "GET", path: str = "", timeout: float = 3) -> dict:
        err = None
        for scheme, port in (("http", 8001), ("https", 8002)):
            try:
                async with self.ctx.session.request(method, f"{scheme}://{self.ip}:{port}/api/v2/{path}", ssl=False,
                                                    timeout=aiohttp.ClientTimeout(total=timeout)) as r:
                    if r.status == 404:
                        return {}
                    return json.loads(await r.text())
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
                err = e
        raise DriverError("The Samsung TV is not answering.") from err

    async def _connect(self, timeout: float) -> aiohttp.ClientWebSocketResponse:
        token = self.cfg.get("token")
        last: Exception | None = None
        for scheme, port in (("wss", 8002), ("ws", 8001)):
            url = f"{scheme}://{self.ip}:{port}/api/v2/channels/samsung.remote.control?name={NAME}"
            if token and port == 8002:
                url += f"&token={token}"
            ws = None
            try:
                ws = await asyncio.wait_for(self.ctx.session.ws_connect(url, ssl=False, heartbeat=30), 6)
                async with asyncio.timeout(timeout):
                    while True:
                        msg = await ws.receive()
                        if msg.type != aiohttp.WSMsgType.TEXT:
                            raise DriverError("The Samsung TV closed the connection.")
                        ev = json.loads(msg.data)
                        name = ev.get("event")
                        if name == "ms.channel.connect":
                            new = (ev.get("data") or {}).get("token")
                            if new and str(new) != token:
                                self.cfg["token"] = str(new)
                            self.cfg["paired"] = True
                            self.ctx.save()
                            return ws
                        if name in ("ms.channel.unauthorized", "ms.channel.timeOut"):
                            await ws.close()
                            self.cfg["paired"] = False
                            self.cfg.pop("token", None)
                            self.ctx.save()
                            raise NeedsPairing(
                                "The Samsung TV did not allow ScreenInfo. Choose Allow when the TV asks. If it never asks, "
                                "on the TV open Settings > General > External Device Manager > Device Connection Manager, "
                                "set Access Notification to First Time Only, and remove ScreenInfo from the Device List.")
            except NeedsPairing:
                raise
            except asyncio.TimeoutError as e:
                if ws is not None:  # connected, but nobody pressed Allow
                    await ws.close()
                    raise NeedsPairing("Nobody pressed Allow on the TV in time. Try again.") from None
                last = e
            except (aiohttp.ClientError, OSError, ValueError) as e:
                last = e
        raise DriverError("The Samsung TV is not accepting a remote connection. Is it on?") from last

    async def _socket(self, timeout: float = 5) -> aiohttp.ClientWebSocketResponse:
        async with self._lock:
            if self._ws is None or self._ws.closed:
                self._ws = await self._connect(timeout)
                self._reader = asyncio.create_task(self._read(self._ws))
            return self._ws

    async def _read(self, ws) -> None:
        async for msg in ws:
            if msg.type != aiohttp.WSMsgType.TEXT:
                continue
            try:
                ev = json.loads(msg.data)
            except ValueError:
                continue
            if ev.get("event") == "ed.installedApp.get":
                self._apps = [{"id": a["appId"], "name": a.get("name", a["appId"]), "type": a.get("app_type")}
                              for a in (ev.get("data") or {}).get("data", []) if a.get("appId")]
                self._apps_event.set()

    async def _send(self, method: str, params: dict) -> None:
        for attempt in (0, 1):
            ws = await self._socket()
            try:
                return await ws.send_json({"method": method, "params": params})
            except (ConnectionError, aiohttp.ClientError, RuntimeError):
                self._ws = None
                if attempt:
                    raise DriverError("Lost the connection to the Samsung TV.") from None

    async def _click(self, key: str) -> None:
        await self._send("ms.remote.control", {"Cmd": "Click", "DataOfCmd": key, "Option": "false",
                                               "TypeOfRemote": "SendRemoteKey"})

    async def pair_start(self) -> dict:
        self.cfg.pop("token", None)
        await self.close()
        await self._socket(timeout=45)
        return {"done": True}

    async def status(self) -> dict:
        dev = (await self._rest()).get("device", {})
        power = dev.get("PowerState")
        st = {"online": True, "power": power != "standby", "mac": dev.get("wifiMac")}
        if st["power"] and self.paired:
            for aid, name in KNOWN_APPS.items():
                try:
                    if (await self._rest(path=f"applications/{aid}", timeout=1.5)).get("visible"):
                        st.update(app=name, app_id=aid)
                        break
                except DriverError:
                    break
        return st

    async def key(self, key: str) -> None:
        await self._click(KEYS.get(key) or (f"KEY_{key}" if key.isdigit() else self._nope()))

    async def power_off(self) -> None:
        # The power key is a toggle, so check first.
        if (await self.status())["power"]:
            await self._click("KEY_POWER")

    async def power_on_key(self) -> None:
        if not (await self.status())["power"]:
            await self._click("KEY_POWER")

    async def media_control(self, cmd: str) -> None:
        await self.key(cmd)

    async def apps(self) -> list[dict]:
        self._apps_event.clear()
        await self._send("ms.channel.emit", {"event": "ed.installedApp.get", "to": "host"})
        try:
            await asyncio.wait_for(self._apps_event.wait(), 3)
            if self._apps:
                return self._apps
        except asyncio.TimeoutError:
            pass
        found = []
        for aid, name in KNOWN_APPS.items():
            try:
                if (await self._rest(path=f"applications/{aid}")).get("id"):
                    found.append({"id": aid, "name": name})
            except DriverError:
                break
        return found

    async def launch(self, app_id: str) -> None:
        if app_id != BROWSER and (await self._rest("POST", f"applications/{app_id}")).get("ok"):
            return
        kind = next((a.get("type") for a in self._apps or [] if a["id"] == app_id), 2)
        await self._emit_launch(app_id, "DEEP_LINK" if kind == 2 and app_id != BROWSER else "NATIVE_LAUNCH", "")

    async def _emit_launch(self, app_id: str, action: str, meta: str) -> None:
        await self._send("ms.channel.emit", {"event": "ed.apps.launch", "to": "host", "data": {
            "action_type": action, "appId": app_id, "metaTag": meta}})

    async def open_url(self, url: str) -> None:
        await self._emit_launch(BROWSER, "NATIVE_LAUNCH", url)

    async def inputs(self) -> list[dict]:
        return [{"id": k, "name": n} for k, n in INPUTS]

    async def set_input(self, input_id: str) -> None:
        if input_id not in dict(INPUTS):
            self._nope()
        await self._click(input_id)

    async def send_text(self, text: str) -> None:
        await self._send("ms.remote.control", {"Cmd": base64.b64encode(text.encode()).decode(), "DataOfCmd": "base64",
                                               "TypeOfRemote": "SendInputString"})
        await self._send("ms.remote.control", {"TypeOfRemote": "SendInputEnd"})

    async def close(self) -> None:
        if self._reader:
            self._reader.cancel()
        if self._ws:
            await self._ws.close()
        self._ws = self._reader = None
