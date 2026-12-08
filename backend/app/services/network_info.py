from __future__ import annotations

import ipaddress
import socket
import time

import psutil

_CACHE_TTL_SECONDS = 10.0
_cached_at: float = 0.0
_cached_interfaces: list[tuple[str, str]] = []


def _rank_ip(iface_name: str, addr_str: str) -> int:
    lower_if = (iface_name or "").lower()
    virtual_hint = any(
        tok in lower_if
        for tok in ("vethernet", "wsl", "hyper-v", "docker", "vmware", "virtualbox", "tailscale", "vpn")
    )
    if not virtual_hint and (addr_str.startswith("192.168.") or addr_str.startswith("10.") or addr_str.startswith("172.")):
        return 0
    if not virtual_hint:
        return 1
    return 2


def list_lan_ipv4_interfaces(*, use_cache: bool = False) -> list[tuple[str, str]]:
    """Return ranked (interface_name, ipv4_str) pairs excluding loopback/link-local/unspecified."""
    global _cached_at, _cached_interfaces
    now = time.monotonic()
    if use_cache and _cached_interfaces and (now - _cached_at) < _CACHE_TTL_SECONDS:
        return list(_cached_interfaces)

    candidates: list[tuple[int, str, str]] = []
    seen_ips: set[str] = set()
    try:
        if_addrs = psutil.net_if_addrs()
    except Exception:
        if_addrs = {}

    for iface_name, addrs in if_addrs.items():
        for snic in addrs:
            if snic.family != socket.AF_INET:
                continue
            raw_ip = str(snic.address or "").split("%", 1)[0].strip()
            if not raw_ip or raw_ip in seen_ips:
                continue
            try:
                ip_obj = ipaddress.IPv4Address(raw_ip)
            except ipaddress.AddressValueError:
                continue
            if ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_unspecified or ip_obj.is_multicast:
                continue
            seen_ips.add(raw_ip)
            candidates.append((_rank_ip(iface_name, raw_ip), iface_name, raw_ip))

    if not candidates:
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                raw_ip = str(info[4][0]).strip()
                if not raw_ip or raw_ip in seen_ips:
                    continue
                try:
                    ip_obj = ipaddress.IPv4Address(raw_ip)
                except ipaddress.AddressValueError:
                    continue
                if ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_unspecified or ip_obj.is_multicast:
                    continue
                seen_ips.add(raw_ip)
                candidates.append((1, "Host LAN", raw_ip))
        except OSError:
            pass

    candidates.sort(key=lambda item: (item[0], item[1].lower(), item[2]))
    result = [(iface, ip) for _prio, iface, ip in candidates]
    _cached_at = now
    _cached_interfaces = list(result)
    return result


def get_lan_ipv4_set(*, use_cache: bool = True) -> frozenset[str]:
    return frozenset(ip for _iface, ip in list_lan_ipv4_interfaces(use_cache=use_cache))


def is_loopback_host(host: str | None) -> bool:
    clean = (host or "").strip().strip("[]").lower()
    if clean in {"localhost", "127.0.0.1", "::1"}:
        return True
    try:
        return ipaddress.ip_address(clean).is_loopback
    except ValueError:
        return False


def is_private_or_loopback_ip(host: str | None) -> bool:
    clean = (host or "").strip().strip("[]").lower()
    if clean == "localhost":
        return True
    try:
        ip_obj = ipaddress.ip_address(clean)
        return bool(ip_obj.is_private or ip_obj.is_loopback)
    except ValueError:
        return False
