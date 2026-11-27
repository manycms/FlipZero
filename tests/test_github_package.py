import json
from pathlib import Path
import zipfile
import pytest
from cleaner.version import APP_VERSION
from tools.package_github_release import package, digest


def test_package_is_exact_and_rejects_modified_binary(tmp_path):
    stage = tmp_path / 'build' / 'release-stage'
    stage.mkdir(parents=True)
    names = ('FlipZero.exe', 'FlipZeroUpdater.exe')
    for name in names:
        (stage / name).write_bytes(b'MZ' + b'x' * (1024 * 1024))
    receipt = {'version': APP_VERSION, 'sha256': {name: digest(stage / name) for name in names}}
    (stage / 'build-receipt.json').write_text(json.dumps(receipt))
    (tmp_path / 'CHANGELOG.md').write_text(f'# Changelog\n\n## {APP_VERSION}\n\n- Test\n')
    archive = package(tmp_path)
    with zipfile.ZipFile(archive) as z:
        assert tuple(z.namelist()) == names
        assert z.testzip() is None
    assert (archive.parent / 'SHA256SUMS.txt').read_text().split()[0] == digest(archive)
    (stage / names[0]).write_bytes(b'MZ' + b'y' * (1024 * 1024))
    with pytest.raises(ValueError, match='receipt mismatch'):
        package(tmp_path)
