"""Network helpers: local addresses, MAC lookup, Wake-on-LAN, port checks."""
from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
import subprocess
import sys

import ifaddr

MAC_RE = re.compile(r"([0-9a-fA-F]{2}(?:[:-][0-9a-fA-F]{2}){5})")


def local_ipv4() -> list[tuple[str, int]]:
    """(address, prefix) of every usable IPv4 interface."""
    out = []
    for adapter in ifaddr.get_adapters():
        for ip in adapter.ips:
            if isinstance(ip.ip, str) and not ip.ip.startswith(("127.", "169.254.")):
                out.append((ip.ip, ip.network_prefix))
    return out


def source_ip_for(target: str) -> str:
    """The address of this PC that the given TV can reach.

    A PC with VPN or virtual-machine adapters has several; asking the routing
    table picks the one that actually faces the TV.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect((target, 9))
            return s.getsockname()[0]
        except OSError:
            ips = local_ipv4()
            return ips[0][0] if ips else "127.0.0.1"


async def port_open(ip: str, port: int, timeout: float = 1.2) -> bool:
    try:
        _, w = await asyncio.wait_for(asyncio.open_connection(ip, port), timeout)
    except (OSError, asyncio.TimeoutError):
        return False
    w.close()
    return True


def normalise_mac(mac: str | None) -> str | None:
    if not mac:
        return None
    m = MAC_RE.search(mac)
    if not m:
        return None
    mac = m.group(1).replace("-", ":").lower()
    return None if mac in ("00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff") else mac


def _arp(ip: str) -> str | None:
    if sys.platform == "win32":
        cmd = ["arp", "-a", ip]
        flags = {"creationflags": 0x08000000}  # no console window
    else:
        try:
            with open("/proc/net/arp", encoding="ascii") as fh:
                for line in fh:
                    if line.split()[0] == ip:
                        return normalise_mac(line)
        except OSError:
            pass
        cmd, flags = ["arp", "-n", ip], {}
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, errors="replace",
                             timeout=5, **flags).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    for line in out.splitlines():
        if re.search(rf"(?<![\d.]){re.escape(ip)}(?![\d.])", line):
            mac = normalise_mac(line)
            if mac:
                return mac
    return None


async def lookup_mac(ip: str) -> str | None:
    return await asyncio.to_thread(_arp, ip)


def wake(mac: str, ip: str | None = None) -> None:
    """Send Wake-on-LAN out of every interface, plus straight at the TV's IP."""
    packet = b"\xff" * 6 + bytes.fromhex(mac.replace(":", "")) * 16
    targets: list[tuple[str, str]] = []
    for addr, prefix in local_ipv4():
        net = ipaddress.ip_network(f"{addr}/{prefix}", strict=False)
        targets += [(addr, str(net.broadcast_address)), (addr, "255.255.255.255")]
    if ip:
        targets.append(("", ip))
    for src, dst in targets:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                s.bind((src, 0))
                for _ in range(3):
                    s.sendto(packet, (dst, 9))
            except OSError:
                continue


def is_private(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    # 100.64/10 covers Tailscale and carrier NAT style site links.
    return a.version == 4 and (a.is_private or a in ipaddress.ip_network("100.64.0.0/10"))


def parse_range(text: str) -> list[str]:
    """Accept 192.168.1.20, 192.168.1.0/24 or 192.168.1.10-60."""
    text = text.strip()
    m = re.fullmatch(r"(\d+\.\d+\.\d+)\.(\d+)\s*-\s*(\d+)", text)
    try:
        if m:
            lo, hi = int(m[2]), int(m[3])
            ips = [str(ipaddress.ip_address(f"{m[1]}.{i}")) for i in range(lo, hi + 1)]
        elif "/" in text:
            net = ipaddress.ip_network(text, strict=False)
            if net.num_addresses > 1024:
                raise ValueError("That range is too large. Use /22 (1,024 addresses) or smaller.")
            ips = [str(i) for i in net.hosts()]
        else:
            ips = [str(ipaddress.ip_address(text))]
    except ValueError as e:
        if "too large" in str(e):
            raise
        raise ValueError("Enter an address like 192.168.1.20, 192.168.1.0/24 or 192.168.1.10-60.") from None
    if not ips or not all(is_private(i) for i in (ips[0], ips[-1])):
        raise ValueError("Only private network addresses can be scanned.")
    return ips
