import io
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import common
import deploy
import dns_setup
import vm


class Inputs(unittest.TestCase):
    def test_hostname_and_urls(self):
        self.assertEqual(common.hostname("STATUS.Example.org."), "status.example.org")
        for value in ["example.org {", "127.0.0.1", "http://example.org", "*.example.org"]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                common.hostname(value)
        self.assertEqual(common.monitor_url("Example.org"), "https://example.org/")
        self.assertEqual(common.monitor_url("https://EXAMPLE.org:443/health?q=a"), "https://example.org/health?q=a")
        self.assertEqual(common.monitor_url("http://[::1]:3001"), "http://[::1]:3001/")
        self.assertEqual(common.monitor_url("http://intranet/health"), "http://intranet/health")
        for value in ["ftp://example.org", "https://user:pw@example.org", "https://example.org:99999", "a b"]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                common.monitor_url(value)

    def test_install_and_updates_run_on_current_vm(self):
        for mode, uid, flags in [("1", 0, []), ("2", 1000, []), ("1", 0, ["--local"])]:
            with self.subTest(mode=mode, uid=uid, flags=flags), patch("sys.argv", ["deploy.py", *flags]), \
                    patch("sys.platform", "linux"), patch.object(deploy.os, "geteuid", create=True, return_value=uid), \
                    patch("builtins.input", side_effect=[mode, ""]) as answers, \
                    patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0)) as run, \
                    redirect_stdout(io.StringIO()) as displayed:
                self.assertEqual(deploy.main(), 0)
                self.assertIn("setup on this VM:", displayed.getvalue())
                self.assertEqual(answers.call_count, 2)
                prefix = ["sudo"] if uid else []
                run.assert_called_once_with([*prefix, sys.executable, "-B", str(ROOT / "vm.py"),
                                             mode, "--domain", "", "--ipv4", ""])

    def test_bad_menu_domain_and_ip_are_retried(self):
        answers = ["9", "2", "invalid/host", "STATUS.example.org", "bad address", "203.0.113.10"]
        with patch("sys.argv", ["deploy.py"]), patch("sys.platform", "linux"), \
                patch.object(deploy.os, "geteuid", create=True, return_value=0), \
                patch("builtins.input", side_effect=answers), \
                patch("subprocess.run", return_value=subprocess.CompletedProcess([], 2)) as run:
            self.assertEqual(deploy.main(), 2)
            self.assertEqual(run.call_args.args[0][-5:], ["2", "--domain", "status.example.org", "--ipv4", "203.0.113.10"])

    def test_check_still_works_from_another_computer(self):
        with patch("sys.argv", ["deploy.py", "--check", "status.example.org", "203.0.113.10"]), \
                patch("sys.platform", "win32"), patch("subprocess.run") as run, \
                patch.object(deploy, "verify_public", return_value=True) as check:
            self.assertEqual(deploy.main(), 0)
            check.assert_called_once_with("status.example.org", "203.0.113.10")
            run.assert_not_called()

    def test_skipped_website_and_email_ask_no_followups(self):
        with patch("builtins.input", side_effect=["", ""]) as answers, patch.object(vm, "getpass") as secret:
            self.assertIsNone(vm.monitor_inputs())
            self.assertIsNone(vm.smtp_inputs())
            self.assertEqual(answers.call_count, 2)
            secret.assert_not_called()

    def test_simple_smtp_defaults(self):
        answers = ["smtp.example.org", "", "not a number", "", "team@example.org", "team@example.org",
                   "one@example.org, two@example.org", "", ""]
        with patch("builtins.input", side_effect=answers), patch.object(vm, "getpass", return_value="test-only"):
            profile = vm.smtp_inputs()
        self.assertEqual(profile["smtpPort"], 587)
        self.assertFalse(profile["smtpSecure"])
        self.assertEqual(profile["smtpTo"], "one@example.org, two@example.org")
        self.assertTrue(profile["test"] and profile["isDefault"] and profile["applyExisting"])
        self.assertFalse(profile["replace"])

    def test_advanced_mail_settings_are_still_available(self):
        answers = ["mail.example.org", "On-call", "465", "", "team@example.org", "ops@example.org",
                   "yes", "", "cc@example.org", "", "no", "no", "yes", "no"]
        with patch("builtins.input", side_effect=answers), patch.object(vm, "getpass") as secret:
            profile = vm.smtp_inputs()
            secret.assert_not_called()
        self.assertTrue(profile["smtpSecure"] and profile["replace"])
        self.assertEqual(profile["smtpCC"], "cc@example.org")
        self.assertFalse(profile["test"] or profile["isDefault"] or profile["applyExisting"])


class Publication(unittest.TestCase):
    site = "status.example.org"
    ip = "192.0.2.1"

    def test_stale_dns_probes_only_the_intended_vm_and_never_reports_success(self):
        with patch("socket.getaddrinfo", return_value=[(None, None, None, None, ("192.0.2.9", 443))]), \
                patch("socket.create_connection") as conn, patch.object(common, "verify_https", return_value=True) as https:
            self.assertFalse(common.verify_public(self.site, self.ip))
            conn.assert_called_once_with((self.ip, 80), timeout=6)
            https.assert_called_once_with(self.site, self.ip)

    def test_closed_http_port_does_not_hide_a_working_https_dashboard(self):
        with patch("socket.getaddrinfo", return_value=[(None, None, None, None, (self.ip, 443))]), \
                patch("socket.create_connection", side_effect=TimeoutError("timed out")), \
                patch.object(common, "verify_https", return_value=True), redirect_stdout(io.StringIO()) as log:
            self.assertTrue(common.verify_public(self.site, self.ip))
            self.assertIn(f"{self.ip}:80 failed", log.getvalue())
            self.assertIn("Public dashboard verified", log.getvalue())

    def test_https_identifies_blocked_tcp_and_tls_errors(self):
        with patch("socket.create_connection", side_effect=TimeoutError("timed out")), redirect_stdout(io.StringIO()) as log:
            self.assertFalse(common.verify_https(self.site, self.ip))
            self.assertIn(f"TCP {self.ip}:443 failed", log.getvalue())
        with patch("socket.create_connection"), patch("ssl.create_default_context") as ctx, redirect_stdout(io.StringIO()) as log:
            ctx.return_value.wrap_socket.side_effect = common.ssl.SSLError("internal alert")
            self.assertFalse(common.verify_https(self.site, self.ip))
            self.assertIn(f"TLS for {self.site}", log.getvalue())

    def test_socket_endpoint_must_return_an_engine_io_session(self):
        with patch("socket.create_connection"), patch("ssl.create_default_context"), \
                patch("http.client.HTTPResponse") as response, redirect_stdout(io.StringIO()) as log:
            reply = response.return_value.__enter__.return_value
            reply.status = 200
            reply.read.side_effect = [b"<title>Uptime Kuma</title>", b"<html>other site</html>"]
            self.assertFalse(common.verify_https(self.site, self.ip))
            self.assertIn("Kuma realtime connection failed", log.getvalue())

    def test_vm_verifies_dns_and_local_https_independently_and_points_to_an_outside_check(self):
        for dns, tls, result in [(True, True, 0), (False, True, 2), (True, False, 2)]:
            with self.subTest(dns=dns, tls=tls), patch.object(dns_setup, "authority_ready", return_value=dns), \
                    patch.object(vm, "verify_https", return_value=tls) as https, patch("time.sleep"), \
                    redirect_stdout(io.StringIO()) as log:
                self.assertEqual(vm.check_publication(self.site, self.ip), result)
                https.assert_called_with(self.site, "127.0.0.1")
                self.assertIn(f"--check {self.site} {self.ip}", log.getvalue())
                self.assertNotIn("Public dashboard verified", log.getvalue())


class DNS(unittest.TestCase):
    def test_already_correct_and_split_dns_do_not_write(self):
        for second in ("192.0.2.1", "192.0.2.2"):
            rows = {"ns1": {("A", "192.0.2.1")}, "ns2": {("A", second)}}
            with patch.object(dns_setup, "authoritative", return_value=rows), \
                    patch.object(dns_setup, "yes", return_value=True), \
                    patch.object(dns_setup, "prompt", return_value="example.org"), \
                    patch.object(dns_setup, "write_record") as write:
                dns_setup.configure("status.example.org", "192.0.2.1")
                write.assert_not_called()

    def test_api_edit_uses_specific_old_ip_and_relative_name(self):
        with patch.object(dns_setup, "build_opener") as opener:
            opener.return_value.open.return_value.__enter__.return_value = io.BytesIO(b'{"status":"Success"}')
            dns_setup.write_record("status.example.org", "example.org", "192.0.2.1", "192.0.2.2", "123", "dummy")
            req = opener.return_value.open.call_args.args[0]
            self.assertTrue(req.full_url.endswith("/update-ipv4-record.json"))
            self.assertNotIn("dummy", req.full_url)
            self.assertIn(b"current-value=192.0.2.2", req.data)
            self.assertIn(b"host=status", req.data)

if __name__ == "__main__":
    unittest.main()
