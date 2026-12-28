# Changelog

## 1.7.7 (2026-12-28) - QR login and 2FA

- Show a compact dedicated password screen when Telegram requires two-step verification after QR or phone sign-in.
- Arm the QR confirmation waiter before presenting the token, respect its real expiry and bound stalled finalization.
- Display unsuccessful QR outcomes next to the code and in the footer; surface authorization failures explicitly.

## 1.7.6 (2026-12-27) - Telegram session recovery

- Handle invalidated Telegram authorization keys separately from proxy/network failures. Stop account operations, clear only the invalid DPAPI-protected session, and require an explicit new sign-in.
- Detect authorization loss from the tray heartbeat and background operations. Show the sign-in requirement in the window and tray; keep saved API credentials and preferences.
- Stop route changes if a previous transport cannot be closed; require a full restart rather than reusing the authorization key. Keep temporary proxy probes separate from the account.

## 1.7.5 (2026-12-03) - Live tray connection status

- Four matching tray icons indicate disconnected (gray), connecting or reconnecting (yellow), connected (green) and connection error (red).
- Show a localized connection and automation status in the tray tooltip, without exposing credentials or account details.
- Confirm the initial chat snapshot before showing a healthy connection; detect connection loss while the window is hidden, including when automation is disabled.
- Check idle Telegram connectivity every 90 seconds with a bounded 10-second timeout. Foreground operations take priority; respect Telegram cooldowns and avoid duplicate tray icons.
- Add regression tests for connection transitions, background probes and native icon updates; retain existing proxy settings, protected chats and local dependencies.

## 1.7.4 (2026-12-02) - Connection recovery

- Includes the Smart Connect improvements in 1.7.3: six concurrent proxy probes, first successful Telegram route selected immediately, no eight-attempt limit, and one main connect/stop action.
- Bound stalled Telegram RPCs to 20 seconds, including the first dialog snapshot; paginated loading has a 120-second total budget and progress reporting.
- Recover automatically from a stalled proxy and retry the read-only dialog snapshot once. Never replay write operations.
- Keep last known counters and selection settings on failure; display loading/unknown rather than a false zero at first startup.
- Retry a transient automatic-proxy snapshot failure after a pause; avoid starting long searches from background counter refreshes.

## 1.7.3 (2026-12-02) - Smart Connect

- Automatic connection checks up to six proxy candidates concurrently, uses the first Telegram-confirmed route, and stops other probes before authenticating.
- Removed the eight-attempt cap. Actual checked/available counts are shown; the list remains bounded to 2,000 unique candidates.
- One main connect/stop action. Editable HTTPS sources, TXT import and optional full-list diagnostics remain in advanced settings.
- Existing sessions, consent, proxy settings, all supported transports and offline dependencies are preserved.
- Automatic background reconnect has a 90-second search budget; the explicit connection action can continue through the candidate list until stopped.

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
