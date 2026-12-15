"""Samsung commercial displays (QMC, QBC, QHC, QMR and similar) through Multiple
Display Control on TCP 1515. This is how ScreenInfo takes over such a display:
it switches the source to the display's own web browser, whose home page is the
ScreenInfo page. URL Launcher is left alone on purpose: current displays only
accept Samsung-signed apps there, and another signage player may be using it."""
from __future__ import annotations

import asyncio
import contextlib
import ssl

from .base import Driver, DriverError, NeedsPairing

STATUS, POWER, VOLUME, MUTE, SOURCE = 0x00, 0x11, 0x12, 0x13, 0x14
WEB_BROWSER = 0x65
SOURCES = {
    0x21: "HDMI 1", 0x23: "HDMI 2", 0x31: "HDMI 3", 0x33: "HDMI 4", 0x25: "DisplayPort 1", 0x26: "DisplayPort 2",
    0x18: "DVI", 0x14: "PC", 0x40: "TV", 0x60: "MagicInfo", 0x20: "MagicInfo", 0x62: "Internal storage",
    0x61: "Screen mirroring", 0x63: "Custom app", WEB_BROWSER: "Web browser", 0x66: "Workspace",
    0x22: "HDMI 1", 0x24: "HDMI 2", 0x32: "HDMI 3", 0x34: "HDMI 4",
}
OFFERED = (0x21, 0x23, 0x31, 0x25, 0x60, 0x63, WEB_BROWSER)


class Refused(DriverError):
    pass


class PinRequired(NeedsPairing):
    """Secured Protocol is on."""


def pack(cmd: int, display: int, data: bytes = b"") -> bytes:
    body = bytes([cmd, display, len(data)]) + data
    return b"\xaa" + body + bytes([sum(body) % 256])


class MdcDriver(Driver):
    kind = "mdc"
    label = "Samsung display control"
    pairing = "pin"
    static_caps = frozenset({"power_on", "power_off", "set_volume", "set_mute", "inputs"})

    def __init__(self, ip, cfg, ctx):
        super().__init__(ip, cfg, ctx)
        self._lock = asyncio.Lock()  # the display handles one connection at a time

    async def _session(self, cmd: int, data: bytes, pin: str | None, display: int) -> bytes:
        r, w = await asyncio.open_connection(self.ip, int(self.cfg.get("port", 1515)))
        try:
            if pin is not None:
                if await r.readexactly(15) != b"MDCSTART<<TLS>>":
                    raise DriverError("The display answered in a way ScreenInfo does not know.")
                tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)  # displays use self-signed certificates
                tls.check_hostname, tls.verify_mode = False, ssl.CERT_NONE
                tls.minimum_version = ssl.TLSVersion.MINIMUM_SUPPORTED
                await w.start_tls(tls)
                w.write(pin.encode())
                await w.drain()
                answer = await r.readexactly(15)
                if answer != b"MDCAUTH<<PASS>>":
                    self.cfg.update(paired=False)
                    self.cfg.pop("pin", None)
                    self.ctx.save()
                    with contextlib.suppress(asyncio.TimeoutError, OSError, ssl.SSLError):
                        answer += await asyncio.wait_for(r.read(16), 1)
                    raise NeedsPairing("The display is blocking sign-ins after too many wrong PINs. Wait a while, or restart it."
                                       if b"2>>" in answer else "That PIN is not right.")
            w.write(pack(cmd, display, data))
            await w.drain()
            head = await r.readexactly(4)
            if head == b"MDCS":
                raise PinRequired("The display now asks for a PIN. Connect Samsung display control again in the Details tab.")
            if head[:2] != b"\xaa\xff":
                raise DriverError("The display answered in a way ScreenInfo does not know.")
            body = await r.readexactly(head[3] + 1)
            if (sum(head[1:]) + sum(body[:-1])) % 256 != body[-1]:
                raise DriverError("The display's answer was garbled. Try again.")
            if body[0] != 0x41:
                raise Refused("The display refused that. It may be off, or this model may not have that option.")
            return body[2:-1]
        finally:
            w.close()

    async def _send(self, cmd: int, data: bytes = b"") -> bytes:
        """A display only answers to its own Device ID. 0 and 1 are the factory values."""
        known = self.cfg.get("display")
        ids = [0, 1, 0, 1] if known is None else [known, known]
        async with self._lock:
            for attempt, display in enumerate(ids):
                try:
                    out = await asyncio.wait_for(self._session(cmd, data, self.cfg.get("pin"), display),
                                                 6 if known is not None or attempt > 1 else 3)
                    if known is None:
                        self.cfg["display"] = display
                        self.ctx.save()
                    return out
                except PinRequired:
                    self.cfg["paired"] = False
                    self.ctx.save()
                    raise
                except ConnectionRefusedError:
                    raise DriverError("The display is not accepting control on port 1515. Check that it is on.") from None
                except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, ssl.SSLError):
                    if attempt == len(ids) - 1:
                        raise DriverError("The display is not answering on its control port (1515). Check that it is on and that "
                                          "its Device ID, under ID Settings, is 0 or 1.") from None
                    await asyncio.sleep(0.5)

    async def pair_start(self) -> dict:
        self.cfg.pop("pin", None)
        self.cfg.pop("display", None)
        try:
            await self._send(STATUS)
        except PinRequired:
            return {"done": False, "ask": "pin"}
        self.cfg["paired"] = True
        self.ctx.save()
        return {"done": True}

    async def pair_finish(self, code: str) -> None:
        code = code.strip()
        if not code.isdigit() or not 4 <= len(code) <= 8:
            raise DriverError("The PIN is 4 to 8 digits.")
        self.cfg["pin"] = code
        try:
            await self._send(STATUS)
        except DriverError:
            self.cfg.pop("pin", None)
            raise
        self.cfg["paired"] = True
        self.ctx.save()

    async def status(self) -> dict:
        if not self.paired:
            return {}
        d = await self._send(STATUS)
        st = {"online": True, "power": d[0] == 1}
        if st["power"] and len(d) >= 4:
            st["volume"] = d[1] if d[1] <= 100 else None
            st["muted"] = d[2] == 1
            st["app"], st["app_id"] = SOURCES.get(d[3]), d[3]
        return st

    async def power_on(self) -> None:
        await self._send(POWER, b"\x01")

    async def power_off(self) -> None:
        await self._send(POWER, b"\x00")

    async def set_volume(self, level: int) -> None:
        await self._send(VOLUME, bytes([level]))

    async def set_mute(self, muted: bool) -> None:
        await self._send(MUTE, bytes([int(muted)]))

    async def inputs(self) -> list[dict]:
        return [{"id": f"mdc{s}", "name": SOURCES[s]} for s in OFFERED]

    async def set_input(self, input_id: str) -> None:
        if input_id not in {f"mdc{s}" for s in SOURCES}:
            self._nope()
        await self._send(SOURCE, bytes([int(input_id[3:])]))

    async def source(self) -> int:
        return (await self._send(SOURCE))[0]

    async def show_browser(self) -> None:
        # Leaving and returning makes the browser load its home page again.
        if await self.source() == WEB_BROWSER:
            await self._send(SOURCE, b"\x21")
            await asyncio.sleep(2)
        await self._send(SOURCE, bytes([WEB_BROWSER]))
