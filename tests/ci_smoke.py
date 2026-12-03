"""Interactive deployment smoke test for a clean GitHub-hosted Ubuntu runner."""
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import time

import pexpect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def menu(answers):
    child = pexpect.spawn("/usr/bin/python3", ["-B", "deploy.py"],
                          cwd=str(ROOT), encoding="utf8", timeout=300, echo=False)
    try:
        for label, answer in answers:
            child.expect_exact(label)
            child.sendline(answer)
        child.expect(pexpect.EOF)
        trail = child.before
    finally:
        child.close()
    if child.exitstatus != 0:
        raise RuntimeError(f"Menu failed ({child.exitstatus}): {trail[-1000:]}")


def main():
    if os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted" or os.geteuid() != 0:
        sys.exit("This test installs disposable services and must run on a hosted CI runner.")
    if Path("/opt/uptime-kuma").exists() or Path("/etc/caddy/Caddyfile").exists():
        sys.exit("A Kuma or Caddy installation already exists on this runner.")
    import vm
    password = secrets.token_urlsafe(24) + "aA1!"
    first = [("Choose 1 or 2", "1"), ("Domain for opening the Kuma dashboard", ""), ("Website you want Kuma to check", ""),
             ("Email server for alerts", ""), ("Choose a username for your Kuma login", "admin"),
             ("Choose a password for Kuma", password), ("Type the same password again", password)]
    menu(first)
    menu([("Choose 1 or 2", "2"), ("Domain for opening the Kuma dashboard", ""),
          ("Website you want Kuma to check", ""), ("Email server for alerts", "")])

    # A loopback SMTP sink inside the test container accepts the Kuma test emails.
    # The receiver is reachable only from this container. No DNS or external mail is used.
    sink = r"""
const net = require('node:net'), fs = require('node:fs');
net.createServer(s => {
  s.setEncoding('utf8'); let buffer = '', data = false;
  const out = line => s.write(line + '\r\n');
  out('220 test ESMTP');
  s.on('data', chunk => {
    buffer += chunk; let i;
    while ((i = buffer.indexOf('\r\n')) >= 0) {
      const line = buffer.slice(0, i); buffer = buffer.slice(i + 2);
      if (data) {
        if (line === '.') { data = false; fs.appendFileSync('/tmp/kuma-test-mail', '1\n'); out('250 accepted'); }
      } else if (/^DATA/i.test(line)) { data = true; out('354 continue'); }
      else if (/^QUIT/i.test(line)) { out('221 bye'); s.end(); }
      else out('250 localhost');
    }
  });
}).listen(2525, '127.0.0.1');
"""
    subprocess.run(["docker", "exec", "-d", "uptime-kuma", "node", "-e", sink], check=True)
    def addition(name):
        return [("Choose 1 or 2", "2"), ("Domain for opening the Kuma dashboard", ""),
                ("Website you want Kuma to check", "http://127.0.0.1:3001/"),
                ("Name to show for this website", "Smoke"), ("Email server for alerts", "127.0.0.1"),
                ("Name for these email alerts", name), ("Mail server port", "2525"), ("Mail server login", ""),
                ("Email address to send alerts from", "kuma@example.test"), ("Who should receive alerts", "operator@example.test"),
                ("Change these settings", ""), ("Send a test email", ""),
                ("Your Kuma username", ""), ("Your Kuma password", password), ("Kuma two-factor login code", "")]
    menu(addition("Operations"))
    menu(addition("On-call"))
    menu(addition("On-call"))
    with sqlite3.connect("file:/opt/uptime-kuma/data/kuma.db?mode=ro", uri=True) as db:
        for table, count in (("user", 1), ("monitor", 1), ("notification", 2), ("monitor_notification", 2)):
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == count, table
    msgcount = subprocess.check_output(["docker", "exec", "uptime-kuma", "cat", "/tmp/kuma-test-mail"], text=True)
    assert len(msgcount.splitlines()) >= 3

    # Exercise Caddy with a local CA in place of public certificate issuance.
    vm.apt("caddy")
    vm.CADDY.write_text("{\n    local_certs\n}\nother.example.test {\n    respond \"preserved\"\n}\n")
    site = "dashboard.example.test"
    vm.publish(site)
    vm.publish(site)
    cfg = vm.CADDY.read_text()
    assert cfg.count(site) == 1 and "other.example.test" in cfg
    ca = "/var/lib/caddy/.local/share/caddy/pki/authorities/local/root.crt"
    for attempt in range(20):
        req = subprocess.run(["curl", "-fsS", "--noproxy", "*", "--cacert", ca,
                              "--resolve", f"{site}:443:127.0.0.1", f"https://{site}/dashboard"], capture_output=True)
        if req.returncode == 0 and b"uptime kuma" in req.stdout.lower():
            break
        time.sleep(1)
    else:
        raise RuntimeError("Caddy did not return the Kuma dashboard over verified TLS.")
    os.environ["SSL_CERT_FILE"] = ca
    assert vm.verify_https(site, "127.0.0.1")
    print("Verified both menus, persisted data, SMTP delivery, monitor deduplication and Caddy HTTPS.")


if __name__ == "__main__":
    main()
