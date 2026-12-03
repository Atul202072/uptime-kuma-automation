#!/usr/bin/env python3
"""Run on the destination Ubuntu VM. Use deploy.py as the interactive entry point."""
import argparse
from email.headerregistry import Address
from email.errors import MessageError
from getpass import getpass
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

from common import hostname, monitor_url, prompt, verify_https, yes
import dns_setup

ROOT = Path(__file__).resolve().parent
APP = Path("/opt/uptime-kuma")
CADDY = Path("/etc/caddy/Caddyfile")
CONTAINER = "uptime-kuma"
COMPOSE_NAMES = ("compose.yaml", "compose.yml", "docker-compose.yml", "docker-compose.yaml")


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def run(*args):
    subprocess.run(args, check=True)


def apt(*packages):
    cmd = ["apt-get", "-o", "DPkg::Lock::Timeout=180", "-o", "Acquire::Retries=3"]
    run(*cmd, "update")
    subprocess.run([*cmd, "install", "-y", "--no-remove", *packages], check=True,
                   env={**os.environ, "DEBIAN_FRONTEND": "noninteractive"})


def ensure_docker():
    if not shutil.which("docker"):
        apt("docker.io", "docker-compose-v2")
    elif subprocess.run(["docker", "compose", "version"], stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL).returncode:
        ce = subprocess.run(["dpkg-query", "-W", "-f=${Status}", "docker-ce"],
                            capture_output=True, text=True).stdout == "install ok installed"
        apt("docker-compose-plugin" if ce else "docker-compose-v2")
    run("systemctl", "enable", "--now", "docker")


def kuma_image(image):
    return bool(re.fullmatch(r"(?:docker\.io/)?louislam/uptime-kuma:2(?:\.\d+){0,2}(?:-[\w.-]+)?(?:@sha256:[0-9a-f]{64})?", image))


def check_container(info):
    mounts = info["Mounts"]
    if not kuma_image(info["Config"]["Image"]) or not any(
        m["Type"] == "bind" and m["Destination"] == "/app/data" and Path(m["Source"]) == APP / "data"
        for m in mounts
    ):
        raise ValueError("The existing uptime-kuma container does not match the runbook image/data layout.")
    bindings = info["HostConfig"].get("PortBindings") or {}
    if bindings != {"3001/tcp": [{"HostIp": "127.0.0.1", "HostPort": "3001"}]}:
        raise ValueError("Expected Kuma port 3001 to be bound only to 127.0.0.1:3001. Review its Compose file.")


def start_kuma(install):
    if install:
        ensure_docker()
    names = output("docker", "ps", "-a", "--format", "{{.Names}}").splitlines()
    if CONTAINER not in names:
        if not install:
            raise ValueError("Kuma is not installed. Choose option 1.")
        APP.mkdir(mode=0o755, parents=True, exist_ok=True)
        files = [APP / name for name in COMPOSE_NAMES if (APP / name).exists()]
        data = APP / "data"
        if not files and (not any(APP.iterdir()) or
                          (set(APP.iterdir()) == {data} and data.is_dir() and not any(data.iterdir()))):
            data.mkdir(mode=0o700, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=APP, prefix=".compose-", delete=False) as staged:
                staged.write((ROOT / "compose.yaml").read_bytes())
            os.replace(staged.name, APP / "compose.yaml")
            files = [APP / "compose.yaml"]
        if len(files) != 1:
            raise ValueError("The application directory contains existing files. Verify its Compose and data paths before installing.")
        compose = ["docker", "compose", "-f", str(files[0])]
        services = json.loads(output(*compose, "config", "--format", "json"))["services"]
        service = services.get(CONTAINER, {})
        ports = service.get("ports", [])
        if (not kuma_image(service.get("image", "")) or service.get("container_name") != CONTAINER
                or not any(v.get("source") == str(APP / "data") and v.get("target") == "/app/data"
                           and v.get("type") == "bind" for v in service.get("volumes", []))
                or len(ports) != 1 or ports[0].get("host_ip") != "127.0.0.1"
                or str(ports[0].get("published")) != "3001" or str(ports[0].get("target")) != "3001"):
            raise ValueError("Existing Compose settings differ from the loopback-only Kuma layout. Review them before starting.")
        run(*compose, "up", "-d", "--no-deps", "--no-build", CONTAINER)
    info = json.loads(output("docker", "inspect", CONTAINER))[0]
    check_container(info)
    if not info["State"]["Running"]:
        if not install:
            raise ValueError("The Kuma container is stopped. Start it or choose option 1.")
        run("docker", "start", CONTAINER)


def database_ready(install):
    initialized = False
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        conn = http.client.HTTPConnection("127.0.0.1", 3001, timeout=4)
        try:
            conn.request("GET", "/setup-database-info")
            response = conn.getresponse()
            state = json.loads(response.read()) if response.status == 200 else {}
            if state.get("needSetup") is False:
                return
            if state.get("needSetup") is True and not state.get("runningSetup") and not initialized:
                if not install:
                    raise ValueError("Kuma needs database initialization. Use option 1.")
                conn.request("POST", "/setup-database", '{"dbConfig":{"type":"sqlite"}}',
                             {"Content-Type": "application/json"})
                reply = conn.getresponse()
                if reply.status != 200 or not json.loads(reply.read()).get("ok"):
                    raise ValueError("Kuma rejected SQLite initialization.")
                initialized = True
        except (OSError, http.client.HTTPException, json.JSONDecodeError):
            pass
        finally:
            conn.close()
        time.sleep(2)
    raise ValueError("Kuma did not become ready within three minutes. Inspect docker logs uptime-kuma.")


def client(payload, capture=False):
    source = (ROOT / "kuma-client.cjs").read_text(encoding="utf-8")
    result = subprocess.run(["docker", "exec", "-i", "-w", "/app", CONTAINER, "node", "-e", source],
                            input=json.dumps(payload), text=True, check=True,
                            stdout=subprocess.PIPE if capture else None)
    return result.stdout.strip() if capture else None


def email_list(label, required=True, single=False):
    while True:
        raw = prompt(label, optional=not required)
        if not raw:
            return ""
        try:
            addresses = [Address(addr_spec=x.strip()) for x in raw.split(",")]
            if (single and len(addresses) != 1) or not all(a.username and a.domain for a in addresses):
                raise ValueError()
            return ", ".join(a.addr_spec for a in addresses)
        except (ValueError, MessageError):
            print("Enter one email address, like alerts@example.com." if single else
                  "Enter email addresses like a@example.com, b@example.com.")


def mail_host(value):
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        return hostname(value, fully_qualified=False)


def mail_port(value):
    if not value.isascii() or not value.isdecimal() or not 1 <= int(value) <= 65535:
        raise ValueError("Enter a port number from 1 to 65535. Most email providers use 587 or 465.")
    return int(value)


def required_password(label):
    while True:
        password = getpass(label + ": ")
        if password:
            return password
        print("Please enter a password to continue.")


def smtp_inputs():
    host = prompt("Email server for alerts (example: smtp.gmail.com)", optional=True, parse=mail_host)
    if not host:
        return None
    name = prompt("Name for these email alerts in Kuma", f"Email ({host})")
    port = prompt("Mail server port", "587", parse=mail_port)
    user = prompt("Mail server login (usually your email address; skip if no login is needed)", optional=True)
    password = required_password("Mail password (for Gmail, use an App Password)") if user else ""
    sender = email_list("Email address to send alerts from", single=True)
    recipients = email_list("Who should receive alerts? Separate email addresses with commas")
    implicit = port == 465
    cc = bcc = ""
    future = existing = True
    replace = False
    print(f"Email defaults: {'TLS' if implicit else 'STARTTLS'} on port {port}. "
          "Send alerts for all current and new website checks.")
    if yes("Change these settings, add Cc/Bcc, or update an existing email setup?", False):
        implicit = yes("Use TLS from the start (usually port 465)? Choose No for STARTTLS", implicit)
        cc = email_list("Who should get a copy (Cc)?", False)
        bcc = email_list("Who should get a hidden copy (Bcc)?", False)
        future = yes("Use these email alerts for new website checks?")
        existing = yes("Also use these email alerts for existing website checks?")
        replace = yes("Update an existing email setup in Kuma if it has the same name?", False)
    return dict(name=name, smtpHost=host, smtpPort=port, smtpSecure=implicit, smtpUsername=user,
                smtpPassword=password, smtpFrom=sender, smtpTo=recipients, smtpCC=cc, smtpBCC=bcc,
                isDefault=future, applyExisting=existing, replace=replace,
                test=yes("Send a test email to these recipients now?"))


def monitor_inputs():
    url = prompt("Website you want Kuma to check (example: https://www.example.com)",
                 optional=True, parse=monitor_url)
    if not url:
        return None
    host = urlsplit(url).hostname
    try:
        ipaddress.ip_address(host)
        check_domain = False
    except ValueError:
        check_domain = True
    return dict(name=prompt("Name to show for this website in Kuma", host), url=url, checkDomain=check_domain)


def config_for_host(routes, site):
    for route in routes:
        if any(site in matcher.get("host", []) for matcher in route.get("match", [])):
            return route
        for handle in route.get("handle", []):
            nested = config_for_host(handle.get("routes", []), site)
            if nested:
                return nested
    return None


def proxies_to_kuma(node):
    if isinstance(node, list):
        return any(proxies_to_kuma(item) for item in node)
    if isinstance(node, dict):
        if node.get("handler") == "reverse_proxy":
            return any(u.get("dial") in ("127.0.0.1:3001", "localhost:3001") for u in node.get("upstreams", []))
        return any(proxies_to_kuma(value) for value in node.values())
    return False


def replace_config(path, content, stat):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".kuma-", delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(content)
            f.flush()
            os.fchown(f.fileno(), stat.st_uid, stat.st_gid)
            os.fchmod(f.fileno(), stat.st_mode & 0o777)
            os.fsync(f.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    os.replace(tmp, path)


def publish(site):
    if not shutil.which("caddy"):
        apt("caddy")
    if CADDY.is_symlink() or not CADDY.is_file():
        raise ValueError("Expected /etc/caddy/Caddyfile to be a regular configuration file.")
    original = CADDY.read_bytes()
    adapted = json.loads(output("caddy", "adapt", "--config", str(CADDY), "--adapter", "caddyfile"))
    servers = adapted.get("apps", {}).get("http", {}).get("servers", {})
    matches = [config_for_host(s.get("routes", []), site) for s in servers.values()]
    if any(m and not proxies_to_kuma(m) for m in matches):
        raise ValueError(f"Caddy already routes {site} to another application.")
    candidate = original
    stat = CADDY.stat()
    if not any(matches):
        candidate += f"\n\n{site} {{\n\treverse_proxy 127.0.0.1:3001\n}}\n".encode()
        with tempfile.NamedTemporaryFile(dir=CADDY.parent) as staged:
            staged.write(candidate)
            staged.flush()
            run("caddy", "validate", "--config", staged.name, "--adapter", "caddyfile")
        backup = Path("/var/backups/kuma-deploy")
        backup.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(prefix="Caddyfile-", dir=backup, delete=False) as f:
            f.write(original)
            print("Saved previous Caddyfile:", f.name)
        if CADDY.read_bytes() != original:
            raise ValueError("The Caddyfile changed while validating. Rerun option 2.")
        replace_config(CADDY, candidate, stat)
    try:
        run("systemctl", "enable", "--now", "caddy")
        run("systemctl", "reload", "caddy")
    except subprocess.CalledProcessError:
        if candidate != original and CADDY.read_bytes() == candidate:
            replace_config(CADDY, original, stat)
            subprocess.run(["systemctl", "reload", "caddy"])
        raise
    if shutil.which("ufw") and re.search(r"^Status: active$", output("ufw", "status"), re.M):
        for port in ("80/tcp", "443/tcp"):
            run("ufw", "allow", port)
    print(f"Caddy is configured for {site}.")


def check_publication(site, ip):
    print("Checking the authoritative DNS servers and HTTPS on this VM.")
    for attempt in range(6):
        dns_ok = dns_setup.authority_ready(site, ip)
        https_ok = verify_https(site, "127.0.0.1")
        if dns_ok and https_ok:
            print("DNS and HTTPS passed from inside the VM. Public access still needs an outside check.")
            break
        if attempt < 5:
            time.sleep(5)
    if not dns_ok:
        print(f"Check that every nameserver for {site} publishes only A {ip}. "
              "After a DNS change, different locations can see different answers for a time.")
    if not https_ok:
        print("HTTPS on the VM is pending. Check Caddy's certificate log and allow public TCP 80 and 443 "
              "in the VM and cloud firewalls. Keep Kuma port 3001 private.")
    print("From a computer outside the VM, run this command in the project folder:")
    print(f"python3 deploy.py --check {site} {ip}")
    return 0 if dns_ok and https_ok else 2


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("1", "2"))
    parser.add_argument("--domain", default="")
    parser.add_argument("--ipv4", default="")
    args = parser.parse_args()
    if sys.platform != "linux" or os.geteuid() != 0 or not sys.stdin.isatty():
        raise ValueError("Open a terminal on the VM and run sudo python3 deploy.py.")
    import fcntl  # Linux file lock shared by installer processes on this VM.
    os.environ.pop("DOCKER_CONTEXT", None)
    os.environ["DOCKER_HOST"] = "unix:///var/run/docker.sock"
    os.environ["LC_ALL"] = "C"
    if not any(line in ('ID=ubuntu', 'ID="ubuntu"') for line in Path("/etc/os-release").read_text().splitlines()):
        raise ValueError("Run the installer on your Ubuntu VM.")
    site = hostname(args.domain) if args.domain else ""
    ip = str(ipaddress.IPv4Address(args.ipv4)) if site else ""
    install = args.mode == "1"
    with open("/run/lock/kuma-deploy.lock", "a", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Another Kuma deployment is running on this VM.") from None
        monitor = monitor_inputs()
        smtp = smtp_inputs()
        if not any((install, site, monitor, smtp)):
            print("All optional inputs were blank. Nothing to configure.")
            return 0
        start_kuma(install)
        database_ready(install)
        state = client({"action": "probe"}, capture=True)
        if state not in ("fresh", "ready") or (state == "fresh" and not install):
            raise ValueError("A configured Kuma v2 installation is required. Use option 1 for first setup.")
        fresh = state == "fresh"
        user = prompt("Choose a username for your Kuma login" if fresh else "Your Kuma username", "admin")
        password = required_password("Choose a password for Kuma" if fresh else "Your Kuma password")
        if fresh:
            while password != getpass("Type the same password again: "):
                print("The passwords did not match. Try again.")
                password = required_password("Choose a password for Kuma")
        token = "" if fresh else getpass("Kuma two-factor login code (press Enter if you do not use one): ").strip()
        client(dict(install=install, publishing=bool(site), username=user, password=password, token=token,
                    monitor=monitor, smtp=smtp))
        print("Kuma is running on this VM at http://127.0.0.1:3001/dashboard")
        if not site:
            print("You can add a public dashboard domain later with option 2.")
            return 0
        if not shutil.which("dig"):
            apt("dnsutils")
        dns_setup.configure(site, ip)
        publish(site)
        return check_publication(site, ip)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except subprocess.CalledProcessError as exc:
        sys.exit(f"Setup stopped: {exc.cmd[0]} exited with status {exc.returncode}.")
    except (ValueError, OSError, EOFError) as exc:
        sys.exit(f"Setup stopped: {exc}")
    except KeyboardInterrupt:
        sys.exit("Cancelled.")
