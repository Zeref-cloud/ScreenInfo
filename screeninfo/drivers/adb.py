"""Android debugging over the network (port 5555). The deepest control of Android
TV, Google TV and Fire TV: a live picture, every installed app, any web page."""
from __future__ import annotations

import asyncio
import io
import re
import shlex
import threading

from adb_shell.adb_device import AdbDeviceTcp
from adb_shell.auth.keygen import keygen
from adb_shell.auth.sign_cryptography import CryptographySigner
from PIL import Image

from .base import Driver, DriverError, MediaRef, NeedsPairing
from .packages import nice

KEYS = {
    "up": 19, "down": 20, "left": 21, "right": 22, "ok": 23, "back": 4, "home": 3, "menu": 82, "info": 165,
    "volup": 24, "voldown": 25, "mute": 164, "play": 126, "pause": 127, "stop": 86, "rewind": 89, "forward": 90,
    "chup": 166, "chdown": 167, "power": 26, "red": 183, "green": 184, "yellow": 185, "blue": 186, "source": 178,
}
_keygen_lock = threading.Lock()


class AdbDriver(Driver):
    kind = "adb"
    label = "Android debugging"
    pairing = "accept"
    static_caps = frozenset({"key", "power_on", "power_off", "apps", "launch", "inputs", "open_url", "send_text",
                             "screenshot", "volume_step", "mute_toggle", "media_control", "play_video", "play_image"})

    def __init__(self, ip, cfg, ctx):
        super().__init__(ip, cfg, ctx)
        self._dev: AdbDeviceTcp | None = None
        self._lock = asyncio.Lock()

    def _signer(self) -> CryptographySigner:
        path = self.ctx.data_dir / "adbkey"
        with _keygen_lock:
            if not path.exists():
                keygen(str(path))
        signer = CryptographySigner(str(path))
        signer.public_key = (self.ctx.data_dir / "adbkey.pub").read_bytes()
        return signer

    def _connect(self, auth_timeout: float) -> None:
        dev = AdbDeviceTcp(self.ip, int(self.cfg.get("port", 5555)), default_transport_timeout_s=9)
        dev.connect(rsa_keys=[self._signer()], auth_timeout_s=auth_timeout, read_timeout_s=10)
        self._dev = dev

    def _run(self, cmd: str, raw: bool):
        if self._dev is None or not self._dev.available:
            self._connect(4)
        return self._dev.exec_out(cmd, decode=False, read_timeout_s=15) if raw else self._dev.shell(cmd, read_timeout_s=12)

    async def _shell(self, cmd: str, raw: bool = False):
        async with self._lock:
            for attempt in (0, 1):
                try:
                    return await asyncio.to_thread(self._run, cmd, raw)
                except Exception as e:  # the library raises many unrelated types on a dropped link
                    self._drop()
                    if attempt:
                        raise DriverError("Android debugging is not answering. Check that the TV is on and that "
                                          "USB or network debugging is still enabled.") from e

    def _drop(self) -> None:
        if self._dev:
            try:
                self._dev.close()
            except Exception:
                pass
        self._dev = None

    async def pair_start(self) -> dict:
        async with self._lock:
            self._drop()
            try:
                await asyncio.to_thread(self._connect, 45)
            except (ConnectionRefusedError, OSError):
                raise DriverError("Debugging is off on this TV. Open Settings > System > About, press OK on the build "
                                  "number seven times, then turn on USB debugging (or Network debugging) in Developer "
                                  "options.") from None
            except Exception:
                raise NeedsPairing("Nobody allowed debugging on the TV in time. Tick Always allow, choose Allow, and "
                                   "try again.") from None
        self.cfg["paired"] = True
        self.ctx.save()
        return {"done": True}

    async def status(self) -> dict:
        if not self.paired:
            return {}
        out = await self._shell("dumpsys power | grep -m1 mWakefulness=; "
                                "dumpsys window | grep -E -m1 'mCurrentFocus=Window|mFocusedApp='")
        st = {"online": True, "power": "Awake" in out}
        if m := re.search(r"([\w.]+)/[\w.$]+", out):
            st["app_id"], st["app"] = m[1], nice(m[1])
        return st

    async def key(self, key: str) -> None:
        code = KEYS.get(key) or (7 + int(key) if key.isdigit() and len(key) == 1 else self._nope())
        await self._shell(f"input keyevent {code}")

    async def power_on(self) -> None:
        await self._shell("input keyevent 224")

    async def power_off(self) -> None:
        await self._shell("input keyevent 223")

    async def media_control(self, cmd: str) -> None:
        await self.key(cmd)

    async def apps(self) -> list[dict]:
        out = await self._shell("cmd package query-activities --brief -a android.intent.action.MAIN "
                                "-c android.intent.category.LEANBACK_LAUNCHER")
        pk = sorted(set(re.findall(r"^\s*([\w.]+)/", out, re.M)))
        return [{"id": p, "name": nice(p)} for p in pk]

    async def launch(self, app_id: str) -> None:
        p = shlex.quote(app_id)
        out = await self._shell(f"monkey -p {p} -c android.intent.category.LEANBACK_LAUNCHER 1 2>&1 || "
                                f"monkey -p {p} 1 2>&1")
        if "No activities found" in out:
            raise DriverError("That app could not be opened on this TV.")

    async def _view(self, url: str, mime: str | None = None) -> None:
        extra = f" -t {shlex.quote(mime)}" if mime else ""
        out = await self._shell(f"am start -a android.intent.action.VIEW -d {shlex.quote(url)}{extra} 2>&1")
        if "unable to resolve" in out or "Error" in out:
            raise DriverError("No app on this TV can open that. Installing VLC (for video) or a web browser fixes it.")

    async def open_url(self, url: str) -> None:
        await self._view(url)

    async def play(self, m: MediaRef) -> None:
        await self._view(m.url, "video/*" if m.kind == "video" else "image/*")

    async def inputs(self) -> list[dict]:
        return [{"id": str(242 + i), "name": f"HDMI {i}"} for i in range(1, 5)]

    async def set_input(self, input_id: str) -> None:
        if input_id not in ("243", "244", "245", "246"):
            self._nope()
        await self._shell(f"input keyevent {input_id}")

    async def send_text(self, text: str) -> None:
        await self._shell("input text " + shlex.quote(text.replace("%", "").replace(" ", "%s")))

    async def screenshot(self) -> tuple[bytes, str]:
        png = await self._shell("screencap -p", raw=True)
        start = png.find(b"\x89PNG")
        if start < 0:
            raise DriverError("The TV would not share its picture.")

        def shrink() -> bytes:
            with Image.open(io.BytesIO(png[start:])) as im:
                im = im.convert("RGB")
                im.thumbnail((1280, 720))
                buf = io.BytesIO()
                im.save(buf, "JPEG", quality=78)
                return buf.getvalue()

        return await asyncio.to_thread(shrink), "image/jpeg"

    async def close(self) -> None:
        self._drop()
