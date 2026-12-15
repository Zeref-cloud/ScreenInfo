"""DLNA / UPnP media renderer. Built into most Samsung, LG, Sony, Panasonic,
Philips and Hisense TVs, so it is the widest fallback for casting."""
from __future__ import annotations

import asyncio
import re
import xml.etree.ElementTree as ET
from urllib.parse import urljoin
from xml.sax.saxutils import escape

import aiohttp

from .base import Driver, DriverError, MediaRef

AVT = "urn:schemas-upnp-org:service:AVTransport:1"
RC = "urn:schemas-upnp-org:service:RenderingControl:1"


def _strip(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_description(xml: str, location: str) -> dict:
    """Pull names and service addresses out of a UPnP device description."""
    root = ET.fromstring(xml)
    for el in root.iter():
        el.tag = _strip(el.tag)
    base = (root.findtext("URLBase") or "").strip() or location
    dev = root.find("device")
    out = {"name": "", "brand": "", "model": "", "udn": "", "avt": None, "rc": None, "location": location}
    if dev is None:
        return out
    out.update(name=(dev.findtext("friendlyName") or "").strip(), brand=(dev.findtext("manufacturer") or "").strip(),
               model=(dev.findtext("modelName") or "").strip(), udn=(dev.findtext("UDN") or "").strip())
    for s in root.iter("service"):
        st, url = s.findtext("serviceType") or "", s.findtext("controlURL") or ""
        if ":AVTransport:" in st:
            out["avt"], out["avt_type"] = urljoin(base, url.strip()), st.strip()
        elif ":RenderingControl:" in st:
            out["rc"], out["rc_type"] = urljoin(base, url.strip()), st.strip()
    return out


def _hms(sec: float) -> str:
    sec = int(sec)
    return f"{sec // 3600}:{sec % 3600 // 60:02}:{sec % 60:02}"


def _sec(hms: str | None) -> float | None:
    m = re.match(r"(\d+):(\d+):(\d+)", hms or "")
    return int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3]) if m else None


def dlna_features(kind: str) -> str:
    if kind == "image":
        return "DLNA.ORG_OP=01;DLNA.ORG_CI=0;DLNA.ORG_FLAGS=00D00000000000000000000000000000"
    return "DLNA.ORG_OP=01;DLNA.ORG_CI=0;DLNA.ORG_FLAGS=01700000000000000000000000000000"


def didl(m: MediaRef) -> str:
    cls = "object.item.imageItem.photo" if m.kind == "image" else "object.item.videoItem.movie"
    dur = f' duration="{_hms(m.duration)}"' if m.duration else ""
    size = f' size="{m.size}"' if m.size else ""
    return ('<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/">'
            f'<item id="1" parentID="0" restricted="1"><dc:title>{escape(m.title)}</dc:title>'
            f'<upnp:class>{cls}</upnp:class><res protocolInfo="http-get:*:{m.mime}:{dlna_features(m.kind)}"{size}{dur}>'
            f"{escape(m.url)}</res></item></DIDL-Lite>")


class DlnaDriver(Driver):
    kind = "dlna"
    label = "DLNA"

    @property
    def caps(self):
        c = set()
        if self.cfg.get("avt"):
            c |= {"play_image", "play_video", "media_control", "seek"}
        if self.cfg.get("rc"):
            c |= {"set_volume", "set_mute"}
        return frozenset(c)

    async def _soap(self, svc: str, action: str, args: dict | None = None, timeout: float = 8) -> dict:
        url = self.cfg.get(svc)
        if not url:
            self._nope()
        st = self.cfg.get(svc + "_type") or (AVT if svc == "avt" else RC)
        inner = "".join(f"<{k}>{escape(str(v))}</{k}>" for k, v in {"InstanceID": 0, **(args or {})}.items())
        body = ('<?xml version="1.0" encoding="utf-8"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
                's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
                f'<u:{action} xmlns:u="{st}">{inner}</u:{action}></s:Body></s:Envelope>')
        try:
            async with self.ctx.session.post(
                    url, data=body.encode(), timeout=aiohttp.ClientTimeout(total=timeout),
                    headers={"Content-Type": 'text/xml; charset="utf-8"', "SOAPACTION": f'"{st}#{action}"'}) as r:
                text = await r.text(errors="replace")
        except (aiohttp.ClientError, asyncio.TimeoutError):
            raise DriverError("The TV's media player is not answering. Is the TV on?") from None
        try:
            root = ET.fromstring(text)
        except ET.ParseError:
            raise DriverError(f"The TV refused the request (error {r.status}).") from None
        vals = {_strip(e.tag): (e.text or "") for e in root.iter()}
        if r.status >= 400:
            code, desc = vals.get("errorCode", ""), vals.get("errorDescription", "")
            raise DriverError(f"The TV refused the request: {desc or 'error'} {code}".strip() + ".")
        return vals

    async def status(self) -> dict:
        if not self.cfg.get("avt"):
            return {}
        t = await self._soap("avt", "GetTransportInfo", timeout=4)
        st = {"online": True, "power": True}
        state = {"PLAYING": "playing", "PAUSED_PLAYBACK": "paused", "TRANSITIONING": "buffering"}.get(
            t.get("CurrentTransportState", ""))
        if state:
            st["state"] = state
            try:
                p = await self._soap("avt", "GetPositionInfo", timeout=4)
                st["position"], st["duration"] = _sec(p.get("RelTime")), _sec(p.get("TrackDuration"))
                st["url"] = p.get("TrackURI")
                if m := re.search(r"<dc:title>(.*?)</dc:title>", p.get("TrackMetaData", "")):
                    st["title"] = m[1]
            except DriverError:
                pass
        if self.cfg.get("rc"):
            try:
                st["volume"] = int((await self._soap("rc", "GetVolume", {"Channel": "Master"}, 4))["CurrentVolume"])
                st["muted"] = (await self._soap("rc", "GetMute", {"Channel": "Master"}, 4)).get("CurrentMute") in ("1", "true")
            except (DriverError, KeyError, ValueError):
                pass
        return st

    async def play(self, m: MediaRef) -> None:
        try:
            await self._soap("avt", "Stop")
        except DriverError:
            pass  # nothing was playing
        try:
            await self._soap("avt", "SetAVTransportURI", {"CurrentURI": m.url, "CurrentURIMetaData": didl(m)}, 15)
        except DriverError:
            # A few TVs reject any description; the bare address still works there.
            await self._soap("avt", "SetAVTransportURI", {"CurrentURI": m.url, "CurrentURIMetaData": ""}, 15)
        for attempt in range(6):
            try:
                return await self._play()
            except DriverError:  # "transition not available" while the TV is still loading
                if attempt == 5:
                    raise
                await asyncio.sleep(0.7)

    async def _play(self) -> None:
        await self._soap("avt", "Play", {"Speed": 1}, 15)

    async def media_control(self, cmd: str) -> None:
        if cmd == "play":
            await self._play()
        else:
            await self._soap("avt", {"pause": "Pause", "stop": "Stop"}.get(cmd) or self._nope())

    async def seek(self, position: float) -> None:
        await self._soap("avt", "Seek", {"Unit": "REL_TIME", "Target": _hms(position)})

    async def set_volume(self, level: int) -> None:
        await self._soap("rc", "SetVolume", {"Channel": "Master", "DesiredVolume": level})

    async def set_mute(self, muted: bool) -> None:
        await self._soap("rc", "SetMute", {"Channel": "Master", "DesiredMute": int(muted)})
