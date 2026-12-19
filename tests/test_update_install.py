from contextlib import nullcontext
import hashlib
import sys

import pytest

import update_install as updater


@pytest.fixture
def update_files(tmp_path, monkeypatch):
    monkeypatch.setattr(updater.tempfile, 'gettempdir', lambda: str(tmp_path))
    folder = updater.create_update_directory()
    helper = folder / 'update-helper.exe'
    target = tmp_path / 'Редактор.exe'
    staged = folder / updater.STAGED_EXECUTABLE_NAME
    target.write_bytes(b'MZ original')
    helper.write_bytes(target.read_bytes())
    staged.write_bytes(b'MZ replacement')
    digest = hashlib.sha256(staged.read_bytes()).hexdigest()
    return target, helper, staged, digest


def test_starts_detached_helper_with_verified_input(update_files, monkeypatch):
    target, helper, staged, digest = update_files
    helper.unlink()
    launches = []
    monkeypatch.setattr(updater, 'can_install_update', lambda: True)
    monkeypatch.setattr(sys, 'executable', str(target))
    monkeypatch.setattr(updater.subprocess, 'Popen', lambda args, **kw: launches.append((args, kw)))

    updater.start_update_install(staged, digest, 'ru')

    [(command, options)] = launches
    assert command == [str(helper), '--apply-update', str(target), str(updater.os.getpid()), digest, 'ru']
    assert helper.read_bytes() == target.read_bytes() == b'MZ original'
    assert options['cwd'] == target.parent
    assert options['env']['PYINSTALLER_RESET_ENVIRONMENT'] == '1'
    assert not options['shell']


def test_handoff_refuses_a_bad_digest_and_unwritable_directory(update_files, monkeypatch):
    target, helper, staged, digest = update_files
    helper.unlink()
    monkeypatch.setattr(updater, 'can_install_update', lambda: True)
    monkeypatch.setattr(sys, 'executable', str(target))
    monkeypatch.setattr(updater, '_spawn', lambda *args: pytest.fail('must not launch a failed update'))
    with pytest.raises(ValueError, match='staged update changed'):
        updater.start_update_install(staged, 'a' * 64, 'en')

    def deny_write(**kwargs):
        assert kwargs['dir'] == target.parent
        raise PermissionError('folder is read-only')

    monkeypatch.setattr(updater.tempfile, 'NamedTemporaryFile', deny_write)
    with pytest.raises(PermissionError, match='folder is read-only'):
        updater.start_update_install(staged, digest, 'en')
    assert not helper.exists()
    assert target.read_bytes() == b'MZ original'


def test_applies_update_once_and_preserves_a_newer_target(update_files, monkeypatch):
    target, helper, staged, digest = update_files
    launches = []
    monkeypatch.setattr(updater, 'can_install_update', lambda: True)
    monkeypatch.setattr(sys, 'executable', str(helper))
    waited = []
    monkeypatch.setattr(updater, '_wait_for_editor', waited.append)
    monkeypatch.setattr(updater, '_lock_target', lambda target: nullcontext())
    errors = []
    monkeypatch.setattr(updater, '_show_failure', lambda language, error: errors.append(str(error)))
    monkeypatch.setattr(updater, 'cleanup_update_files', lambda directory: None)

    class Running:
        def poll(self):
            return None

    def spawn(executable, args, cwd):
        launches.append((executable, args, cwd))
        assert executable.read_bytes() == b'MZ replacement'
        updater.mark_update_ready(helper.parent)
        return Running()

    monkeypatch.setattr(updater, '_spawn', spawn)
    args = [str(target), '123', digest, 'en']
    assert updater.apply_update_from_cli(args) == 0
    assert (helper.parent / 'completed').is_file()
    assert updater.apply_update_from_cli(args) == 1
    assert waited == [123, 123]
    assert launches == [(target, ['--cleanup-update', str(helper.parent)], target.parent)]
    assert target.read_bytes() == b'MZ replacement'
    assert len(errors) == 1 and 'changed' in errors[0]
    assert (helper.parent / 'failed').is_file()
    assert not list(target.parent.glob('.cs3-update-*.tmp'))


def test_tampered_staged_file_is_rejected_before_target_is_changed(update_files, monkeypatch):
    target, helper, staged, digest = update_files
    staged.write_bytes(b'MZ tampered')
    monkeypatch.setattr(updater, '_spawn', lambda *args: pytest.fail('must not launch a failed update'))
    with pytest.raises(ValueError, match='staged update changed'):
        updater._replace_and_restart(target, helper, staged, digest)
    assert target.read_bytes() == b'MZ original'
    assert not list(target.parent.glob('.cs3-update-*.tmp'))


def test_launch_failure_restores_original_atomically(update_files, monkeypatch):
    target, helper, staged, digest = update_files
    replacements = []
    replace = updater.os.replace

    def record_replacement(source, destination):
        assert source.parent == destination.parent == target.parent
        replacements.append(source.read_bytes())
        replace(source, destination)

    def fail_to_launch(executable, args, cwd):
        assert executable.read_bytes() == b'MZ replacement'
        raise OSError('process creation failed')

    monkeypatch.setattr(updater.os, 'replace', record_replacement)
    monkeypatch.setattr(updater, '_spawn', fail_to_launch)
    with pytest.raises(OSError, match='previous executable was restored'):
        updater._replace_and_restart(target, helper, staged, digest)
    assert replacements == [b'MZ replacement', b'MZ original']
    assert target.read_bytes() == b'MZ original'
    assert not list(target.parent.glob('.cs3-update-*.tmp'))


def test_clean_early_exit_without_gui_acknowledgement_rolls_back(update_files, monkeypatch):
    target, helper, staged, digest = update_files

    class Exited:
        def poll(self):
            return 0

    monkeypatch.setattr(updater, '_spawn', lambda *args: Exited())
    with pytest.raises(OSError, match='exited before opening its window'):
        updater._replace_and_restart(target, helper, staged, digest)
    assert target.read_bytes() == b'MZ original'
    assert not list(target.parent.glob('.cs3-update-*.tmp'))


def test_gui_startup_timeout_preserves_backup_and_never_terminates_process(update_files, monkeypatch):
    target, helper, staged, digest = update_files

    class Running:
        def poll(self):
            return None

    monkeypatch.setattr(updater, '_STARTUP_SECONDS', 0)
    monkeypatch.setattr(updater, '_spawn', lambda *args: Running())
    with pytest.raises(OSError, match='did not confirm startup') as error:
        updater._replace_and_restart(target, helper, staged, digest)
    [backup] = target.parent.glob('.cs3-update-*.tmp')
    assert str(backup) in str(error.value)
    assert backup.read_bytes() == b'MZ original'
    assert target.read_bytes() == b'MZ replacement'


def test_failed_replacement_preserves_original(update_files, monkeypatch):
    target, helper, staged, digest = update_files

    def fail_to_replace(source, destination):
        raise PermissionError('folder is read-only')

    monkeypatch.setattr(updater.os, 'replace', fail_to_replace)
    monkeypatch.setattr(updater, '_spawn', lambda *args: pytest.fail('must not launch a failed update'))
    with pytest.raises(PermissionError, match='folder is read-only'):
        updater._replace_and_restart(target, helper, staged, digest)
    assert target.read_bytes() == b'MZ original'
    assert not list(target.parent.glob('.cs3-update-*.tmp'))


def test_retry_preserves_an_executable_replaced_while_waiting(update_files, monkeypatch):
    target, helper, staged, digest = update_files
    replacements = []

    def replace_in_another_process(source, destination):
        replacements.append(source)
        destination.write_bytes(b'MZ installed manually')
        sharing_error = PermissionError('bootloader has not released the image')
        sharing_error.winerror = 32
        raise sharing_error

    monkeypatch.setattr(updater.os, 'replace', replace_in_another_process)
    monkeypatch.setattr(updater.time, 'sleep', lambda seconds: None)
    monkeypatch.setattr(updater, '_spawn', lambda *args: pytest.fail('must not launch a failed update'))
    with pytest.raises(OSError, match='changed while waiting'):
        updater._replace_and_restart(target, helper, staged, digest)
    assert len(replacements) == 1
    assert target.read_bytes() == b'MZ installed manually'
    assert not list(target.parent.glob('.cs3-update-*.tmp'))


def test_retry_rechecks_the_replacement_while_waiting(update_files, monkeypatch):
    target, helper, staged, digest = update_files
    replace = updater.os.replace

    def wait_for_unlock(source, destination):
        if source.read_bytes() == b'MZ replacement':
            source.write_bytes(b'MZ changed during retry')
            sharing_error = PermissionError('bootloader has not released the image')
            sharing_error.winerror = 32
            raise sharing_error
        replace(source, destination)

    monkeypatch.setattr(updater.os, 'replace', wait_for_unlock)
    monkeypatch.setattr(updater.time, 'sleep', lambda seconds: None)
    monkeypatch.setattr(updater, '_spawn', lambda *args: pytest.fail('must not launch changed content'))
    with pytest.raises(ValueError, match='staged update changed'):
        updater._replace_and_restart(target, helper, staged, digest)
    assert target.read_bytes() == b'MZ original'
    assert not list(target.parent.glob('.cs3-update-*.tmp'))


@pytest.mark.parametrize('missing', [False, True])
def test_rollback_reconstructs_a_damaged_or_missing_backup(update_files, monkeypatch, missing):
    target, helper, staged, digest = update_files

    def startup_failure(*args):
        [backup] = target.parent.glob('.cs3-update-*.tmp')
        if missing:
            backup.unlink()
        else:
            backup.write_bytes(b'MZ damaged backup')
        raise OSError('process creation failed')

    monkeypatch.setattr(updater, '_spawn', startup_failure)
    with pytest.raises(OSError, match='previous executable was restored'):
        updater._replace_and_restart(target, helper, staged, digest)
    assert target.read_bytes() == b'MZ original'
    assert helper.read_bytes() == b'MZ original'
    assert not list(target.parent.glob('.cs3-update-*.tmp'))


def test_rollback_preserves_an_executable_replaced_during_startup(update_files, monkeypatch):
    target, helper, staged, digest = update_files

    def replace_during_startup(executable, args, cwd):
        executable.write_bytes(b'MZ installed manually')
        raise OSError('process creation failed')

    monkeypatch.setattr(updater, '_spawn', replace_during_startup)
    with pytest.raises(OSError, match='changed while waiting'):
        updater._replace_and_restart(target, helper, staged, digest)
    [backup] = target.parent.glob('.cs3-update-*.tmp')
    assert target.read_bytes() == b'MZ installed manually'
    assert backup.read_bytes() == b'MZ original'


def test_failed_rollback_keeps_the_recovery_backup(update_files, monkeypatch):
    target, helper, staged, digest = update_files
    replace = updater.os.replace

    def replace_once(source, destination):
        if destination.read_bytes() == b'MZ replacement':
            raise PermissionError('replacement is locked')
        replace(source, destination)

    def fail_to_launch(*args):
        raise OSError('process creation failed')

    monkeypatch.setattr(updater.os, 'replace', replace_once)
    monkeypatch.setattr(updater, '_spawn', fail_to_launch)
    with pytest.raises(OSError, match='Could not restore the previous executable') as error:
        updater._replace_and_restart(target, helper, staged, digest)
    [backup] = target.parent.glob('.cs3-update-*.tmp')
    assert str(backup) in str(error.value)
    assert backup.read_bytes() == b'MZ original'


def test_cleanup_refuses_unrelated_paths_and_only_removes_known_stage_files(update_files):
    target, helper, staged, _ = update_files
    unrelated = target.parent / updater.STAGED_EXECUTABLE_NAME
    unrelated.write_bytes(b'unrelated')
    preserve = staged.parent / 'keep.txt'
    preserve.write_text('leave other files alone')

    updater._clean_update_directory(target.parent)
    updater._clean_update_directory(staged.parent)

    assert target.is_file() and unrelated.is_file() and preserve.is_file()
    assert not helper.exists() and not staged.exists()


def test_failed_cleanup_only_removes_marked_staging_directories(update_files):
    target, helper, staged, _ = update_files
    failed_folder = staged.parent
    (failed_folder / 'failed').touch()
    active_folder = updater.create_update_directory()
    (active_folder / 'ready').touch()
    active_executable = active_folder / updater.STAGED_EXECUTABLE_NAME
    active_executable.write_bytes(b'active')
    completed_folder = updater.create_update_directory()
    (completed_folder / 'completed').touch()
    (completed_folder / updater.STAGED_EXECUTABLE_NAME).write_bytes(b'completed')
    (completed_folder / 'update-helper.exe').write_bytes(b'old')
    unrelated = target.parent / f'{updater.UPDATE_DIRECTORY_PREFIX}other'
    unrelated.mkdir()
    (unrelated / 'failed').touch()

    updater._clean_failed_updates()

    assert not failed_folder.exists()
    assert not completed_folder.exists()
    assert active_executable.read_bytes() == b'active'
    assert unrelated.is_dir()


def test_cleanup_worker_start_failure_does_not_prevent_launch(update_files, monkeypatch, caplog):
    _, helper, staged, _ = update_files

    def deny_start(self):
        raise RuntimeError('cannot start cleanup worker')

    monkeypatch.setattr(updater.Thread, 'start', deny_start)
    updater.cleanup_failed_updates()
    updater.mark_update_ready(helper.parent)
    assert (helper.parent / 'ready').is_file()
    assert staged.is_file()
    assert 'cannot start cleanup worker' in caplog.text
