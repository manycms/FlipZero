"""Telethon lives exclusively in a dedicated asyncio thread, never in Tk's thread."""
from __future__ import annotations

import asyncio
from concurrent.futures import CancelledError as FutureCancelledError
import queue
import re
import threading
import time
from pathlib import Path
from .config import data_dir, atomic_write

from .security import SecretStore
from .smart_connect import (SmartConnector, ConnectionStore, SmartConnectionError,
                            ProxyConfigError, RECONNECT_COOLDOWN, disconnect_client, network_error,
                            ConnectionCleanupError, SessionInvalidatedError, session_invalidated)
from .dialog_filter import split_active_dialogs
from .forum_topics import is_forum, topic_summary, page_offset, overview


# Telethon's constructor timeout limits socket connection, not RPC response time.
# A half-open proxy can keep an RPC pending indefinitely; use explicit deadlines.
RPC_TIMEOUT = 20
DIALOGS_TOTAL_TIMEOUT = 120
BACKGROUND_COUNTS_TIMEOUT = 25
TRAY_HEALTH_TIMEOUT = 10
_AUTH_OPERATIONS = {"connect", "request_code", "qr_login", "sign_in_code", "sign_in_password"}
_ACTIVE_OPERATIONS = {"list_dialogs", "mark_read", "force_mark_one", "inspect_dialog", "leave_dialog", "refresh_unread_counts"}


async def _telegram_rpc(awaitable, timeout=None):
    async with asyncio.timeout(RPC_TIMEOUT if timeout is None else timeout):
        return await awaitable


class TelegramCooldownError(RuntimeError):
    def __init__(self, seconds: int):
        self.seconds = int(seconds)
        super().__init__(f"Telegram API cooldown: {seconds} seconds")


class TelegramAuthorizationRequired(RuntimeError):
    pass


class TelegramWorker:
    def __init__(self, events: queue.Queue, secrets: SecretStore):
        self.events = events
        self.secrets = secrets
        self.loop = asyncio.new_event_loop()
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self._run, name="TelegramWorker", daemon=True)
        self.client = None
        self.dialogs = {}
        self.excluded_reasons = {}
        self.phone = ""
        self.phone_code_hash = ""
        self.qr_task = None
        self._avatar_account_id = None
        self._cooldown_until = 0.0  # Shared minimum pause after Telegram FloodWait
        self._connection_lock = asyncio.Lock()
        self.smart_connect = SmartConnector(report=self._report_connection)
        self._connection_credentials = None
        self._discard_session_pending = False
        self._unsafe_transport = False
        self._connection_state = ('disconnected', '')
        self._tray_snapshot_ready = False
        self._tray_health_task = None
        self._tray_health_pending = False
        self.thread.start()
        if not self.ready.wait(timeout=5):
            raise RuntimeError("Не удалось запустить сетевой поток")

    def _cooldown_remaining(self) -> int:
        return max(0, int(getattr(self, "_cooldown_until", 0.0) - time.monotonic() + 0.999))

    def _register_flood(self, seconds: int) -> int:
        """Observe a global Telegram cooldown; never repeatedly probe while limited."""
        pause = max(900, max(1, int(seconds)) + 60)
        self._cooldown_until = max(getattr(self, "_cooldown_until", 0.0), time.monotonic() + pause)
        remaining = self._cooldown_remaining()
        events = getattr(self, 'events', None)
        if events is not None:
            events.put({'kind': 'connection_cooldown', 'seconds': remaining})
        return remaining

    def _assert_not_cooled_down(self) -> None:
        remaining = self._cooldown_remaining()
        if remaining:
            raise TelegramCooldownError(remaining)

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.ready.set()
        self.loop.run_forever()
        try:
            pending = asyncio.all_tasks(self.loop)
            for task in pending:
                task.cancel()
            if pending:
                self.loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        finally:
            self.loop.close()

    def submit(self, operation: str, *args) -> None:
        fut = asyncio.run_coroutine_threadsafe(self._dispatch(operation, *args), self.loop)
        if operation == "qr_login":
            self.qr_task = fut
        def on_done(future):
            try:
                result = future.result()
                self.events.put({"kind": "done", "operation": operation, "result": result})
            except (asyncio.CancelledError, FutureCancelledError):
                self.events.put({"kind": "done", "operation": operation, "result": {"cancelled": True}})
            except Exception as exc:
                if type(exc).__name__ == "FloodWaitError" and hasattr(exc, "seconds"):
                    self._register_flood(exc.seconds)
                # Never log login codes, API hashes, or session strings.
                manager = self.smart_connect
                retryable = (operation == "list_dialogs" and manager.mode == "auto"
                             and manager.authorized and manager.needs_switch
                             and not isinstance(exc, TelegramCooldownError)
                             and type(exc).__name__ != "FloodWaitError")
                auth_failure = operation not in ("test_connection", "scan_proxies") and (
                    session_invalidated(exc) or isinstance(exc, ConnectionCleanupError))
                self.events.put({"kind": "error", "operation": operation,
                                 "error": safe_error(exc), "retryable": retryable and not auth_failure,
                                 "auth_failure": auth_failure})
        fut.add_done_callback(on_done)

    def _set_connection_state(self, state, detail=''):
        """Structured, secret-free events; never call Tk or parse display text."""
        value = (state, detail)
        if getattr(self, '_connection_state', None) == value:
            return
        self._connection_state = value
        events = getattr(self, 'events', None)
        if events is not None:
            events.put({'kind': 'connection_state', 'state': state, 'detail': detail})

    def request_connection_health(self):
        """One low-priority, read-only heartbeat even when the window is hidden."""
        if not self.loop.is_running() or getattr(self, '_tray_health_pending', False):
            return
        self._tray_health_pending = True
        probe = self._probe_tray_health()
        try:
            future = asyncio.run_coroutine_threadsafe(probe, self.loop)
        except RuntimeError:
            probe.close()
            self._tray_health_pending = False
            return
        def completed(fut):
            self._tray_health_pending = False
            try:
                fut.result()
            except (asyncio.CancelledError, FutureCancelledError):
                pass
            except Exception:
                # An internal failure must not silently imply a healthy connection.
                self._set_connection_state('error', 'check_failed')
        future.add_done_callback(completed)

    async def _probe_tray_health(self):
        # Do not queue behind a write, search, or snapshot. A new foreground
        # operation cancels this short, read-only probe before taking the lock.
        manager = self.smart_connect
        if self._connection_lock.locked() or not manager.authorized or self._cooldown_remaining():
            return
        async with self._connection_lock:
            self._tray_health_task = asyncio.current_task()
            try:
                if self.client is None or (manager.mode == 'auto' and manager.needs_switch):
                    self._set_connection_state('error', 'reconnect_required')
                    return
                user = await _telegram_rpc(self.client.get_me(), TRAY_HEALTH_TIMEOUT)
                if user is None:
                    # A foreground operation may cancel an idle RPC, but not
                    # the terminal session cleanup that follows it.
                    self._tray_health_task = None
                    await self._invalidate_session()
                elif getattr(self, '_tray_snapshot_ready', False):
                    self._set_connection_state('connected')
            except Exception as exc:
                if session_invalidated(exc):
                    self._tray_health_task = None
                    await self._invalidate_session(duplicated=type(exc).__name__ == 'AuthKeyDuplicatedError')
                elif type(exc).__name__ == 'FloodWaitError' and hasattr(exc, 'seconds'):
                    self._register_flood(exc.seconds)
                elif network_error(exc):
                    self._proxy_network_failed(exc)
                else:
                    self._set_connection_state('error', 'check_failed')
            finally:
                self._tray_health_task = None

    def _pause_account(self):
        """Stop all account work, including pending automatic route changes."""
        manager = self.smart_connect
        manager.authorized = False
        manager.needs_switch = False
        manager.label = ""
        self._connection_credentials = None
        self._tray_snapshot_ready = False
        self.dialogs = {}
        self.excluded_reasons = {}
        self._avatar_account_id = None
        self.phone = self.phone_code_hash = ""

    async def _invalidate_session(self, *, cleanup_failed=False, duplicated=False):
        """Called under the connection lock, never while a second client dials.

        Only discard the invalid authorization key, not API credentials, chat
        preferences, or other Telegram sessions. A failed DPAPI write must not
        permit this process to reuse the stale key.
        """
        self._pause_account()
        self._discard_session_pending = True
        self._unsafe_transport = getattr(self, '_unsafe_transport', False) or cleanup_failed
        try:
            await disconnect_client(self.client)
            self.client = None
        except ConnectionCleanupError:
            self._unsafe_transport = True
        try:
            self.secrets.save_session("")
            self._discard_session_pending = False
        except Exception:
            # Preserve the protected store on disk and retry its write only on
            # an explicit Connect. No sensitive exception data crosses threads.
            pass
        self._set_connection_state('error', 'auth_lost')
        self.events.put({'kind': 'session_invalidated',
                         'restart_required': self._unsafe_transport,
                         'duplicated': duplicated,
                         'storage_error': self._discard_session_pending})

    def _block_unsafe_transport(self):
        # A failed dial may have lost its client reference. Never try another
        # route with this process until the previous process has exited.
        self._unsafe_transport = True
        self._pause_account()
        self._set_connection_state('error', 'restart_required')
        self.events.put({'kind': 'session_blocked'})

    async def _recover_auto_connection(self):
        """Keep the old auth key, close its transport, then select ONE new route."""
        manager = self.smart_connect
        if time.monotonic() < manager.retry_after:
            raise SmartConnectionError("Переподключение отложено, повторите позднее / Reconnect cooling down")
        self._assert_not_cooled_down()
        if not manager.needs_switch:
            manager.mark_failed()
        self._set_connection_state('connecting', 'reconnecting')
        try:
            if getattr(self, "events", None) is not None:
                self._report_connection("Прокси не отвечает. Ищем другой / Proxy stalled. Reconnecting")
            await disconnect_client(self.client)
            self.client = None
            api_id, api_hash = self._connection_credentials
            session = self.secrets.load().get("session", "")
            if not session:
                manager.authorized = False
                raise SmartConnectionError("Сессия отсутствует. Подключитесь заново / Sign in again")
            connected = await manager.connect(manager.options, api_id, api_hash, session,
                                              require_authorized=True)
            self.client = connected.client
            saved_session = self.client.session.save()
            if saved_session and saved_session != session:
                self.secrets.save_session(saved_session)
        except Exception:
            manager.retry_after = time.monotonic() + RECONNECT_COOLDOWN
            self._set_connection_state('error', 'reconnect_required')
            raise

    async def _dispatch(self, operation: str, *args):
        # Never use the same Telegram session on two routes concurrently.
        # A foreground operation need not wait for the tray's idle heartbeat.
        health = getattr(self, '_tray_health_task', None)
        if health is not None and health is not asyncio.current_task() and not health.done():
            health.cancel()
        async with self._connection_lock:
            if operation == 'connect':
                self._tray_snapshot_ready = False
                self._set_connection_state('connecting')
            elif operation in _AUTH_OPERATIONS:
                self._set_connection_state('connecting')
            try:
                result = await self._dispatch_locked(operation, *args)
            except asyncio.CancelledError:
                if operation in _AUTH_OPERATIONS:
                    self._set_connection_state('disconnected', 'cancelled')
                elif getattr(self, '_connection_state', None) == ('connecting', 'reconnecting'):
                    self._set_connection_state('error', 'reconnect_required')
                raise
            except Exception as exc:
                if operation not in ('test_connection', 'scan_proxies'):
                    cleanup_failed = isinstance(exc, ConnectionCleanupError)
                    if session_invalidated(exc) or (cleanup_failed and exc.__cause__ is not None
                                                    and session_invalidated(exc.__cause__)):
                        cause = exc.__cause__ if cleanup_failed else exc
                        await self._invalidate_session(cleanup_failed=cleanup_failed,
                                                       duplicated=type(cause).__name__ == 'AuthKeyDuplicatedError')
                        raise
                    if cleanup_failed:
                        self._block_unsafe_transport()
                        raise
                self._report_operation_failure(operation, args, exc)
                raise
            self._report_operation_success(operation, result)
            return result

    def _report_operation_failure(self, operation, args, exc):
        if operation in ('test_connection', 'scan_proxies', 'fetch_avatars'):
            return  # Diagnostics and thumbnail failures are not account failures.
        if operation == 'list_dialogs':
            self._tray_snapshot_ready = False
        if operation == 'connect':
            if len(args) > 2 and args[2] is not None and args[2].is_set():
                self._set_connection_state('disconnected', 'cancelled')
            else:
                self._set_connection_state('error', 'connect_failed')
        elif isinstance(exc, TelegramAuthorizationRequired):
            self._set_connection_state('error', 'auth_lost')
        elif network_error(exc):
            self._set_connection_state('error', 'network')
        elif isinstance(exc, SmartConnectionError) and operation in _ACTIVE_OPERATIONS:
            self._set_connection_state('error', 'reconnect_required')
        elif operation == 'list_dialogs':
            if isinstance(exc, TelegramCooldownError) or type(exc).__name__ == 'FloodWaitError':
                if getattr(self, '_connection_state', ('', ''))[0] == 'connecting':
                    self._set_connection_state('error', 'sync_paused')
            else:
                self._set_connection_state('error', 'sync_failed')
        elif operation in _AUTH_OPERATIONS:
            # Wrong code/password or an expired QR does not mean a broken proxy.
            self._set_connection_state('disconnected', 'auth_required')
        elif getattr(self, '_connection_state', None) == ('connecting', 'reconnecting'):
            self._set_connection_state('error', 'check_failed')

    def _report_operation_success(self, operation, result):
        if operation in _AUTH_OPERATIONS:
            if isinstance(result, dict) and result.get('authorized'):
                self._tray_snapshot_ready = False
                self._set_connection_state('connecting', 'initial_sync')
            else:
                self._set_connection_state('disconnected', 'auth_required')
        elif operation == 'logout':
            self._tray_snapshot_ready = False
            self._set_connection_state('disconnected')
        elif operation == 'list_dialogs':
            self._tray_snapshot_ready = True
            self._set_connection_state('connected')
        elif operation == 'refresh_unread_counts' and result:
            # Nonempty counts are a real Telegram RPC response, not a local no-op.
            if getattr(self, '_tray_snapshot_ready', False) and not getattr(self.smart_connect, 'needs_switch', False):
                self._set_connection_state('connected')
        elif operation in _ACTIVE_OPERATIONS and getattr(self, '_connection_state', None) == ('connecting', 'reconnecting'):
            # Successful handoff already verified get_me(). Never replace a red
            # status emitted by an internally caught network failure during a write.
            self._set_connection_state('connected')

    async def _dispatch_locked(self, operation: str, *args):
        manager = self.smart_connect
        if getattr(self, '_unsafe_transport', False) and operation in (_AUTH_OPERATIONS | _ACTIVE_OPERATIONS | {'fetch_avatars'}):
            raise ConnectionCleanupError()
        auto = manager.mode == "auto" and manager.authorized and operation in _ACTIVE_OPERATIONS
        recovered = False
        if auto and (self.client is None or not self.client.is_connected() or manager.needs_switch):
            # A silent background poll must not hold up the next foreground action
            # by starting a potentially long search for a different proxy.
            if operation == "refresh_unread_counts":
                manager.mark_failed()
                raise SmartConnectionError("Прокси требует переподключения / Reconnect required")
            await self._recover_auto_connection()
            recovered = True
        fn = getattr(self, f"_op_{operation}")
        try:
            if operation == "fetch_avatars":
                if manager.mode == "auto" and manager.needs_switch:
                    return None
                return await asyncio.wait_for(fn(*args), timeout=12)
            if operation == "refresh_unread_counts":
                return await _telegram_rpc(fn(*args), BACKGROUND_COUNTS_TIMEOUT)
            return await fn(*args)
        except Exception as exc:
            if not (auto and network_error(exc)):
                raise
            manager.mark_failed()
            # Only a read-only full snapshot is safe to repeat automatically.
            # Retry it once on a different route, never replay a write.
            if operation != "list_dialogs" or recovered:
                raise
            await self._recover_auto_connection()
            try:
                return await fn(*args)
            except Exception as retry_exc:
                if network_error(retry_exc):
                    manager.mark_failed()
                raise

    async def _op_connect(self, api_id: int, api_hash: str, stop_event=None):
        # Keep the Telegram session and API keys in the existing DPAPI store.
        options = ConnectionStore().load()
        self._assert_not_cooled_down()
        await disconnect_client(self.client)
        self.client = None
        self.dialogs = {}
        self.excluded_reasons = {}
        self._avatar_account_id = None
        self.phone = ""
        self.phone_code_hash = ""
        self.smart_connect.authorized = False
        self.smart_connect.needs_switch = False
        self.smart_connect.label = ""
        self.smart_connect.retry_after = 0.0
        self.smart_connect.bad.clear()
        self._connection_credentials = (api_id, api_hash)
        if getattr(self, '_discard_session_pending', False):
            try:
                self.secrets.save_session("")
            except Exception:
                raise SessionInvalidatedError() from None
            self._discard_session_pending = False
        saved = self.secrets.load()
        connected = await self.smart_connect.connect(options, api_id, api_hash, saved.get("session", ""),
                                                       stopped=stop_event.is_set if stop_event is not None else lambda: False)
        self.client = connected.client
        if connected.user is not None:
            new_session = self.client.session.save()
            if new_session and new_session != saved.get("session", ""):
                self.secrets.save_session(new_session)
            return {"authorized": True, "name": display_name(connected.user), "connection": connected.label}
        return {"authorized": False, "connection": connected.label}

    async def _op_test_connection(self, api_id: int, api_hash: str, options):
        # Independent, unauthorised test session. Never send phone/code/2FA or
        # replace the authenticated client, and never persist its auth key.
        self._assert_not_cooled_down()
        checker = SmartConnector(report=self._report_connection)
        result = await checker.connect(options, api_id, api_hash, "", probe=True, refresh=False)
        await disconnect_client(result.client)
        return {"label": result.label, "milliseconds": result.milliseconds, "attempts": result.attempts}

    async def _op_scan_proxies(self, api_id, api_hash, options, stop_event):
        self._assert_not_cooled_down()
        checker=SmartConnector(report=self._report_connection)
        return await checker.scan(options,api_id,api_hash,stopped=stop_event.is_set,
            row=lambda item:self.events.put({'kind':'proxy_scan_row','item':item}))

    def _report_connection(self, message: str):
        self.events.put({"kind": "connection_status", "message": message})

    def _proxy_network_failed(self, exc: BaseException) -> bool:
        # Stop the current write pass on any transport loss, including a manual
        # proxy or direct connection. Only auto mode may choose a new route.
        # Do not let per-chat error handling swallow a definitive auth failure
        # and continue a write pass with an already-invalidated key.
        if session_invalidated(exc):
            raise exc
        if not network_error(exc):
            return False
        self._set_connection_state('error', 'network')
        manager = getattr(self, "smart_connect", None)
        if manager is not None and manager.mode == "auto" and manager.authorized:
            manager.mark_failed()
        return True

    def cancel_qr(self) -> None:
        """Stop QR confirmation without disconnecting the Telegram session."""
        if self.qr_task and not self.qr_task.done():
            self.qr_task.cancel()

    async def _op_qr_login(self):
        from telethon.errors import SessionPasswordNeededError
        if not self.client:
            raise RuntimeError("Сначала подключитесь к Telegram API")
        qr = await _telegram_rpc(self.client.qr_login())
        # Arm Telethon's login update handler before exposing the QR to Tk.
        # Use the actual Telegram token expiry, not a hard-coded 60 seconds.
        # A separate overall deadline also bounds stalled finalization RPCs.
        waiter = asyncio.create_task(qr.wait())
        try:
            await asyncio.sleep(0)
            if not waiter.done():
                # Temporary token: never print, persist or send to analytics.
                self.events.put({"kind": "qr_ready", "url": qr.url})
                self._set_connection_state('disconnected', 'auth_required')
            user = await asyncio.wait_for(waiter, timeout=90)
        except SessionPasswordNeededError:
            return {"need_password": True}
        except asyncio.TimeoutError:
            return {"expired": True}
        finally:
            if not waiter.done():
                waiter.cancel()
                await asyncio.gather(waiter, return_exceptions=True)
        if user is None:
            raise TelegramAuthorizationRequired("Telegram did not confirm QR sign-in")
        self._persist_session()
        return {"authorized": True, "name": display_name(user)}

    async def _op_request_code(self, phone: str):
        phone = re.sub(r"[\s()\-]", "", phone)
        if not re.fullmatch(r"\+[1-9]\d{6,14}", phone):
            raise ValueError("Телефон укажите в формате +79991234567")
        if not self.client:
            raise RuntimeError("Сначала подключитесь к Telegram API")
        code = await asyncio.wait_for(self.client.send_code_request(phone), timeout=45)
        if not getattr(code, "phone_code_hash", None):
            if await _telegram_rpc(self.client.is_user_authorized()):
                me = await _telegram_rpc(self.client.get_me())
                self._persist_session()
                return {"authorized": True, "name": display_name(me)}
            raise RuntimeError("Telegram не вернул данные для кода. Попробуйте вход по QR")
        self.phone, self.phone_code_hash = phone, code.phone_code_hash
        return {"sent": True, **code_delivery_info(code)}

    async def _op_sign_in_code(self, code: str):
        from telethon.errors import SessionPasswordNeededError
        if not self.phone or not self.phone_code_hash:
            raise RuntimeError("Сначала запросите код Telegram")
        if not re.fullmatch(r"\d{4,8}", code.strip()):
            raise ValueError("Код должен состоять из цифр")
        try:
            me = await _telegram_rpc(self.client.sign_in(phone=self.phone, code=code.strip(),
                                           phone_code_hash=self.phone_code_hash))
        except SessionPasswordNeededError:
            return {"need_password": True}
        self._persist_session()
        return {"authorized": True, "name": display_name(me)}

    async def _op_sign_in_password(self, password: str):
        if not password:
            raise ValueError("Введите пароль двухэтапной аутентификации")
        me = await _telegram_rpc(self.client.sign_in(password=password))
        self._persist_session()
        return {"authorized": True, "name": display_name(me)}

    def _persist_session(self) -> None:
        self.secrets.save_session(self.client.session.save())
        if hasattr(self, "smart_connect"):
            self.smart_connect.authorized = True

    async def _fetch_dialogs(self, *, report=False):
        iterate = getattr(self.client, "iter_dialogs", None)
        if not callable(iterate):
            return await _telegram_rpc(self.client.get_dialogs(limit=None))
        raw = []
        iterator = iterate(limit=None).__aiter__()
        async with asyncio.timeout(DIALOGS_TOTAL_TIMEOUT):
            while True:
                try:
                    dialog = await _telegram_rpc(anext(iterator))
                except StopAsyncIteration:
                    break
                raw.append(dialog)
                if report and len(raw) % 100 == 0:
                    self._report_connection(f"Загружено диалогов: {len(raw)} / Chats loaded: {len(raw)}")
        return raw

    async def _op_list_dialogs(self):
        if not self.client or not await _telegram_rpc(self.client.is_user_authorized()):
            raise TelegramAuthorizationRequired("Необходима авторизация Telegram")
        self._assert_not_cooled_down()
        try:
            raw = await self._fetch_dialogs(report=True)
        except Exception as exc:
            if type(exc).__name__ == "FloodWaitError" and hasattr(exc, "seconds"):
                raise TelegramCooldownError(self._register_flood(exc.seconds)) from None
            raise
        active, reasons, self.excluded_reasons = split_active_dialogs(raw)
        self.dialogs = {str(dialog.id): dialog for dialog in active}
        return {"dialogs": [dialog_info(dialog) for dialog in active], "excluded": reasons}

    async def _op_leave_dialog(self, ident: str) -> dict:
        """Leave group/channel; block + remove bot; delete private history only for self.

        The UI must first confirm and disallow protected dialogs. This worker
        uses a cached entity, never resolves arbitrary user-supplied strings.
        """
        from telethon import functions
        if not self.client or not await _telegram_rpc(self.client.is_user_authorized()):
            raise TelegramAuthorizationRequired("Необходима авторизация Telegram")
        self._assert_not_cooled_down()
        ident = str(ident)
        dialog = self.dialogs.get(ident)
        if dialog is None:
            raise ValueError("Диалог не найден. Обновите список каналов и чатов.")
        info = dialog_info(dialog)
        kind = info["kind"]
        if kind not in ("channel", "group", "bot", "private"):
            raise ValueError("Неподдерживаемый тип диалога")
        if getattr(getattr(dialog, "entity", None), "is_self", False) or getattr(getattr(dialog, "entity", None), "self", False):
            raise ValueError("Нельзя удалить «Избранное» через FlipZero")
        if kind == "bot":
            # Telegram bots are users; there is no channel-style "leave" action.
            # Block first to stop future messages; revoke=False never clears the other side.
            await _telegram_rpc(self.client(functions.contacts.BlockRequest(id=dialog.input_entity)))
            try:
                await _telegram_rpc(self.client.delete_dialog(dialog.entity, revoke=False))
            except Exception as exc:
                self._proxy_network_failed(exc)
                return {"id": ident, "name": info["name"], "kind": kind,
                        "removed": False, "blocked": True, "error": safe_error(exc)}
        else:
            await _telegram_rpc(self.client.delete_dialog(dialog.entity, revoke=False))
        self.dialogs.pop(ident, None)
        self.excluded_reasons.pop(ident, None)
        return {"id": ident, "name": info["name"], "kind": kind,
                "removed": True, "blocked": kind == "bot"}

    def request_unread_counts(self, ids: list[str], generation: int) -> None:
        """Fetch fresh read state for selected/visible peers without touching read markers."""
        if not self.loop.is_running():
            self.events.put({"kind": "unread_counts_error", "generation": generation,
                             "error": "Нет соединения с Telegram"})
            return
        future = asyncio.run_coroutine_threadsafe(self._dispatch("refresh_unread_counts", ids), self.loop)

        def completed(fut):
            try:
                counts = fut.result()
            except Exception as exc:
                if type(exc).__name__ == "FloodWaitError" and hasattr(exc, "seconds"):
                    raise_seconds = self._register_flood(exc.seconds)
                    error = f"Ограничение Telegram, запросы остановлены на {raise_seconds} сек."
                else:
                    error = safe_error(exc)
                self.events.put({"kind": "unread_counts_error", "generation": generation,
                                 "error": error})
            else:
                self.events.put({"kind": "unread_counts", "generation": generation,
                                 "counts": counts})
        future.add_done_callback(completed)

    async def _op_refresh_unread_counts(self, ids: list[str]) -> dict[str, dict]:
        """Read-only messages.getPeerDialogs, batched to avoid full-history polling."""
        if not self.client or not await _telegram_rpc(self.client.is_user_authorized()):
            raise TelegramAuthorizationRequired("Необходима авторизация Telegram")
        self._assert_not_cooled_down()
        from telethon import functions, types, utils
        known = []
        for ident in dict.fromkeys(str(value) for value in ids):
            dialog = self.dialogs.get(ident)
            if dialog is not None:
                known.append(types.InputDialogPeer(peer=dialog.input_entity))
        counts: dict[str, dict] = {}
        for start in range(0, len(known), 90):
            response = await _telegram_rpc(self.client(functions.messages.GetPeerDialogsRequest(peers=known[start:start + 90])))
            for raw in response.dialogs:
                peer = getattr(raw, "peer", None)
                if peer is None or not hasattr(raw, "unread_count"):
                    continue
                ident = str(utils.get_peer_id(peer))
                if ident not in self.dialogs:
                    continue
                counts[ident] = {
                    "unread": max(0, int(raw.unread_count or 0)),
                    "unread_mark": bool(getattr(raw, "unread_mark", False)),
                }
        return counts

    async def _get_forum_topics(self, dialog, *, max_pages: int = 12) -> list[dict]:
        """Read only topic counters, paginating all topics up to safety limit.

        The Telegram server may return fewer than the requested page size. If the
        safety limit is reached, fail closed instead of declaring unread=0.
        """
        from telethon import functions
        if not is_forum(dialog):
            return []
        seen = set()
        results = []
        offset_date = offset_id = offset_topic = 0
        for page in range(max_pages):
            self._assert_not_cooled_down()
            response = await _telegram_rpc(self.client(functions.messages.GetForumTopicsRequest(
                peer=dialog.input_entity, offset_date=offset_date,
                offset_id=offset_id, offset_topic=offset_topic, limit=100)))
            fetched = list(getattr(response, 'topics', ()) or ())
            unique = []
            for topic in fetched:
                if not hasattr(topic, 'unread_count'):
                    continue
                ident = int(topic.id)
                if ident not in seen:
                    seen.add(ident)
                    unique.append(topic)
                    results.append(topic_summary(topic))
            total = int(getattr(response, 'count', len(results)) or 0)
            if len(results) >= total or not fetched:
                return results
            if not unique:
                raise RuntimeError('Telegram повторил страницу тем; сверка неполная')
            last = unique[-1]
            offset_date, offset_id, offset_topic = page_offset(
                last, getattr(response, 'messages', ()) or ())
            await asyncio.sleep(0.1)
        raise RuntimeError('В группе слишком много тем для одной проверки; результат не подтверждён')

    async def _read_unread_forum_topics(self, dialog, topics: list[dict], *, max_reads: int = 50) -> dict:
        """Mark only unread topics, respecting backoff and topic count limits."""
        from telethon import functions
        candidates = [item for item in topics if item['unread'] > 0]
        written = []
        issues = []
        for topic in candidates[:max_reads]:
            self._assert_not_cooled_down()
            if topic['top_message'] <= 0:
                issues.append(f'{topic["name"]}: Telegram не предоставил ID последнего сообщения')
                continue
            try:
                ok = await _telegram_rpc(self.client(functions.messages.ReadDiscussionRequest(
                    peer=dialog.input_entity, msg_id=topic['id'],
                    read_max_id=topic['top_message'])))
                if ok is False:
                    issues.append(f'{topic["name"]}: Telegram не подтвердил тему')
                else:
                    written.append(topic['id'])
            except Exception as exc:
                if type(exc).__name__ == 'FloodWaitError':
                    self._register_flood(getattr(exc, 'seconds', 60))
                    raise
                if self._proxy_network_failed(exc):
                    raise
                issues.append(f'{topic["name"]}: {safe_error(exc)}')
            await asyncio.sleep(0.2)
        if len(candidates) > max_reads:
            issues.append('Остальные непрочитанные темы будут обработаны в следующем проходе')
        return {'attempted': len(written), 'issues': issues}

    async def _op_inspect_dialog(self, ident: str):
        """Compare the current list snapshot with Telegram's read-only peer dialog state.

        Do not fetch messages or alter any read markers. The report intentionally
        excludes message text, session keys and authentication credentials.
        """
        from telethon import functions, types
        ident = str(ident)
        if not self.client or not await _telegram_rpc(self.client.is_user_authorized()):
            raise TelegramAuthorizationRequired("Необходима авторизация Telegram")
        self._assert_not_cooled_down()
        d = self.dialogs.get(ident)
        if d is None:
            raise ValueError("Чат отсутствует в текущем списке. Обновите список.")
        response = await _telegram_rpc(self.client(functions.messages.GetPeerDialogsRequest(
            peers=[types.InputDialogPeer(peer=d.input_entity)])))
        if not response.dialogs:
            raise ValueError("Telegram не вернул сведения о выбранном чате")
        remote = response.dialogs[0]
        # Help compare the session to the account opened in Telegram Web.
        account_id, username = None, None
        if callable(getattr(self.client, "get_me", None)):
            try:
                me = await _telegram_rpc(self.client.get_me())
                account_id = getattr(me, "id", None)
                username = getattr(me, "username", None)
            except Exception as exc:
                self._proxy_network_failed(exc)
                pass  # Diagnostics should remain useful without profile lookup.
        local_raw = getattr(d, "dialog", None)
        def integer(obj, key):
            val = getattr(obj, key, None)
            return int(val) if isinstance(val, int) and not isinstance(val, bool) else None
        topic_details = []
        topic_error = None
        if is_forum(d):
            try:
                topic_details = await self._get_forum_topics(d)
            except Exception as exc:
                self._proxy_network_failed(exc)
                topic_error = safe_error(exc)
        return {
            "id": ident,
            "name": str(getattr(d, "name", ident))[:100],
            "account_id": str(account_id) if account_id is not None else None,
            "account_username": str(username) if username else None,
            "snapshot_unread": int(d.unread_count or 0),
            "snapshot_unread_mark": bool(getattr(local_raw, "unread_mark", False)),
            "server_unread": integer(remote, "unread_count"),
            "server_unread_mark": bool(getattr(remote, "unread_mark", False)),
            "top_message_id": integer(remote, "top_message"),
            "read_inbox_max_id": integer(remote, "read_inbox_max_id"),
            "unread_mentions": integer(remote, "unread_mentions_count"),
            "unread_reactions": integer(remote, "unread_reactions_count"),
            "is_forum": bool(getattr(getattr(d, "entity", None), "forum", False)),
            "topic_overview": overview(topic_details) if topic_error is None and is_forum(d) else None,
            "topic_details": topic_details if topic_error is None and is_forum(d) else [],
            "topic_error": topic_error,
        }

    async def _op_force_mark_one(self, ident: str):
        """Explicitly mark one chosen dialog read even when cached unread_count is zero."""
        ident = str(ident)
        if not self.client or not await _telegram_rpc(self.client.is_user_authorized()):
            raise TelegramAuthorizationRequired("Необходима авторизация Telegram")
        self._assert_not_cooled_down()
        d = self.dialogs.get(ident)
        if d is None:
            raise ValueError("Чат не найден. Обновите список.")
        acknowledged = await _telegram_rpc(self.client.send_read_acknowledge(d.entity, max_id=0))
        if acknowledged is False:
            raise RuntimeError("Telegram не подтвердил отметку прочитанным")
        await asyncio.sleep(0.4)
        try:
            counts = await self._op_refresh_unread_counts([ident])
        except Exception as exc:
            self._proxy_network_failed(exc)
            return {"id": ident, "name": str(d.name)[:100], "verified": False,
                    "unread": None, "unread_mark": None, "reason": safe_error(exc)}
        info = counts.get(ident)
        if info is None:
            return {"id": ident, "name": str(d.name)[:100], "verified": False,
                    "unread": None, "unread_mark": None, "reason": "Нет ответа Telegram о счётчике"}
        remaining = int(info.get("unread", 0))
        marker = bool(info.get("unread_mark", False))
        return {"id": ident, "name": str(d.name)[:100],
                "verified": remaining == 0 and not marker,
                "unread": remaining, "unread_mark": marker, "reason": None}

    def request_avatars(self, ids: list[str]):
        """Low-priority operation with separate events (never changes GUI's busy state)."""
        ids = [str(i) for i in ids[:8] if str(i).lstrip("-").isdigit()]
        if not ids or not self.loop.is_running():
            self.events.put({"kind": "avatar_batch_done"})
            return
        future = asyncio.run_coroutine_threadsafe(self._dispatch("fetch_avatars", ids), self.loop)
        def complete(fut):
            # Avatar failure must never block the main chat actions.
            try:
                fut.result()
            except Exception:
                pass
            self.events.put({"kind": "avatar_batch_done"})
        future.add_done_callback(complete)

    async def _op_fetch_avatars(self, ids: list[str]):
        """Download only visible Telegram dialog photos to local per-account cache."""
        if self.client is None or not self.dialogs or self._cooldown_remaining():
            return
        if self._avatar_account_id is None:
            me = await _telegram_rpc(self.client.get_me())
            if me is None or not getattr(me, "id", None):
                return
            self._avatar_account_id = str(me.id)
        folder = data_dir() / "avatars" / self._avatar_account_id
        folder.mkdir(parents=True, exist_ok=True)
        for ident in ids:
            dialog = self.dialogs.get(ident)
            if dialog is None:
                continue
            target = folder / (ident + ".jpg")
            empty = folder / (ident + ".none")
            if target.is_file():
                self.events.put({"kind": "avatar_ready", "id": ident, "path": str(target)})
                continue
            if empty.is_file():
                # If a chat adds a photo later, retry after one day.
                if time.time() - empty.stat().st_mtime < 24 * 3600:
                    continue
                empty.unlink(missing_ok=True)
            if not getattr(getattr(dialog, "entity", None), "photo", None):
                empty.touch(exist_ok=True)
                continue
            try:
                # Small photo, in memory; safe from partial downloads.
                blob = await asyncio.wait_for(
                    self.client.download_profile_photo(dialog.entity, file=bytes, download_big=False),
                    timeout=22,
                )
                if isinstance(blob, bytes) and 0 < len(blob) < 1024 * 1024:
                    atomic_write(target, blob)
                    self.events.put({"kind": "avatar_ready", "id": ident, "path": str(target)})
                elif blob is None:
                    empty.touch(exist_ok=True)
            except Exception as exc:
                if session_invalidated(exc):
                    raise
                # Don't retry aggressively on rate limit. Future visits may try again next session.
                if type(exc).__name__ == "FloodWaitError":
                    self._register_flood(getattr(exc, "seconds", 60))
                    break
                continue
            await asyncio.sleep(0.12)

    async def _op_mark_read(self, ids: list[str]):
        """Mark selected dialogs as read and then verify counts with a fresh server snapshot.

        A successful API response is not sufficient to claim that all unread counts
        reached zero. Never hide partial failures or silently zero dialog counters.
        """
        from telethon.errors import FloodWaitError
        if not self.client or not await _telegram_rpc(self.client.is_user_authorized()):
            raise TelegramAuthorizationRequired("Необходима авторизация Telegram")
        ids = list(dict.fromkeys(str(ident) for ident in ids))
        requested = len(ids)
        # Cached dialog entities are reusable. Do not paginate 600+ dialogs on
        # every 5-minute run: that was the largest avoidable source of FloodWait.
        previous_dialogs = dict(self.dialogs)
        if self._cooldown_remaining():
            wait = self._cooldown_remaining()
            return {"requested": requested, "processed": 0, "messages": 0, "skipped": 0,
                    "already_read": 0, "missing": 0, "pending": requested, "verified": 0,
                    "remaining": [], "verification_error": None,
                    "errors": [f"Пауза запросов Telegram, осталось {wait} сек. Обработка отложена."],
                    "flood_wait_seconds": 0, "cooldown_seconds": wait,
                    "dialogs": [dialog_info(d) for d in self.dialogs.values()],
                    "outcomes": {ident: "pending" for ident in ids}, "missing_details": []}
        fresh_peer_mode = bool(self.dialogs) and callable(getattr(self.client, "__call__", None))
        if not fresh_peer_mode:
            try:
                raw = await self._fetch_dialogs()
            except FloodWaitError as exc:
                wait = max(1, int(exc.seconds))
                pause = self._register_flood(wait)
                return {"requested": requested, "processed": 0, "messages": 0, "skipped": 0,
                        "already_read": 0, "missing": 0, "pending": requested, "verified": 0,
                        "remaining": [], "verification_error": None,
                        "errors": [f"Telegram требует паузу {wait} сек. Обработка остановлена."],
                        "flood_wait_seconds": wait, "cooldown_seconds": pause,
                        "dialogs": [dialog_info(d) for d in self.dialogs.values()],
                        "outcomes": {ident: "pending" for ident in ids}, "missing_details": []}
            active, _, self.excluded_reasons = split_active_dialogs(raw)
            self.dialogs = {str(d.id): d for d in active}
        attempted = []
        outcomes = {}
        errors = []
        missing_details = []
        already_read = 0
        missing = 0
        messages = 0
        flood_wait_seconds = 0
        visited = 0
        verified = 0
        remaining = []
        forum_checked = 0
        forum_topics_cleared = 0
        forum_topics_remaining = 0
        forum_topics_uncertain = []
        forum_details = []
        # get_dialogs is a snapshot and can disagree with a targeted server
        # GetPeerDialogs query. Cross-check zero counts before deciding to skip.
        authoritative = {}
        preflight_mismatches = []
        preflight_error = None
        zero_ids = [ident for ident in ids if ident in self.dialogs and
                    (fresh_peer_mode or int(self.dialogs[ident].unread_count or 0) == 0)]
        if zero_ids and callable(getattr(self.client, "__call__", None)):
            try:
                authoritative = await self._op_refresh_unread_counts(zero_ids)
                for ident, state in authoritative.items():
                    if int(state.get("unread", 0)) > 0 or state.get("unread_mark", False):
                        preflight_mismatches.append({
                            "id": ident,
                            "name": str(self.dialogs[ident].name)[:100],
                            "snapshot": int(self.dialogs[ident].unread_count or 0),
                            "server": int(state.get("unread", 0)),
                        })
            except FloodWaitError as exc:
                wait = max(1, int(exc.seconds))
                pause = self._register_flood(wait)
                return {"requested": requested, "processed": 0, "messages": 0,
                        "skipped": 0, "already_read": 0, "missing": 0,
                        "pending": requested, "verified": 0,
                        "remaining": [], "verification_error": None,
                        "errors": [f"Telegram требует паузу {wait} сек. Обработка остановлена."],
                        "flood_wait_seconds": wait, "cooldown_seconds": pause,
                        "dialogs": [dialog_info(d) for d in self.dialogs.values()],
                        "outcomes": {ident: "pending" for ident in ids},
                        "missing_details": [], "preflight_mismatches": [],
                        "preflight_error": "Ограничение Telegram до начала отметок"}
            except Exception as exc:
                self._proxy_network_failed(exc)
                preflight_error = safe_error(exc)
            if not preflight_error:
                missing_counts = set(zero_ids) - set(authoritative)
                if missing_counts:
                    preflight_error = ("Telegram не вернул сведения о " +
                                       str(len(missing_counts)) + " чатах при предварительной сверке")
            if not preflight_error:
                # Update only counters returned by Telegram (not optimistic zeros).
                for ident, state in authoritative.items():
                    dialog = self.dialogs.get(ident)
                    if dialog is not None:
                        dialog.unread_count = int(state["unread"])
                        raw_marker = getattr(dialog, "dialog", None)
                        if raw_marker is not None:
                            raw_marker.unread_mark = bool(state.get("unread_mark", False))
            if preflight_error:
                # Do not claim cached zeros were already read if the server check
                # failed. Stop without writes so a new pass can be retried.
                return {"requested": requested, "processed": 0, "messages": 0,
                        "skipped": 0, "already_read": 0, "missing": 0,
                        "pending": requested, "verified": 0,
                        "remaining": [], "verification_error": None,
                        "errors": ["Предварительная проверка Telegram не удалась: " + preflight_error],
                        "flood_wait_seconds": 0,
                        "dialogs": [dialog_info(d) for d in self.dialogs.values()],
                        "outcomes": {ident: "pending" for ident in ids},
                        "missing_details": [], "preflight_mismatches": [],
                        "preflight_error": preflight_error}
        for index, ident in enumerate(ids, start=1):
            dialog = self.dialogs.get(ident)
            if dialog is None:
                missing += 1
                old = previous_dialogs.get(ident)
                label = str(getattr(old, "name", ident))[:90]
                reason = self.excluded_reasons.get(ident)
                missing_details.append({"id": ident, "name": label, "reason": reason})
                outcomes[ident] = "inactive" if reason else "missing"
                visited += 1
            elif is_forum(dialog) and callable(getattr(self.client, "__call__", None)):
                forum_checked += 1
                try:
                    topics_before = await self._get_forum_topics(dialog)
                    summary_before = overview(topics_before)
                    if summary_before['unread_topics']:
                        written = await self._read_unread_forum_topics(dialog, topics_before)
                        await asyncio.sleep(0.3)
                        topics_after = await self._get_forum_topics(dialog)
                        summary_after = overview(topics_after)
                        forum_topics_cleared += max(0, summary_before['unread_topics'] - summary_after['unread_topics'])
                        forum_topics_remaining += summary_after['unread_topics']
                        forum_details.append({'id': ident, 'name': str(dialog.name)[:90],
                            'before': summary_before, 'after': summary_after,
                            'before_topics': topics_before, 'after_topics': topics_after})
                        messages += summary_before['unread_messages']
                        # A forum can also have a parent/General read marker.
                        # Confirm both topic state and main-dialog state before success.
                        parent_after = await self._op_refresh_unread_counts([ident])
                        parent_state = parent_after.get(ident)
                        if parent_state is None:
                            raise RuntimeError('Telegram не вернул счётчик самой группы')
                        if parent_state.get('unread', 0) or parent_state.get('unread_mark', False):
                            acknowledged = await _telegram_rpc(self.client.send_read_acknowledge(dialog.entity, max_id=0))
                            if acknowledged is False:
                                raise RuntimeError('Telegram не подтвердил отметку прочитанным')
                            parent_after = await self._op_refresh_unread_counts([ident])
                            parent_state = parent_after.get(ident)
                        main_unread = None if parent_state is None else int(parent_state.get('unread', 0))
                        main_mark = bool(parent_state.get('unread_mark', False)) if parent_state else False
                        if summary_after['unread_topics'] or written['issues'] or main_unread != 0 or main_mark:
                            outcomes[ident] = 'still_unread'
                            remaining.append({'id': ident, 'name': str(dialog.name)[:90],
                                'unread': summary_after['unread_messages'] + (main_unread or 0),
                                'topics': summary_after['unread_topics']})
                            for issue in written['issues']:
                                forum_topics_uncertain.append(f'{dialog.name[:55]} / {issue}')
                        else:
                            outcomes[ident] = 'verified'
                            attempted.append(ident)
                            verified += 1
                            dialog.unread_count = 0
                    elif int(authoritative.get(ident, {}).get('unread', dialog.unread_count) or 0) > 0:
                        # The global/General unread count is separate. Preserve
                        # existing logic instead of wrongly claiming an empty forum.
                        ack = await _telegram_rpc(self.client.send_read_acknowledge(dialog.entity, max_id=0))
                        if ack is False:
                            raise RuntimeError('Telegram не подтвердил отметку прочитанным')
                        fresh = await self._op_refresh_unread_counts([ident])
                        if fresh.get(ident, {}).get('unread', 1) == 0:
                            outcomes[ident] = 'verified'
                            attempted.append(ident)
                            verified += 1
                        else:
                            outcomes[ident] = 'still_unread'
                            remaining.append({'id': ident, 'name': str(dialog.name)[:90],
                                'unread': fresh.get(ident, {}).get('unread')})
                    else:
                        already_read += 1
                        outcomes[ident] = 'already_read'
                except FloodWaitError as exc:
                    flood_wait_seconds = max(1, int(exc.seconds))
                    self._register_flood(flood_wait_seconds)
                    forum_topics_uncertain.append(f'{dialog.name[:65]}: Telegram запросил паузу')
                    outcomes[ident] = 'pending'
                    break
                except Exception as exc:
                    forum_topics_uncertain.append(f'{dialog.name[:65]}: {safe_error(exc)}')
                    outcomes[ident] = 'failed'
                    if self._proxy_network_failed(exc):
                        visited += 1
                        break
                visited += 1
            elif not int(authoritative.get(ident, {}).get("unread", dialog.unread_count) or 0) and not (
                    authoritative.get(ident, {}).get("unread_mark", False) or
                    bool(getattr(getattr(dialog, "dialog", None), "unread_mark", False))):
                already_read += 1
                outcomes[ident] = "already_read"
                visited += 1
            else:
                before_unread = int(authoritative.get(ident, {}).get("unread", dialog.unread_count) or 0)
                try:
                    acknowledged = await _telegram_rpc(self.client.send_read_acknowledge(dialog.entity, max_id=0))
                    if acknowledged is False:
                        raise RuntimeError("Telegram не подтвердил отметку прочитанным")
                except FloodWaitError as exc:
                    flood_wait_seconds = max(1, int(exc.seconds))
                    self._register_flood(flood_wait_seconds)
                    errors.append(f"Telegram требует паузу {flood_wait_seconds} сек. Обработка остановлена.")
                    outcomes[ident] = "pending"
                    self.events.put({"kind": "progress", "index": index - 1, "total": requested,
                                     "processed": len(attempted), "messages": messages})
                    break
                except Exception as exc:
                    errors.append(f"{dialog.name[:80]}: {safe_error(exc)}")
                    outcomes[ident] = "failed"
                    if self._proxy_network_failed(exc):
                        visited += 1
                        break
                else:
                    attempted.append(ident)
                    outcomes[ident] = "unverified"
                    messages += before_unread
                visited += 1
                await asyncio.sleep(0.2)
            self.events.put({"kind": "progress", "index": index, "total": requested,
                             "processed": len(attempted), "messages": messages})

        # Verify with the server. No local optimistic unread_count=0 assignment.
        verification_error = None
        peers_to_verify = [ident for ident in attempted if not is_forum(self.dialogs.get(ident))]
        if peers_to_verify:
            try:
                await asyncio.sleep(0.5)
                # Prefer one small targeted read-only verification over a second
                # pagination of all dialogs. Fall back only for fake/older clients.
                fresh_verify = {}
                if callable(getattr(self.client, "__call__", None)):
                    fresh_verify = await self._op_refresh_unread_counts(peers_to_verify)
                else:
                    current = await self._fetch_dialogs()
                    active, _, self.excluded_reasons = split_active_dialogs(current)
                    self.dialogs = {str(d.id): d for d in active}
                for ident in peers_to_verify:
                    d = self.dialogs.get(ident)
                    if d is None or (fresh_peer_mode and ident not in fresh_verify):
                        remaining.append({"id": ident, "name": str(getattr(d, "name", ident))[:100], "unread": None})
                        outcomes[ident] = "missing_after"
                    elif (int(fresh_verify.get(ident, {}).get("unread", d.unread_count) or 0) > 0 or
                          bool(fresh_verify.get(ident, {}).get("unread_mark", getattr(getattr(d, "dialog", None), "unread_mark", False)))):
                        outcomes[ident] = "still_unread"
                        remaining.append({"id": ident, "name": str(d.name)[:100],
                                          "unread": int(fresh_verify.get(ident, {}).get("unread", d.unread_count) or 0),
                                          "marked_unread": bool(fresh_verify.get(ident, {}).get("unread_mark", getattr(getattr(d, "dialog", None), "unread_mark", False)))})
                    else:
                        verified += 1
                        outcomes[ident] = "verified"
                        if ident in fresh_verify:
                            d.unread_count = 0
                            raw_marker = getattr(d, "dialog", None)
                            if raw_marker is not None:
                                raw_marker.unread_mark = False
            except FloodWaitError as exc:
                verification_error = f"Telegram ограничил проверку результата на {int(exc.seconds)} сек."
                flood_wait_seconds = max(flood_wait_seconds, max(1, int(exc.seconds)))
                self._register_flood(flood_wait_seconds)
            except Exception as exc:
                self._proxy_network_failed(exc)
                verification_error = "Не удалось получить повторные счётчики: " + safe_error(exc)
        for ident in ids:
            outcomes.setdefault(ident, "pending")
        skipped = already_read + missing
        return {"requested": requested, "processed": len(attempted), "messages": messages,
                "skipped": skipped, "already_read": already_read, "missing": missing,
                "pending": requested - visited, "verified": verified,
                "remaining": remaining, "verification_error": verification_error,
                "errors": errors, "flood_wait_seconds": flood_wait_seconds,
                "cooldown_seconds": self._cooldown_remaining(),
                "dialogs": [dialog_info(d) for d in self.dialogs.values()],
                "outcomes": outcomes, "missing_details": missing_details,
                "preflight_mismatches": preflight_mismatches,
                "preflight_error": preflight_error,
                "forum_checked": forum_checked,
                "forum_topics_cleared": forum_topics_cleared,
                "forum_topics_remaining": forum_topics_remaining,
                "forum_details": forum_details,
                "forum_topics_uncertain": forum_topics_uncertain}

    async def _op_logout(self):
        if self.client:
            try:
                await _telegram_rpc(self.client.log_out())
            finally:
                await disconnect_client(self.client)
        self.client = None
        self.dialogs = {}
        self.excluded_reasons = {}
        self._avatar_account_id = None
        self.secrets.clear_session()
        if hasattr(self, "smart_connect"):
            self.smart_connect.authorized = False
            self.smart_connect.needs_switch = False
            self.smart_connect.label = ""
        return {"ok": True}

    async def _op_shutdown(self):
        if self.client:
            await disconnect_client(self.client)
        self.client = None
        return {"ok": True}

    def shutdown(self) -> None:
        if self.loop.is_closed() or not self.loop.is_running():
            return
        future = asyncio.run_coroutine_threadsafe(self._op_shutdown(), self.loop)
        try:
            future.result(timeout=4)
        except Exception:
            pass
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(timeout=2)


def code_delivery_info(sent) -> dict:
    """Safe UI labels extracted from MTProto SentCode, without exposing login tokens."""
    typ = type(getattr(sent, "type", None)).__name__
    next_typ = type(getattr(sent, "next_type", None)).__name__
    channels = {
        "SentCodeTypeApp": "telegram",
        "SentCodeTypeSms": "sms",
        "SentCodeTypeSmsWord": "sms",
        "SentCodeTypeSmsPhrase": "sms",
        "SentCodeTypeEmailCode": "email",
        "SentCodeTypeSetUpEmailRequired": "email_setup",
        "SentCodeTypeFragmentSms": "fragment",
        "SentCodeTypeCall": "call",
        "SentCodeTypeFlashCall": "call",
        "SentCodeTypeMissedCall": "call",
        "SentCodeTypeFirebaseSms": "official_mobile",
    }
    timeout = getattr(sent, "timeout", None)
    return {
        "delivery": channels.get(typ, "unknown"),
        "next_delivery": channels.get(next_typ, "unknown"),
        "wait_seconds": timeout if isinstance(timeout, int) and 0 <= timeout <= 3600 else None,
    }


def display_name(user) -> str:
    first = getattr(user, "first_name", "") or ""
    last = getattr(user, "last_name", "") or ""
    return " ".join((first, last)).strip() or getattr(user, "username", None) or "Telegram"


def dialog_info(dialog) -> dict:
    if dialog.is_user:
        # Telethon User.bot is the Telegram-provided account type flag.
        # Regular users and bots must never share the same visibility option.
        kind = "bot" if getattr(getattr(dialog, "entity", None), "bot", False) else "private"
    elif dialog.is_group:
        kind = "group"
    else:
        kind = "channel"
    return {"id": str(dialog.id), "name": str(dialog.name or "Без названия"),
            "kind": kind, "unread": int(dialog.unread_count or 0),
            "unread_mark": bool(getattr(getattr(dialog, "dialog", None), "unread_mark", False)),
            "is_forum": is_forum(dialog)}


def safe_error(exc: Exception) -> str:
    """Limit what is shown in the UI; do not forward unknown exception details."""
    name = type(exc).__name__
    if name == "AuthKeyDuplicatedError":
        return "Telegram аннулировал сессию из-за повторного использования ключа. Войдите заново"
    if session_invalidated(exc):
        return "Сессия Telegram недействительна. Выполните вход повторно"
    if isinstance(exc, (SmartConnectionError, ProxyConfigError)):
        return str(exc)[:240]
    if isinstance(exc, TelegramCooldownError):
        return f"Ограничение Telegram: пауза запросов ещё {exc.seconds} сек."
    if isinstance(exc, TelegramAuthorizationRequired):
        return "Telegram не подтвердил авторизацию. Подключитесь заново"
    known = {
        "PhoneCodeInvalidError": "Неверный код Telegram",
        "PhoneCodeExpiredError": "Срок действия кода истёк. Запросите новый",
        "PhoneNumberInvalidError": "Некорректный номер телефона",
        "PasswordHashInvalidError": "Неверный пароль двухэтапной аутентификации",
        "ApiIdInvalidError": "Неверные api_id или api_hash",
        "AuthKeyUnregisteredError": "Сессия устарела. Выполните вход повторно",
        "PhoneNumberFloodError": "Telegram ограничил запросы кодов. Не повторяйте сразу, попробуйте позже или вход по QR",
        "PhonePasswordFloodError": "Слишком много попыток входа. Подождите перед повтором",
        "PhoneNumberBannedError": "Telegram заблокировал этот номер телефона",
        "PhoneNumberAppSignupForbiddenError": "Для этого номера требуется вход через официальное приложение Telegram",
        "ApiIdPublishedFloodError": "Этот API ID заблокирован Telegram. Создайте собственный API ID",
        "UpdateAppToLoginError": "Telegram требует обновить приложение для входа",
        "SmsCodeCreateFailedError": "Telegram не смог создать SMS-код. Попробуйте вход по QR",
        "AuthRestartError": "Telegram требует заново начать вход",
        "FloodWaitError": "Telegram ограничил частоту запросов. Повторите позже",
        "ChannelPrivateError": "Нет доступа к каналу: он может быть закрытым или недоступным аккаунту",
        "UserBannedInChannelError": "Для аккаунта ограничен доступ к этому каналу",
        "PeerIdInvalidError": "Telegram не распознал идентификатор чата",
        "ChatAdminRequiredError": "Telegram требует права администратора для этого действия",
        "TimeoutError": "Тайм-аут соединения с Telegram",
        "ConnectionError": "Ошибка подключения к Telegram",
    }
    if name in known:
        return known[name]
    if isinstance(exc, ValueError):
        # Our own validation errors are whitelisted by origin of the caller.
        return str(exc)[:180]
    if isinstance(exc, RuntimeError) and str(exc) in (
        "Telegram не подтвердил отметку прочитанным",
        "Необходима авторизация Telegram", "Сначала подключитесь к Telegram API",
        "Сначала запросите код Telegram", "Telegram не вернул данные для кода. Попробуйте вход по QR"):
        return str(exc)
    return f"{name}. Проверьте соединение и настройки"
