"""FlipZero 1.5.0 - retention and system tray safety checks."""
from __future__ import annotations
import json
import queue
import tempfile
import tkinter as tk
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from cleaner.config import Settings, SettingsStore
from cleaner.history import HistoryStore, valid_retention
from cleaner.ui import CleanerUI, PALETTES
from cleaner.tray import TrayController


class JournalRetentionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "history.jsonl"
        self.history = HistoryStore(self.path)
        self.now = datetime(2026, 11, 19, 12, 0, 0)

    def tearDown(self):
        self.tmp.cleanup()

    def populate(self):
        ages = [2, 29, 31, 88, 91, 364, 366]
        rows = [dict(time=(self.now-timedelta(days=i)).isoformat(), message=f"event_age_{i}", mode="info") for i in ages]
        rows += [dict(time="2026-11-18T11:20:01+03:00",message="aware",mode="info")]
        rows += [dict(time="not a date",message="unknown age",mode="info")]
        self.path.write_text("".join(json.dumps(row,ensure_ascii=False)+"\n" for row in rows),encoding="utf-8")

    def test_30_days_deletes_only_expired_and_preserves_legacy_unknown(self):
        self.populate()
        self.assertEqual(self.history.cleanup(30, now=self.now), 5)
        remaining = [row['message'] for row in self.history.read_all()]
        self.assertEqual(remaining, ["event_age_2","event_age_29","aware","unknown age"])

    def test_90_and_365_days_have_correct_cutoffs(self):
        self.populate()
        self.assertEqual(self.history.cleanup(90, now=self.now), 3)
        self.populate()
        self.assertEqual(self.history.cleanup(365, now=self.now), 1)

    def test_never_keeps_everything(self):
        self.populate()
        before = self.path.read_bytes()
        self.assertEqual(self.history.cleanup(None, now=self.now), 0)
        self.assertEqual(before,self.path.read_bytes())

    def test_all_lines_exportable_not_just_last_350(self):
        for i in range(390):
            self.history.append(f"log-{i}")
        self.assertEqual(len(self.history.read()), 350)
        self.assertEqual(len(self.history.read_all()), 390)
        self.assertEqual(self.history.read_all()[0]['message'],'log-0')

    def test_invalid_settings_fail_safe_and_retain_choices(self):
        s = Settings(log_retention_days=777, minimize_to_tray=True, close_to_tray=True)
        s.normalize()
        self.assertEqual(s.log_retention_days, 90)
        with tempfile.TemporaryDirectory() as tmp:
            store = SettingsStore(Path(tmp)/'settings.json')
            s.log_retention_days = None
            store.save(s)
            restored = store.load()
            self.assertIsNone(restored.log_retention_days)
            self.assertTrue(restored.minimize_to_tray)
            self.assertTrue(restored.close_to_tray)
            self.assertEqual(SettingsStore(Path(tmp)/'missing.json').load().log_retention_days,90)
        self.assertEqual(valid_retention(0),90)
        self.assertEqual(valid_retention(None),None)


class TraySafetyTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.ui = CleanerUI.__new__(CleanerUI)
        self.ui.root = self.root
        self.ui.p = PALETTES['light']
        self.ui.settings = Settings()
        self.ui.authorized = True
        self.ui._closed = False
        self.ui._tray_hidden = False
        self.ui._tray_ready = False
        self.ui.busy = ''
        self.ui.page = 'dashboard'
        self.ui.status_var = tk.StringVar()
        self.ui.tray_events = queue.Queue()
        self.ui.tray = SimpleNamespace(start=lambda *args: True, stop=lambda: None)
        self.ui._manual_mark = lambda: setattr(self.ui, 'mark_called', True)
        self.ui._toggle_auto = lambda: setattr(self.ui, 'auto_toggled', True)
        self.ui._show_page = lambda p: setattr(self.ui, 'page', p)
        self.ui._close_qr_dialog = lambda: None
        self.ui.worker = SimpleNamespace(cancel_qr=lambda: None, shutdown=lambda: None)

    def tearDown(self):
        try:
            if self.root.winfo_exists():
                self.root.destroy()
        except tk.TclError:
            pass

    def test_hide_restores_without_stopping_worker(self):
        self.ui._hide_to_tray()
        self.assertTrue(self.ui._tray_hidden)
        self.assertEqual(self.root.state(),'withdrawn')
        self.ui.tray_events.put(('tray_open',None))
        self.ui._poll_tray_events()
        self.assertFalse(self.ui._tray_hidden)
        self.assertEqual(self.root.state(),'normal')

    def test_mark_from_tray_opens_ui_and_uses_existing_confirmation(self):
        self.ui._hide_to_tray()
        self.ui.tray_events.put(('tray_mark',None))
        self.ui._poll_tray_events()
        self.assertTrue(self.ui.mark_called)
        self.assertEqual(self.ui.page,'chats')

    def test_close_button_always_hides_and_explicit_exit_quits(self):
        self.ui.settings.close_to_tray = False  # old saved opt-out must not override new rule
        self.ui._on_close()
        self.assertEqual(self.root.state(), 'withdrawn')
        self.assertFalse(self.ui._closed)
        self.ui._quit_application()
        self.assertTrue(self.ui._closed)

    def test_tray_icon_error_restores_window(self):
        self.ui._hide_to_tray()
        self.ui.tray_events.put(('tray_error','not available'))
        self.ui._poll_tray_events()
        self.assertEqual(self.root.state(),'normal')
        self.assertFalse(self.ui._tray_hidden)


if __name__ == '__main__':
    unittest.main()
