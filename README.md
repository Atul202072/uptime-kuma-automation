# Uptime Kuma deployment

Run this installer in a terminal on the Ubuntu VM where you want Uptime Kuma to run. You can use the same command later to add a dashboard domain, a website to check, or email alerts.

## Quick start on the VM

1. Sign in to the Ubuntu VM that will run Kuma.
2. For a public dashboard, point the domain's A record to this VM's static public IPv4. Allow inbound TCP 80 and 443 to the VM in your cloud firewall. The Azure steps are below. For a private installation, skip this step.
3. Extract the project ZIP or clone the repository. In the `uptime-kuma-deploy` directory, run the installer.

```sh
python3 deploy.py
```

Use Python 3.9 or newer. To check your version, run `python3 --version`. If you are logged in as `root`, the installer runs directly. Other users need sudo access on this VM. The first line of the menu shows the VM name.

```text
1  Install Uptime Kuma on this VM
2  Add a dashboard domain, a website to check, or email alerts
```

| What you want | What to enter |
|---|---|
| Install just Kuma | Choose **1**. Press Enter at the dashboard domain, website and email server questions. Then create your Kuma login. |
| Install with a public dashboard and alerts | Choose **1**. Enter the dashboard domain, the VM’s public IPv4 address, the website you want to check, and the email details. |
| Add a dashboard domain | Choose **2**. Enter the dashboard domain and this VM’s public IPv4 address. Skip the website and email questions. |
| Add a website check | Choose **2**. Skip the dashboard domain, enter the website to check, and skip the email server to use your existing default alerts. |
| Add another email setup | Choose **2**. Skip the dashboard domain and the website. Enter the email server and give this setup a new name. |

Press **Enter** when a question says **Enter to skip**. For a suggested answer such as `[587]` or `[Yes]`, pressing Enter accepts it. A private install listens on `http://127.0.0.1:3001/dashboard` on the VM. To access the dashboard from your computer using a public domain, add the domain with option 1 or 2.

## Setup details

The installer uses Docker Compose and stores Kuma’s SQLite data in `/opt/uptime-kuma/data`. The VM needs outbound DNS and HTTPS to install packages. If you set up email, allow outbound connections to your chosen mail server and port.

**Dashboard hostname.** Enter a name such as `status.example.org` to publish Kuma itself. Supply the inbound static public IPv4 shown by the cloud provider. On an existing VM, allow inbound TCP 80 and 443 in its cloud firewall. The installer also adds those ports to UFW when UFW is active. Leaving the hostname blank skips DNS and Caddy. Existing dashboard names continue working.

**Website to monitor.** Enter a domain, such as `www.example.org`, or a full URL such as `https://api.example.org/health`. A bare domain becomes HTTPS. The installer adds an HTTP GET monitor with a 60-second interval, two retries, a 30-second timeout and an accepted status range of 200–299 after redirects. HTTPS monitors check certificate expiry. DNS hostnames also enable Kuma's domain expiry check where supported. An existing HTTP monitor with the same normalized URL retains its settings. Leaving the field blank skips monitor creation.

**SMTP channel.** Leave the SMTP server blank to skip every email prompt. Enter the name, port, mail login if needed, sender address and recipients. Separate multiple recipients with commas. By default, all current and new website checks use these alerts. Choose **Yes** at “Change these settings” to adjust the connection security, add Cc/Bcc, choose which checks use the alerts, or update a setup with the same name. Choosing a new name adds a separate channel. Selecting the test sends a real message to the entered recipients before Kuma saves the channel.

| SMTP setting | Gmail or Google Workspace example |
|---|---|
| SMTP server | `smtp.gmail.com` |
| Port and TLS | `587` selects STARTTLS. `465` selects TLS from the start. Press Enter to keep the suggested settings. |
| Username and password | Full sending email address and its Google App Password, when enabled for that account. |
| From and To | Your authorized sender address and the intended alert recipients. |

SMTP certificate validation is enabled. On port 587, Kuma's mail client negotiates STARTTLS when the relay advertises it. For a relay requiring encryption from connection start, use its implicit TLS endpoint. The default subject includes the monitor name and state. The body includes the target, event message and recovery or expiry guidance. [Google App Passwords](https://support.google.com/accounts/answer/185833)

**Administrator.** A fresh install asks for a username and a new password twice. An existing installation asks for the current administrator and an optional two-factor code. Passwords use hidden prompts. A new install starts with SQLite on `/opt/uptime-kuma/data` and creates the administrator before configuring a public Caddy route. Option 1 sets the certificate and domain expiry reminder thresholds to 30, 14 and 7 days. Option 2 preserves the existing thresholds.

## Allow public access on Azure

1. In the Azure portal, open **Virtual machines**, select the VM, then open **Networking → Network settings**. Confirm its public IPv4 matches the dashboard A record. Note the private IPv4 on the network interface.
2. Open the network interface's **Effective security rules**. Check inbound TCP **80** and **443** at every attached network security group (NSG). When both the subnet and the interface have an NSG, both must allow the traffic.
3. For each NSG that blocks it, add an inbound **Allow** rule. Use source **Service Tag → Internet**, source port *****, destination **IP Addresses** with this VM's private IPv4 **/32**, protocol **TCP**, and destination ports **80,443**. Use an unused priority number smaller than any matching deny. Scoping the destination to this VM also works when other VMs share the NSG. Keep port **3001** private.
4. Run `python3 deploy.py` on the VM. If you already installed Kuma and configured the domain, continue to the outside check below. Caddy retries certificate issuance automatically.

The installer configures the guest firewall when UFW is active. Azure applies its NSGs before traffic reaches Ubuntu. [Azure effective security rules](https://learn.microsoft.com/en-us/azure/virtual-network/diagnose-network-traffic-filter-problem)

## Publish DNS and HTTPS

For the normal BigRock control panel, point the dashboard hostname's A record to the VM's static IP. If it already points there, accept the default when the installer asks whether to manage DNS through the reseller API. With another DNS provider, configure the equivalent A record there. The included public check expects a direct, single-IPv4 origin. Check for a stale AAAA record, an earlier VM's A record, a CNAME, or a proxy/CDN if the published answers differ. [BigRock DNS panel](https://www.bigrock.in/help/article/How-to-add-DNS-records-under-the-BigRock-DNS-panel)

**Automated BigRock DNS.** An API-enabled BigRock/LogicBoxes reseller account can add or update the A record during the same run. The account must manage the zone and allow API requests from the VM's outbound IP. Choose **yes**, enter the delegated zone (for example `example.org`), review the existing and proposed values, then enter the reseller ID and API key. The script calls the production LogicBoxes HTTPS endpoint with a 300-second TTL. It leaves conflicting records for review and skips a record already pointing at the VM. Regular BigRock control-panel credentials use the manual path above. [Add A record](https://manage.resellerclub.com/kb/node/1093) · [Update A record](https://manage.resellerclub.com/kb/kb/node/1098)

Caddy requests and renews the public certificate. The installer validates a candidate Caddyfile, backs up the original under `/var/backups/kuma-deploy/`, and reloads it. Additional dashboard names get their own site blocks. An exact hostname already assigned to another application is reported as a conflict. [Caddy automatic HTTPS](https://caddyserver.com/docs/automatic-https)

The VM queries the authoritative DNS servers and checks Caddy at `127.0.0.1:443` with the dashboard hostname. This verifies the certificate, dashboard and realtime connection inside the VM. To verify public access, run the following from **your own computer**, in a copy of the project directory. Substitute your dashboard domain and the VM's public IPv4. On Windows, use `py -3` or `python` if that is how you launch Python.

```sh
python3 deploy.py --check status.example.org 203.0.113.10
```

The outside check compares your computer's DNS answer with the expected IP, probes TCP 80 and checks trusted HTTPS on the expected IP using the domain name. It fetches both `/dashboard` and the Socket.IO handshake. Exit code **0** means DNS and the HTTPS dashboard passed from that computer. Port 80 is reported separately because browsers can use a working HTTPS site even when its HTTP redirect is unreachable. Exit code **2** means DNS or HTTPS is pending. Open `https://YOUR-DASHBOARD-DOMAIN/dashboard` when the outside check passes.

### If email works but the dashboard does not open

| What you see | Next step |
|---|---|
| The test email arrived | Kuma can reach the mail server. Run the outside check above to test inbound web traffic. |
| DNS returns an old IP from one location | At the DNS provider, check the A record for the dashboard and remove an obsolete address if present. If the panel already shows only the intended address, compare answers from both networks. Allow for the record's TTL and provider replication. If authoritative answers continue to disagree, give the provider both answers and query times. |
| TCP 443 times out | On the VM, run `sudo ss -lnt` and `sudo ufw status`. If Caddy listens on 443 and the guest allows it, check the cloud firewall and IP mapping. On Azure, use the effective security rules above. |
| TCP 443 connects but TLS fails | Read `sudo journalctl -u caddy -n 60 --no-pager`. ACME challenge timeouts show which IP the certificate authority tried. After correcting DNS and ingress, allow Caddy to retry. If its log shows a long backoff, use the one-time reload below. |
| TLS passes but the dashboard or realtime check fails | On the VM, run `curl -fsS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:3001/dashboard`. Expect `200`. Inspect the Kuma container and confirm that Caddy proxies this hostname and `/socket.io/` to `127.0.0.1:3001`. |

To trigger one certificate retry after correcting the network or DNS, run on the VM:

```sh
sudo caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile && \
  sudo caddy reload --force --config /etc/caddy/Caddyfile --adapter caddyfile
```

Rerun the outside check once the Caddy journal reports that it obtained the certificate.

## Existing installs and recovery

The project supports the runbook layout with the official Kuma v2 container named `uptime-kuma`, a bind mount from `/opt/uptime-kuma/data` to `/app/data`, and `127.0.0.1:3001:3001`. Fresh deployments pin Kuma 2.5.13 for repeatable builds. The installer reuses a matching running deployment and preserves its Compose file and database. It can resume a stopped matching container in option 1. A VM-wide lock prevents two copies of this installer from configuring the same Kuma instance concurrently. [Compose configuration](compose.yaml) · [Upstream image tags](https://github.com/louislam/uptime-kuma/wiki/Docker-Tags)

If a step fails, previously completed steps remain in effect. For example, after an SMTP test fails, rerun option 2 with corrected SMTP details once the admin exists. Re-enter any hostname or monitor you still want to add. A test email is sent each time you opt in. After an ambiguous timeout, check the channel and recipient inbox before retrying. Registrars, DNS propagation and ACME issuance can take longer than the script's verification window.

For a backup of this SQLite deployment, stop Kuma briefly and archive its data and actual Compose file. Run the following on the VM. Store the resulting archive encrypted off the VM because Kuma's data contains notification credentials.

```bash
sudo bash -e <<'BACKUP'
cd /opt/uptime-kuma
umask 077
install -d -m 0700 /var/backups/uptime-kuma
archive=$(mktemp /var/backups/uptime-kuma/kuma-XXXXXXXX.tgz.part)
files=(data)
for f in compose.yaml compose.yml docker-compose.yml docker-compose.yaml; do
    if [[ -f "$f" ]]; then files+=("$f"); fi
done
docker compose stop uptime-kuma
trap 'docker compose start uptime-kuma' EXIT
tar -czf "$archive" "${files[@]}"
tar -tzf "$archive" >/dev/null
mv "$archive" "${archive%.part}"
echo "${archive%.part}"
BACKUP
```

For recovery, extract a trusted archive into an empty `/opt/uptime-kuma` on a replacement VM and use option 1 with the restored administrator credentials. Use the same image version that created the backup. A Caddyfile backup covers reverse proxy configuration separately. To troubleshoot, inspect `sudo docker logs --tail 100 uptime-kuma` and `sudo journalctl -u caddy -n 100 --no-pager`. [Uptime Kuma](https://github.com/louislam/uptime-kuma)

## Verification and GitHub

Run the portable checks from the repository root:

```sh
python3 -B tests/test_cli.py
node --test tests/client.test.cjs
```

Node is needed only for the local JavaScript tests. The installer uses the Node runtime bundled in the Kuma container. The GitHub Actions workflow exercises both menus on a disposable Ubuntu runner with the pinned Kuma image, a local SMTP sink, persistent SQLite, and Caddy HTTPS using a local CA. The workflow uses a test mail server and a local certificate. Public DNS updates, certificate issuance and real mailbox delivery use the services you configure on your VM.

To publish, create an empty GitHub repository and run the following from this project directory, substituting your repository URL. Include the hidden `.github` directory to enable the workflow.

```sh
git init -b main
git add .
git commit -m "Add interactive Uptime Kuma deployment"
git remote add origin https://github.com/YOUR-ACCOUNT/uptime-kuma-deploy.git
git push -u origin main
```
