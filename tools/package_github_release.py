"""Package the exact verified Windows build without website or private keys."""
from __future__ import annotations
import hashlib
import json
from pathlib import Path
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from cleaner.version import APP_VERSION
from tools.build_windows import verify_exes


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def package(root: Path = ROOT) -> Path:
    stage = root / 'build' / 'release-stage'
    verify_exes(root, dist_dir=stage)
    receipt = json.loads((stage / 'build-receipt.json').read_text(encoding='utf-8'))
    if receipt.get('version') != APP_VERSION:
        raise ValueError('Build version mismatch')
    names = ('FlipZero.exe', 'FlipZeroUpdater.exe')
    for name in names:
        if receipt.get('sha256', {}).get(name) != digest(stage / name):
            raise ValueError(f'Build receipt mismatch: {name}')
    out = root / 'release-assets'
    out.mkdir(exist_ok=True)
    archive = out / f'FlipZero-{APP_VERSION}-win-x64.zip'
    with zipfile.ZipFile(archive, 'w', compression=zipfile.ZIP_DEFLATED) as z:
        for name in names:
            z.write(stage / name, name)
    with zipfile.ZipFile(archive) as z:
        if tuple(z.namelist()) != names or z.testzip() is not None:
            raise ValueError('ZIP verification failed')
        for name in names:
            if hashlib.sha256(z.read(name)).hexdigest() != receipt['sha256'][name]:
                raise ValueError(f'ZIP content mismatch: {name}')
    (out / 'SHA256SUMS.txt').write_text(f'{digest(archive)}  {archive.name}\n', encoding='ascii', newline='\n')
    changelog = (root / 'CHANGELOG.md').read_text(encoding='utf-8')
    block = changelog.split(f'## {APP_VERSION}', 1)
    if len(block) != 2:
        raise ValueError('Missing release changelog entry')
    notes = block[1].split('\n## ', 1)[0].split('\n', 1)[1].strip()
    (out / 'RELEASE_NOTES.md').write_text(f'''## What's new\n\n{notes}\n\n## Download for Windows\n\nDownload `{archive.name}`, extract both EXEs to the same folder, and run `FlipZero.exe`. Requires Windows 10/11 x64 and a Telegram account.\n\nVerify the ZIP against `SHA256SUMS.txt`. This GitHub build is not Authenticode-signed; Windows may show a SmartScreen warning.\n\nOfficial website: https://manycms.ru/flipzero/\n''', encoding='utf-8')
    return archive


if __name__ == '__main__':
    print(package())
