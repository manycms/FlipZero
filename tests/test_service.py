import asyncio
import queue
import sys
import types
import unittest
from unittest.mock import patch

from cleaner.service import TelegramWorker, dialog_info, safe_error


class FakeDialog:
    def __init__(self, dialog_id, name, unread, kind="channel"):
        self.id = dialog_id
        self.name = name
        self.unread_count = unread
        self.entity = object()
        self.is_user = kind == "private"
        self.is_group = kind == "group"


class FakeClient:
    def __init__(self, dialogs, fail_at=None):
        self.dialogs = dialogs
        self.calls = []
        self.fail_at = fail_at

    async def is_user_authorized(self):
        return True

    async def get_dialogs(self, limit=None):
        return self.dialogs

    async def send_read_acknowledge(self, entity, max_id=None):
        self.calls.append((entity, max_id))
        if self.fail_at == entity:
            raise FakeFloodWait(60)
        for dialog in self.dialogs:
            if dialog.entity is entity:
                dialog.unread_count = 0  # Simulate Telegram's fresh server count.


class FakeFloodWait(Exception):
    def __init__(self, seconds):
        super().__init__(seconds)
        self.seconds = seconds


class ServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_explicit_dialogs_and_unread_are_processed(self):
        a = FakeDialog(-10001, "Selected", 71)
        b = FakeDialog(-10002, "Not selected", 9)
        c = FakeDialog(-10003, "Already read", 0)
        client = FakeClient([a, b, c])
        worker = TelegramWorker.__new__(TelegramWorker)
        worker.client = client
        worker.dialogs = {}
        worker.events = queue.Queue()
        telethon = types.ModuleType("telethon")
        telethon.__path__ = []
        errors = types.ModuleType("telethon.errors")
        errors.FloodWaitError = FakeFloodWait
        with patch.dict(sys.modules, {"telethon": telethon, "telethon.errors": errors}):
            with patch("cleaner.service.asyncio.sleep", return_value=None):
                result = await worker._op_mark_read(["-10001", "-10003", "-10004"])
        self.assertEqual(client.calls, [(a.entity, 0)])
        self.assertEqual(result["processed"], 1)
        self.assertEqual(result["messages"], 71)
        self.assertEqual(result["skipped"], 2)
        self.assertEqual(result["errors"], [])
        self.assertEqual(a.unread_count, 0)

    async def test_ack_accepted_but_server_still_has_unread_is_reported(self):
        a = FakeDialog(-10021, "Still unread", 7)
        client = FakeClient([a])
        async def ack_without_change(entity, max_id=None):
            client.calls.append((entity, max_id))
            return True
        client.send_read_acknowledge = ack_without_change
        worker = TelegramWorker.__new__(TelegramWorker)
        worker.client, worker.dialogs, worker.events = client, {}, queue.Queue()
        telethon = types.ModuleType("telethon")
        telethon.__path__ = []
        errors = types.ModuleType("telethon.errors")
        errors.FloodWaitError = FakeFloodWait
        with patch.dict(sys.modules, {"telethon": telethon, "telethon.errors": errors}):
            with patch("cleaner.service.asyncio.sleep", return_value=None):
                result = await worker._op_mark_read(["-10021"])
        self.assertEqual(result["processed"], 1)
        self.assertEqual(result["verified"], 0)
        self.assertEqual(result["remaining"][0]["unread"], 7)
        self.assertEqual(result["dialogs"][0]["unread"], 7)

    async def test_report_counts_distinguish_zero_missing_and_verified(self):
        a = FakeDialog(-10031, "Unread", 8)
        b = FakeDialog(-10032, "Already read", 0)
        client = FakeClient([a, b])
        worker = TelegramWorker.__new__(TelegramWorker)
        worker.client, worker.dialogs, worker.events = client, {}, queue.Queue()
        telethon = types.ModuleType("telethon")
        telethon.__path__ = []
        errors = types.ModuleType("telethon.errors")
        errors.FloodWaitError = FakeFloodWait
        with patch.dict(sys.modules, {"telethon": telethon, "telethon.errors": errors}):
            with patch("cleaner.service.asyncio.sleep", return_value=None):
                result = await worker._op_mark_read(["-10031", "-10032", "-10033"])
        self.assertEqual(result["requested"], 3)
        self.assertEqual(result["verified"], 1)
        self.assertEqual(result["already_read"], 1)
        self.assertEqual(result["missing"], 1)
        self.assertEqual(result["pending"], 0)
        self.assertEqual(result["remaining"], [])

    async def test_flood_wait_aborts_without_retry(self):
        a = FakeDialog(-10001, "First", 1)
        b = FakeDialog(-10002, "Second", 2)
        client = FakeClient([a, b], fail_at=a.entity)
        worker = TelegramWorker.__new__(TelegramWorker)
        worker.client = client
        worker.dialogs = {}
        worker.events = queue.Queue()
        telethon = types.ModuleType("telethon")
        telethon.__path__ = []
        errors = types.ModuleType("telethon.errors")
        errors.FloodWaitError = FakeFloodWait
        with patch.dict(sys.modules, {"telethon": telethon, "telethon.errors": errors}):
            result = await worker._op_mark_read(["-10001", "-10002"])
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(result["processed"], 0)
        self.assertIn("паузу 60", result["errors"][0])

    async def test_api_false_ack_does_not_count_success(self):
        a = FakeDialog(-10011, "Declined", 30)
        client = FakeClient([a])
        async def return_false(*args, **kwargs):
            return False
        client.send_read_acknowledge = return_false
        worker = TelegramWorker.__new__(TelegramWorker)
        worker.client, worker.dialogs, worker.events = client, {}, queue.Queue()
        telethon = types.ModuleType("telethon")
        telethon.__path__ = []
        errors = types.ModuleType("telethon.errors")
        errors.FloodWaitError = FakeFloodWait
        with patch.dict(sys.modules, {"telethon": telethon, "telethon.errors": errors}):
            with patch("cleaner.service.asyncio.sleep", return_value=None):
                result = await worker._op_mark_read(["-10011"])
        self.assertEqual(result["processed"], 0)
        self.assertEqual(a.unread_count, 30)
        self.assertEqual(len(result["errors"]), 1)

    async def test_flood_during_dialog_fetch_returns_cooldown(self):
        client = FakeClient([])
        async def flood(*args, **kwargs):
            raise FakeFloodWait(222)
        client.get_dialogs = flood
        worker = TelegramWorker.__new__(TelegramWorker)
        worker.client, worker.dialogs, worker.events = client, {}, queue.Queue()
        telethon = types.ModuleType("telethon")
        telethon.__path__ = []
        errors = types.ModuleType("telethon.errors")
        errors.FloodWaitError = FakeFloodWait
        with patch.dict(sys.modules, {"telethon": telethon, "telethon.errors": errors}):
            result = await worker._op_mark_read(["-10011"])
        self.assertEqual(result["flood_wait_seconds"], 222)
        self.assertEqual(result["processed"], 0)

    def test_dialog_type_and_safe_error(self):
        self.assertEqual(dialog_info(FakeDialog(123, "Person", 0, "private"))["kind"], "private")
        self.assertEqual(safe_error(ValueError("Некорректный ввод")), "Некорректный ввод")
        self.assertEqual(safe_error(Exception("private session secret")), "Exception. Проверьте соединение и настройки")


if __name__ == "__main__":
    unittest.main()
