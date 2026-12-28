"""Telegram-only transports. No system proxy, no credentials in logs or feeds.

Auto mode is opt-in. The public feed is untrusted data, never executable code.
We validate addresses and secrets and require an actual Telegram RPC response.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import ipaddress
import json
import re
import random
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable

from .config import atomic_write, data_dir
from .security import _dpapi
from .proxy_bootstrap import BOOTSTRAP_LINKS
from .proxy_seed172 import EXTRA_LINKS

MODES = ("direct", "auto", "mtproto", "socks5")
MAX_LINK = 2048
MAX_FEED = 256 * 1024
MAX_CACHE = 2000
MAX_SOURCES = 24
DEFAULT_SOURCES = (
    "https://tgmtproxy.github.io/mtproxy/proxies.txt",
    "https://raw.githubusercontent.com/SoliSpirit/mtproto/master/verified.txt",
    "https://raw.githubusercontent.com/kort0881/telegram-proxy-collector/main/proxy_ru.txt",
)
AUTO_PARALLELISM = 6
# Bound imported/downloaded candidates, not an arbitrary eight-attempt search.
PROBE_TIMEOUT = 15
WEB_PROBE_TIMEOUT = 28
RECONNECT_SEARCH_TIMEOUT = 90
CACHE_TTL = 6 * 3600
BAD_TTL = 180
RECONNECT_COOLDOWN = 45
SOURCE_ROOTS = (
    "https://raw.githubusercontent.com/0xRadikal/Free-Telegram-Proxy/main/",
    "https://cdn.jsdelivr.net/gh/0xRadikal/Free-Telegram-Proxy@main/",
)
FEEDS = ("secure/tme.txt", "classic/tme.txt")


class ProxyConfigError(ValueError):
    """Only constant, non-secret-bearing error messages may be used here."""


class SmartConnectionError(RuntimeError):
    pass


class ConnectionCleanupError(SmartConnectionError):
    """The previous transport might still be alive; do not reuse its key."""

    def __init__(self):
        super().__init__("Не удалось закрыть старое соединение. Перезапустите FlipZero / Restart FlipZero to reconnect")


class SessionInvalidatedError(SmartConnectionError):
    """Telegram no longer recognizes a previously authorized session."""

    def __init__(self):
        super().__init__("Сессия Telegram недействительна. Выполните вход повторно / Sign in again")


def session_invalidated(exc: BaseException) -> bool:
    # AuthKeyNotFound is deliberately excluded: it may be temporary.
    return isinstance(exc, SessionInvalidatedError) or type(exc).__name__ in {
        "AuthKeyDuplicatedError", "AuthKeyUnregisteredError", "SessionRevokedError",
        "SessionExpiredError"}


class ScanStopped(Exception):
    pass


async def scan_wait(awaitable, stopped, timeout):
    """Cancel an active probe on request and wait for its cleanup."""
    task=asyncio.ensure_future(awaitable)
    deadline=time.monotonic()+timeout
    try:
        while not task.done():
            if stopped(): raise ScanStopped()
            if time.monotonic()>=deadline: raise TimeoutError()
            await asyncio.wait({task},timeout=.15)
        return task.result()
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)



@dataclass(frozen=True)
class Endpoint:
    kind: str
    host: str
    port: int
    secret: str = field(default="", repr=False)
    username: str = field(default="", repr=False)
    password: str = field(default="", repr=False)
    connect_ip: str = field(default="", repr=False, compare=False)

    def label(self) -> str:
        names = {"classic": "MTProto", "dd": "MTProto dd", "socks5": "SOCKS5", "ee": "Fake TLS", "web": "WEB"}
        return f"{names[self.kind]} · {self.host}:{self.port}"

    def link(self) -> str:
        if self.kind == "socks5":
            args = {"server": self.host, "port": self.port}
            if self.username or self.password:
                args.update(user=self.username, pass_=self.password)
                args["pass"] = args.pop("pass_")
            return "tg://socks?" + urllib.parse.urlencode(args)
        if self.kind == "web":
            return "tg://webproxy?" + urllib.parse.urlencode({"server": self.host, "secret": self.secret})
        return "tg://proxy?" + urllib.parse.urlencode(
            {"server": self.host, "port": self.port, "secret": self.secret})


@dataclass(frozen=True)
class ConnectOptions:
    mode: str = "direct"
    link: str = field(default="", repr=False)
    public_consent: bool = False
    sources: tuple[str, ...] = field(default=DEFAULT_SOURCES, repr=False)

    def validate(self) -> "ConnectOptions":
        sources = normalize_sources(self.sources)
        if self.mode not in MODES:
            raise ProxyConfigError("Unknown connection mode / Неизвестный режим подключения")
        if self.mode == "auto" and self.public_consent is not True:
            raise ProxyConfigError("Подтвердите использование публичных прокси / Confirm public proxy use")
        if self.mode in ("mtproto", "socks5"):
            endpoint = parse_proxy(self.link)
            if (endpoint.kind == "socks5") != (self.mode == "socks5"):
                raise ProxyConfigError("Тип ссылки не соответствует режиму подключения / Wrong proxy type")
            return ConnectOptions(self.mode, endpoint.link(), False, sources)
        return ConnectOptions(self.mode, "", self.mode == "auto", sources)


def _host(value: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 253:
        raise ProxyConfigError("Некорректный адрес прокси / Invalid proxy host")
    value = value.strip().strip("[]").rstrip(".")
    if not value or "%" in value:
        raise ProxyConfigError("Некорректный адрес прокси / Invalid proxy host")
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        pass
    try:
        value = value.encode("idna").decode("ascii").lower()
    except UnicodeError:
        raise ProxyConfigError("Некорректный адрес прокси / Invalid proxy host") from None
    if not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", x) for x in value.split(".")):
        raise ProxyConfigError("Некорректный адрес прокси / Invalid proxy host")
    # Ambiguous legacy numeric IPv4 spellings must not bypass IP validation.
    if re.fullmatch(r"[0-9.]+", value):
        raise ProxyConfigError("Некорректный IP-адрес / Invalid IP address")
    return value


def _port(value) -> int:
    if not re.fullmatch(r"[0-9]{1,5}", str(value)) or not 1 <= int(value) <= 65535:
        raise ProxyConfigError("Порт должен быть от 1 до 65535 / Invalid proxy port")
    return int(value)


def _secret(value: str) -> tuple[str, str]:
    if not isinstance(value, str) or not value or len(value) > 1024:
        raise ProxyConfigError("Некорректный secret MTProto / Invalid MTProto secret")
    # Hex and URL-safe base64 links are both used by Telegram.
    try:
        if re.fullmatch(r"[0-9a-fA-F]+", value) and len(value) % 2 == 0:
            raw = bytes.fromhex(value)
        else:
            if not re.fullmatch(r"[A-Za-z0-9_+/\-=]+", value):
                raise ValueError()
            raw = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
    except (ValueError, binascii.Error):
        raise ProxyConfigError("Некорректный secret MTProto / Invalid MTProto secret") from None
    if len(raw) == 16:
        return "classic", raw.hex()
    if len(raw) == 17 and raw[0] == 0xDD:
        return "dd", raw.hex()
    if len(raw) > 17 and raw[0] == 0xEE:
        try:
            domain = raw[17:].decode('ascii')
            if len(domain) > 180 or '.' not in domain or _host(domain) != domain.lower().rstrip('.'):
                raise ValueError()
            try:
                ipaddress.ip_address(domain)
            except ValueError:
                return 'ee', raw.hex()
        except (ValueError, UnicodeError):
            pass
        raise ProxyConfigError('Некорректный домен Fake TLS / Invalid Fake TLS domain')
    raise ProxyConfigError("Некорректный secret MTProto / Invalid MTProto secret")


def _auth(value: str) -> str:
    if not isinstance(value, str) or len(value.encode("utf-8")) > 255 or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ProxyConfigError("Некорректные данные SOCKS5 / Invalid SOCKS5 credentials")
    return value


def parse_proxy(link: str) -> Endpoint:
    if isinstance(link, str):
        link = link.strip(" \t\r\n\ufeff\u200b\u200c\u200d\u2060")
    if not isinstance(link, str) or not link or len(link) > MAX_LINK:
        raise ProxyConfigError("Вставьте ссылку на прокси / Paste a proxy link")
    try:
        u = urllib.parse.urlsplit(link.strip())
        if u.fragment:
            raise ValueError()
        if u.scheme == "socks5":
            if u.query or u.path not in ("", "/"):
                raise ValueError()
            return Endpoint("socks5", _host(u.hostname or ""), _port(u.port),
                            username=_auth(urllib.parse.unquote(u.username or "")),
                            password=_auth(urllib.parse.unquote(u.password or "")))
        if u.scheme == "tg" and u.netloc.lower() in ("proxy", "socks", "webproxy") and not u.path:
            kind = u.netloc.lower()
        elif u.scheme == "https" and u.netloc.lower() in ("t.me", "telegram.me") and u.path in ("/proxy", "/socks", "/webproxy"):
            kind = u.path[1:]
        else:
            raise ValueError()
        q = urllib.parse.parse_qs(u.query, keep_blank_values=True, max_num_fields=8, strict_parsing=True)
        if any(len(v) != 1 for v in q.values()):
            raise ValueError()
        if kind == 'webproxy':
            if set(q) != {'server','secret'}:
                raise ValueError()
            host = _host(q['server'][0])
            if '.' not in host:
                raise ProxyConfigError('WEB-прокси требует домен / WEB proxy requires a DNS hostname')
            try:
                ipaddress.ip_address(host)
            except ValueError:
                pass
            else:
                raise ProxyConfigError('WEB-прокси требует домен / WEB proxy requires a DNS hostname')
            mode, secret = _secret(q['secret'][0])
            if mode not in ('classic','dd'):
                raise ProxyConfigError('WEB-прокси не поддерживает ee / WEB proxy supports classic or dd secrets, not ee')
            return Endpoint('web',host,443,secret=secret)
        allowed = {"server", "port", "secret"} if kind == "proxy" else {"server", "port", "user", "pass"}
        if set(q) - allowed:
            raise ValueError()
        host, port = _host(q["server"][0]), _port(q["port"][0])
        if kind == "socks":
            return Endpoint("socks5", host, port, username=_auth(q.get("user", [""])[0]),
                            password=_auth(q.get("pass", [""])[0]))
        mode, secret = _secret(q["secret"][0])
        return Endpoint(mode, host, port, secret=secret)
    except ProxyConfigError:
        raise
    except (ValueError, KeyError, UnicodeError, TypeError):
        raise ProxyConfigError("Неверная ссылка на прокси / Invalid proxy link") from None


class ConnectionStore:
    """Separate DPAPI blob: never modify auth.dpapi or ordinary preferences."""
    def __init__(self, path: Path | None = None, crypt: Callable = _dpapi):
        self.path = path or data_dir() / "connection.dpapi"
        self.crypt = crypt

    def configured(self) -> bool:
        """No file means the user has not selected a transport yet."""
        return self.path.is_file()

    def load(self) -> ConnectOptions:
        if not self.path.exists():
            return ConnectOptions()
        try:
            data = json.loads(self.crypt(self.path.read_bytes(), False).decode("utf-8"))
            return ConnectOptions(data["mode"], data.get("link", ""), data.get("consent") is True, tuple(data.get("sources", DEFAULT_SOURCES))).validate()
        except Exception:
            # Never silently fall back to direct when encrypted proxy settings fail.
            raise SmartConnectionError("Настройки подключения повреждены. Выберите режим заново / Reconfigure connection") from None

    def save(self, options: ConnectOptions) -> None:
        options = options.validate()
        packed = json.dumps({"mode": options.mode, "link": options.link, "consent": options.public_consent, "sources": options.sources}).encode()
        atomic_write(self.path, self.crypt(packed, True))


@dataclass
class ProxyCache:
    updated: float = 0
    endpoints: list[Endpoint] = field(default_factory=list, repr=False)
    last: Endpoint | None = field(default=None, repr=False)


class CacheStore:
    def __init__(self, path: Path | None = None, crypt: Callable = _dpapi):
        self.path = path or data_dir() / "proxy-cache.dpapi"
        self.crypt = crypt

    def load(self) -> ProxyCache:
        try:
            obj = json.loads(self.crypt(self.path.read_bytes(), False).decode("utf-8"))
            last = parse_proxy(obj["last"]) if obj.get("last") else None
            return ProxyCache(float(obj["updated"]), parse_feed("\n".join(obj["links"][:MAX_CACHE])),
                              last if last and last.kind != "socks5" else None)
        except Exception:
            return ProxyCache()

    def _write(self, cache: ProxyCache) -> None:
        obj = {"updated": cache.updated, "links": [p.link() for p in cache.endpoints[:MAX_CACHE]],
               "last": cache.last.link() if cache.last else None}
        atomic_write(self.path, self.crypt(json.dumps(obj).encode(), True))

    def save(self, cache: ProxyCache) -> None:
        try:
            self._write(cache)
        except Exception:
            # A cache write failure cannot erase or break a working session.
            pass

    def import_file(self, path: Path) -> int:
        # Only bounded local plaintext data; no URL requests or executable content.
        try:
            with path.open("rb") as stream:
                raw = stream.read(MAX_FEED + 1)
            if len(raw) > MAX_FEED:
                raise ProxyConfigError("Список слишком большой / Proxy list too large")
            text = raw.decode("utf-8-sig")
        except (OSError, UnicodeError) as exc:
            raise ProxyConfigError("Не удалось прочитать список / Cannot read proxy list") from exc
        return self.import_text(text)

    def import_text(self, text: str) -> int:
        if len(text.encode("utf-8")) > MAX_FEED:
            raise ProxyConfigError("Proxy list too large")
        endpoints = parse_feed(text)
        if not endpoints:
            raise ProxyConfigError("Нет поддерживаемых публичных MTProto / WEB / No supported public MTProto links")
        if len(endpoints) > MAX_CACHE:
            raise ProxyConfigError(f"Proxy list exceeds {MAX_CACHE} unique entries")
        old = self.load()
        # Prioritise explicitly imported candidates; preserve the rest as alternatives.
        merged = list(dict.fromkeys(endpoints + old.endpoints))[:MAX_CACHE]
        self._write(ProxyCache(time.time(), merged, None))
        return len(endpoints)


def _public_ip(addr: str) -> bool:
    try:
        ip = ipaddress.ip_address(addr)
        return ip.version == 4 and ip.is_global and not ip.is_multicast and not ip.is_reserved
    except ValueError:
        return False


def parse_feed(text: str) -> list[Endpoint]:
    """No HTML, code, arbitrary destinations, SOCKS or malformed secrets in feeds."""
    seen: set[Endpoint] = set()
    out: list[Endpoint] = []
    for line in text.splitlines()[:10000]:
        try:
            line = line.strip(" \t\ufeff")
            if not line or line.startswith("#"):
                continue
            p = parse_proxy(line)
            if p.kind not in ("classic", "dd", "ee", "web") or p in seen:
                continue
            try:
                ipaddress.ip_address(p.host)
                if not _public_ip(p.host):
                    continue
            except ValueError:
                if "." not in p.host or p.host.endswith((".local", ".localhost", ".internal", ".lan")):
                    continue
            seen.add(p)
            out.append(p)
        except ProxyConfigError:
            continue
    return out


def bootstrap_candidates() -> list[Endpoint]:
    endpoints = parse_feed(BOOTSTRAP_LINKS + "\n" + EXTRA_LINKS)
    random.SystemRandom().shuffle(endpoints)
    return endpoints


def normalize_sources(entries) -> tuple[str,...]:
    if not isinstance(entries,(list,tuple)) or len(entries)>MAX_SOURCES:
        raise ProxyConfigError(f'Maximum {MAX_SOURCES} source URLs')
    result=[]
    for value in entries:
        if not isinstance(value,str): raise ProxyConfigError('Invalid list source')
        value=value.strip().lstrip('\ufeff')
        if not value or value.startswith('#'): continue
        try:
            u=urllib.parse.urlsplit(value)
            if (len(value)>2048 or any(ord(c)<33 or ord(c)>126 for c in value) or
                u.scheme!='https' or u.username or u.password or u.fragment or u.port not in (None,443)
                or not u.hostname or not u.path or u.path=='/'):
                raise ValueError()
            host=_host(u.hostname)
            if '.' not in host: raise ValueError()
            try:
                ipaddress.ip_address(host)
            except ValueError:
                if host.endswith(('.local','.localhost','.internal','.lan')): raise ValueError()
            else:
                if not _public_ip(host): raise ValueError()
            if value not in result: result.append(value)
        except (ValueError,TypeError):
            raise ProxyConfigError('Нужны публичные HTTPS-ссылки, по одной на строку / List sources must be public HTTPS URLs, one per line') from None
    return tuple(result)


def fetch_url(url: str) -> list[Endpoint]:
    from .proxy_https import request, resolve_host
    url=normalize_sources((url,))[0]
    u=urllib.parse.urlsplit(url)
    host=_host(u.hostname)
    ip=resolve_host(host)
    status,_,raw=request(host,ip,'GET',urllib.parse.urlunsplit(('', '', u.path, u.query, '')),
                        timeout=8,limit=MAX_FEED)
    if status!=200: raise ConnectionError('List source HTTP error')
    return parse_feed(raw.decode('utf-8-sig'))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # fixed, HTTPS-only feed endpoints


def fetch_feed(path: str) -> list[Endpoint]:
    if path.startswith("https://"):
        return fetch_url(path)
    if path not in FEEDS:
        raise ValueError("Unknown feed")
    opener = urllib.request.build_opener(_NoRedirect())
    for base in SOURCE_ROOTS:
        try:
            req = urllib.request.Request(base + path, headers={"User-Agent": "FlipZero-SmartConnect/1.7", "Accept": "text/plain"})
            with opener.open(req, timeout=6) as response:
                chunks = bytearray()
                deadline = time.monotonic() + 8
                while len(chunks) <= MAX_FEED:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Feed deadline exceeded")
                    # read1 returns one buffered/network chunk, not a blocking
                    # read for the entire (potentially slowly streamed) body.
                    chunk = response.read1(min(16384, MAX_FEED + 1 - len(chunks)))
                    if not chunk:
                        break
                    chunks.extend(chunk)
                raw = bytes(chunks)
            if len(raw) > MAX_FEED:
                continue
            result = parse_feed(raw.decode("utf-8"))
            if result:
                return result
        except (OSError, UnicodeError, ValueError, urllib.error.URLError):
            continue
    return []


async def resolve_public(p: Endpoint) -> Endpoint:
    """Pin a checked public address. Never allow downloaded feeds to access LAN."""
    try:
        ipaddress.ip_address(p.host)
        if not _public_ip(p.host):
            raise ProxyConfigError("Non-public automatic proxy")
        return p
    except ValueError as exc:
        if isinstance(exc, ProxyConfigError):
            raise
    loop = asyncio.get_running_loop()
    records = await asyncio.wait_for(loop.getaddrinfo(p.host, p.port, family=socket.AF_INET,
                                                     type=socket.SOCK_STREAM), 4)
    addresses = list(dict.fromkeys(r[4][0] for r in records))
    if not addresses or not all(_public_ip(addr) for addr in addresses):
        raise ProxyConfigError("Non-public automatic proxy")
    if p.kind == "web":
        return replace(p, connect_ip=addresses[0])
    return replace(p, host=addresses[0])


def client_kwargs(endpoint: Endpoint | None) -> dict:
    if endpoint is None:
        return {}
    if endpoint.kind == "socks5":
        # Explicit import makes the optional dependency visible to PyInstaller.
        # Refuse to connect rather than falling back to an unproxied client.
        from python_socks.async_.asyncio import Proxy  # noqa: F401
        return {"proxy": {"proxy_type": "socks5", "addr": endpoint.host, "port": endpoint.port,
                          "username": endpoint.username or None, "password": endpoint.password or None,
                          "rdns": True}}
    if endpoint.kind in ('ee','web'):
        from .proxy_transports import FakeTLSConnection, WebProxyConnection
        if endpoint.kind == 'ee':
            return {'connection': FakeTLSConnection, 'proxy': (endpoint.host,endpoint.port,endpoint.secret)}
        return {'connection': WebProxyConnection, 'proxy': (endpoint.host,443,endpoint.secret,endpoint.connect_ip)}
    from telethon import connection
    transport = (connection.ConnectionTcpMTProxyRandomizedIntermediate if endpoint.kind == "dd"
                 else connection.ConnectionTcpMTProxyAbridged)
    return {"connection": transport, "proxy": (endpoint.host, endpoint.port, endpoint.secret)}


def network_error(exc: BaseException) -> bool:
    return isinstance(exc, (OSError, TimeoutError, EOFError)) or type(exc).__name__ in {
        "ProxyError", "ProxyConnectionError", "ProxyTimeoutError", "IncompleteReadError",
        "ServerDisconnectedError", "ConnectionError", "InvalidBufferError", "InvalidChecksumError"}


async def disconnect_client(client) -> None:
    if client is not None:
        # A previous authenticated client must be disconnected before trying a new route.
        async def close():
            await asyncio.wait_for(client.disconnect(), timeout=6)
        task = asyncio.create_task(close())
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            # Stop/cancel must not abandon the transport and release the lock
            # while its connection is still alive.
            try:
                await task
            except (Exception, asyncio.CancelledError):
                raise ConnectionCleanupError() from None
            raise
        except Exception:
            raise ConnectionCleanupError() from None


async def open_client(endpoint: Endpoint | None, api_id: int, api_hash: str, session: str,
                      *, probe: bool = False):
    from telethon import TelegramClient, functions
    from telethon.sessions import StringSession
    try:
        client = TelegramClient(StringSession(session), api_id, api_hash,
                                receive_updates=not probe, request_retries=0 if probe else 2,
                                connection_retries=0 if probe else (1 if endpoint else 3), retry_delay=1,
                                timeout=8, flood_sleep_threshold=0, **client_kwargs(endpoint))
    except ValueError:
        raise SmartConnectionError("Неверные параметры подключения Telegram / Invalid connection parameters") from None
    try:
        async def handshake():
            await client.connect()
            # A TCP handshake is not evidence that the proxy relays Telegram.
            await client(functions.help.GetConfigRequest())
            return None if probe else await client.get_me()
        user = await asyncio.wait_for(handshake(), (28 if endpoint.kind == "web" else 15) if endpoint else 35)
        return client, user
    except BaseException as exc:
        try:
            await disconnect_client(client)
        except ConnectionCleanupError as close_error:
            # Keep definitive authorization failure even if cleanup also fails.
            if session and session_invalidated(exc):
                raise close_error from exc
            raise
        except asyncio.CancelledError:
            if session and session_invalidated(exc):
                raise exc
            raise
        if isinstance(exc, ValueError):
            raise SmartConnectionError("Ошибка параметров транспорта Telegram / Invalid transport parameters") from None
        raise


@dataclass
class Connected:
    client: object = field(repr=False)
    user: object = field(repr=False)
    label: str
    milliseconds: int
    endpoint: Endpoint | None = field(default=None, repr=False)
    attempts: int = 1


class SmartConnector:
    def __init__(self, cache_store: CacheStore | None = None, *, opener=open_client,
                 resolver=resolve_public, fetcher=fetch_feed, report=lambda _msg: None,
                 bootstrap=bootstrap_candidates):
        self.cache_store = cache_store or CacheStore()
        self.opener, self.resolver, self.fetcher, self.report = opener, resolver, fetcher, report
        self.bootstrap = bootstrap
        self.bad: dict[Endpoint, float] = {}
        self.active: Endpoint | None = None
        self.mode = "direct"
        self.options = ConnectOptions()
        self.authorized = False
        self.needs_switch = False
        self.retry_after = 0.0
        self.label = ""

    async def _download_candidates(self, sources):
        """Fetch independently of live probes; never mutate the cache from a background task."""
        from itertools import zip_longest
        limit = asyncio.Semaphore(4)
        async def fetch(url):
            async with limit:
                try:
                    return await asyncio.wait_for(asyncio.to_thread(self.fetcher, url), 15)
                except (OSError, TimeoutError, ValueError):
                    return []
        lists = await asyncio.gather(*(fetch(url) for url in sources))
        return list(dict.fromkeys(p for group in zip_longest(*lists)
                                  for p in group if p is not None))

    async def scan(self, options, api_id, api_hash, *, stopped=lambda: False, row=lambda item: None,
                   pasted=()):
        options=options.validate()
        if options.mode!='auto': raise ProxyConfigError('Choose automatic proxy mode')
        cache=self.cache_store.load()
        candidates=[]; successful_sources=0; failed_sources=0
        for i,url in enumerate(options.sources,1):
            if stopped(): break
            self.report(f'Списки / Lists: {i}/{len(options.sources)}')
            try:
                items=await scan_wait(asyncio.to_thread(self.fetcher,url),stopped,15)
                if items:
                    candidates.extend(items); successful_sources+=1
                else: failed_sources+=1
            except ScanStopped: break
            except (OSError,ValueError,TimeoutError): failed_sources+=1
        # All downloaded, pasted and cached candidates are eligible; never rely on feed claims.
        # Interleave downloaded sources at refresh time; preserve pasted and saved candidates.
        candidates=list(dict.fromkeys(list(pasted)+candidates+cache.endpoints+self.bootstrap()))
        truncated=max(0,len(candidates)-MAX_CACHE)
        candidates=candidates[:MAX_CACHE]
        ok=[]; checked=0
        try:
            for i,endpoint in enumerate(candidates,1):
                if stopped(): break
                self.report(f'Прокси / Proxy: {i}/{len(candidates)}: {endpoint.label()}')
                start=time.monotonic(); client=None; ms=None; status='failed'
                try:
                    actual=await scan_wait(self.resolver(endpoint),stopped,5)
                    client,_=await scan_wait(self.opener(actual,api_id,api_hash,'',probe=True),stopped,35)
                    ms=int((time.monotonic()-start)*1000); status='ok'
                except ScanStopped:
                    break
                except Exception as exc:
                    if not (network_error(exc) or isinstance(exc,ProxyConfigError)):
                        # Telegram FloodWait, invalid API credentials and programming errors stop the scan.
                        raise
                finally:
                    await disconnect_client(client)
                if status=='ok': ok.append((ms,endpoint))
                checked+=1
                item={'index':i,'total':len(candidates),'label':endpoint.label(),'status':status,'ms':ms}
                row(item)
                if i<len(candidates): await asyncio.sleep(.2)
        finally:
            if ok:
                ordered=[p for _,p in sorted(ok,key=lambda pair:pair[0])]
                # Preserve all candidates as fallback; successful entries are tried first.
                rest=[p for p in candidates if p not in ordered]
                self.cache_store.save(ProxyCache(time.time(),(ordered+rest)[:MAX_CACHE],ordered[0]))
            elif candidates and not stopped():
                self.cache_store.save(ProxyCache(time.time(),candidates,cache.last))
        return {'label':f'{len(ok)}/{checked}', 'checked':checked,'total':len(candidates),'working':len(ok),
                'sources_ok':successful_sources,'sources_failed':failed_sources,'cancelled':stopped(),
                'truncated':truncated,'milliseconds':min((ms for ms,_ in ok),default=0),'attempts':checked}

    def mark_failed(self) -> None:
        if self.active is not None:
            self.bad[self.active] = time.monotonic() + BAD_TTL
        self.needs_switch = True

    async def connect(self, options: ConnectOptions, api_id: int, api_hash: str, session: str,
                      *, probe: bool = False, refresh: bool = False,
                      require_authorized: bool = False, stopped=lambda: False) -> Connected:
        """Race temporary clients, then use the saved session on ONE route only.

        A probe must receive a Telegram RPC response. Cancellation owns all
        unfinished probes and closes any clients that won a completion race.
        Manual connection remains serial and never falls back to public proxies.
        """
        options = options.validate()
        if stopped():
            raise SmartConnectionError("Подключение остановлено / Connection stopped")
        if not probe:
            self.options, self.mode = options, options.mode
        task = asyncio.create_task(self._select_connection(options, api_id, api_hash, session,
                                     probe=probe, refresh=refresh, require_authorized=require_authorized))
        deadline = time.monotonic() + RECONNECT_SEARCH_TIMEOUT if require_authorized and options.mode == 'auto' else None
        try:
            while not task.done():
                if stopped():
                    raise SmartConnectionError("Подключение остановлено / Connection stopped")
                if deadline is not None and time.monotonic() >= deadline:
                    raise SmartConnectionError("Автопереподключение не удалось за 90 с. Запустите поиск вручную / Reconnect timed out")
                await asyncio.wait({task}, timeout=.1)
            if stopped():
                raise SmartConnectionError("Подключение остановлено / Connection stopped")
            result = task.result()
        except BaseException:
            if not task.done():
                task.cancel()
            outcome = (await asyncio.gather(task, return_exceptions=True))[0]
            if isinstance(outcome, Connected):
                await disconnect_client(outcome.client)
            elif isinstance(outcome, ConnectionCleanupError):
                raise outcome
            elif not probe and session and isinstance(outcome, Exception) and session_invalidated(outcome):
                raise outcome
            raise
        if not probe:
            self.active, self.label = result.endpoint, result.label
            self.authorized = result.user is not None
            self.needs_switch = False
            self.retry_after = 0.0
        self.report(f"Telegram OK · {result.label} · {result.milliseconds} ms")
        return result

    async def _select_connection(self, options, api_id, api_hash, session, *, probe, refresh, require_authorized):
        automatic = options.mode == 'auto'
        cache = self.cache_store.load() if automatic else ProxyCache()
        self.bad = {p: until for p, until in self.bad.items() if until > time.monotonic()}
        checked = set()
        candidates = []
        selected = None
        total = 0
        download = None
        refreshed = False

        def progress(active=0):
            self.report(f"Прокси: проверено {len(checked)} из {total}, одновременно {active} / "
                        f"Proxies: checked {len(checked)} of {total}, active {active}")

        async def dial(endpoint, *, temporary, pinned=None):
            start = time.monotonic()
            client = None
            try:
                actual = pinned if pinned is not None else endpoint
                if actual is not None and automatic and pinned is None:
                    async with asyncio.timeout(5):
                        actual = await self.resolver(endpoint)
                timeout = (WEB_PROBE_TIMEOUT if actual and actual.kind == 'web' else PROBE_TIMEOUT) if temporary else (
                    35 if actual is None else 32 if actual.kind == 'web' else 20)
                async with asyncio.timeout(timeout):
                    client, user = await self.opener(actual, api_id, api_hash,
                                                      '' if temporary else session, probe=temporary)
                if not temporary and (session or require_authorized) and user is None:
                    old, client = client, None
                    try:
                        await disconnect_client(old)
                    except ConnectionCleanupError as close_error:
                        raise close_error from SessionInvalidatedError()
                    except asyncio.CancelledError:
                        raise SessionInvalidatedError() from None
                    raise SessionInvalidatedError()
                label = actual.label() if actual else "Прямое подключение / Direct (VPN)"
                result = Connected(client, user, label, int((time.monotonic()-start)*1000), endpoint)
                client = None  # Ownership transfers to the selection loop.
                return result, actual
            except Exception as exc:
                # Probe keys are disposable and must never invalidate a user's
                # saved session. Only the authenticated handoff may do that.
                if temporary and session_invalidated(exc):
                    if automatic:
                        return None
                    raise SmartConnectionError("Не удалось проверить Telegram / Telegram probe failed") from None
                if automatic and (network_error(exc) or isinstance(exc, ProxyConfigError)):
                    if endpoint is not None and not probe:
                        self.bad[endpoint] = time.monotonic() + BAD_TTL
                    return None
                if network_error(exc):
                    raise SmartConnectionError("Не удалось подключиться к Telegram выбранным способом / Connection failed") from None
                raise
            finally:
                if client is not None:
                    await disconnect_client(client)

        async def race(batch):
            """Return the earliest successful probe(s), cancelling unfinished peers.

            A real session is never used here. If its later handoff fails, only
            completed failures are skipped; cancelled candidates remain eligible.
            """
            tasks = {asyncio.create_task(dial(p, temporary=True)): p for p in batch}
            pending = set(tasks)
            winners = []
            keep = None
            try:
                progress(len(pending))
                while pending:
                    done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                    # Observe all completed errors before accepting a success,
                    # including Telegram rate limits and invalid API credentials.
                    for job, endpoint in tasks.items():
                        if job not in done:
                            continue
                        value = job.result()
                        checked.add(endpoint)
                        if value is not None:
                            winners.append(value)
                    progress(len(pending))
                    if winners:
                        if probe:
                            keep = winners[0][0].client
                        break
                return winners
            finally:
                async def cleanup():
                    for job in tasks:
                        if not job.done():
                            job.cancel()
                    values = await asyncio.gather(*tasks, return_exceptions=True)
                    cleanup_error = None
                    for value in values:
                        if isinstance(value, tuple) and value[0].client is not keep:
                            try:
                                await disconnect_client(value[0].client)
                            except Exception as exc:
                                cleanup_error = cleanup_error or exc
                        elif isinstance(value, Exception) and not network_error(value):
                            cleanup_error = cleanup_error or value
                    if cleanup_error:
                        if keep is not None:
                            await disconnect_client(keep)
                        raise cleanup_error
                cleanup_task = asyncio.create_task(cleanup())
                try:
                    await asyncio.shield(cleanup_task)
                except asyncio.CancelledError:
                    # Even when Stop is clicked during loser cleanup, finish
                    # closing all probes before the operation reports completion.
                    try:
                        await cleanup_task
                    finally:
                        if keep is not None:
                            await disconnect_client(keep)
                    raise

        def available():
            return [p for p in candidates if p not in checked and (probe or p not in self.bad)]

        def remember(result):
            nonlocal selected
            selected = result
            result.attempts = max(1, len(checked))
            if not probe and automatic:
                cache.endpoints = list(dict.fromkeys([result.endpoint] + candidates))[:MAX_CACHE]
                cache.last = result.endpoint
                if refreshed or not cache.updated:
                    cache.updated = time.time()
                self.cache_store.save(cache)
            return result

        async def absorb_sources():
            nonlocal download, refreshed, candidates, total
            incoming = await download
            download = None
            if incoming:
                # Preserve local/imported candidates and alternate sources rather
                # than letting a single large source consume the entire budget.
                from itertools import zip_longest
                refreshed = True
                merged = [p for group in zip_longest(incoming, candidates) for p in group if p is not None]
                # Preserve the order of completed routes and prioritize fresh
                # eligible candidates without losing the completed count.
                completed = [p for p in candidates if p in checked]
                candidates = [p for p in dict.fromkeys(completed + merged)
                              if p in checked or probe or p not in self.bad][:MAX_CACHE]
                total = len(candidates)
            else:
                self.report("Онлайн-списки недоступны, продолжаем локальный поиск / Online lists unavailable")

        if not automatic:
            endpoint = parse_proxy(options.link) if options.mode != 'direct' else None
            self.report("Подключение к Telegram / Connecting to Telegram")
            result, _ = await dial(endpoint, temporary=probe)
            return result

        # First use the last authenticated working route (if any), without a
        # throwaway probe. This is safe because the worker disconnected its old client.
        # Never silently open a direct connection when auto mode is selected.
        from itertools import zip_longest
        seeds = list(self.bootstrap())
        local = list(cache.endpoints)
        first = local[:AUTO_PARALLELISM] if local else seeds[:AUTO_PARALLELISM]
        if local:
            rest = [p for group in zip_longest(seeds, local[AUTO_PARALLELISM:]) for p in group if p is not None]
        else:
            rest = seeds[AUTO_PARALLELISM:]
        candidates = list(dict.fromkeys(([cache.last] if cache.last and not refresh else []) + first + rest))[:MAX_CACHE]
        if not probe:
            candidates = [p for p in candidates if p not in self.bad]
        total = len(candidates)
        try:
            if cache.last and not refresh and (probe or cache.last not in self.bad):
                self.report("Последний рабочий прокси / Last working proxy")
                value = await dial(cache.last, temporary=probe)
                checked.add(cache.last)
                if value:
                    return remember(value[0])
            first_wave = True
            while True:
                if download is not None and download.done():
                    await absorb_sources()
                batch = available()[:AUTO_PARALLELISM]
                if not batch:
                    if first_wave:
                        first_wave = False
                        if options.sources:
                            self.report("Загрузка источников прокси / Loading proxy lists")
                            download = asyncio.create_task(self._download_candidates(options.sources))
                    if download is not None:
                        await absorb_sources()
                        continue
                    break
                winners = await race(batch)
                if winners:
                    if probe:
                        return remember(winners[0][0])
                    for found, pinned in winners:
                        self.report(f"Прокси найден: {found.endpoint.label()} / Proxy found. Connecting")
                        # All parallel temporary clients are closed. Only now is
                        # the real session used, serially, on the pinned endpoint.
                        value = await dial(found.endpoint, temporary=False, pinned=pinned)
                        if value:
                            return remember(value[0])
                if first_wave:
                    first_wave = False
                    if options.sources:
                        download = asyncio.create_task(self._download_candidates(options.sources))
            if refreshed and not probe:
                cache.endpoints, cache.updated = candidates, time.time()
                self.cache_store.save(cache)
            raise SmartConnectionError(f"Рабочий прокси не найден (проверено: {len(checked)} из {total}) / No working proxy found")
        finally:
            if download is not None:
                download.cancel()
                try:
                    await asyncio.gather(download, return_exceptions=True)
                except BaseException:
                    if selected is not None:
                        await disconnect_client(selected.client)
                    raise
