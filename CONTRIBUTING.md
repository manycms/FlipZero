# Contributing

Bug reports and small, focused pull requests are welcome. Please describe the Windows version, FlipZero version, reproduction steps and expected behavior. Use fictional data in screenshots, and never attach sessions, API credentials or logs containing private information.

## Development

Use Windows 10/11 x64 with Python 3.11–3.14. Install dependencies with `python -m pip install -r requirements-build.txt`, run `python main.py`, and execute `python -m pytest -q tests` before submitting a change. Regression tests use fake Telegram clients rather than a live account.

Keep the selected/protected/hidden rules intact; never bypass Telegram limits or introduce automatic destructive operations. Keep UI updates on Tk's main thread. New network behavior should be explicit and documented.

For changes to the release version, update `cleaner/version.py`, the version-specific tests and `CHANGELOG.md`. The GitHub workflow verifies tests and both EXEs before making a release. No website deployment credentials are needed.
