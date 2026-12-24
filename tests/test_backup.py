import importlib.util
import io
import ipaddress
import tomllib
import os
import test_support
from ai_usage_dashboard.setup_cli import Setup
import sqlite3
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_PATH = Path(__file__).resolve().parents[1] / "deploy" / "backup.py"
_SPEC = importlib.util.spec_from_file_location("backup", _PATH)
backup = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(backup)


class BackupTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "device"
        self.other = Path(folder.name) / "new-device"
        self.calls = []
        self.fill(self.root, "first")

    def fill(self, root, text):
        for name in backup.FILES.keys() - backup.TLS_FILES:
            path = backup._path(root, name)
            path.parent.mkdir(parents=True, exist_ok=True)
            if name.endswith(".sqlite3"):
                conn = sqlite3.connect(path)
                conn.execute("PRAGMA journal_mode = WAL")
                conn.execute("CREATE TABLE IF NOT EXISTS item (value TEXT)")
                conn.execute("INSERT INTO item VALUES (?)", (text,))
                conn.commit()
                self.addCleanup(conn.close)  # Keep the write-ahead log in place.
            elif name == "dashboard.toml":
                path.write_text(f'[server]\ndevice_label = "{text}"\n')
            else:
                path.write_text(f'value = "{text}"\n')

    def values(self, root):
        found = {}
        for name in backup.FILES.keys() - backup.TLS_FILES:
            path = backup._path(root, name)
            if name.endswith(".sqlite3"):
                conn = sqlite3.connect(path)
                found[name] = [row[0] for row in conn.execute("SELECT value FROM item")]
                conn.close()
            else:
                found[name] = path.read_text()
        return found

    def save(self):
        output = io.BytesIO()
        backup.save(self.root, output)
        return output.getvalue()

    def restore(self, root, data):
        return backup.restore(
            root,
            io.BytesIO(data),
            chown=lambda *_: None,
            systemctl=lambda *arguments: self.calls.append(arguments[0]),
        )

    def enable_tls(self):
        folder = backup._path(self.root, "collector.toml").parent
        setup = Setup(str(folder / "dashboard.toml"), chown=lambda *_: None)
        setup._issue_certificate("dashboard.example.invalid", os.getgid())
        (folder / "collector.toml").write_text(
            '[claude]\nlisten_host = "0.0.0.0"\nkey_file = "/etc/ai-usage-dashboard/report-key"\n'
        )
        (folder / "report-key").write_text("x" * 43)
        return folder

    def test_tls_roundtrip_and_permissions(self):
        folder = self.enable_tls()
        self.restore(self.other, self.save())
        for name in backup.TLS_FILES | {"report-key"}:
            dest = backup._path(self.other, name)
            self.assertEqual(dest.read_bytes(), (folder / name).read_bytes())
            self.assertEqual(dest.stat().st_mode & 0o777, backup.FILES[name][3])
        backup.check_telemetry(backup._path(self.other, "collector.toml").parent)

    def test_tls_failure_before_service_stop(self):
        folder = self.enable_tls()
        other = self.other
        other.mkdir()
        Setup(str(other / "dashboard.toml"), chown=lambda *_: None)._issue_certificate(
            "other.example.invalid", os.getgid()
        )
        for name in ("server.key", "issuer.pem", "server.pem", "report-key"):
            path = folder / name
            original = path.read_bytes()
            path.unlink()
            with self.assertRaises(backup.BackupError):
                self.save()
            if name != "report-key":
                path.write_bytes((other / name).read_bytes())
            output = io.BytesIO()
            backup.save(self.root, output, partial=True)
            with self.assertRaises(backup.BackupError):
                self.restore(other, output.getvalue())
            path.write_bytes(original)
        self.assertEqual(self.calls, [])

    def test_public_pem_cannot_contain_private_key(self):
        folder = self.enable_tls()
        with (folder / "server.pem").open("ab") as handle:
            handle.write((folder / "server.key").read_bytes())
        with self.assertRaises(backup.BackupError):
            self.save()

    def test_local_restore_removes_unrelated_secrets(self):
        for name in ("report-key", "litellm.key"):
            backup._path(self.root, name).unlink()
        self.fill(self.other, "old")
        self.restore(self.other, self.save())
        for name in ("report-key", "litellm.key"):
            self.assertFalse(backup._path(self.other, name).exists())

    def test_restore_requires_secure_gateway_before_stopping_services(self):
        path = backup._path(self.root, "dashboard.toml")
        host = ipaddress.ip_network("10.0.0.0/8")[5]
        path.write_text(f'[litellm]\nbase_url = "http://{host}"\n'
                        'allow_lan_http = true\nscope_id = "example"\n')
        archive = self.save()
        with self.assertRaisesRegex(backup.BackupError, "disable-gateway"):
            self.restore(self.other, archive)
        self.assertEqual(self.calls, [])
        self.assertFalse(self.other.exists())
        self.fill(self.other, "previous")
        backup.restore(self.other, io.BytesIO(archive), disable_gateway=True,
                       chown=lambda *_: None, systemctl=lambda *_: None)
        restored = tomllib.loads(backup._path(self.other, "dashboard.toml").read_text())
        self.assertEqual(restored["litellm"]["base_url"], "")
        self.assertFalse(restored["litellm"]["allow_lan_http"])
        self.assertFalse(backup._path(self.other, "litellm.key").exists())

    def test_https_and_loopback_gateway_restore(self):
        for url in ("https://gateway.example.invalid", "http://127.0.0.1:4000"):
            backup._path(self.root, "dashboard.toml").write_text(
                f'[litellm]\nbase_url = "{url}"\nscope_id = "example"\n')
            self.restore(self.other, self.save())
            self.assertTrue(backup._path(self.other, "litellm.key").exists())

    def test_restore_on_a_new_device(self):
        expected = self.values(self.root)
        self.assertIsNone(self.restore(self.other, self.save()))
        self.assertEqual(self.values(self.other), expected)
        self.assertEqual(self.calls, ["stop", "start"])
        for name, (*_, mode, _) in backup.FILES.items():
            if name in backup.TLS_FILES:
                continue
            self.assertEqual(backup._path(self.other, name).stat().st_mode & 0o777, mode)

    def test_replaced_data_can_be_restored_again(self):
        data = self.save()
        self.fill(self.root, "second")
        changed = self.values(self.root)
        self.assertEqual(changed["usage.sqlite3"], ["first", "second"])
        previous = self.restore(self.root, data)
        self.assertEqual(self.values(self.root)["usage.sqlite3"], ["first"])
        self.assertEqual(previous.stat().st_mode & 0o777, 0o600)
        self.restore(self.root, previous.read_bytes())
        self.assertEqual(self.values(self.root), changed)

    def test_bad_archives_change_nothing(self):
        def archive(entries):
            output = io.BytesIO()
            with tarfile.open(fileobj=output, mode="w:gz") as target:
                for name, body in entries:
                    entry = tarfile.TarInfo(name)
                    entry.size = len(body)
                    target.addfile(entry, io.BytesIO(body))
            return output.getvalue()

        good = self.save()
        before = self.values(self.root)
        for data in (
            b"",
            b"not an archive",
            good[: len(good) // 2],
            archive([("../dashboard.toml", b"")]),
            archive([("dashboard.toml", b"")]),
            archive([(name, b"broken") for name in backup.FILES]),
        ):
            with self.assertRaises(backup.BackupError):
                self.restore(self.root, data)
        self.assertEqual(self.values(self.root), before)
        self.assertEqual(self.calls, [])

    def test_history_is_kept_when_other_files_are_missing_or_damaged(self):
        data = self.save()
        self.fill(self.root, "second")
        backup._path(self.root, "collector.toml").unlink()
        state = backup._path(self.root, "state.sqlite3")
        for path in state.parent.glob("state.sqlite3*"):
            path.unlink()
        state.write_bytes(b"broken" * 1000)
        previous = self.restore(self.root, data)
        with tarfile.open(previous) as archive:
            self.assertIn("usage.sqlite3", archive.getnames())
            self.assertEqual(archive.extractfile("state.sqlite3").read(6), b"broken")
        self.assertEqual(self.values(self.root)["usage.sqlite3"], ["first"])

    def test_a_planted_link_is_not_followed(self):
        data = self.save()
        victim = self.root / "victim"
        victim.write_text("keep")
        for name in backup.FILES:
            path = backup._path(self.root, name)
            path.with_name(f".{name}.restore").symlink_to(victim)
        self.restore(self.root, data)
        self.assertEqual(victim.read_text(), "keep")

    def test_a_failed_write_changes_nothing(self):
        data = self.save()
        self.fill(self.root, "second")
        before = self.values(self.root)
        real, calls = backup._stage, []

        def stage(*arguments):
            calls.append(1)
            if len(calls) == 4:
                raise OSError("disk full")
            return real(*arguments)

        with mock.patch.object(backup, "_stage", stage):
            with self.assertRaisesRegex(backup.BackupError, "ai-usage-dashboard-"):
                self.restore(self.root, data)
        self.assertEqual(self.values(self.root), before)
        self.assertEqual(self.calls, ["stop", "start"])
        self.assertEqual(list(self.root.rglob(".*")), [])

    def test_a_missing_history_is_not_saved_silently(self):
        backup._path(self.root, "usage.sqlite3").unlink()
        with self.assertRaises(backup.BackupError):
            self.save()


if __name__ == "__main__":
    unittest.main()
