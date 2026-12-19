"""Install a staged update after the portable Windows editor exits."""

from __future__ import annotations

from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import hashlib
import logging
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from threading import Thread
import time

from app_info import APP_NAME


logger = logging.getLogger(__name__)
UPDATE_DIRECTORY_PREFIX = 'cs3-editor-update-'
STAGED_EXECUTABLE_NAME = 'update-new.exe'
_HELPER_NAME = 'update-helper.exe'
_READY_NAME = 'ready'
_FAILED_NAME = 'failed'
_COMPLETED_NAME = 'completed'
_WAIT_MS = 60_000
_REPLACE_SECONDS = 12
_STARTUP_SECONDS = 60
_DIGEST = re.compile(r'[0-9a-f]{64}')


def can_install_update() -> bool:
    return sys.platform == 'win32' and bool(getattr(sys, 'frozen', False))


def create_update_directory() -> Path:
    return Path(tempfile.mkdtemp(prefix=UPDATE_DIRECTORY_PREFIX)).resolve()


def _update_directory(path: Path) -> Path:
    resolved = path.resolve(strict=True)
    if (path != resolved or resolved.parent != Path(tempfile.gettempdir()).resolve()
            or not re.fullmatch(UPDATE_DIRECTORY_PREFIX + r'[a-z0-9_]{8}', resolved.name)
            or not resolved.is_dir()):
        raise ValueError('Invalid update directory')
    return resolved


def _regular_executable(path: Path) -> Path:
    resolved = path.resolve(strict=True)
    if path != resolved or path.suffix.casefold() != '.exe' or not stat.S_ISREG(path.stat().st_mode):
        raise ValueError('Invalid executable path')
    with path.open('rb') as executable:
        if executable.read(2) != b'MZ':
            raise ValueError('Invalid Windows executable')
    return resolved


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for data in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(data)
    return digest.hexdigest()


def _spawn(executable: Path, args: list[str], cwd: Path) -> subprocess.Popen:
    environment = {**os.environ, 'PYINSTALLER_RESET_ENVIRONMENT': '1'}
    return subprocess.Popen([str(executable), *args], cwd=cwd, env=environment,
                            shell=False, close_fds=True)


def _discard(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def start_update_install(staged_executable: Path, expected_digest: str, language: str) -> None:
    if not can_install_update():
        raise RuntimeError('Automatic installation requires the portable Windows EXE')
    directory = _update_directory(staged_executable.parent)
    if staged_executable.name != STAGED_EXECUTABLE_NAME:
        raise ValueError('Unexpected staged executable name')
    staged = _regular_executable(staged_executable)
    target = _regular_executable(Path(sys.executable).resolve())
    if not _DIGEST.fullmatch(expected_digest) or _sha256(staged) != expected_digest:
        raise ValueError('The staged update changed after verification')
    # Check that the installer can create its replacement and backup beside the EXE.
    with tempfile.NamedTemporaryFile(prefix='.cs3-update-', dir=target.parent):
        pass
    helper = directory / _HELPER_NAME
    copy = helper.open('xb')
    try:
        with copy, target.open('rb') as original:
            shutil.copyfileobj(original, copy, length=1024 * 1024)
        _spawn(helper, ['--apply-update', str(target), str(os.getpid()), expected_digest, language], target.parent)
    except OSError:
        _discard(helper)
        raise


def _kernel32():
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.ReleaseMutex.argtypes = [wintypes.HANDLE]
    kernel.ReleaseMutex.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    return kernel


def _wait_for_editor(pid: int) -> None:
    kernel = _kernel32()
    process = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not process:
        error = ctypes.get_last_error()
        if error == 87:  # ERROR_INVALID_PARAMETER: process has already exited
            return
        raise ctypes.WinError(error)
    try:
        result = kernel.WaitForSingleObject(process, _WAIT_MS)
        if result == 0x102:  # WAIT_TIMEOUT
            raise TimeoutError('The running editor did not exit in time')
        if result != 0:
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel.CloseHandle(process)


@contextmanager
def _lock_target(target: Path):
    kernel = _kernel32()
    digest = hashlib.sha256(os.path.normcase(str(target)).encode('utf-8')).hexdigest()
    mutex = kernel.CreateMutexW(None, False, f'Local\\CS3InventoryEditorUpdate-{digest}')
    if not mutex:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        result = kernel.WaitForSingleObject(mutex, _WAIT_MS)
        if result == 0x102:
            raise TimeoutError('Another updater is using this executable')
        if result not in (0, 0x80):  # WAIT_OBJECT_0 or WAIT_ABANDONED
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            yield
        finally:
            kernel.ReleaseMutex(mutex)
    finally:
        kernel.CloseHandle(mutex)


def _copy_for_replacement(source: Path, target: Path) -> Path:
    descriptor, name = tempfile.mkstemp(prefix='.cs3-update-', suffix='.tmp', dir=target.parent)
    path = Path(name)
    try:
        with os.fdopen(descriptor, 'wb') as copy, source.open('rb') as original:
            shutil.copyfileobj(original, copy, length=1024 * 1024)
            copy.flush()
            os.fsync(copy.fileno())
    except OSError:
        _discard(path)
        raise
    return path


def _verified_replacement(path: Path, digest: str) -> bool:
    return path.is_file() and path.resolve(strict=True) == path and _sha256(path) == digest


def _replace_when_ready(source: Path, target: Path, expected_current_digest: str,
                        expected_source_digest: str) -> None:
    # The PyInstaller bootloader can still hold the executable after Python exits.
    deadline = time.monotonic() + _REPLACE_SECONDS
    while True:
        try:
            if _sha256(_regular_executable(target)) != expected_current_digest:
                raise OSError('The installed editor changed while waiting for replacement')
            # Either file can change during a sharing violation or while awaiting GUI startup.
            if not _verified_replacement(source, expected_source_digest):
                raise ValueError('The staged update changed after verification')
            os.replace(source, target)
            return
        except PermissionError as exc:
            if getattr(exc, 'winerror', None) not in (5, 32, 33) or time.monotonic() >= deadline:
                raise
            time.sleep(0.25)


def _wait_for_gui(app: subprocess.Popen, ready: Path) -> bool:
    deadline = time.monotonic() + _STARTUP_SECONDS
    while True:
        code = app.poll()
        if ready.is_file():
            return True
        if code is not None:
            raise OSError(f'The updated editor exited before opening its window ({code})')
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.25)


def _replace_and_restart(target: Path, helper: Path, staged: Path, expected_digest: str) -> None:
    original_digest = _sha256(helper)
    if _sha256(_regular_executable(target)) != original_digest:
        raise ValueError('The installed editor changed before the update could be applied')
    replacement = _copy_for_replacement(staged, target)
    try:
        backup = _copy_for_replacement(helper, target)
        keep_backup = False
        try:
            if not _verified_replacement(backup, original_digest):
                raise ValueError('The backup changed before installation')
            _replace_when_ready(replacement, target, original_digest, expected_digest)
            try:
                app = _spawn(target, ['--cleanup-update', str(helper.parent)], target.parent)
                started = _wait_for_gui(app, helper.parent / _READY_NAME)
            except OSError as exc:
                try:
                    if not _verified_replacement(backup, original_digest):
                        # The running helper is a second copy of the previous editor.
                        fresh_backup = _copy_for_replacement(helper, target)
                        _discard(backup)
                        backup = fresh_backup
                    _replace_when_ready(backup, target, expected_digest, original_digest)
                except (OSError, ValueError) as restore_error:
                    keep_backup = True
                    raise OSError(f'Could not restore the previous executable. Backup: {backup}. '
                                  f'{restore_error}') from exc
                raise OSError(f'The previous executable was restored at {target}. {exc}') from exc
            if not started:
                keep_backup = True
                raise OSError(f'The updated editor did not confirm startup. Previous executable backup: {backup}')
            # The editor may close before its cleanup thread can delete the locked helper.
            # Only mark a directory for next-launch cleanup after consuming its ready signal.
            try:
                (helper.parent / _READY_NAME).rename(helper.parent / _COMPLETED_NAME)
            except OSError as error:
                logger.warning('Could not mark update for next-launch cleanup: %s', error)
        finally:
            if not keep_backup:
                _discard(backup)
    finally:
        _discard(replacement)


def _show_failure(language: str, error: Exception) -> None:
    message = ('Не удалось установить обновление. Проверьте доступ на запись в папку редактора '
               'или скачайте выпуск на GitHub.' if language == 'ru' else
               'The update could not be installed. Check that the editor folder is writable '
               'or download the release from GitHub.')
    ctypes.windll.user32.MessageBoxW(None, f'{message}\n\n{error}', APP_NAME, 0x10)


def apply_update_from_cli(args: list[str]) -> int:
    if not can_install_update():
        return 2
    language = args[3] if len(args) == 4 else 'en'
    directory = None
    try:
        if len(args) != 4:
            raise ValueError('Invalid update arguments')
        target_arg, pid_arg, expected_digest, _ = args
        target = Path(target_arg)
        pid = int(pid_arg)
        if (not target.is_absolute() or not 1 <= pid <= 0xFFFFFFFF
                or not _DIGEST.fullmatch(expected_digest)):
            raise ValueError('Invalid update arguments')
        helper = Path(sys.executable).resolve(strict=True)
        if helper.name != _HELPER_NAME or target.parent == helper.parent:
            raise ValueError('Unexpected update helper path')
        directory = _update_directory(helper.parent)
        staged = _regular_executable(directory / STAGED_EXECUTABLE_NAME)
        _wait_for_editor(pid)
        with _lock_target(target):
            _replace_and_restart(target, helper, staged, expected_digest)
    except (OSError, ValueError, RuntimeError) as error:
        if directory is not None:
            _discard(directory / STAGED_EXECUTABLE_NAME)
            try:
                (directory / _FAILED_NAME).touch(exist_ok=False)
            except OSError:
                pass
        _show_failure(language, error)
        return 1
    return 0


def _clean_update_directory(directory: Path) -> None:
    deadline = time.monotonic() + _REPLACE_SECONDS
    while True:
        try:
            directory = _update_directory(directory)
            (directory / _HELPER_NAME).unlink(missing_ok=True)
            (directory / STAGED_EXECUTABLE_NAME).unlink(missing_ok=True)
            (directory / _READY_NAME).unlink(missing_ok=True)
            (directory / _FAILED_NAME).unlink(missing_ok=True)
            (directory / _COMPLETED_NAME).unlink(missing_ok=True)
            directory.rmdir()
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                return
            time.sleep(0.25)
        except (OSError, ValueError, RuntimeError):
            return


def _start_cleanup(work, *args) -> None:
    try:
        Thread(target=work, args=args, daemon=True).start()
    except (RuntimeError, OSError) as error:
        logger.warning('Could not start update cleanup: %s', error)


def cleanup_update_files(directory: Path) -> None:
    """Remove known staging files after Windows unlocks the updater executable."""
    _start_cleanup(_clean_update_directory, directory)


def _clean_failed_updates() -> None:
    temp = Path(tempfile.gettempdir()).resolve()
    for candidate in temp.glob(f'{UPDATE_DIRECTORY_PREFIX}*'):
        try:
            directory = _update_directory(candidate)
        except (OSError, ValueError, RuntimeError):
            continue
        if (directory / _FAILED_NAME).is_file() or (directory / _COMPLETED_NAME).is_file():
            _clean_update_directory(directory)


def cleanup_failed_updates() -> None:
    """Retry cleanup for staging directories explicitly marked by a finished helper."""
    _start_cleanup(_clean_failed_updates)


def mark_update_ready(directory: Path) -> None:
    """Acknowledge startup once the installed editor's main window is ready."""
    try:
        directory = _update_directory(directory)
        with (directory / _READY_NAME).open('xb'):
            pass
    except (OSError, ValueError, RuntimeError):
        return
    cleanup_update_files(directory)
