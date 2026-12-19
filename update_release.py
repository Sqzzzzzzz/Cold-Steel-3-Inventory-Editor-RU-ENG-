"""Read and verify Windows updates from the project's public GitHub releases."""

from dataclasses import dataclass
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import stat
import tempfile
from threading import Event
from time import monotonic
from typing import BinaryIO
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zipfile import BadZipFile, ZipFile, ZipInfo
import zlib


_REPOSITORY = 'Sqzzzzzzz/Cold-Steel-3-Inventory-Editor-RU-ENG-'
RELEASES_URL = f'https://github.com/{_REPOSITORY}/releases'
_LATEST_URL = f'https://api.github.com/repos/{_REPOSITORY}/releases/latest'
_ASSET_HOSTS = frozenset(('github.com', 'release-assets.githubusercontent.com', 'objects.githubusercontent.com'))
_EXECUTABLE = 'CS3_Inventory_Editor.exe'
_VERSION = re.compile(r'v?((?:0|[1-9][0-9]{0,8})\.(?:0|[1-9][0-9]{0,8})\.(?:0|[1-9][0-9]{0,8}))')
_SHA256 = re.compile(r'[0-9a-f]{64}')
_MAX_METADATA = 1024 * 1024
_MAX_NOTES = 32_000
_MAX_PACKAGE = 256 * 1024 * 1024
_CHUNK_SIZE = 256 * 1024
_REQUEST_TIMEOUT = 10
_METADATA_TIMEOUT = 30
_DOWNLOAD_TIMEOUT = 300


class UpdateError(Exception):
    """The release could not be read, downloaded, or verified."""


@dataclass(frozen=True)
class Release:
    version: str
    notes: str
    download_url: str
    sha256: str
    size: int


def _trusted_url(url: str, hosts: frozenset[str]) -> bool:
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    return parsed.scheme == 'https' and parsed.netloc.lower() in hosts


class _ReleaseRedirect(HTTPRedirectHandler):
    def __init__(self, hosts: frozenset[str]):
        self.hosts = hosts

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _trusted_url(newurl, self.hosts):
            raise UpdateError('GitHub redirected the update request to an unexpected URL.')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url: str, hosts: frozenset[str], *, metadata: bool = False):
    if not _trusted_url(url, hosts):
        raise UpdateError('The update URL is outside the expected GitHub hosts.')
    headers = {'User-Agent': 'CS3-Inventory-Editor'}
    if metadata:
        headers['Accept'] = 'application/vnd.github+json'
        headers['X-GitHub-Api-Version'] = '2022-11-28'
    request = Request(url, headers=headers)
    return build_opener(_ReleaseRedirect(hosts)).open(request, timeout=_REQUEST_TIMEOUT)


def _version_numbers(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split('.'))


def _asset_url(tag: str, name: str) -> str:
    return f'{RELEASES_URL}/download/{tag}/{name}'


def _archive_name(version: str) -> str:
    return f'CS3_Inventory_Editor_v{version}_Windows.zip'


def _release_from_metadata(data: dict, current_version: str) -> Release | None:
    if not all(isinstance(data.get(key), bool) for key in ('draft', 'prerelease')):
        raise UpdateError('GitHub returned invalid release information.')
    if data['draft'] or data['prerelease']:
        return None
    tag = data.get('tag_name')
    match = _VERSION.fullmatch(tag) if isinstance(tag, str) else None
    if match is None:
        raise UpdateError('GitHub returned an unexpected release version.')
    version = match[1]
    if _version_numbers(version) <= _version_numbers(current_version):
        return None

    name = _archive_name(version)
    assets = data.get('assets')
    if not isinstance(assets, list):
        raise UpdateError('GitHub returned an invalid release asset list.')
    matches = [asset for asset in assets if isinstance(asset, dict) and asset.get('name') == name]
    if len(matches) != 1 or matches[0].get('state') != 'uploaded':
        raise UpdateError('The new release does not have a published Windows archive.')
    asset = matches[0]
    url = _asset_url(tag, name)
    if asset.get('browser_download_url') != url:
        raise UpdateError('GitHub returned an unexpected Windows archive URL.')
    size, digest = asset.get('size'), asset.get('digest')
    if type(size) is not int or not 0 < size <= _MAX_PACKAGE:
        raise UpdateError('The Windows archive size is invalid.')
    if not isinstance(digest, str) or not digest.startswith('sha256:') or not _SHA256.fullmatch(digest[7:]):
        raise UpdateError('GitHub did not provide a valid SHA-256 digest for the Windows archive.')

    notes = data.get('body')
    return Release(version, notes[:_MAX_NOTES] if isinstance(notes, str) else '', url, digest[7:], size)


def check_for_update(current_version: str) -> Release | None:
    """Return a newer stable release, if one is published for Windows."""
    version = _VERSION.fullmatch(current_version)
    if version is None:
        raise UpdateError('The installed editor version is invalid.')
    deadline = monotonic() + _METADATA_TIMEOUT
    raw = bytearray()
    try:
        with _open(_LATEST_URL, frozenset(('api.github.com',)), metadata=True) as response:
            # A socket timeout alone does not bound a slow but continuous transfer.
            while len(raw) <= _MAX_METADATA:
                if monotonic() >= deadline:
                    raise UpdateError('Reading the GitHub release information took too long.')
                chunk = response.read1(min(_CHUNK_SIZE, _MAX_METADATA + 1 - len(raw)))
                if not chunk:
                    break
                raw.extend(chunk)
    except HTTPError as exc:
        exc.close()
        if exc.code == 404:
            return None
        raise UpdateError(f'GitHub release lookup returned HTTP {exc.code}.') from exc
    except (OSError, HTTPException) as exc:
        raise UpdateError('Could not read the GitHub release information.') from exc
    if len(raw) > _MAX_METADATA:
        raise UpdateError('The GitHub release information is too large.')
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise UpdateError('GitHub returned invalid release information.') from exc
    if not isinstance(data, dict):
        raise UpdateError('GitHub returned invalid release information.')
    return _release_from_metadata(data, version[1])


def _check_cancelled(cancel: Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise UpdateError('The update download was cancelled.')


def _download_archive(release: Release, archive: BinaryIO, cancel: Event | None) -> None:
    checksum = hashlib.sha256()
    remaining = release.size
    deadline = monotonic() + _DOWNLOAD_TIMEOUT
    try:
        with _open(release.download_url, _ASSET_HOSTS) as response:
            while True:
                _check_cancelled(cancel)
                if monotonic() >= deadline:
                    raise UpdateError('Downloading the Windows archive took too long.')
                chunk = response.read1(min(_CHUNK_SIZE, remaining + 1))
                if not chunk:
                    break
                remaining -= len(chunk)
                if remaining < 0:
                    raise UpdateError('The Windows archive is larger than advertised by GitHub.')
                checksum.update(chunk)
                archive.write(chunk)
    except HTTPError as exc:
        exc.close()
        raise UpdateError(f'Downloading the Windows archive returned HTTP {exc.code}.') from exc
    except (URLError, TimeoutError, HTTPException) as exc:
        raise UpdateError('Could not download the Windows archive.') from exc

    if remaining:
        raise UpdateError('The Windows archive download is incomplete.')
    if checksum.hexdigest() != release.sha256:
        raise UpdateError('The downloaded Windows archive does not match the SHA-256 digest.')
    archive.seek(0)


def _archive_file(package: ZipFile, name: str, max_size: int) -> ZipInfo:
    matches = [entry for entry in package.infolist() if entry.filename == name]
    if len(matches) != 1:
        raise UpdateError(f'The Windows archive must contain exactly one {name}.')
    entry = matches[0]
    file_type = stat.S_IFMT(entry.external_attr >> 16)
    if entry.orig_filename != name or file_type not in (0, stat.S_IFREG) or not 0 < entry.file_size <= max_size:
        raise UpdateError(f'The {name} entry in the Windows archive is invalid.')
    return entry


def _extract_executable(release: Release, archive: BinaryIO, staged: Path, cancel: Event | None) -> str:
    checksum = hashlib.sha256()
    try:
        with ZipFile(archive) as package:
            version_entry = _archive_file(package, 'VERSION.txt', 64)
            if package.read(version_entry).strip() != release.version.encode('ascii'):
                raise UpdateError('The version inside the Windows archive does not match the release.')
            executable = _archive_file(package, _EXECUTABLE, _MAX_PACKAGE)
            with package.open(executable) as source, staged.open('xb+') as output:
                while True:
                    _check_cancelled(cancel)
                    chunk = source.read(_CHUNK_SIZE)
                    if not chunk:
                        break
                    checksum.update(chunk)
                    output.write(chunk)
                output.seek(0)
                header = output.read(64)
                pe_offset = int.from_bytes(header[60:64], 'little')
                if header[:2] != b'MZ' or not 64 <= pe_offset <= executable.file_size - 4:
                    raise UpdateError('The Windows archive does not contain a valid executable.')
                output.seek(pe_offset)
                if output.read(4) != b'PE\x00\x00':
                    raise UpdateError('The Windows archive does not contain a valid executable.')
    except (BadZipFile, EOFError, NotImplementedError, RuntimeError, zlib.error) as exc:
        raise UpdateError('The Windows archive is damaged or uses an unsupported format.') from exc
    return checksum.hexdigest()


def download_update(release: Release, destination: Path, *, cancel: Event | None = None) -> str:
    """Stage the executable and return the SHA-256 of its verified contents."""
    name = _archive_name(release.version)
    valid_urls = (_asset_url(f'v{release.version}', name), _asset_url(release.version, name))
    if (
        not _VERSION.fullmatch(release.version)
        or release.version.startswith('v')
        or release.download_url not in valid_urls
        or not _SHA256.fullmatch(release.sha256)
        or type(release.size) is not int
        or not 0 < release.size <= _MAX_PACKAGE
    ):
        raise UpdateError('The Windows release metadata is invalid.')
    destination = Path(destination)
    try:
        _check_cancelled(cancel)
        if destination.exists():
            raise FileExistsError(destination)
        with tempfile.TemporaryDirectory(
            prefix='download-', dir=destination.parent, ignore_cleanup_errors=True,
        ) as temp:
            staged = Path(temp) / _EXECUTABLE
            with tempfile.TemporaryFile(dir=temp) as archive:
                _download_archive(release, archive, cancel)
                _check_cancelled(cancel)
                digest = _extract_executable(release, archive, staged, cancel)
            _check_cancelled(cancel)
            if os.name == 'nt':
                # On Windows rename fails when the destination already exists.
                staged.rename(destination)
            else:
                os.link(staged, destination)
    except FileExistsError as exc:
        raise UpdateError('The update staging destination already exists.') from exc
    except OSError as exc:
        raise UpdateError('Could not write the Windows update to its staging directory.') from exc
    return digest
