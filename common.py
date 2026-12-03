"""Shared prompts, validation and read-only public endpoint checks."""
import http.client
import ipaddress
import json
import re
import socket
import ssl
from urllib.parse import urlsplit, urlunsplit


def prompt(label, default="", *, optional=False, parse=None):
    hint = " [Enter to skip]" if optional else (f" [{default}]" if default else "")
    while True:
        value = input(label + hint + ": ").strip() or default
        if not value:
            if optional:
                return ""
            print("Please enter a value to continue.")
            continue
        try:
            return parse(value) if parse else value
        except ValueError as exc:
            print(exc)


def yes(label, default=True):
    while True:
        answer = input(label + (" [Yes]: " if default else " [No]: ")).strip().lower()
        if not answer:
            return default
        if answer in ("y", "yes", "n", "no"):
            return answer in ("y", "yes")
        print("Type yes or no, or press Enter to use the answer in brackets.")


def ipv4_address(value):
    try:
        return str(ipaddress.IPv4Address(value))
    except ValueError:
        raise ValueError("Enter an IPv4 address such as 203.0.113.10.") from None


def hostname(value, fully_qualified=True):
    name = value.lower().removesuffix(".").encode("idna").decode("ascii")
    label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    if (len(name) > 253 or not all(re.fullmatch(label, part) for part in name.split("."))
            or name.split(".")[-1].isdigit() or (fully_qualified and "." not in name)):
        raise ValueError("Enter a domain name such as status.example.com, without https:// or a path.")
    return name


def monitor_url(value):
    if not value or any(c.isspace() or ord(c) < 32 or c == "\\" for c in value):
        raise ValueError("Enter an HTTP(S) hostname or URL without whitespace.")
    parts = urlsplit(value if "://" in value else "https://" + value)
    if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None
            or parts.password is not None or parts.fragment):
        raise ValueError("Use an HTTP(S) URL without embedded credentials or a fragment.")
    try:
        addr = ipaddress.ip_address(parts.hostname)
        host = f"[{addr}]" if addr.version == 6 else str(addr)
    except ValueError:
        host = hostname(parts.hostname, fully_qualified=False)
    port = parts.port
    if port == 0:
        raise ValueError("Port must be between 1 and 65535.")
    if port and (parts.scheme, port) not in (("https", 443), ("http", 80)):
        host += f":{port}"
    return urlunsplit((parts.scheme, host, parts.path or "/", parts.query, ""))


def verify_https(site, address):
    """Test the specified VM with the browser's Host header, SNI and certificate checks."""
    stage = "TLS trust store"
    try:
        context = ssl.create_default_context()
        for path in ("/dashboard", "/socket.io/?EIO=4&transport=polling"):
            stage = f"TCP {address}:443"
            with socket.create_connection((address, 443), timeout=6) as raw:
                stage = f"TLS for {site} on {address}:443"
                with context.wrap_socket(raw, server_hostname=site) as tls:
                    stage = "Kuma dashboard" if path == "/dashboard" else "Kuma realtime connection"
                    tls.sendall(f"GET {path} HTTP/1.1\r\nHost: {site}\r\nConnection: close\r\n\r\n".encode("ascii"))
                    with http.client.HTTPResponse(tls) as reply:
                        reply.begin()
                        body = reply.read(65536)
                        if reply.status != 200:
                            raise ValueError(f"{path} returned HTTP {reply.status}")
                        if path == "/dashboard" and b"uptime kuma" not in body.lower():
                            raise ValueError("The dashboard response did not identify Uptime Kuma.")
                        if path.startswith("/socket"):
                            handshake = json.loads(body[1:]) if body.startswith(b"0") else None
                            if not isinstance(handshake, dict) or not handshake.get("sid"):
                                raise ValueError("Kuma's realtime connection handshake failed.")
        print(f"HTTPS passed on {address}: trusted certificate, Kuma dashboard and realtime connection.")
        return True
    except (OSError, ValueError, http.client.HTTPException) as exc:
        print(f"{stage} failed: {exc}")
        if stage.startswith("TCP "):
            print("Check the Caddy listener, the VM firewall and the cloud inbound rules for TCP 443.")
        elif stage.startswith("TLS for"):
            print("Check certificate issuance on the VM with sudo journalctl -u caddy -n 60 --no-pager.")
        return False


def verify_public(site, expected):
    dns_ok = False
    try:
        addrs = {r[4][0] for r in socket.getaddrinfo(site, 443, type=socket.SOCK_STREAM)}
        dns_ok = addrs == {expected}
        print(f"DNS on this computer: {site} -> {', '.join(sorted(addrs)) or '(no addresses)'}.")
    except OSError as exc:
        print(f"DNS lookup failed for {site}: {exc}")
    if not dns_ok:
        print(f"Expected only {expected}. Check the A and AAAA records at your DNS provider.")
    # Pin both probes to the intended VM even when DNS still points at an old server.
    try:
        with socket.create_connection((expected, 80), timeout=6):
            print(f"TCP {expected}:80 is reachable.")
    except OSError as exc:
        print(f"TCP {expected}:80 failed: {exc}. Check inbound HTTP for redirects and ACME HTTP validation.")
    https_ok = verify_https(site, expected)
    if dns_ok and https_ok:
        print(f"Public dashboard verified from this computer: https://{site}/dashboard")
    return dns_ok and https_ok
