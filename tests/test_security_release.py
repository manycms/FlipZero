"""Safety properties of Authenticode signing and release gate (mocked Win APIs)."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tools.windows_signing import (
    SigningError, authenticode_status, signing_command, signing_mode,
    sign_release_exes, verify_release_signatures,
)


class SigningPolicyTests(unittest.TestCase):
    def test_unsigned_build_not_misrepresented_as_signed(self):
        self.assertEqual(signing_mode({}), 'unsigned')
        self.assertIsNone(signing_command(Path('FlipZero.exe'), env={}))

    def test_conflicting_signing_methods_rejected(self):
        with self.assertRaises(SigningError):
            signing_mode({'FLIPZERO_SIGN_CERT_SHA1':'f'*40,
                          'FLIPZERO_ARTIFACT_SIGN_DLIB':'c:/a.dll'})

    def test_cert_fingerprint_validation(self):
        with self.assertRaises(SigningError):
            signing_command(Path('main.exe'), env={'FLIPZERO_SIGN_CERT_SHA1':'bad'},
                            signtool=Path('signtool.exe'))

    def test_cert_sign_command_contains_timestamp_and_sha256(self):
        cmd=signing_command(Path('FlipZero.exe'), env={'FLIPZERO_SIGN_CERT_SHA1':'A'*40},
                            signtool=Path('signtool.exe'))
        self.assertIn('/sha1', cmd)
        self.assertIn('A'*40, cmd)
        self.assertIn('/fd', cmd)
        self.assertIn('/td', cmd)
        self.assertIn('/tr', cmd)
        self.assertNotIn('/f', cmd)  # no PFX password in command line

    def test_artifact_signing_requires_two_real_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)
            (path/'dlib.dll').write_bytes(b'FAKE')
            (path/'metadata.json').write_text('{}')
            cmd=signing_command(path/'FlipZero.exe', env={
                'FLIPZERO_ARTIFACT_SIGN_DLIB':str(path/'dlib.dll'),
                'FLIPZERO_ARTIFACT_SIGN_METADATA':str(path/'metadata.json')
            }, signtool=Path('signtool.exe'))
            self.assertIn('/dlib',cmd)
            self.assertIn('/dmdf',cmd)

    def test_verification_requires_trusted_status_and_same_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)
            for name in ('FlipZero.exe','FlipZeroUpdater.exe'):
                (path/name).write_bytes(b'MZ')
            good=lambda exe: {'status':'Valid', 'subject':'CN=publisher', 'thumbprint':'B'*40}
            self.assertEqual(len(verify_release_signatures(path,inspector=good)), 2)
            for status in ('NotSigned', 'HashMismatch', 'UnknownError'):
                with self.subTest(status=status), self.assertRaises(SigningError):
                    verify_release_signatures(path, inspector=lambda _:dict(good(None),status=status))
            with self.assertRaisesRegex(SigningError,'same publisher'):
                verify_release_signatures(path,inspector=lambda p: dict(good(p),
                                    subject=('CN=other' if p.name.startswith('FlipZeroUpdater') else 'CN=publisher')))

    def test_real_windows_check_parses_status(self):
        result=SimpleNamespace(returncode=0,stdout=json.dumps({
            'status':'Valid','subject':'CN=dev','thumbprint':'C'*40}),stderr='')
        runner=Mock(return_value=result)
        obj=authenticode_status(Path('a.exe'),runner=runner,platform='nt')
        self.assertEqual(obj['status'],'Valid')
        self.assertEqual(obj['thumbprint'],'C'*40)
        self.assertEqual(runner.call_args.kwargs['env']['FLIPZERO_VERIFY_TARGET'],str(Path('a.exe').resolve()))

    def test_signing_must_fail_if_signtool_returns_nonzero(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/'FlipZero.exe').write_bytes(b'MZ')
            (root/'FlipZeroUpdater.exe').write_bytes(b'MZ')
            env={'FLIPZERO_SIGN_CERT_SHA1':'A'*40, 'FLIPZERO_SIGNTOOL':str(root/'signtool.exe')}
            (root/'signtool.exe').write_text('fake')
            with self.assertRaisesRegex(SigningError,'Code signing failed'):
                sign_release_exes(root, env=env, runner=lambda *a,**k:SimpleNamespace(
                    returncode=1,stdout='no',stderr='signing rejected'))


