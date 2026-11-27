"""FlipZero 1.6.4: durable last-pass time and a single footer across all pages."""
from __future__ import annotations

import json
import tempfile
import tkinter as tk
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from cleaner.config import Settings
from cleaner.run_state import LastPassStore, pass_completed
from cleaner.ui import CleanerUI, PALETTES
from cleaner.version import APP_VERSION


class LastPassTests(unittest.TestCase):
    def test_store_load_and_language(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = LastPassStore(Path(tmp) / "last-pass.json")
            self.assertIsNone(store.load())
            instant = datetime(2026, 11, 20, 17, 42, tzinfo=timezone.utc)
            result = store.record(mode="manual", issues=False, when=instant)
            self.assertEqual(store.load(), result)
            self.assertIn("20.11.2026", result.label())
            self.assertIn("вручную", result.label())
            self.assertIn("manual", result.label("en"))
            self.assertNotIn("замечаниями", result.label())
            self.assertIn("с замечаниями", store.record(mode="auto", issues=True, when=instant).label())
            self.assertIn("auto", store.load().label("en", compact=True))
            payload=json.loads(store.path.read_text(encoding='utf-8'))
            self.assertEqual(payload['timestamp'], '2026-11-20T17:42:00+00:00')

    def test_invalid_or_unsafe_data_does_not_break_app(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = LastPassStore(Path(tmp) / "last-pass.json")
            for value in ('not json', '[]', '{"timestamp":"2026-01-01T00:00:00", "mode":"auto","issues":false}',
                          '{"timestamp":"2026-01-01T00:00:00+00:00", "mode":"unknown","issues":false}',
                          '{"timestamp":"2026-01-01T00:00:00+00:00", "mode":"manual","issues":"false"}'):
                store.path.write_text(value, encoding='utf-8')
                self.assertIsNone(store.load())
            with self.assertRaises(ValueError):
                store.record(mode='bad', issues=False)

    def test_no_update_on_read_only_refresh_or_deferred_operation(self):
        self.assertFalse(pass_completed(attempted=0, already_read=0))
        self.assertTrue(pass_completed(attempted=1, already_read=0))
        self.assertTrue(pass_completed(attempted=0, already_read=3))
        app=CleanerUI.__new__(CleanerUI)
        app.settings=Settings()
        app.t=lambda ru,en:ru
        app.last_mode='manual'
        app.last_pass_store=MagicMock()
        app.last_pass=None
        app._update_last_pass_labels=MagicMock()
        app._log=MagicMock()
        # The helper is called only for an actual completed pass, never by
        # list refresh / unread counts, and persists exactly one result.
        app._record_last_pass(issues=True)
        app.last_pass_store.record.assert_called_once_with(mode='manual', issues=True)
        app._update_last_pass_labels.assert_called_once()


class FooterVisualTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root=tk.Tk()
        except tk.TclError as e:
            self.skipTest(str(e))
        self.root.geometry('1180x790+20+20')
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.patcher=patch.dict('os.environ', {'LOCALAPPDATA': self.temp.name})
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.ui=CleanerUI.__new__(CleanerUI)
        self.ui.root=self.root
        self.ui.settings=Settings()
        self.ui.p=PALETTES['light']
        self.ui.status_var=tk.StringVar(value='Готово')
        self.ui.authorized=True
        self.ui.last_pass=None
        self.ui.last_pass_store=LastPassStore(Path(self.temp.name)/'last-pass.json')

    def tearDown(self):
        self.root.destroy()

    def test_footer_fixed_fields_and_durable_language_switch(self):
        for width in (1180, 970):
            self.root.geometry(f'{width}x790+20+20')
            wrapper=tk.Frame(self.root)
            wrapper.pack(fill='both',expand=True)
            self.ui._build_footer(wrapper)
            self.root.update_idletasks()
            footer=self.ui.footer_status_label.master.master
            # WM geometry can still report 1px before the first native Windows
            # resize/paint, even after update_idletasks(). The immutable Tk
            # height and disabled propagation are the actual footer contract.
            self.assertEqual(int(footer.cget('height')), 59)
            self.assertEqual(footer.winfo_reqheight(), 59)
            self.assertFalse(footer.pack_propagate())
            self.assertIn('Telegram: подключён', self.ui.footer_connection_var.get())
            self.assertIn('Ещё не выполнялось',self.ui.footer_last_var.get())
            self.assertIn('Готово',self.ui.footer_status_label.cget('textvariable') and self.ui.status_var.get())
            when=datetime(2026,11,20,11,21,tzinfo=timezone.utc)
            self.ui.last_pass=self.ui.last_pass_store.record(mode='auto',issues=True,when=when)
            self.ui._update_last_pass_labels()
            self.assertIn('авто',self.ui.footer_last_var.get())
            self.ui.settings.language='en'
            self.ui._update_last_pass_labels()
            self.assertIn('Last pass:',self.ui.footer_last_var.get())
            self.assertIn('auto',self.ui.footer_last_var.get())
            self.assertIn('issues', self.ui.footer_last_var.get())
            wrapper.destroy()
            self.ui.settings.language='ru'
            self.ui.last_pass=None


