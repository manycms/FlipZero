"""Platform-independent tests for the Windows build plan."""
import importlib.util
import tempfile
import unittest
from pathlib import Path

PATH = Path(__file__).resolve().parent.parent / 'tools' / 'build_windows.py'
spec = importlib.util.spec_from_file_location('fz_build_windows', PATH)
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


class BuildPlanTests(unittest.TestCase):
    def test_supported_versions(self):
        for v in [(3, 11), (3, 12), (3, 13), (3, 14)]:
            builder.check_python(v, windows=True, bits=64)
        for v in [(3, 10), (3, 15)]:
            with self.assertRaises(builder.BuildError):
                builder.check_python(v, windows=True, bits=64)
        with self.assertRaises(builder.BuildError):
            builder.check_python((3, 12), windows=True, bits=32)

    def test_version_file_mentions_real_version_without_fake_publisher(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            (root / 'cleaner').mkdir()
            (root / 'cleaner' / 'version.py').write_text('APP_VERSION="1.6.4"')
            files=builder.write_version_resources(root)
            for f in files:
                content=f.read_text()
                self.assertIn('1,6,4,0',content)
                self.assertNotIn('CompanyName',content)
                compile(content,str(f),'eval')

    def test_requires_windows(self):
        with self.assertRaises(builder.BuildError):
            builder.check_python((3, 12), windows=False, bits=64)

    def test_builds_both_executables(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            steps = builder.build_commands(root / '.venv' / 'Scripts' / 'python.exe', root)
            self.assertEqual(len(steps), 4)
            self.assertEqual(steps[1][0], 'Verify dependency consistency')
            self.assertEqual(steps[2][0], 'Build FlipZero.exe')
            self.assertEqual(steps[3][0], 'Build FlipZeroUpdater.exe')
            self.assertIn('--windowed', steps[2][1])
            self.assertIn('--onefile', steps[3][1])
            self.assertIn('assets;assets', steps[2][1])

    def test_launcher_accepts_python_314(self):
        root = PATH.parent.parent
        cmd = (root / 'build-exe.bat').read_text(encoding='utf-8')
        self.assertIn('py -3.14 -c', cmd)
        self.assertIn(':python314', cmd)
        self.assertIn('goto python314', cmd)
        self.assertIn('<= (3,14)', cmd)

    def test_pyinstaller_supports_314(self):
        root = PATH.parent.parent
        requirements = (root / 'requirements-build.txt').read_text(encoding='utf-8')
        self.assertIn('pyinstaller>=6.18,<7', requirements)

    def test_rejects_incomplete_source(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(builder.BuildError):
                builder.check_sources(Path(d))

    def test_rejects_stale_or_invalid_outputs(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / 'dist').mkdir()
            for n in ('FlipZero.exe', 'FlipZeroUpdater.exe'):
                (root / 'dist' / n).write_bytes(b'MZ')
            with self.assertRaises(builder.BuildError):
                builder.verify_exes(root)


if __name__ == '__main__':
    unittest.main()


def test_builder_uses_separate_output_for_release_build():
    import tempfile
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        stage = root / 'build' / 'release-stage'
        steps = builder.build_commands(root / '.venv' / 'Scripts' / 'python.exe', root, dist_dir=stage)
        for _, cmd in steps[2:]:
            assert '--distpath' in cmd
            assert cmd[cmd.index('--distpath') + 1] == str(stage)


def test_locked_old_dist_does_not_block_release(monkeypatch):
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        stage = root / 'build' / 'release-stage'
        stage.mkdir(parents=True)
        dist = root / 'dist'
        dist.mkdir()
        for name in ('FlipZero.exe', 'FlipZeroUpdater.exe'):
            (dist / name).write_bytes(b'MZold')
            (stage / name).write_bytes(b'MZnew')
        (dist / 'build-receipt.json').write_text('old receipt')
        (stage / 'build-receipt.json').write_text('new receipt')
        def locked(src, dst):
            raise PermissionError(13, 'Access denied', str(dst))
        monkeypatch.setattr(builder.os, 'replace', locked)
        ok, message = builder.synchronize_dist(root, stage)
        assert not ok and 'staged EXEs' in message
        assert (stage / 'build-receipt.json').read_text() == 'new receipt'
        assert (stage / 'FlipZero.exe').read_bytes() == b'MZnew'
        assert not (dist / 'build-receipt.json').exists()
        assert not list(dist.glob('*.new'))


def test_successful_sync_preserves_new_receipt():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        stage = root / 'build' / 'release-stage'
        stage.mkdir(parents=True)
        for name in ('FlipZero.exe', 'FlipZeroUpdater.exe'):
            (stage / name).write_bytes(b'MZnew')
        (stage / 'build-receipt.json').write_text('new receipt')
        ok, _ = builder.synchronize_dist(root, stage)
        assert ok
        assert (root / 'dist' / 'FlipZero.exe').read_bytes() == b'MZnew'
        assert (root / 'dist' / 'FlipZeroUpdater.exe').read_bytes() == b'MZnew'
        assert (root / 'dist' / 'build-receipt.json').read_text() == 'new receipt'


