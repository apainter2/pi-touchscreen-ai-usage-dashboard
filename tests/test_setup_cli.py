import grp
import ipaddress
import os
import pwd
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from test_support import NOW

from ai_usage_dashboard import __version__, setup_cli, storage
from ai_usage_dashboard.config import load_config

SECRET = "sk-test-canary"
SCOPE = "scope-canary-id"
URL = "https://gateway.example.invalid/proxy"

LAN_HOST = ipaddress.ip_network("10.0.0.0/8")[5]


class SetupCase(unittest.TestCase):
    def setUp(self):
        # Tests may run as root on a host without the dashboard accounts.
        group = mock.patch.object(setup_cli, "CONFIG_GROUP", grp.getgrgid(os.getgid()).gr_name)
        report = mock.patch.object(setup_cli, "REPORT_GROUP", grp.getgrgid(os.getgid()).gr_name)
        report.start()
        self.addCleanup(report.stop)
        group.start()
        self.addCleanup(group.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        mask = os.umask(0o077)
        self.addCleanup(os.umask, mask)
        self.root = Path(folder.name)
        self.config = self.root / "dashboard.toml"
        self.key = self.root / "litellm.key"
        self.database = self.root / "usage.sqlite3"
        self.config.write_text(
            "# Top comment\n[storage]\n"
            f'database = "{self.database}"\n\n'
            '[server]\ndevice_label = "old"  # keep this # comment\nport = 9000\n\n'
            '[litellm]\nbase_url = ""   # empty disables\n'
        )
        storage.connect(self.database).close()
        self.output = []
        self.answers = []
        self.setup = setup_cli.Setup(
            str(self.config),
            str(self.key),
            pwd.getpwuid(os.getuid()).pw_name,
            ask=lambda _: self.answers.pop(0),
            ask_secret=lambda _: SECRET,
            say=self.output.append,
            chown=lambda *_: None,
            run=lambda argv: (0, "active"),
            transport=lambda url, headers, timeout, size: (
                (200, b'{"status": "healthy"}') if "readiness" in url else (401, b"")
            ),
            clock_ms=lambda: NOW,
        )

    def text(self):
        return "\n".join(self.output)

    def configure(self):
        self.setup.set_scope("key", SCOPE)
        self.setup.set_url(URL)
        self.setup.set_key()

    def test_status_starts_with_the_version(self):
        self.setup.status()
        self.assertEqual(self.output[0], f"version: {__version__}")
        self.assertIn("ai-usage-dashboard.service: active", self.output)

    def test_every_version_matches_the_project(self):
        root = Path(__file__).resolve().parents[1]
        project = tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"]
        companion = (root / "companion/ai_usage_companion/__init__.py").read_text()
        self.assertEqual(__version__, project)
        self.assertIn(f'__version__ = "{project}"', companion)

    def test_computers_need_a_key_that_can_be_replaced(self):
        collector = self.root / "collector.toml"
        original = '[claude]\nlisten_host = "127.0.0.1"\n# key_file = "x"\nplan = "pro"\n'
        collector.write_text(original)
        calls = []
        self.setup.run = lambda argv: calls.append(argv) or (0, "")
        self.setup.computers()
        key = (self.root / "report-key").read_text().strip()
        self.assertGreaterEqual(len(key), 40)
        self.assertIn(key, self.text())
        self.assertEqual((self.root / "report-key").stat().st_mode & 0o777, 0o640)
        settings = tomllib.loads(collector.read_text())["claude"]
        self.assertEqual(settings["listen_host"], "0.0.0.0")
        self.assertEqual(settings["key_file"], str(self.root / "report-key"))
        self.setup.computers()
        self.assertEqual((self.root / "report-key").read_text().strip(), key)
        self.setup.computers(new_key=True)
        self.assertNotEqual((self.root / "report-key").read_text().strip(), key)
        self.setup.run = lambda argv: (1, "")
        self.assertFalse(self.setup.guard(lambda: self.setup.computers(off=True)))
        self.assertTrue((self.root / "report-key").exists())
        self.setup.run = lambda argv: calls.append(argv) or (0, "")
        self.setup.computers(off=True)
        self.assertEqual(len(calls), 4)
        self.assertFalse((self.root / "report-key").exists())
        self.assertIn('listen_host = "127.0.0.1"', collector.read_text())

    def test_http_migration_and_renewal(self):
        (self.root / "collector.toml").write_text('[claude]\nlisten_host = "0.0.0.0"\n')
        key = self.root / "report-key"
        key.write_text("k" * 43)
        with self.assertRaises(setup_cli.SetupError):
            self.setup.computers(tls_name="bad,name")
        self.setup.computers(tls_name="dashboard.example.invalid")
        first = key.read_text()
        self.assertNotEqual(first.strip(), "k" * 43)
        issuer = self.root / "issuer.pem"
        saved = issuer.read_bytes()
        self.assertFalse((self.root / "issuer.key").exists())
        self.assertEqual((self.root / "server.key").stat().st_mode & 0o777, 0o640)
        self.setup.computers(new_key=True)
        self.assertEqual(saved, issuer.read_bytes())
        self.assertNotEqual(first, key.read_text())
        self.setup.computers(tls_name="192.0.2.10")
        self.assertNotEqual(saved, issuer.read_bytes())

    def test_edit_keeps_comments_and_unrelated_keys(self):
        self.setup.set_label("new # label")
        text = self.config.read_text()
        self.assertIn('device_label = "new # label"  # keep this # comment\n', text)
        self.assertIn("# Top comment", text)
        self.assertEqual(load_config(self.config).server.port, 9000)
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o640)

    def test_invalid_change_leaves_the_file_untouched(self):
        self.setup.set_scope("key", SCOPE)
        before = self.config.read_bytes()
        self.assertFalse(
            self.setup.guard(lambda: self.setup.set_url("http://gateway.example.invalid"))
        )
        self.assertEqual(self.config.read_bytes(), before)
        self.assertEqual(sorted(p.name for p in self.root.glob(".setup-*")), [])

    def test_lan_http_is_confirmed_and_withdrawn(self):
        self.configure()
        lan = f"http://{LAN_HOST}:4000"
        self.assertFalse(self.setup.guard(lambda: self.setup.set_url(lan)))
        self.answers = [lan, "n"]
        self.assertFalse(self.setup.guard(lambda: self.setup._choose("2")))
        self.assertEqual(load_config(self.config).litellm.base_url, URL)
        self.answers = [lan, "y", "n"]
        self.setup._choose("2")
        self.assertIn("not encrypted", self.text())
        self.assertTrue(load_config(self.config).litellm.allow_lan_http)
        self.setup.set_url(URL)
        self.assertFalse(load_config(self.config).litellm.allow_lan_http)

    def test_key_is_private_and_never_printed(self):
        self.configure()
        self.setup.test()
        self.setup.diagnostics()
        self.assertEqual(self.key.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.key.read_text(), SECRET + "\n")
        self.assertNotIn(SECRET, self.text())
        self.assertIn("readiness: online", self.text())
        self.assertIn("read access: key_rejected", self.text())

    def test_diagnostics_hide_scope_and_address(self):
        self.configure()
        self.output.clear()
        self.setup.diagnostics()
        for value in (SECRET, SCOPE, "gateway.example.invalid"):
            self.assertNotIn(value, self.text())

    def test_display_and_manual_values(self):
        self.setup.display({"dim_after_minutes": 10})
        self.assertIn("dim_after_minutes: 10", self.text())
        self.assertFalse(
            self.setup.guard(lambda: self.setup.display({"off_after_minutes": 5}))
        )
        self.output.clear()
        self.setup.display({}, reset=True)
        self.assertIn("dim_after_minutes: 30", self.text())
        self.setup.manual("set", "codex", "credits", "12")
        conn = storage.connect(self.database)
        self.addCleanup(conn.close)
        self.assertEqual(storage.get_manual_values(conn), [("codex", "credits", "12", NOW)])

    def test_documented_global_restart(self):
        for command in (["set-url", URL], ["set-scope", "user", "example"],
                        ["label", "kitchen-panel"], ["currency", "GBP"]):
            self.assertTrue(setup_cli._parser().parse_args(["--restart", *command]).restart)

    def test_menu_and_subcommand(self):
        self.answers = ["8", "menu-label", "n", "0"]
        self.assertEqual(self.setup.menu(), 0)
        self.assertEqual(load_config(self.config).server.device_label, "menu-label")
        said = []
        code = setup_cli.main(
            ["--config", str(self.config), "label", "cli-label"],
            say=said.append,
            chown=lambda *_: None,
        )
        self.assertEqual(code, 0)
        self.assertIn("systemctl restart", "\n".join(said))


if __name__ == "__main__":
    unittest.main()
