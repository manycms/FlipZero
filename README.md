<p align="center">
  <img src="assets/FlipZero-256.png" width="96" alt="FlipZero logo">
</p>
<h1 align="center">FlipZero</h1>
<p align="center"><b>Clear unread counters in selected Telegram chats and channels.</b><br>Keep the conversations you care about unread.</p>
<p align="center">
  <a href="https://github.com/manycms/FlipZero/releases/latest"><img alt="Latest release" src="https://img.shields.io/github/v/release/manycms/FlipZero?label=download"></a>
  <a href="https://github.com/manycms/FlipZero/releases"><img alt="Downloads" src="https://img.shields.io/github/downloads/manycms/FlipZero/total"></a>
  <a href="https://github.com/manycms/FlipZero/stargazers"><img alt="Stars" src="https://img.shields.io/github/stars/manycms/FlipZero"></a>
  <img alt="Windows 10 and 11" src="https://img.shields.io/badge/Windows-10%20%7C%2011-blue">
  <a href="LICENSE"><img alt="MIT" src="https://img.shields.io/badge/license-MIT-green"></a>
</p>
<p align="center"><a href="https://github.com/manycms/FlipZero/releases/latest"><b>Download for Windows</b></a> · <a href="https://manycms.ru/flipzero/">Website</a> · <a href="README.ru.md">Русский</a></p>
<p align="center"><img src="screenshots/screen-chats.png" alt="FlipZero chat list using fictional demonstration data" width="860"></p>
<p align="center"><sub>Application interface with fictional demonstration data. No real Telegram account was used to make these screenshots.</sub></p>

## Why FlipZero?

I subscribe to Telegram channels that I don't need to read every day. Instead of opening each one just to clear its unread counter, I select the channels once and let FlipZero mark them as read. Work and personal conversations can be protected from that operation.

## What it does

- Select channels, groups and optionally personal chats or bots; protected and hidden chats are excluded from mark-read passes.
- Mark selected chats as read manually, or automatically at a chosen interval while FlipZero is running.
- Check unread counters and forum topics, view operation results in the local journal, and export the journal.
- Run in the Windows notification area, with optional Windows startup. The tray icon and tooltip show disconnected (gray), connecting or reconnecting (yellow), connected (green) and connection error (red). Connection monitoring continues while the window is hidden, even when automatic marking is disabled.
- Use English or Russian, with light and dark themes.
- Configure Smart Connect before login: direct/VPN, SOCKS5, MTProto classic/dd, Fake TLS and WEB proxy transports; import proxy links or lists and check availability. Public proxy use is opt-in and connectivity depends on your network.

<p align="center">
  <img src="screenshots/screen-dashboard.png" alt="Dashboard with demo counters" width="49%">
  <img src="screenshots/screen-automation.png" alt="Automation settings" width="49%">
</p>

## Download and start

1. Download `FlipZero-<version>-win-x64.zip` from [Releases](https://github.com/manycms/FlipZero/releases/latest), or use the [official website](https://manycms.ru/flipzero/).
2. Extract both EXE files to the same folder and run `FlipZero.exe`.
3. Get your own Telegram API ID and API Hash at [my.telegram.org](https://my.telegram.org/). Enter them in FlipZero and authorize with Telegram. Never share credentials or login codes.
4. Select the chats you want to mark as read. Protect important conversations. Click the mark-read button.

**Requirements:** Windows 10 or 11 (64-bit), internet access and your Telegram account. Telegram Desktop is not required. No channel administrator rights are needed. GitHub builds without a code-signing certificate may trigger Windows SmartScreen warnings; verify the ZIP checksum before running it.

## Privacy and safety

Mark-read operations do not delete messages. Separate context-menu commands for leaving or removing conversations have confirmation and are not part of automation. Selected, hidden and protected chat settings are stored locally. API credentials and Telegram sessions are encrypted with Windows DPAPI. The application connects to Telegram directly or through the configured proxy; it is not an official Telegram product.

Optional Pulse usage statistics are off by default. If enabled, the application sends a random installation ID, version, event type and limited run metadata to the official website, without Telegram IDs, chat names, message content or logs. Updates use the official site's signed manifest and verify the archive. See [SECURITY.md](SECURITY.md) for details.

## Build from source

On Windows x64, install Python 3.11–3.14. Run `install.bat`, then `start.bat` to run the application from source. To build both executables, run `build-exe.bat`. The build logs are local; the verified files are staged in `build/release-stage/` and copied to `dist/` when possible.

```powershell
python -m tools.offline_build_dependencies
python -m pytest -q tests
```

[Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [MIT License](LICENSE)

If FlipZero is useful to you, a star helps others find it.
