"""Google Cast: Chromecast, Google TV, Android TV, Vizio, and many 2024+ LG and Hisense sets."""
from __future__ import annotations

import asyncio
import logging
import time
import uuid

import pychromecast
from pychromecast.error import PyChromecastError
from pychromecast.models import CastInfo, HostServiceInfo

from ..netutil import port_open
from .base import Driver, DriverError, MediaRef

logging.getLogger("pychromecast").setLevel(logging.CRITICAL)
DEFAULT_RECEIVER = "CC1AD845"


class CastDriver(Driver):
    kind = "cast"
    label = "Google Cast"
    static_caps = frozenset({"play_image", "play_video", "media_control", "seek", "set_volume", "set_mute", "stop_app"})

    def __init__(self, ip, cfg, ctx):
        super().__init__(ip, cfg, ctx)
        self._c: pychromecast.Chromecast | None = None
        self._lock = asyncio.Lock()

    def _open(self) -> pychromecast.Chromecast:
        port = int(self.cfg.get("port", 8009))
        try:
            uid = uuid.UUID(str(self.cfg.get("uuid")))
        except ValueError:
            uid = uuid.uuid5(uuid.NAMESPACE_URL, f"cast://{self.ip}")
        c = pychromecast.Chromecast(
            CastInfo({HostServiceInfo(self.ip, port)}, uid, self.cfg.get("model") or "Cast", "TV", self.ip, port,
                     "cast", "Unknown"), tries=2, timeout=5, retry_wait=1)
        try:
            c.wait(timeout=8)
        except Exception:
            c.disconnect(timeout=0)
            raise
        return c

    async def _cast(self) -> pychromecast.Chromecast:
        async with self._lock:
            if self._c and self._c.socket_client.is_connected:
                return self._c
            if self._c:
                await asyncio.to_thread(self._c.disconnect, 0)
                self._c = None
            if not await port_open(self.ip, int(self.cfg.get("port", 8009))):
                raise DriverError("Google Cast is not answering on this TV. Is it on?")
            try:
                self._c = await asyncio.to_thread(self._open)
            except (PyChromecastError, OSError, RuntimeError):
                raise DriverError("Could not connect to Google Cast on this TV.") from None
            return self._c

    async def _do(self, fn):
        c = await self._cast()
        try:
            return await asyncio.to_thread(fn, c)
        except (PyChromecastError, OSError, RuntimeError) as e:
            raise DriverError(f"Google Cast refused that: {e}") from None

    async def status(self) -> dict:
        c = await self._cast()
        s, m = c.status, c.media_controller.status
        st = {"online": True}
        if s:
            # While idle a Chromecast shows its own ambient screen, so leave "app" to better-informed drivers.
            st.update(power=not s.is_stand_by, volume=round((s.volume_level or 0) * 100), muted=s.volume_muted)
            if s.app_id and s.display_name and s.display_name != "Backdrop":
                st["app"], st["app_id"] = s.display_name, s.app_id
        state = {"PLAYING": "playing", "PAUSED": "paused", "BUFFERING": "buffering"}.get(m.player_state)
        if state and st.get("app_id"):
            st.update(state=state, title=m.title, url=m.content_id, duration=m.duration, position=m.adjusted_current_time)
            if m.images and m.images[0].url:
                st["thumb"] = m.images[0].url
        return st

    async def play(self, m: MediaRef) -> None:
        def load(c: pychromecast.Chromecast) -> None:
            mc = c.media_controller
            before = mc.status.last_updated  # ignore an error left over from an earlier file
            mc.play_media(m.url, m.mime, title=m.title, thumb=m.thumb or None,
                          stream_type="NONE" if m.kind == "image" else "BUFFERED")
            end = time.time() + 15
            while time.time() < end:
                s = mc.status
                if s.content_id == m.url and s.player_state in ("PLAYING", "PAUSED", "BUFFERING"):
                    return
                if s.last_updated != before and s.player_state == "IDLE" and s.idle_reason == "ERROR":
                    raise DriverError("The TV could not load this file from the PC. If it happens with every file, "
                                      "Windows Firewall is probably blocking it: run allow-firewall.bat.")
                time.sleep(0.2)
            raise DriverError("The TV did not start playing in time.")

        await self._do(load)

    async def media_control(self, cmd: str) -> None:
        if cmd == "stop":
            return await self.stop_app()
        if cmd not in ("play", "pause"):
            self._nope()
        await self._do(lambda c: getattr(c.media_controller, cmd)())

    async def stop_app(self) -> None:
        await self._do(lambda c: c.quit_app())

    async def seek(self, position: float) -> None:
        await self._do(lambda c: c.media_controller.seek(position))

    async def set_volume(self, level: int) -> None:
        await self._do(lambda c: c.set_volume(level / 100))

    async def set_mute(self, muted: bool) -> None:
        await self._do(lambda c: c.set_volume_muted(muted))

    async def close(self) -> None:
        if self._c:
            c, self._c = self._c, None
            await asyncio.to_thread(c.disconnect, 1)
