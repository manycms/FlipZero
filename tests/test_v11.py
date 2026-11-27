import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cleaner.config import Settings, SettingsStore, migrate_legacy
from cleaner.history import HistoryStore


class Version11Tests(unittest.TestCase):
    def test_theme_language_defaults_and_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            store = SettingsStore(Path(d) / "settings.json")
            self.assertEqual(store.load().theme, "light")
            self.assertEqual(store.load().language, "ru")
            s = Settings(theme="dark", language="en", auto_enabled=True,
                         selected={"-12345"}, interval_minutes=30)
            store.save(s)
            self.assertEqual(store.load(), s)
            self.assertEqual(json.loads(store.path.read_text())["version"], 2)

    def test_invalid_appearance_settings_fall_back_to_safe_values(self):
        s = Settings(theme="hacked", language="bad", interval_minutes=999)
        s.normalize()
        self.assertEqual((s.theme, s.language, s.interval_minutes), ("light", "ru", 60))

    def test_migrate_preserves_original_and_never_overwrites_new_auth(self):
        with tempfile.TemporaryDirectory() as d:
            legacy = Path(d) / "TelegramCleaner"
            legacy.mkdir()
            (legacy / "settings.json").write_text('{"selected":["-55"],"auto_enabled":false}', encoding="utf-8")
            (legacy / "auth.dpapi").write_bytes(b"encrypted-original")
            with patch.dict(os.environ, {"LOCALAPPDATA": d}):
                self.assertEqual(set(migrate_legacy()), {"settings.json", "auth.dpapi"})
                new = Path(d) / "FlipZero"
                self.assertEqual((new / "auth.dpapi").read_bytes(), b"encrypted-original")
                self.assertEqual(SettingsStore().load().selected, {"-55"})
                (new / "auth.dpapi").write_bytes(b"updated-new-version")
                self.assertEqual(migrate_legacy(), [])
                self.assertEqual((new / "auth.dpapi").read_bytes(), b"updated-new-version")
                self.assertEqual((legacy / "auth.dpapi").read_bytes(), b"encrypted-original")

    def test_history_persists_and_can_be_cleared(self):
        with tempfile.TemporaryDirectory() as d:
            h = HistoryStore(Path(d) / "history.jsonl")
            h.append("Handled 20 chats", mode="manual")
            h.append("Automated 9 chats", mode="auto")
            self.assertEqual(len(h.read()), 2)
            self.assertEqual(h.read()[1]["mode"], "auto")
            h.clear()
            self.assertEqual(h.read(), [])

    def test_history_discards_corrupted_lines(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "history.jsonl"
            p.write_text('not-json\n{"message":"OK","time":"2026-01-01"}\n',encoding="utf-8")
            self.assertEqual(len(HistoryStore(p).read()), 1)

    def test_history_keeps_full_history_without_old_350_limit(self):
        with tempfile.TemporaryDirectory() as d:
            h = HistoryStore(Path(d) / "history.jsonl")
            for i in range(355):
                h.append(f"event_{i}")
            self.assertEqual(len(h.read(limit=500)), 355)
            self.assertEqual(h.read(limit=500)[0]["message"], "event_0")
            self.assertEqual([x["message"] for x in h.read(limit=2)], ["event_353", "event_354"])
