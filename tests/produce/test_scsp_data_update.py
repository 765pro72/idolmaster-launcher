"""Synthetic December-template import and restore. No executables are launched."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import scsp_data_update as update


class TemplateUpdate(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        folder = Path(temp.name).resolve()
        self.root = folder / "installation"
        self.backup = folder / "backup"
        self.archive = folder / "template.zip"
        self.spec = {"client_version": "2.18.0", "client_update_mode": "current-installed-client",
                     "immutable": {"启动本地服.exe": "old"}}
        self.before = {update.PACKAGE + update.ITEMS: b"default",
                       update.PACKAGE + update.SPEC: json.dumps(self.spec).encode(),
                       update.UPGRADE: b'{"format":1,"files":[]}'}
        self.bridge = self.root / update.PACKAGE / "SCSPBridge.exe"
        for key, value in self.before.items():
            target = self.root / key
            target.parent.mkdir(exist_ok=True, parents=True)
            target.write_bytes(value)
        self.bridge.write_bytes(b"fixture-bridge")
        (self.root / "tools/scsp_bridge.py").touch()
        with zipfile.ZipFile(self.archive, "w") as archive:
            for i in range(277):
                name = "data/shared_" + str(i)
                (self.root / update.PACKAGE / name).write_bytes(b"matched")
                archive.writestr("source/" + name, b"matched")
            archive.writestr("source/" + update.ITEMS, b"new-template")
            archive.writestr("source/" + update.PREVIOUS, b"default")
            archive.writestr("source/" + update.SPEC,
                             json.dumps(dict(self.spec, client_version="2.21.0",
                                             immutable={"启动本地服.exe": "standalone"})))
            archive.writestr("source/启动本地服.exe", b"standalone-not-for-install")
        pin = patch.object(update, "ZIP_DIGEST", update.checksum(self.archive))
        pin.start()
        self.addCleanup(pin.stop)

    def state(self):
        return {k: (self.root / k).read_bytes() for k in self.before}

    def run_update(self, apply=True):
        return update.commit(self.root, self.backup, update.plan(self.root, self.archive), apply)

    @staticmethod
    def fail_second_write():
        original = update.put
        attempts = []
        def fail(target, expected, data):
            attempts.append(target)
            if len(attempts) == 2:
                raise IOError("simulated disk error")
            original(target, expected, data)
        return patch.object(update, "put", fail)

    def test_idempotent_with_bridge_and_backup(self):
        self.assertEqual(set(self.run_update(False)), set(self.before))
        self.assertEqual(self.state(), self.before)
        self.assertFalse(self.backup.exists())
        self.assertEqual(set(self.run_update()), set(self.before))
        self.assertEqual(self.run_update(), [])
        self.assertEqual(self.bridge.read_bytes(), b"fixture-bridge")
        self.assertFalse((self.bridge.parent / "启动本地服.exe").exists())
        rule = json.loads((self.root / update.UPGRADE).read_bytes())["files"][0]
        self.assertEqual(rule["before_sha256"], update.digest(b"default"))
        self.assertEqual(rule["after_sha256"], update.digest(b"new-template"))
        self.assertEqual(len(update.restore(self.root, self.backup, True)), 3)
        self.assertEqual(update.restore(self.root, self.backup, True), [])
        self.assertEqual(self.state(), self.before)

    def test_custom_item_data_kept_on_import_and_restore(self):
        product = self.root / update.PACKAGE / update.ITEMS
        product.write_bytes(b"custom")
        with self.assertRaises(ValueError):
            self.run_update()
        self.assertEqual(product.read_bytes(), b"custom")
        product.write_bytes(b"default")
        self.run_update()
        product.write_bytes(b"new-custom")
        saved = self.state()
        with self.assertRaises(ValueError):
            update.restore(self.root, self.backup, True)
        self.assertEqual(self.state(), saved)

    def test_archive_drift_stops_before_mutation(self):
        with self.archive.open("ab") as f:
            f.write(b"change")
        with self.assertRaises(ValueError):
            self.run_update()
        self.assertEqual(self.state(), self.before)

    def test_interrupted_install_rolls_back(self):
        with self.fail_second_write(), self.assertRaises(IOError):
            self.run_update()
        self.assertEqual(self.state(), self.before)

    def test_interrupted_restore_is_reversible(self):
        self.run_update()
        installed = self.state()
        with self.fail_second_write(), self.assertRaises(IOError):
            update.restore(self.root, self.backup, True)
        self.assertEqual(self.state(), installed)
        update.restore(self.root, self.backup, True)
        self.assertEqual(self.state(), self.before)


if __name__ == "__main__":
    unittest.main()
