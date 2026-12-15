"""Android TV and Google TV (Sony, TCL, Hisense, Philips, Xiaomi, Chromecast with
Google TV...) through the Google TV phone-remote protocol, ports 6466 and 6467."""
from __future__ import annotations

import asyncio
import ssl

from androidtvremote2 import AndroidTVRemote, CannotConnect, ConnectionClosed, InvalidAuth

from .base import Driver, DriverError, NeedsPairing
from .packages import nice

KEYS = {
    "up": "DPAD_UP", "down": "DPAD_DOWN", "left": "DPAD_LEFT", "right": "DPAD_RIGHT", "ok": "DPAD_CENTER",
    "back": "BACK", "home": "HOME", "menu": "MENU", "info": "INFO", "volup": "VOLUME_UP", "voldown": "VOLUME_DOWN",
    "mute": "VOLUME_MUTE", "play": "MEDIA_PLAY", "pause": "MEDIA_PAUSE", "stop": "MEDIA_STOP",
    "rewind": "MEDIA_REWIND", "forward": "MEDIA_FAST_FORWARD", "chup": "CHANNEL_UP", "chdown": "CHANNEL_DOWN",
    "power": "POWER", "red": "PROG_RED", "green": "PROG_GREEN", "yellow": "PROG_YELLOW", "blue": "PROG_BLUE",
    "source": "TV_INPUT",
}
# This protocol cannot list installed apps, so offer the links that open the common ones.
APPS = {
    "https://www.youtube.com": "YouTube", "https://www.netflix.com/title": "Netflix",
    "https://app.primevideo.com": "Prime Video", "https://www.disneyplus.com": "Disney+", "spotify://": "Spotify",
    "https://tv.apple.com": "Apple TV", "plex://": "Plex", "com.android.vending": "Play Store",
    "com.android.tv.settings": "Settings",
}
INPUTS = [("TV_INPUT_HDMI_1", "HDMI 1"), ("TV_INPUT_HDMI_2", "HDMI 2"), ("TV_INPUT_HDMI_3", "HDMI 3"),
          ("TV_INPUT_HDMI_4", "HDMI 4"), ("TV", "TV"), ("TV_INPUT", "Source menu")]


class AndroidTvDriver(Driver):
    kind = "androidtv"
    label = "Android TV remote"
    pairing = "code"
    static_caps = frozenset({"key", "power_on", "power_off", "apps", "launch", "inputs", "send_text", "volume_step",
                             "mute_toggle", "media_control", "open_link"})

    def __init__(self, ip, cfg, ctx):
        super().__init__(ip, cfg, ctx)
        self._r: AndroidTVRemote | None = None
        self._connected = False
        self._lock = asyncio.Lock()

    async def _make(self) -> AndroidTVRemote:
        r = AndroidTVRemote("ScreenInfo", str(self.ctx.data_dir / "androidtv_cert.pem"),
                            str(self.ctx.data_dir / "androidtv_key.pem"), self.ip)
        await r.async_generate_cert_if_missing()
        return r

    async def _remote(self) -> AndroidTVRemote:
        async with self._lock:
            if self._r and self._connected:
                return self._r
            if self._r is None:
                self._r = await self._make()
                self._r.add_is_available_updated_callback(self._available)
            try:
                await asyncio.wait_for(self._r.async_connect(), 6)
            except InvalidAuth:
                self.cfg["paired"] = False
                self.ctx.save()
                raise NeedsPairing("This TV needs pairing. Press Connect and type the code it shows.") from None
            except (CannotConnect, ConnectionClosed, asyncio.TimeoutError, OSError):
                raise DriverError("The TV is not answering. Is it on?") from None
            self._connected = True
            self._r.keep_reconnecting(lambda: self._available(False))
            return self._r

    def _available(self, ok: bool) -> None:
        self._connected = ok
        if not ok and self._r:  # reconnect on the next poll instead of in the background
            r, self._r = self._r, None
            asyncio.get_running_loop().call_soon(r.disconnect)

    async def pair_start(self) -> dict:
        await self.close()
        self._r = await self._make()
        try:
            await asyncio.wait_for(self._r.async_start_pairing(), 10)
        except (CannotConnect, ConnectionClosed, asyncio.TimeoutError, OSError, ssl.SSLError):
            raise DriverError("The TV did not start pairing. Check that it is on and try again.") from None
        return {"done": False, "ask": "code"}

    async def pair_finish(self, code: str) -> None:
        if not self._r:
            raise DriverError("Start pairing again.")
        try:
            await asyncio.wait_for(self._r.async_finish_pairing(code.strip()), 10)
        except InvalidAuth:
            raise DriverError("That code is not right. Check it and try again.") from None
        except (ConnectionClosed, asyncio.TimeoutError, ValueError):
            raise DriverError("Pairing was cancelled on the TV. Start again.") from None
        self.cfg["paired"] = True
        self.ctx.save()
        self._r.disconnect()
        self._r = None

    async def status(self) -> dict:
        if not self.paired:
            return {}
        r = await self._remote()
        st = {"online": True, "power": bool(r.is_on), "app": nice(r.current_app), "app_id": r.current_app}
        st["model"] = (r.device_info or {}).get("model")
        v = r.volume_info
        if v and v.get("max"):
            st["volume"], st["muted"] = round(100 * v["level"] / v["max"]), v.get("muted")
        return st

    async def _press(self, code: str) -> None:
        r = await self._remote()
        try:
            r.send_key_command(code)
        except ConnectionClosed:
            self._available(False)
            raise DriverError("Lost the connection to the TV. Try again.") from None

    async def key(self, key: str) -> None:
        await self._press(KEYS.get(key) or (key if key.isdigit() else self._nope()))

    async def power_on(self) -> None:
        if not (await self._remote()).is_on:
            await self._press("POWER")

    async def power_off(self) -> None:
        if (await self._remote()).is_on:
            await self._press("POWER")

    async def media_control(self, cmd: str) -> None:
        await self.key(cmd)

    async def apps(self) -> list[dict]:
        return [{"id": k, "name": v} for k, v in APPS.items()]

    async def launch(self, app_id: str) -> None:
        (await self._remote()).send_launch_app_command(app_id)

    async def open_url(self, url: str) -> None:
        await self.launch(url)

    async def inputs(self) -> list[dict]:
        return [{"id": k, "name": n} for k, n in INPUTS]

    async def set_input(self, input_id: str) -> None:
        if input_id not in dict(INPUTS):
            self._nope()
        await self._press(input_id)

    async def send_text(self, text: str) -> None:
        (await self._remote()).send_text(text)

    async def close(self) -> None:
        if self._r:
            self._r.disconnect()
        self._r, self._connected = None, False
