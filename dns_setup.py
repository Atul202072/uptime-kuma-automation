"""Optional BigRock/LogicBoxes IPv4 updates, with authoritative DNS checks."""
from concurrent.futures import ThreadPoolExecutor
from getpass import getpass
import ipaddress
import json
import re
import subprocess
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from common import hostname, prompt, yes


def dig(*args):
    return subprocess.check_output(["dig", "-r", "+time=3", "+tries=1", *args], text=True, timeout=9)


def authoritative(site, zone):
    """Query each delegated server name. Unknown or non-authoritative answers are errors."""
    ns = [s.rstrip(".") for s in dig("+short", zone, "NS").splitlines() if s.endswith(".")]
    if not ns:
        raise ValueError(f"No nameservers found for zone {zone}. Check its delegation.")

    def query(endpoint):
        server, address = endpoint
        label = f"{server} ({address})"
        records = set()
        for kind in ("A", "AAAA"):
            result = dig("@" + address, "+norecurse", "+noall", "+comments", "+answer", site, kind)
            if not re.search(r"status: (NOERROR|NXDOMAIN),", result) or not re.search(r"flags:[^;]*\baa\b", result):
                raise ValueError(f"{label} did not give an authoritative answer for {site}.")
            for line in result.splitlines():
                fields = line.split()
                if len(fields) >= 5 and fields[0].lower().rstrip(".") == site and fields[3] in {"A", "AAAA", "CNAME"}:
                    records.add((fields[3], fields[4]))
        return label, records

    endpoints = []
    for server in ns:
        host = hostname(server)
        # A provider can give one nameserver several IPv4 addresses with different zone copies.
        addresses = {str(ipaddress.IPv4Address(row)) for row in dig("+short", host, "A").splitlines()
                     if re.fullmatch(r"[0-9.]+", row)}
        endpoints.extend((host, address) for address in sorted(addresses or {host}))
    with ThreadPoolExecutor(max_workers=min(16, len(endpoints))) as pool:
        return dict(pool.map(query, endpoints))


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def authority_ready(site, ip):
    labels = site.split(".")
    try:
        for index in range(len(labels) - 1):
            zone = ".".join(labels[index:])
            if dig("+short", zone, "SOA").strip():
                rows = authoritative(site, zone)
                pending = {ns: rr for ns, rr in rows.items() if rr != {("A", ip)}}
                if pending:
                    for ns, records in pending.items():
                        answers = ", ".join(f"{kind} {value}" for kind, value in sorted(records))
                        print(f"DNS from this VM: {ns} returned {answers or 'no record'} for {site}. "
                              f"Expected A {ip}.")
                    return False
                return True
        print(f"Could not locate the authoritative DNS zone for {site}.")
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print(f"Authoritative DNS check pending: {exc}")
    return False


def write_record(site, zone, ip, old, userid, key):
    fields = {"auth-userid": userid, "api-key": key, "domain-name": zone, "ttl": "300"}
    if site != zone:
        fields["host"] = site[:-(len(zone) + 1)]
    if old:
        action = "update-ipv4-record"
        fields.update({"current-value": old, "new-value": ip})
    else:
        action = "add-ipv4-record"
        fields["value"] = ip
    req = Request(f"https://httpapi.com/api/dns/manage/{action}.json", data=urlencode(fields).encode())
    try:
        with build_opener(NoRedirect()).open(req, timeout=20) as reply:
            value = json.load(reply)
    except (HTTPError, URLError, ValueError, OSError):
        raise ValueError("DNS API request failed. Check the zone, API access and allowed source IP. "
                         "Inspect the record before retrying.") from None
    status = value.get("status") if isinstance(value, dict) else value
    if str(status).lower() != "success":
        raise ValueError("DNS provider did not confirm success. Inspect the record in its control panel.")
    print(f"DNS provider accepted {site} -> {ip}.")


def configure(site, ip):
    print(f"Required public DNS: {site}  A  {ip}")
    if not yes("Do you want Kuma setup to update BigRock DNS for you? This needs a reseller API key.", False):
        print(f"At your DNS provider, set the A record for {site} to {ip}. "
              "If it already shows that address, leave it in place while the nameservers update.")
        return
    zone = prompt("Domain you manage in BigRock (example: example.com)", parse=hostname)
    if site != zone and not site.endswith("." + zone):
        raise ValueError("The dashboard hostname is outside that DNS zone.")
    snapshot = authoritative(site, zone)
    for ns, rows in snapshot.items():
        print(f"{ns}: {sorted(rows) or '(no records)'}")
    values = list(snapshot.values())
    if all(rows == {("A", ip)} for rows in values):
        print("All queried authoritative nameservers already publish the requested IP.")
        return
    if any(rows != values[0] for rows in values):
        print("Nameservers disagree. Allow replication or review the zone before making another DNS change.")
        return
    rows = values[0]
    if len(rows) > 1 or any(kind != "A" for kind, _ in rows):
        raise ValueError("This name has multiple addresses, an AAAA record or a CNAME. Review it in your DNS panel.")
    old = next((addr for _, addr in rows), None)
    change = f"Change {site} from {old} to {ip}" if old else f"Point {site} to {ip}"
    if not yes(change + " in BigRock DNS?", False):
        return
    userid = prompt("Your BigRock reseller user ID")
    key = getpass("Your BigRock API key (hidden): ")
    if not userid.isdigit() or not key:
        raise ValueError("A numeric API user ID and a nonempty key are required.")
    write_record(site, zone, ip, old, userid, key)
