import base64
import hashlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization
from cleaner.config import Settings, SettingsStore
from cleaner.update_client import (UpdateError, canonical_manifest, check_for_update, download_package,
                                   validate_manifest, verify_signed_manifest, version_tuple)
from updater_helper import inspect_archive, apply_release, InstallerError


class UpdateProtocolTests(unittest.TestCase):
    def setUp(self):
        self.key = Ed25519PrivateKey.generate()
        self.pub = base64.b64encode(self.key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()
        self.data = dict(schema=1, version="1.6.1", platform="win-x64",
                         url="https://manycms.ru/flipzero/releases/FlipZero-1.6.1-win-x64.zip",
                         sha256="1" * 64, size=123, notes=["Исправления интерфейса"])

    def signed(self, data=None):
        obj = dict(data if data is not None else self.data)
        obj["signature"] = base64.b64encode(self.key.sign(canonical_manifest(obj))).decode()
        return json.dumps(obj, ensure_ascii=False).encode()

    def test_valid_signed_manifest(self):
        signed = self.signed()
        self.assertEqual(verify_signed_manifest(signed, self.pub)["version"], "1.6.1")

    def test_manifest_modification_rejected(self):
        manifest = json.loads(self.signed())
        manifest["version"] = "9.9.9"
        with self.assertRaises(UpdateError):
            verify_signed_manifest(json.dumps(manifest).encode(), self.pub)

    def test_corrupt_signature_rejected(self):
        with self.assertRaises(UpdateError):
            verify_signed_manifest(self.signed(), base64.b64encode(bytes(32)).decode())

    def test_version_comparison(self):
        self.assertGreater(version_tuple("1.6.0"), version_tuple("1.5.11"))
        with self.assertRaises(UpdateError):
            version_tuple("1.6.0-preview")

    def test_reject_external_http_and_url_tricks(self):
        for u in ["http://manycms.ru/flipzero/releases/z.zip", "https://evil.com/flipzero/releases/z.zip",
                  "https://manycms.ru@evil.com/flipzero/releases/z.zip",
                  "https://manycms.ru/flipzero/releases/../z.zip",
                  "https://manycms.ru/flipzero/releases/z.zip?file=x"]:
            with self.subTest(u=u), self.assertRaises(UpdateError):
                validate_manifest(dict(self.data, url=u))

    def test_reject_unsupported_platform(self):
        with self.assertRaises(UpdateError):
            validate_manifest(dict(self.data, platform="linux"))

    def test_skip_old_version(self):
        import cleaner.update_client as mod
        original = mod.verify_signed_manifest
        with patch.object(mod, "verify_signed_manifest", side_effect=lambda raw: original(raw, self.pub)):
            self.assertIsNone(check_for_update("1.6.1", fetch=lambda *args: self.signed()))
            self.assertEqual(check_for_update("1.5.11", fetch=lambda *args: self.signed())["version"], "1.6.1")

    def test_download_verified_package(self):
        import io
        import cleaner.update_client as mod
        payload=b"ZIP-TEST-OK"*150
        manifest=dict(self.data, size=len(payload), sha256=hashlib.sha256(payload).hexdigest())
        class Response(io.BytesIO):
            def geturl(self): return manifest["url"]
            def __enter__(self): return self
            def __exit__(self, *args): self.close()
        with tempfile.TemporaryDirectory() as td, patch.object(mod.urllib.request, "urlopen", side_effect=lambda *a, **k: Response(payload)):
            file=download_package(manifest, Path(td))
            self.assertEqual(file.read_bytes(), payload)
            self.assertFalse(list(Path(td).glob('*.part')))

    def test_download_bad_checksum_cleans_temp(self):
        import io
        import cleaner.update_client as mod
        payload=b"bad-zip"*100
        manifest=dict(self.data, size=len(payload), sha256="f"*64)
        class Response(io.BytesIO):
            def geturl(self): return manifest["url"]
            def __enter__(self): return self
            def __exit__(self, *args): self.close()
        with tempfile.TemporaryDirectory() as td, patch.object(mod.urllib.request, "urlopen", side_effect=lambda *a, **k: Response(payload)):
            with self.assertRaises(UpdateError): download_package(manifest, Path(td))
            self.assertFalse(any(Path(td).iterdir()))

    def test_legacy_config_and_new_settings(self):
        with tempfile.TemporaryDirectory() as td:
            store = SettingsStore(Path(td) / "settings.json")
            s = Settings(show_bots=True, auto_enabled=True, check_updates_automatically=False,
                         skipped_update_version="1.6.1", selected={"112"})
            store.save(s)
            read = store.load()
            self.assertFalse(read.check_updates_automatically)
            self.assertEqual(read.skipped_update_version, "1.6.1")
            self.assertEqual(read.selected, {"112"})
            (Path(td)/"settings.json").write_text('{"selected":["112"]}', encoding="utf8")
            old = store.load()
            self.assertTrue(old.check_updates_automatically)
            self.assertEqual(old.selected, {"112"})


class HelperTests(unittest.TestCase):
    def make_zip(self, directory, wrong=False):
        path = Path(directory) / "archive.zip"
        with zipfile.ZipFile(path,"w") as z:
            z.writestr("FlipZero.exe", b"MZ"+b"new"*10)
            z.writestr("../evil.exe" if wrong else "FlipZeroUpdater.exe", b"MZ"+b"helper"*10)
        return path, hashlib.sha256(path.read_bytes()).hexdigest()

    def test_reject_bad_hash(self):
        with tempfile.TemporaryDirectory() as td:
            path, digest = self.make_zip(td)
            with self.assertRaises(InstallerError):
                inspect_archive(path, "0"*64)

    def test_reject_path_traversal(self):
        with tempfile.TemporaryDirectory() as td:
            path, digest = self.make_zip(td, wrong=True)
            with self.assertRaises(InstallerError):
                inspect_archive(path, digest)

    def test_install_and_backup(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root/"FlipZero.exe").write_bytes(b"MZold")
            (root/"FlipZeroUpdater.exe").write_bytes(b"MZoldhelper")
            package, sha = self.make_zip(td)
            apply_release(package, sha, root/"FlipZero.exe")
            self.assertTrue((root/"FlipZero.exe").read_bytes().startswith(b"MZnew"))
            self.assertEqual((root/"FlipZero.exe.previous").read_bytes(), b"MZold")
            self.assertTrue((root/"FlipZeroUpdater.exe").read_bytes().startswith(b"MZhelper"))


if __name__ == "__main__": unittest.main()
