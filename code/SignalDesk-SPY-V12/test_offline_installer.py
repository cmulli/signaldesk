import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import install_offline_pillow as installer


class OfflineInstallerTests(unittest.TestCase):
    def test_all_supported_windows_wheels_have_verified_bytes_and_valid_zip(self):
        import zipfile
        folder = Path(__file__).parent / 'offline-wheels'
        cases = [(minor, False) for minor in range(10, 15)] + [(13, True), (14, True)]
        for minor, threaded in cases:
            name = installer.wheel_name((3, minor), 'win-amd64', 'cpython', threaded)
            with self.subTest(name=name):
                path = installer.verify_wheel(folder, name)
                with zipfile.ZipFile(path) as archive:
                    self.assertIsNone(archive.testzip())
                    self.assertTrue(any('LICENSE' in n for n in archive.namelist()))

    def test_unsupported_runtime_is_explicit(self):
        for version, platform, implementation in [((3,9),'win-amd64','cpython'),
                ((3,15),'win-amd64','cpython'), ((3,12),'win32','cpython'),
                ((3,12),'win-arm64','cpython'), ((3,12),'win-amd64','pypy')]:
            with self.subTest(version=version, platform=platform, implementation=implementation):
                with self.assertRaises(RuntimeError):
                    installer.wheel_name(version,platform,implementation)

    def test_modified_wheel_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); name = 'test.whl'
            (root/name).write_bytes(b'bad')
            (root/'SHA256.json').write_text(json.dumps([{'filename':name,'size':3,
                'sha256':hashlib.sha256(b'yes').hexdigest()}]))
            with self.assertRaisesRegex(RuntimeError,'checksum'):
                installer.verify_wheel(root,name)

    def test_missing_manifest_entry_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);(root/'SHA256.json').write_text('[]')
            with self.assertRaises(RuntimeError):installer.verify_wheel(root,'unknown.whl')

    def test_installer_cannot_fetch_index_or_dependencies(self):
        args=installer.pip_command(Path('C:/V11/offline-wheels/test.whl'))
        for flag in ['--isolated','--no-index','--no-deps','--only-binary=:all:',
                     '--disable-pip-version-check','--no-cache-dir']:
            self.assertIn(flag,args)
        self.assertEqual(args[-1],'C:/V11/offline-wheels/test.whl')

    def test_existing_functional_renderer_skips_install(self):
        with patch.object(installer.subprocess,'run',return_value=subprocess.CompletedProcess([],0,'ready','')) as run:
            self.assertEqual(installer.main(),0)
            self.assertEqual(run.call_count,1)

    def test_failed_install_does_not_report_success(self):
        results=[subprocess.CompletedProcess([],1,'','missing'),subprocess.CompletedProcess([],7)]
        with patch.object(installer.subprocess,'run',side_effect=results), \
             patch.object(installer,'wheel_name',return_value='test.whl'), \
             patch.object(installer,'verify_wheel',return_value=Path('test.whl')):
            self.assertEqual(installer.main(),7)

    def test_post_install_png_check_is_required(self):
        results=[subprocess.CompletedProcess([],1,'','missing'),subprocess.CompletedProcess([],0),
                 subprocess.CompletedProcess([],4)]
        with patch.object(installer.subprocess,'run',side_effect=results), \
             patch.object(installer,'wheel_name',return_value='test.whl'), \
             patch.object(installer,'verify_wheel',return_value=Path('test.whl')):
            self.assertEqual(installer.main(),4)


if __name__=='__main__':unittest.main()
