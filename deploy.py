#!/usr/bin/env python3
"""Install or configure Uptime Kuma on the Ubuntu VM running this command."""
import argparse
import os
from pathlib import Path
import socket
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
# Also allow --check with the embeddable Windows Python distribution.
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from common import hostname, ipv4_address, prompt, verify_public


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    # Older runbooks used --local. Both spellings now run the same installer.
    parser.add_argument("--local", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--check", nargs=2, metavar=("DASHBOARD_DOMAIN", "PUBLIC_IPV4"),
                        help="check whether the dashboard opens at the expected public IP")
    opt = parser.parse_args()
    if opt.check:
        return 0 if verify_public(hostname(opt.check[0]), ipv4_address(opt.check[1])) else 2
    if sys.platform != "linux":
        raise ValueError("Open a terminal on your Ubuntu VM and run python3 deploy.py there.")

    print(f"Uptime Kuma setup on this VM: {socket.gethostname()}")
    print("1  Install Uptime Kuma on this VM")
    print("2  Add a dashboard domain, a website to check, or email alerts")
    while True:
        mode = prompt("Choose 1 or 2")
        if mode in ("1", "2"):
            break
        print("Type 1 to install or 2 to change your setup.")

    print("\nPress Enter to skip an optional question or use the default in brackets.")
    site = prompt("Domain for opening the Kuma dashboard (example: status.example.com)",
                  optional=True, parse=hostname)
    address = prompt("Public IPv4 address of this VM (from your hosting provider)",
                     parse=ipv4_address) if site else ""
    if site:
        print(f"At your DNS provider, point {site} to {address} with an A record.")
        print("In your cloud firewall, allow incoming TCP ports 80 and 443 to this VM. "
              "On Azure, check the network security groups on both the network interface and subnet.")
    cmd = [sys.executable, "-B", str(ROOT / "vm.py"), mode, "--domain", site, "--ipv4", address]
    if os.geteuid() != 0:
        print("Setup needs administrator access. Your VM may ask for your sudo password.", flush=True)
        cmd.insert(0, "sudo")
    return subprocess.run(cmd).returncode


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, EOFError) as exc:
        sys.exit(f"Setup stopped: {exc}")
    except KeyboardInterrupt:
        sys.exit("Cancelled.")
