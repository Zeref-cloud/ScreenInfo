"""Find TVs: SSDP and mDNS on the local network, plus direct checks of an
address range for sites reached over a VPN, where broadcasts do not travel."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import socket
import threading
import time
import xml.etree.ElementTree as ET

import aiohttp
from zeroconf import IPVersion, ServiceBrowser, ServiceStateChange, Zeroconf

from .drivers.dlna import parse_description
from .netutil import local_ipv4, lookup_mac, normalise_mac, port_open

log = logging.getLogger("screeninfo.discovery")

SEARCH_TARGETS = [
    "ssdp:all", "urn:schemas-upnp-org:device:MediaRenderer:1", "roku:ecp", "urn:dial-multiscreen-org:service:dial:1",
    "urn:lge-com:service:webos-second-screen:1", "urn:samsung.com:device:RemoteControlReceiver:1",
]
MDNS_TYPES = ["_googlecast._tcp.local.", "_androidtvremote2._tcp.local.", "_amzn-wplay._tcp.local."]
TIMEOUT = aiohttp.ClientTimeout(total=3)


def _msearch(st: str, host: str) -> bytes:
    return (f'M-SEARCH * HTTP/1.1\r\nHOST: {host}:1900\r\nMAN: "ssdp:discover"\r\nMX: 2\r\nST: {st}\r\n\r\n').encode()


def ssdp(seconds: float = 4, unicast: list[str] | None = None) -> dict[str, dict]:
    """Returns {ip: {"st": set, "locations": set}}. Blocking; run in a thread."""
    found: dict[str, dict] = {}
    socks = []
    for addr, _ in [("", 0)] if unicast else local_ipv4():
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            if addr:
                s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(addr))
                s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
            s.bind((addr, 0))
            s.settimeout(0.2)
            socks.append(s)
        except OSError:
            s.close()

    def send() -> None:
        for s in socks:
            for host in unicast or ["239.255.255.250"]:
                for st in SEARCH_TARGETS[:2] if unicast else SEARCH_TARGETS:
                    try:
                        s.sendto(_msearch(st, host), (host, 1900))
                    except OSError:
                        pass

    def listen(s: socket.socket, end: float) -> None:
        while time.time() < end:
            try:
                data, (ip, _) = s.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:  # Windows reports a closed port on the far side here; keep listening
                time.sleep(0.001)
                continue
            text = data.decode("utf-8", "replace")
            head = {k.strip().lower(): v.strip() for k, _, v in (ln.partition(":") for ln in text.split("\r\n")[1:]) if v}
            e = found.setdefault(ip, {"st": set(), "locations": set()})
            e["st"].add(head.get("st", ""))
            # Only follow addresses on the device that answered.
            if re.match(rf"http://{re.escape(ip)}[:/]", head.get("location", "")):
                e["locations"].add(head["location"])

    end = time.time() + seconds
    threads = [threading.Thread(target=listen, args=(s, end), daemon=True) for s in socks]
    for t in threads:
        t.start()
    send()
    time.sleep(seconds / 3)
    send()  # UDP gets lost on busy Wi-Fi, so ask twice
    for t in threads:
        t.join()
    for s in socks:
        s.close()
    return found


def mdns(seconds: float = 4) -> dict[str, dict]:
    """Returns {ip: {"cast": {...}, "androidtv": True, "firetv": True, "name": str}}. Blocking."""
    found: dict[str, dict] = {}
    names: list[tuple[str, str]] = []

    def on_change(zeroconf, service_type, name, state_change) -> None:
        if state_change is ServiceStateChange.Added:
            names.append((service_type, name))

    try:
        zc = Zeroconf(ip_version=IPVersion.V4Only)
    except OSError as e:
        log.warning("mDNS search is unavailable: %s", e)
        return found
    try:
        ServiceBrowser(zc, MDNS_TYPES, handlers=[on_change])
        time.sleep(seconds)
        for st, name in list(names):
            info = zc.get_service_info(st, name, timeout=1500)
            if not info or not info.parsed_addresses():
                continue
            ip = info.parsed_addresses()[0]
            txt = {k.decode("utf-8", "replace"): (v or b"").decode("utf-8", "replace") for k, v in info.properties.items()}
            e = found.setdefault(ip, {})
            if st.startswith("_googlecast"):
                if txt.get("md") == "Google Cast Group":
                    continue
                e["cast"] = {"uuid": txt.get("id"), "model": txt.get("md"), "port": info.port}
                e["name"] = txt.get("fn") or e.get("name")
            elif st.startswith("_androidtvremote2"):
                e["androidtv"] = True
                e.setdefault("name", name.split("._")[0])
            else:
                e["firetv"] = True
                e.setdefault("name", txt.get("n") or "Fire TV")
    finally:
        zc.close()
    return found


async def _get(session: aiohttp.ClientSession, url: str) -> str | None:
    try:
        async with session.get(url, timeout=TIMEOUT, ssl=False) as r:
            return (await r.content.read(300_000)).decode("utf-8", "replace") if r.status == 200 else None
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, OSError):
        return None


def _json(text: str | None) -> dict:
    try:
        d = json.loads(text or "")
        return d if isinstance(d, dict) else {}
    except ValueError:
        return {}


async def identify(session: aiohttp.ClientSession, ip: str, ssdp_hit: dict | None = None,
                   mdns_hit: dict | None = None) -> dict | None:
    """Work out what is at an address and which protocols it speaks."""
    ssdp_hit, mdns_hit = ssdp_hit or {}, mdns_hit or {}
    ports = [8009, 8001, 8002, 3000, 3001, 8060, 6466, 5555, 1515]
    is_open = dict(zip(ports, await asyncio.gather(*(port_open(ip, p) for p in ports))))
    sts = " ".join(ssdp_hit.get("st", ()))
    proto: dict[str, dict] = {}
    name, brand, model, mac = mdns_hit.get("name"), "", "", None

    if is_open[8060]:
        try:
            root = ET.fromstring(await _get(session, f"http://{ip}:8060/query/device-info") or "")
            proto["roku"] = {"is_tv": root.findtext("is-tv") == "true"}
            name = root.findtext("user-device-name") or root.findtext("friendly-device-name") or name
            brand, model = "Roku", root.findtext("friendly-model-name") or root.findtext("model-name") or ""
            if root.findtext("vendor-name") not in (None, "", "Roku"):
                brand = f"{root.findtext('vendor-name')} Roku TV"
            mac = root.findtext("wifi-mac")
        except ET.ParseError:
            pass

    if is_open[8001] or is_open[8002]:
        d = _json(await _get(session, f"http://{ip}:8001/api/v2/") or await _get(session, f"https://{ip}:8002/api/v2/"))
        dev = d.get("device") or {}
        if dev and "samsung" in json.dumps(d).lower():
            proto["samsung"] = {}
            brand, model = "Samsung", dev.get("modelName", "")
            name, mac = dev.get("name") or d.get("name") or name, dev.get("wifiMac")

    if is_open[1515]:  # commercial displays only
        proto["mdc"] = {"port": 1515}
        brand = brand or "Samsung"

    if is_open[3000] or is_open[3001]:
        lg = "lge-com" in sts
        if not lg:
            hello = await _get(session, f"http://{ip}:3000/") or await _get(session, f"https://{ip}:3001/")
            lg = (hello or "").strip() == "Hello world"
        if lg:
            proto["lg"] = {}
            brand = "LG"

    if is_open[8009]:
        e = _json(await _get(session, f"http://{ip}:8008/setup/eureka_info?params=name,device_info,version"))
        info = e.get("device_info") or {}
        hit = mdns_hit.get("cast") or {}
        if hit.get("port", 8009) == 8009:
            proto["cast"] = {"uuid": hit.get("uuid") or info.get("ssdp_udn"), "port": 8009,
                             "model": hit.get("model") or info.get("model_name") or "Cast"}
            name = name or e.get("name")
            model = model or proto["cast"]["model"]
            brand = brand or info.get("manufacturer") or ""
            mac = mac or info.get("mac_address")

    if is_open[6466] or mdns_hit.get("androidtv"):
        proto["androidtv"] = {}
        brand = brand or "Android TV"
    if mdns_hit.get("firetv"):
        brand = brand or "Fire TV"
    if is_open[5555] or proto.keys() & {"androidtv"} or mdns_hit.get("firetv"):
        proto["adb"] = {"port": 5555}

    for text, loc in zip(await asyncio.gather(*(_get(session, u) for u in list(ssdp_hit.get("locations", ()))[:8])),
                         list(ssdp_hit.get("locations", ()))[:8]):
        try:
            d = parse_description(text or "", loc)
        except ET.ParseError:
            continue
        if d["avt"]:
            proto["dlna"] = {k: d[k] for k in ("avt", "rc", "avt_type", "rc_type", "udn", "location") if d.get(k)}
            model = model or d["model"]
            name = name or d["name"]
            brand = brand if brand not in ("", "Android TV") else d["brand"] or brand
        elif "lg" in proto:
            name, model = name or d["name"], model or d["model"]

    if not proto:
        return None
    mac = normalise_mac(mac) or await lookup_mac(ip)
    name = re.sub(r"^\[(TV|LG|Samsung)\]\s*", "", name or "") or f"{brand or 'TV'} at {ip}"
    return {"ip": ip, "name": name[:80], "brand": (brand or "Smart TV")[:40], "model": (model or "")[:60], "mac": mac,
            "protocols": proto}


async def scan_local(session: aiohttp.ClientSession) -> list[dict]:
    s, m = await asyncio.gather(asyncio.to_thread(ssdp), asyncio.to_thread(mdns))
    ips = sorted(set(s) | set(m), key=lambda i: tuple(int(p) for p in i.split(".")))
    res = await asyncio.gather(*(identify(session, ip, s.get(ip), m.get(ip)) for ip in ips))
    return [r for r in res if r]


async def scan_ips(session: aiohttp.ClientSession, ips: list[str], progress=None) -> list[dict]:
    """Check each address directly. Works across routed networks and VPNs."""
    sem, done, alive = asyncio.Semaphore(48), 0, set()

    async def check(ip: str) -> None:
        nonlocal done
        async with sem:
            hits = await asyncio.gather(*(port_open(ip, p, 1.0) for p in (8009, 8001, 8002, 3000, 3001, 8060, 6466, 5555, 1515)))
        done += 1
        if progress:
            progress(done, len(ips))
        if any(hits):
            alive.add(ip)

    # Asking every address over SSDP too finds TVs that only speak DLNA, whose port varies by brand.
    _, s = await asyncio.gather(asyncio.gather(*(check(i) for i in ips)), asyncio.to_thread(ssdp, 5, ips))
    res = await asyncio.gather(*(identify(session, ip, s.get(ip)) for ip in ips if ip in alive or ip in s))
    return [r for r in res if r]
