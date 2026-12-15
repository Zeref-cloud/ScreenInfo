"""What every TV driver looks like.

A driver speaks one protocol to one TV. It lists what it can do in `caps`; the
manager picks the best driver for each action and falls back to the next one.
`cfg` is the driver's saved settings (tokens, ports) and is written to disk.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import aiohttp


class DriverError(Exception):
    """Message is shown to the user as is."""


class NeedsPairing(DriverError):
    pass


@dataclass
class MediaRef:
    url: str
    kind: str  # image | video
    mime: str
    title: str
    duration: float = 0
    size: int = 0
    thumb: str = ""


@dataclass
class Context:
    """Shared services handed to each driver."""
    session: aiohttp.ClientSession
    data_dir: Any
    save: Any  # call after changing cfg


class Driver:
    kind = ""
    label = ""
    pairing = None  # None, "accept" (approve on the TV) or "code" (type the code shown on the TV)
    static_caps: frozenset[str] = frozenset()

    def __init__(self, ip: str, cfg: dict, ctx: Context):
        self.ip = ip
        self.cfg = cfg
        self.ctx = ctx

    @property
    def paired(self) -> bool:
        return self.pairing is None or bool(self.cfg.get("paired"))

    @property
    def caps(self) -> frozenset[str]:
        return self.static_caps if self.paired else frozenset()

    async def status(self) -> dict:
        """Any of: online, power, app, title, thumb, state, position, duration, volume, muted, mac."""
        return {}

    async def pair_start(self) -> dict:
        return {"done": True}

    async def pair_finish(self, code: str) -> None:
        raise DriverError("This TV does not use a pairing code.")

    async def close(self) -> None:
        pass

    def _nope(self, *_: Any, **__: Any):
        raise DriverError("This TV does not support that.")

    play = key = set_volume = set_mute = power_on = power_off = _nope
    media_control = seek = apps = launch = inputs = set_input = _nope
    open_url = send_text = screenshot = toast = _nope
