"""LG webOS TVs, through the same connection LG's phone app uses (ports 3001/3000).

aiowebostv handles the details that differ by year: encrypted or plain
connection, and the unsigned pairing that 2026 sets require."""
from __future__ import annotations

import asyncio
from urllib.parse import urlsplit, urlunsplit

import aiohttp
from aiowebostv import WebOsClient
from aiowebostv.exceptions import WebOsTvError, WebOsTvPairError

from .base import Driver, DriverError, NeedsPairing

KEYS = {
    "up": "UP", "down": "DOWN", "left": "LEFT", "right": "RIGHT", "ok": "ENTER", "back": "BACK", "home": "HOME",
    "menu": "MENU", "info": "INFO", "volup": "VOLUMEUP", "voldown": "VOLUMEDOWN", "mute": "MUTE", "play": "PLAY",
    "pause": "PAUSE", "stop": "STOP", "rewind": "REWIND", "forward": "FASTFORWARD", "chup": "CHANNELUP",
    "chdown": "CHANNELDOWN", "red": "RED", "green": "GREEN", "yellow": "YELLOW", "blue": "BLUE", "source": "INPUT_HUB",
    "power": "POWER",
}


class LgDriver(Driver):
    kind = "lg"
    label = "LG webOS"
    pairing = "accept"
    static_caps = frozenset({"key", "set_volume", "set_mute", "volume_step", "power_off", "apps", "launch", "inputs",
                             "open_url", "send_text", "screenshot", "toast", "media_control"})

    def __init__(self, ip, cfg, ctx):
        super().__init__(ip, cfg, ctx)
        self._c: WebOsClient | None = None
        self._lock = asyncio.Lock()

    async def _client(self, timeout: float = 12) -> WebOsClient:
        async with self._lock:
            if self._c and self._c.is_connected():
                return self._c
            if self._c is None:
                # Own session: the library closes connections on it as it sees fit.
                self._c = WebOsClient(self.ip, self.cfg.get("client_key"), connect_timeout=4)
            try:
                async with asyncio.timeout(timeout):
                    await self._c.connect()
            except WebOsTvPairError:
                self.cfg["paired"] = False
                self.cfg.pop("client_key", None)
                self.ctx.save()
                await self._drop()
                raise NeedsPairing("The LG TV needs to approve ScreenInfo. Press Connect, then accept on the TV.") from None
            except asyncio.TimeoutError:
                await self._drop()
                raise DriverError("The LG TV is not answering. Is it on?") from None
            except (WebOsTvError, aiohttp.ClientError, OSError):
                await self._drop()
                raise DriverError("The LG TV is not answering. Is it on?") from None
            if self._c.client_key and (self._c.client_key != self.cfg.get("client_key") or not self.cfg.get("paired")):
                self.cfg.update(client_key=self._c.client_key, paired=True)
                self.ctx.save()
            return self._c

    async def _drop(self) -> None:
        c, self._c = self._c, None
        if c:
            try:
                await asyncio.wait_for(c.disconnect(), 4)
            except Exception:
                pass

    async def _do(self, fn, *args):
        c = await self._client()
        try:
            return await asyncio.wait_for(fn(c, *args), 10)
        except asyncio.TimeoutError:
            raise DriverError("The LG TV took too long to answer.") from None
        except (WebOsTvError, aiohttp.ClientError, OSError) as e:
            raise DriverError(f"The LG TV refused that: {e}") from None

    async def pair_start(self) -> dict:
        self.cfg.pop("client_key", None)
        self.cfg["paired"] = False
        await self._drop()
        await self._client(timeout=70)
        return {"done": True}

    async def status(self) -> dict:
        if not self.paired:
            return {}
        c = await self._client(6)
        s = c.tv_state
        apps = s.apps or {}
        macs = c.mac_addresses if hasattr(c, "mac_addresses") else {}
        st = {"online": True, "power": s.is_on, "volume": s.volume, "muted": s.muted, "app_id": s.current_app_id,
              "app": (apps.get(s.current_app_id) or {}).get("title"), "mac": macs.get("wired") or macs.get("wifi")}
        st["model"] = (c.tv_info.system or {}).get("modelName")
        for info in s.media_state or []:
            if info.get("playState") in ("playing", "paused"):
                st["state"] = info["playState"]
        for inp in (s.inputs or {}).values():
            if inp.get("appId") == s.current_app_id:
                st["app"] = inp.get("label")
        return st

    async def key(self, key: str) -> None:
        btn = KEYS.get(key) or (key if key.isdigit() else self._nope())
        await self._do(lambda c: c.button(btn))

    async def set_volume(self, level: int) -> None:
        await self._do(lambda c: c.set_volume(level))

    async def set_mute(self, muted: bool) -> None:
        await self._do(lambda c: c.set_mute(muted))

    async def power_off(self) -> None:
        await self._do(lambda c: c.power_off())

    async def media_control(self, cmd: str) -> None:
        if cmd not in ("play", "pause", "stop"):
            self._nope()
        await self._do(lambda c: getattr(c, cmd)())

    async def apps(self) -> list[dict]:
        c = await self._client()
        inputs = {i.get("appId") for i in (c.tv_state.inputs or {}).values()}
        return [{"id": i, "name": a.get("title", i)} for i, a in (c.tv_state.apps or {}).items() if i not in inputs]

    async def launch(self, app_id: str) -> None:
        await self._do(lambda c: c.launch_app(app_id))

    async def inputs(self) -> list[dict]:
        c = await self._client()
        return [{"id": v.get("id", k), "name": v.get("label", k)} for k, v in (c.tv_state.inputs or {}).items()]

    async def set_input(self, input_id: str) -> None:
        await self._do(lambda c: c.set_input(input_id))

    async def open_url(self, url: str) -> None:
        await self._do(lambda c: c.request("system.launcher/open", {"target": url}))

    async def send_text(self, text: str) -> None:
        await self._do(lambda c: c.request("com.webos.service.ime/insertText", {"text": text, "replace": 0}))

    async def toast(self, text: str) -> None:
        await self._do(lambda c: c.send_message(text))

    async def screenshot(self) -> tuple[bytes, str]:
        res = await self._do(lambda c: c.request("tv/executeOneShot"))
        uri = res.get("imageUri")
        if not uri:
            raise DriverError("This LG TV does not share its picture.")
        # Only ever fetch from the TV itself, whatever address it reports.
        u = urlsplit(uri)
        uri = urlunsplit((u.scheme, f"{self.ip}:{u.port or 3000}", u.path, u.query, ""))
        try:
            async with self.ctx.session.get(uri, ssl=False, timeout=aiohttp.ClientTimeout(total=8)) as r:
                if r.status != 200:
                    raise DriverError("The LG TV did not hand over its picture.")
                return await r.read(), "image/jpeg"
        except (aiohttp.ClientError, asyncio.TimeoutError):
            raise DriverError("The LG TV did not hand over its picture.") from None

    async def close(self) -> None:
        await self._drop()
