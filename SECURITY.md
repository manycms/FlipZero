# Security policy

Report suspected vulnerabilities privately using GitHub's [private vulnerability reporting](https://github.com/manycms/FlipZero/security/advisories/new), if enabled. If it is unavailable, contact the project maintainer privately through the [official website](https://manycms.ru/flipzero/). Do not post secrets in public issues.

Never attach Telegram API Hashes, login codes, session strings, `auth.dpapi`, private signing keys, certificates, account identifiers or unredacted logs. Include the version, a minimal reproduction, and expected versus actual behavior.

## Application behavior

- The application stores API credentials and session strings in a Windows DPAPI-encrypted local file under `%LOCALAPPDATA%/FlipZero`.
- Mark-read passes only operate on explicitly selected, eligible chats; protected and hidden chats are excluded. Explicit leave/delete actions are separate and require confirmation.
- Telegram rate limits are observed. Read operations are verified where supported.
- Optional telemetry is disabled by default; its limited data fields and destination can be inspected in `cleaner/telemetry.py`.
- The update client embeds only an Ed25519 **public** verification key. It verifies the official HTTPS manifest signature, archive hash and size before installation. Private release keys are never required for building the application.
- GitHub CI builds are unsigned unless a legitimate signing configuration is provided separately. The Windows reputation warning and the update manifest signature are different mechanisms.

## Proxy connections

Public proxy selection requires explicit consent. Proxy operators may observe connection metadata such as IP addresses and timing. Telegram sessions and credentials are kept local; proxy settings and cached candidates are stored in separate DPAPI-protected files. A proxy failure does not silently authorize direct fallback. HTTPS source and WEB relay requests validate certificates. Public proxy candidates are not endorsements or a guarantee of connectivity.
