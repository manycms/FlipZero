"""1.5.11: Telegram bots are distinct from personal chats; native switch rows."""
from __future__ import annotations

import json
import os
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from cleaner.chat_list import filtered_dialogs
from cleaner.config import Settings, SettingsStore
from cleaner.service import dialog_info
from cleaner.toggle import SettingSwitch
from cleaner.ui import CleanerUI, PALETTES


def entry(ident, name, kind, unread=0):
    return dict(id=str(ident), name=name, kind=kind, unread=unread)


class BotCategoryTests(unittest.TestCase):
    def test_classification_uses_telegram_bot_flag_not_name(self):
        d = SimpleNamespace(is_user=True, is_group=False,
                            entity=SimpleNamespace(bot=True, forum=False),
                            id=1, name='Assistant', unread_count=3, dialog=None)
        self.assertEqual(dialog_info(d)['kind'], 'bot')
        d.entity.bot = False
        d.name = 'NotifyBot'
        self.assertEqual(dialog_info(d)['kind'], 'private')  # name doesn't decide type

    def test_false_missing_or_none_flag_is_personal(self):
        for entity in (None, SimpleNamespace(), SimpleNamespace(bot=False)):
            d = SimpleNamespace(is_user=True, is_group=False, entity=entity, id=4,
                                name='Contact', unread_count=0, dialog=None)
            self.assertEqual(dialog_info(d)['kind'], 'private')

    def test_channel_and_group_unchanged(self):
        for is_group, expected in ((False, 'channel'), (True, 'group')):
            d = SimpleNamespace(is_user=False, is_group=is_group,
                                entity=SimpleNamespace(forum=False), id=-4,
                                name='X', unread_count=0, dialog=None)
            self.assertEqual(dialog_info(d)['kind'], expected)

    def test_separate_visibility_and_processing(self):
        rows = [entry(1, 'News Bot', 'bot', 7), entry(2, 'A person', 'private', 3),
                entry(3, 'Channel', 'channel', 1)]
        settings = Settings(selected={'1', '2', '3'}, show_private=True, show_bots=False)
        self.assertEqual(settings.allowed_ids(rows), ['2', '3'])
        self.assertNotIn('1', [x['id'] for x in filtered_dialogs(rows, settings, '', 'all')])
        settings.show_bots = True
        settings.show_private = False
        self.assertEqual(settings.allowed_ids(rows), ['1', '3'])
        self.assertEqual([x['id'] for x in filtered_dialogs(rows, settings, '', 'bot')], ['1'])
        self.assertEqual(filtered_dialogs(rows, settings, '', 'private'), [])

    def test_bot_protection_and_hidden_keep_their_guarantees(self):
        rows = [entry(1, 'Bot', 'bot', 5)]
        settings = Settings(selected={'1'}, protected={'1'}, show_bots=True)
        settings.normalize()
        self.assertEqual(settings.allowed_ids(rows), [])
        self.assertFalse(settings.toggle_selected('1'))
        settings.toggle_protected('1')
        self.assertTrue(settings.toggle_selected('1'))
        self.assertEqual(settings.allowed_ids(rows), ['1'])
        settings.toggle_hidden('1')
        self.assertEqual(settings.allowed_ids(rows), [])
        self.assertEqual([r['id'] for r in filtered_dialogs(rows, settings, '', 'hidden')], ['1'])

    def test_legacy_show_private_true_migrates_bots_to_visible(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'settings.json'
            path.write_text(json.dumps({'show_private': True, 'selected': ['45']}), encoding='utf-8')
            s = SettingsStore(path).load()
            self.assertTrue(s.show_private)
            self.assertTrue(s.show_bots)
            self.assertEqual(s.allowed_ids([entry(45, 'Bot', 'bot')]), ['45'])

    def test_legacy_private_hidden_keeps_bots_hidden(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'settings.json'
            path.write_text(json.dumps({'show_private': False, 'selected': ['45']}), encoding='utf-8')
            s = SettingsStore(path).load()
            self.assertFalse(s.show_bots)
            self.assertEqual(s.allowed_ids([entry(45, 'Bot', 'bot')]), [])

    def test_explicit_bot_visibility_independent_and_roundtrips(self):
        with tempfile.TemporaryDirectory() as d:
            store = SettingsStore(Path(d) / 'settings.json')
            s = Settings(show_bots=True, show_private=False, selected={'1'})
            store.save(s)
            loaded = store.load()
            self.assertEqual(loaded, s)
            loaded.show_private = True
            loaded.show_bots = False
            store.save(loaded)
            self.assertFalse(store.load().show_bots)
            self.assertTrue(store.load().show_private)

    def test_malformed_bot_flag_fails_closed(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'settings.json'
            path.write_text(json.dumps({'show_bots': 'true', 'show_private': False}), encoding='utf-8')
            self.assertFalse(SettingsStore(path).load().show_bots)


class SwitchInteractionTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.root.geometry('540x200')

    def tearDown(self):
        self.root.destroy()

    def test_switch_uses_saved_state_and_allows_keyboard(self):
        state = {'value': False}
        switch = None
        def on_toggle():
            state['value'] = not state['value']
            switch.set_state(state['value'])
        switch = SettingSwitch(self.root, PALETTES['light'], 'Боты', 'Показать ботов', on_toggle)
        switch.pack(fill='x')
        self.root.update()
        self.assertFalse(switch.checked)
        switch._activate()
        self.assertTrue(switch.checked)
        self.assertEqual(state['value'], True)
        switch.set_state(False, enabled=False)
        switch._activate()
        self.assertTrue(state['value'])  # disabled cannot change it

    def test_deny_cancel_keeps_current_visual_state(self):
        calls = []
        switch = SettingSwitch(self.root, PALETTES['dark'], 'Личное', 'Осторожно',
                               lambda: calls.append('asked'), checked=False)
        switch.pack(fill='x')
        self.root.update()
        switch._activate()
        self.assertEqual(calls, ['asked'])
        self.assertFalse(switch.checked)  # e.g. confirmation declined

    def test_real_settings_screen_has_switches(self):
        app = CleanerUI.__new__(CleanerUI)
        app.root = self.root
        app.p = PALETTES['light']
        app.settings = Settings(show_bots=True, show_private=False)
        app.page = 'settings'
        app.pages = {}
        app.body = tk.Frame(self.root, bg=app.p['bg'])
        app.body.pack(fill='both', expand=True)
        with patch('cleaner.ui.startup_enabled', return_value=False):
            app._build_settings()
            self.root.update()
            self.assertTrue(app.bots_switch.checked)
            self.assertFalse(app.private_switch.checked)
            self.assertTrue(app.minimize_tray_switch.winfo_exists())
            self.assertEqual(app.startup_switch._enabled, os.name == 'nt')
            self.assertFalse(app.startup_switch.checked)  # mocked registry setting

if __name__ == '__main__':
    unittest.main()
