"""Roku TVs and sticks, through Roku's External Control Protocol (port 8060)."""
from __future__ import annotations

import asyncio
import xml.etree.ElementTree as ET
from urllib.parse import quote

import aiohttp

from .base import Driver, DriverError, MediaRef

MEDIA_ASSISTANT = "782875"  # free channel that plays a video sent by address
KEYS = {
    "up": "Up", "down": "Down", "left": "Left", "right": "Right", "ok": "Select", "back": "Back", "home": "Home",
    "menu": "Info", "info": "Info", "volup": "VolumeUp", "voldown": "VolumeDown", "mute": "VolumeMute",
    "play": "Play", "pause": "Play", "rewind": "Rev", "forward": "Fwd", "chup": "ChannelUp", "chdown": "ChannelDown",
    "power": "Power",
}
LIMITED = ("The Roku is refusing remote control. On the TV open Settings > System > Advanced system settings > "
           "Control by mobile apps > Network access and choose Enabled.")


class RokuDriver(Driver):
    kind = "roku"
    label = "Roku"

    @property
    def caps(self):
        c = {"key", "power_on", "power_off", "apps", "launch", "send_text", "volume_step", "mute_toggle",
             "media_control", "play_video", "play_image"}
        if self.cfg.get("is_tv"):
            c |= {"inputs"}
        return frozenset(c)

    async def _req(self, method: str, path: str, raw: bool = False):
        url = f"http://{self.ip}:8060/{path}"
        try:
            async with self.ctx.session.request(method, url, timeout=aiohttp.ClientTimeout(total=6),
                                                data=b"" if method == "POST" else None) as r:
                body = await r.read()
                if r.status in (401, 403):
                    raise DriverError(LIMITED)
                if r.status >= 400:
                    raise DriverError(f"The Roku answered with error {r.status}.")
                return (body, r.content_type) if raw else body.decode("utf-8", "replace")
        except (aiohttp.ClientError, asyncio.TimeoutError):
            raise DriverError("The Roku is not answering.") from None

    async def _xml(self, path: str) -> ET.Element:
        try:
            return ET.fromstring(await self._req("GET", path))
        except ET.ParseError:
            raise DriverError("The Roku sent an unreadable answer.") from None

    async def status(self) -> dict:
        info = await self._xml("query/device-info")
        is_tv = info.findtext("is-tv") == "true"
        if is_tv != bool(self.cfg.get("is_tv")):
            self.cfg["is_tv"] = is_tv
            self.ctx.save()
        mac = info.findtext("ethernet-mac") if info.findtext("network-type") == "ethernet" else info.findtext("wifi-mac")
        st = {"online": True, "power": info.findtext("power-mode", "PowerOn") == "PowerOn", "mac": mac}
        try:
            app = (await self._xml("query/active-app")).find("app")
            if app is not None:
                st["app"] = app.text or "Home"
                st["app_id"] = app.get("id")
            mp = await self._xml("query/media-player")
            state = {"play": "playing", "pause": "paused", "buffer": "buffering"}.get(mp.get("state", ""))
            if state:
                st["state"] = state
                for key, tag in (("position", "position"), ("duration", "duration")):
                    if val := mp.findtext(tag):
                        st[key] = int("".join(c for c in val if c.isdigit()) or 0) / 1000
        except DriverError:
            pass  # blocked in Limited mode, basic status still works
        return st

    async def key(self, key: str) -> None:
        await self._req("POST", "keypress/" + (KEYS.get(key) or (f"Lit_{key}" if key.isdigit() else self._nope())))

    async def power_on(self) -> None:
        await self._req("POST", "keypress/PowerOn")

    async def power_off(self) -> None:
        await self._req("POST", "keypress/PowerOff")

    async def media_control(self, cmd: str) -> None:
        await self.key({"stop": "home"}.get(cmd, cmd))

    async def apps(self) -> list[dict]:
        root = await self._xml("query/apps")
        return [{"id": a.get("id"), "name": a.text} for a in root.findall("app") if a.text and a.get("type") != "tvin"]

    async def launch(self, app_id: str) -> None:
        await self._req("POST", f"launch/{quote(app_id, safe='')}")

    async def inputs(self) -> list[dict]:
        root = await self._xml("query/apps")
        return [{"id": a.get("id"), "name": a.text} for a in root.findall("app") if a.get("type") == "tvin"]

    async def set_input(self, input_id: str) -> None:
        await self.launch(input_id)

    async def send_text(self, text: str) -> None:
        for ch in text:
            await self._req("POST", "keypress/Lit_" + quote(ch, safe=""))

    async def play(self, m: MediaRef) -> None:
        root = await self._xml("query/apps")
        if not any(a.get("id") == MEDIA_ASSISTANT for a in root.findall("app")):
            raise DriverError('Roku needs the free "Media Assistant" channel before it can show media from this PC. '
                              "Add it from the Roku channel store on the TV, then try again.")
        await self._req("POST", f"launch/{MEDIA_ASSISTANT}?t=v&videoFormat=mp4&u={quote(m.url, safe='')}"
                                f"&videoName={quote(m.title, safe='')}")
