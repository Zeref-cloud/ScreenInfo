from .adb import AdbDriver
from .androidtv import AndroidTvDriver
from .base import Driver, DriverError, NeedsPairing
from .cast import CastDriver
from .dlna import DlnaDriver
from .lg import LgDriver
from .mdc import MdcDriver
from .roku import RokuDriver
from .samsung import SamsungDriver

DRIVERS: dict[str, type[Driver]] = {
    d.kind: d for d in (LgDriver, SamsungDriver, MdcDriver, RokuDriver, CastDriver, DlnaDriver, AndroidTvDriver, AdbDriver)
}

__all__ = ["DRIVERS", "Driver", "DriverError", "NeedsPairing"]
