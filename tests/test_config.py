import json
import tempfile
import unittest
from pathlib import Path

from cleaner.config import Settings, SettingsStore, INTERVALS


class SettingsTests(unittest.TestCase):
    def test_default_is_manual_and_nobody_selected(self):
        s = Settings()
        self.assertFalse(s.auto_enabled)
        self.assertEqual(s.selected, set())
        self.assertFalse(s.show_private)

    def test_protected_cannot_be_selected(self):
        s = Settings(selected={"-1001", "-1002"})
        s.toggle_protected("-1001")
        self.assertEqual(s.selected, {"-1002"})
        self.assertFalse(s.toggle_selected("-1001"))
        self.assertEqual(s.allowed_ids([
            {"id": "-1001", "kind": "channel"},
            {"id": "-1002", "kind": "group"}]), ["-1002"])

    def test_private_hidden_by_default(self):
        s = Settings(selected={"123", "-1001"})
        dialogs = [{"id": "123", "kind": "private"}, {"id": "-1001", "kind": "channel"}]
        self.assertEqual(s.allowed_ids(dialogs), ["-1001"])
        s.show_private = True
        self.assertEqual(s.allowed_ids(dialogs), ["123", "-1001"])

    def test_normalize_removes_invalid_and_protected(self):
        s = Settings(selected={"-1001", "bad", "123"}, protected={"123"},
                     interval_minutes=999)
        s.normalize()
        self.assertEqual(s.selected, {"-1001"})
        self.assertEqual(s.interval_minutes, 60)

    def test_roundtrip_persists_safe_options(self):
        with tempfile.TemporaryDirectory() as d:
            store = SettingsStore(Path(d) / "settings.json")
            original = Settings(selected={"-1003"}, protected={"-1004"},
                                auto_enabled=True, interval_minutes=15)
            store.save(original)
            self.assertEqual(store.load(), original)
            self.assertEqual(set(json.loads(store.path.read_text())["selected"]), {"-1003"})

    def test_invalid_json_fails_closed(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "settings.json"
            path.write_text('{"auto_enabled":true, broken', encoding="utf-8")
            self.assertEqual(SettingsStore(path).load(), Settings())

    def test_bad_interval_fails_closed(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "settings.json"
            path.write_text('{"auto_enabled":true, "interval_minutes":"nonsense"}', encoding="utf-8")
            self.assertFalse(SettingsStore(path).load().auto_enabled)

    def test_all_intervals_positive(self):
        self.assertTrue(all(x > 0 for x in INTERVALS))


if __name__ == "__main__":
    unittest.main()
