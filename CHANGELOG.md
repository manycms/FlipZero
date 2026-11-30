# Changelog

## 1.7.2 (2026-11-30)

- Proxy Manager: direct/VPN, SOCKS5, MTProto classic/dd, Fake TLS (ee) and WEB proxy connection modes.
- Import Telegram proxy links, local lists and editable HTTPS sources; check up to 2,000 unique candidates, show progress and cancel checks.
- Configure a connection before Telegram login. Offline fallback candidates and last working proxy are available; public proxy use requires consent and is never guaranteed to work in every network.
- Local, SHA-256-verified asyncio python-socks dependency; no new install-time download is needed for this dependency.

## 1.7.1 (2026-11-30)

- Configure proxies before login; bundled offline candidates, TXT import and saved connection options.

## 1.7.0 (2026-11-30)

- Smart Connect: MTProto and SOCKS5, opt-in automatic selection, Telegram RPC checks and reconnection without replaying mark-read commands.

## 1.6.4 (2026-11-22)

- Optional usage statistics (off by default), with explicit consent in Settings.
- No chat names, Telegram IDs, message content or logs are sent to analytics.
- Reliable staging of both Windows executables, even if an old EXE is in use.

## 1.6.3

- Persistent last completed mark-read time and consistent footer across all screens.
- Separate status for manual/automatic operations and results with issues.

## 1.6.2

- Optional Authenticode signing and build version metadata for Windows executables.

## 1.6.1

- Context menu fixes, explicit confirmation for leaving or removing chats, protection checks and progress layout fixes.

## 1.6.0

- Signed update manifests, SHA-256 verification and a separate updater with backups.
- Support for Python 3.11–3.14 and Windows x64 builds.

## 1.5.x

- Forum-topic diagnostics, read-counter verification and Telegram cooldown handling.
- Windows tray integration, journal retention and export, improved chat list and filters.
- Separate visibility controls for bots and private conversations, new logo and settings switches.

## 1.4.x and earlier

- Virtual chat viewport, avatars, search, protection and hidden chats.
- Russian/English desktop interface, QR login, manual and automatic processing.

Earlier versions are historical application versions; this repository's first public release is v1.6.4.
