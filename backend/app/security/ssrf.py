"""
SSRF Protection — block requests to private IPs, localhost, disguised IPv4, and cloud metadata.

Adapted in pure Python from OpenJarvis `security/ssrf.py`,
licensed under the Apache License, Version 2.0.
"""

from __future__ import annotations

import ipaddress
import os
import socket
from typing import Optional
from urllib.parse import urlparse

from ..config import settings

_BLOCKED_HOSTS = frozenset(
    {
        "169.254.169.254",  # AWS/GCP/Azure metadata
        "metadata.google.internal",
        "metadata.google.com",
        "metadata",
        "100.100.100.200",  # Alibaba Cloud metadata
        "localhost",
        "localhost.localdomain",
    }
)

_BLOCKED_CIDR = [
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("192.0.0.0/24"),
    ipaddress.ip_network("198.18.0.0/15"),
    ipaddress.ip_network("224.0.0.0/4"),
    ipaddress.ip_network("240.0.0.0/4"),
    ipaddress.ip_network("255.255.255.255/32"),
    ipaddress.ip_network("::/128"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("64:ff9b:1::/48"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("ff00::/8"),
]

_PUBLIC_PROTOCOL_IPS = frozenset(
    ipaddress.ip_address(ip) for ip in ("192.0.0.9", "192.0.0.10")
)

_ALLOWED_SCHEMES = frozenset({"http", "https"})


def _embedded_ipv4(addr: ipaddress.IPv6Address) -> Optional[ipaddress.IPv4Address]:
    """Return embedded IPv4 for IPv4-mapped/compatible/NAT64/6to4 IPv6 addresses."""
    mapped = addr.ipv4_mapped
    if mapped is not None:
        return mapped
    packed = addr.packed
    if packed[:12] == bytes.fromhex("0064ff9b0000000000000000"):
        return ipaddress.IPv4Address(packed[12:])
    if packed[:2] == b"\x20\x02":
        return ipaddress.IPv4Address(packed[2:6])
    if (
        packed[:12] == b"\x00" * 12
        and addr != ipaddress.IPv6Address("::")
        and addr != ipaddress.IPv6Address("::1")
    ):
        return ipaddress.IPv4Address(packed[12:])
    return None


def _disguised_ipv4(host: str) -> Optional[ipaddress.IPv4Address]:
    """Detect decimal (2130706433), hex (0x7f000001), octal, or short-dotted (127.1) IPv4."""
    try:
        packed = socket.inet_aton(host)
    except OSError:
        return None
    addr = ipaddress.IPv4Address(packed)
    if str(addr) == host:
        return None
    return addr


def is_private_ip(ip_str: str) -> bool:
    """Return True if an IP string falls inside private, loopback, link-local, or reserved ranges."""
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address):
        embedded = _embedded_ipv4(addr)
        if embedded is not None:
            addr = embedded
    return addr not in _PUBLIC_PROTOCOL_IPS and any(addr in net for net in _BLOCKED_CIDR)


def check_ssrf(url: str) -> Optional[str]:
    """
    Validate a URL against SSRF rules.
    Returns ``None`` if safe, or a descriptive error string if blocked.
    Fails closed when resolution fails unless fail-open is explicitly opted into.
    """
    raw_url = (url or "").strip()
    if not raw_url:
        return "Empty URL"

    # Special internal browser page allowed for blank tab only
    if raw_url.lower() == "about:blank":
        return None

    parsed = urlparse(raw_url)
    scheme = (parsed.scheme or "").lower()
    if scheme not in _ALLOWED_SCHEMES:
        return f"Blocked URL scheme: {scheme or 'missing'} (only http/https permitted)"

    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        return "No hostname in URL"

    if hostname in _BLOCKED_HOSTS or hostname.endswith(".local") or hostname.endswith(".internal"):
        return f"Blocked host: {hostname}"

    # Literal IP check (v4 or v6 including ::ffff:169.254.169.254)
    try:
        literal = ipaddress.ip_address(hostname)
    except ValueError:
        literal = None
    if literal is not None:
        if isinstance(literal, ipaddress.IPv6Address):
            embedded = _embedded_ipv4(literal)
            if embedded is not None and str(embedded) in _BLOCKED_HOSTS:
                return f"Blocked host: {embedded} (cloud metadata endpoint)"
        if is_private_ip(hostname):
            return f"URL resolves to private IP: {hostname}"
        return None

    # Disguised IPv4 forms (decimal, hex, octal, short)
    disguised = _disguised_ipv4(hostname)
    if disguised is not None:
        d_str = str(disguised)
        if d_str in _BLOCKED_HOSTS:
            return f"Blocked host: {d_str} (cloud metadata endpoint)"
        if is_private_ip(d_str):
            return f"URL resolves to private IP: {d_str}"
        return None

    # DNS resolution check (fail closed on unresolvable hostnames)
    try:
        resolved = socket.getaddrinfo(hostname, None, socket.AF_UNSPEC, socket.SOCK_STREAM)
    except socket.gaierror:
        fail_open = settings.SSRF_FAIL_OPEN or (
            os.environ.get("OPENJARVIS_SSRF_FAIL_OPEN", "").lower() in ("1", "true", "yes")
        )
        if fail_open:
            return None
        return f"Could not resolve host (blocked, fail-closed): {hostname}"
    except Exception as exc:
        return f"DNS resolution check failed (blocked, fail-closed): {type(exc).__name__}"

    for _, _, _, _, sockaddr in resolved:
        ip = sockaddr[0]
        if is_private_ip(ip):
            return f"URL resolves to private IP: {ip}"

    return None


__all__ = ["check_ssrf", "is_private_ip"]
