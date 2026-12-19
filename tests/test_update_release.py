from dataclasses import replace
import hashlib
from io import BytesIO
import json
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request
from zipfile import ZIP_DEFLATED, ZipExtFile, ZipFile

from update_release import (
    RELEASES_URL, Release, UpdateError, _ASSET_HOSTS, _ReleaseRedirect,
    check_for_update, download_update,
)


VERSION = '7.10.0'
ASSET_NAME = f'CS3_Inventory_Editor_v{VERSION}_Windows.zip'
ASSET_URL = f'{RELEASES_URL}/download/v{VERSION}/{ASSET_NAME}'
EXE_NAME = 'CS3_Inventory_Editor.exe'
EXE_DATA = b'MZ' + b'\x00' * 58 + b'\x40\x00\x00\x00PE\x00\x00'


def archive_bytes(entries):
    buffer = BytesIO()
    with ZipFile(buffer, 'w', compression=ZIP_DEFLATED) as package:
        for name, payload in entries:
            package.writestr(name, payload)
    return buffer.getvalue()


class ReleaseLookupTests(unittest.TestCase):
    def setUp(self):
        self.data = {
            'tag_name': f'v{VERSION}',
            'draft': False,
            'prerelease': False,
            'body': '## Исправления\n- Каталог\n\n## Fixes\n- Catalog',
            'assets': [{
                'name': ASSET_NAME,
                'state': 'uploaded',
                'browser_download_url': ASSET_URL,
                'digest': f'sha256:{"a" * 64}',
                'size': 100,
            }],
        }

    def check(self, current_version='7.9.9'):
        payload = json.dumps(self.data).encode('utf-8')
        with patch('update_release._open', return_value=BytesIO(payload)) as open_release:
            result = check_for_update(current_version)
        url, hosts = open_release.call_args.args
        self.assertIn('api.github.com', hosts)
        self.assertTrue(url.endswith('/releases/latest'))
        self.assertTrue(open_release.call_args.kwargs['metadata'])
        return result

    def test_numeric_version_order_and_release_notes(self):
        self.assertEqual(self.check(), Release(VERSION, self.data['body'], ASSET_URL, 'a' * 64, 100))
        self.assertIsNone(self.check('7.10.0'))
        self.assertIsNone(self.check('8.0.0'))

    def test_draft_and_prerelease_are_excluded(self):
        for status in ('draft', 'prerelease'):
            with self.subTest(status=status):
                self.data[status] = True
                self.assertIsNone(self.check())
                self.data[status] = False

    def test_bad_release_flags_do_not_masquerade_as_current_version(self):
        for value in (None, 'false', 0):
            with self.subTest(value=value), self.assertRaisesRegex(UpdateError, 'release information'):
                self.data['draft'] = value
                self.check()
        del self.data['draft']
        with self.assertRaisesRegex(UpdateError, 'release information'):
            self.check()

    def test_metadata_trickle_timeout_closes_response(self):
        response = BytesIO(json.dumps(self.data).encode('utf-8'))
        read_chunk = response.read1
        with patch.object(response, 'read1', side_effect=lambda n: read_chunk(1)), \
                patch('update_release._open', return_value=response), \
                patch('update_release.monotonic', side_effect=[0, 1, 1000]):
            with self.assertRaisesRegex(UpdateError, 'took too long'):
                check_for_update('7.9.9')
        self.assertTrue(response.closed)

    def test_new_release_requires_an_uploaded_named_asset(self):
        asset = self.data['assets'][0]
        for assets in ([], [asset, asset], [{**asset, 'state': 'starter'}]):
            with self.subTest(assets=assets):
                self.data['assets'] = assets
                with self.assertRaisesRegex(UpdateError, 'published Windows archive'):
                    self.check()

    def test_untrusted_or_unverifiable_metadata_is_rejected(self):
        asset = self.data['assets'][0]
        for key, value in (
            ('browser_download_url', 'https://github.com.evil.example/update.zip'),
            ('browser_download_url', 'https://github.com/someone/another-project/update.zip'),
            ('digest', None),
            ('digest', 'sha256:invalid'),
            ('size', True),
            ('size', 1024**3),
        ):
            with self.subTest(key=key, value=value):
                self.data['assets'] = [{**asset, key: value}]
                with self.assertRaises(UpdateError):
                    self.check()

    def test_http_and_json_errors_have_meaningful_results(self):
        with patch('update_release._open', return_value=BytesIO(b'<html>')):
            with self.assertRaisesRegex(UpdateError, 'invalid release information'):
                check_for_update('7.9.9')
        for code in (404, 429):
            with self.subTest(code=code):
                error = HTTPError('https://api.github.com', code, '', {}, BytesIO())
                with patch('update_release._open', side_effect=error):
                    if code == 404:
                        self.assertIsNone(check_for_update('7.9.9'))
                    else:
                        with self.assertRaisesRegex(UpdateError, 'HTTP 429'):
                            check_for_update('7.9.9')

    def test_redirect_is_limited_to_https_github_hosts(self):
        handler = _ReleaseRedirect(_ASSET_HOSTS)
        request = Request(ASSET_URL)
        trusted = 'https://release-assets.githubusercontent.com/github-production-release-asset/example'
        self.assertEqual(handler.redirect_request(request, None, 302, '', {}, trusted).full_url, trusted)
        for url in (
            'http://github.com/update.zip',
            'https://objects.githubusercontent.com.evil.example/update.zip',
            'https://github.com@evil.example/update.zip',
            'https://evil.example/update.zip',
        ):
            with self.subTest(url=url), self.assertRaisesRegex(UpdateError, 'unexpected URL'):
                handler.redirect_request(request, None, 302, '', {}, url)


class DownloadTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.destination = self.directory / 'Обновление.exe'
        self.entries = [('VERSION.txt', VERSION + '\n'), (EXE_NAME, EXE_DATA)]

    def download(self, payload, *, cancel=None, response=None, **changes):
        release = Release(VERSION, '', ASSET_URL, hashlib.sha256(payload).hexdigest(), len(payload))
        if response is None:
            response = BytesIO(payload)
        with patch('update_release._open', return_value=response):
            return download_update(replace(release, **changes), self.destination, cancel=cancel)

    def test_verified_archive_writes_only_the_exact_executable(self):
        self.download(archive_bytes(self.entries + [('../escape.exe', b'escape'), ('README.md', b'ignored')]))
        self.assertEqual(self.destination.read_bytes(), EXE_DATA)
        self.assertEqual(list(self.directory.iterdir()), [self.destination])

    def test_digest_covers_entire_executable_instead_of_archive(self):
        executable = EXE_DATA + b'x' * (300 * 1024)
        payload = archive_bytes([self.entries[0], (EXE_NAME, executable)])
        digest = self.download(payload)
        self.assertEqual(digest, hashlib.sha256(executable).hexdigest())
        self.assertEqual(self.destination.read_bytes(), executable)

    def test_cancellation_during_download_removes_partial_output(self):
        payload = archive_bytes(self.entries)
        cancel = Event()
        response = BytesIO(payload)
        read_chunk = response.read1

        def read_and_cancel(size):
            chunk = read_chunk(size)
            cancel.set()
            return chunk

        with patch.object(response, 'read1', side_effect=read_and_cancel):
            with self.assertRaisesRegex(UpdateError, 'cancelled'):
                self.download(payload, cancel=cancel, response=response)
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_cancellation_during_extraction_removes_partial_output(self):
        payload = archive_bytes(self.entries)
        cancel = Event()
        read_entry = ZipExtFile.read

        def read_and_cancel(source, size=-1):
            chunk = read_entry(source, size)
            if source.name == EXE_NAME:
                cancel.set()
            return chunk

        with patch.object(ZipExtFile, 'read', new=read_and_cancel):
            with self.assertRaisesRegex(UpdateError, 'cancelled'):
                self.download(payload, cancel=cancel)
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_digest_check_precedes_zip_parsing(self):
        with self.assertRaisesRegex(UpdateError, 'SHA-256'):
            self.download(b'invalid zip', sha256='0' * 64)
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_wrong_download_size_leaves_no_staging_file(self):
        payload = archive_bytes(self.entries)
        for size in (len(payload) - 1, len(payload) + 1):
            with self.subTest(size=size), self.assertRaisesRegex(UpdateError, 'larger|incomplete'):
                self.download(payload, size=size)
            self.assertEqual(list(self.directory.iterdir()), [])

    def test_invalid_archive_never_creates_destination(self):
        for payload, error in (
            (b'invalid zip', 'damaged'),
            (archive_bytes([('VERSION.txt', '6.9.0'), self.entries[1]]), 'does not match the release'),
            (archive_bytes([self.entries[0], ('../' + EXE_NAME, EXE_DATA)]), 'exactly one'),
            (archive_bytes([self.entries[0], (EXE_NAME, b'MZbad')]), 'valid executable'),
        ):
            with self.subTest(error=error), self.assertRaisesRegex(UpdateError, error):
                self.download(payload)
            self.assertEqual(list(self.directory.iterdir()), [])

    def test_existing_destination_is_preserved(self):
        self.destination.write_bytes(b'original')
        with self.assertRaisesRegex(UpdateError, 'already exists'):
            self.download(archive_bytes(self.entries))
        self.assertEqual(self.destination.read_bytes(), b'original')


if __name__ == '__main__':
    unittest.main()
