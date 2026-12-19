"""Exercise the editor's updater tools without network or process launches."""

import hashlib
from shutil import rmtree
from threading import Event
from time import monotonic
from unittest.mock import Mock

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication, QDialog, QDialogButtonBox, QLabel, QMessageBox, QPlainTextEdit, QProgressDialog, QPushButton,
)

import qt_update
from app_info import VERSION
from preview_demo import synthetic_demo_save
from qt_window import MainWindow
from update_release import Release


STAGED_EXE = b'MZ staged test'
STAGED_DIGEST = hashlib.sha256(STAGED_EXE).hexdigest()


@pytest.fixture
def window(tmp_path, monkeypatch):
    monkeypatch.setenv('APPDATA', str(tmp_path / 'profile'))
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    monkeypatch.setattr(MainWindow, 'initial_load', lambda self: None)
    app = QApplication.instance() or QApplication([])
    quit_on_last = app.quitOnLastWindowClosed()
    app.setQuitOnLastWindowClosed(False)
    editor = MainWindow(enable_updates=True)
    try:
        editor.show()
        QTest.mouseClick(editor.navigation['tools'], Qt.MouseButton.LeftButton)
        assert editor.updater.button.isVisible()
        yield editor
    finally:
        dialog = visible_offer(editor)
        if dialog is not None:
            dialog.reject()
        editor.core.reset()
        editor.close()
        editor.deleteLater()
        app.processEvents()
        app.setQuitOnLastWindowClosed(quit_on_last)


@pytest.fixture
def release(monkeypatch):
    notes = '\n'.join(['## Исправления / Fixes'] + [f'- Change {n}' for n in range(150)] +
                      ['<a href="file:///example">Финальная строка</a>'])
    result = Release('99.1.0', notes, 'https://github.com/example.zip', 'a' * 64, 500)
    monkeypatch.setattr(qt_update, 'check_for_update', Mock(return_value=result))
    return result


def wait_for(predicate):
    deadline = monotonic() + 5
    while monotonic() < deadline:
        result = predicate()
        if result:
            return result
        QTest.qWait(20)
    pytest.fail('The updater did not reach the expected UI state')


def visible_offer(window):
    for dialog in window.findChildren(qt_update.ReleaseDialog):
        if dialog.isVisible():
            return dialog


def offer_from_tools(window):
    QTest.mouseClick(window.updater.button, Qt.MouseButton.LeftButton)
    return wait_for(lambda: visible_offer(window))


def assert_dialog_contrast(dialog):
    def luminance(color):
        rgb = color.getRgbF()[:3]
        linear = [v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4 for v in rgb]
        return sum(a * b for a, b in zip(linear, (.2126, .7152, .0722)))

    def check_contrast(widget, background):
        text = widget.palette().color(widget.foregroundRole())
        low, high = sorted([luminance(text), luminance(background)])
        assert (high + .05) / (low + .05) >= 4.5, (widget.text(), text.name(), background.name())

    background = dialog.grab().toImage().pixelColor(4, 4)
    for label in dialog.findChildren(QLabel):
        check_contrast(label, background)
    for button in dialog.findChildren(QPushButton):
        check_contrast(button, button.grab().toImage().pixelColor(5, 5))


def test_update_offer_and_progress_contrast(window, release, monkeypatch):
    dialog = offer_from_tools(window)
    assert_dialog_contrast(dialog)
    monkeypatch.setattr(window.updater, '_start', Mock())
    dialog.accept()
    progress = window.findChild(QProgressDialog)
    assert_dialog_contrast(progress)
    progress.cancel()


@pytest.mark.parametrize(('language', 'dismiss'), [('en', 'later'), ('ru', 'close')])
def test_release_shows_versions_and_notes_before_optional_download(window, release, monkeypatch,
                                                                     language, dismiss):
    if language == 'en':
        window.lang.setCurrentIndex(1)
    download = Mock()
    monkeypatch.setattr(qt_update, 'download_update', download)

    dialog = offer_from_tools(window)
    labels = '\n'.join(label.text() for label in dialog.findChildren(QLabel))
    assert VERSION in labels
    assert release.version in labels
    notes = dialog.findChild(QPlainTextEdit)
    assert notes.isReadOnly()
    assert notes.toPlainText() == release.notes
    download.assert_not_called()

    if dismiss == 'later':
        later = next(button for button in dialog.findChild(QDialogButtonBox).buttons()
                     if button.text() == 'Later')
        QTest.mouseClick(later, Qt.MouseButton.LeftButton)
    else:
        dialog.close()
    wait_for(lambda: visible_offer(window) is None)
    download.assert_not_called()
    assert window.isVisible()
    assert release.version in window.updater.button.text()


def test_enter_defaults_to_later_until_install_is_focused(window, release, monkeypatch, tmp_path):
    stage = tmp_path / 'staging'
    stage.mkdir()
    monkeypatch.setattr(qt_update, 'create_update_directory', lambda: stage)
    download = Mock(return_value=STAGED_DIGEST)
    install = Mock()
    monkeypatch.setattr(qt_update, 'download_update', download)
    monkeypatch.setattr(qt_update, 'start_update_install', install)
    window.lang.setCurrentIndex(1)

    dialog = offer_from_tools(window)
    QTest.keyClick(dialog, Qt.Key.Key_Return)
    wait_for(lambda: visible_offer(window) is None)
    download.assert_not_called()

    dialog = offer_from_tools(window)
    button = next(button for button in dialog.findChild(QDialogButtonBox).buttons()
                  if button.text() == 'Update and restart')
    button.setFocus()
    QTest.keyClick(button, Qt.Key.Key_Return)
    wait_for(lambda: install.called)
    install.assert_called_once_with(stage / qt_update.STAGED_EXECUTABLE_NAME, STAGED_DIGEST, 'en')


@pytest.mark.parametrize('allow_close', [False, True])
def test_update_install_uses_normal_unsaved_changes_prompt(window, release, monkeypatch, tmp_path,
                                                           allow_close):
    source = tmp_path / 'save016.dat'
    original = synthetic_demo_save()
    source.write_bytes(original)
    window.core.open_file(source)
    window.core.change({20: 17})
    assert window.core.save.changed

    stage = tmp_path / 'staging'
    stage.mkdir()
    executable = stage / qt_update.STAGED_EXECUTABLE_NAME
    monkeypatch.setattr(qt_update, 'create_update_directory', lambda: stage)
    def stage_executable(plan, path, **kwargs):
        path.write_bytes(STAGED_EXE)
        return STAGED_DIGEST

    download = Mock(side_effect=stage_executable)
    install = Mock()
    cleanup = Mock(side_effect=rmtree)
    monkeypatch.setattr(qt_update, 'download_update', download)
    monkeypatch.setattr(qt_update, 'start_update_install', install)
    monkeypatch.setattr(qt_update, 'cleanup_update_files', cleanup)
    response = QMessageBox.StandardButton.Yes if allow_close else QMessageBox.StandardButton.No
    prompt = Mock(return_value=response)
    monkeypatch.setattr(QMessageBox, 'question', prompt)

    dialog = offer_from_tools(window)
    install_button = next(button for button in dialog.findChild(QDialogButtonBox).buttons()
                          if button.text() == 'Обновить и перезапустить')
    QTest.mouseClick(install_button, Qt.MouseButton.LeftButton)
    wait_for(lambda: not window.isVisible() if allow_close else cleanup.called)

    assert download.call_count == 1
    assert download.call_args.args == (release, executable)
    prompt.assert_called_once()
    assert 'Несохранённые изменения' in prompt.call_args.args[2]
    assert source.read_bytes() == original
    if allow_close:
        install.assert_called_once_with(executable, STAGED_DIGEST, 'ru')
        cleanup.assert_not_called()
    else:
        install.assert_not_called()
        cleanup.assert_called_once_with(stage)
        assert window.isVisible()
        assert window.core.save.changed
        assert not stage.exists()


@pytest.mark.parametrize('late_completion', [False, True])
def test_cancel_download_discards_staging_and_keeps_editor_open(window, release, monkeypatch,
                                                                 tmp_path, late_completion):
    stage = tmp_path / 'staging'
    stage.mkdir()
    executable = stage / qt_update.STAGED_EXECUTABLE_NAME
    started = Event()

    def download(plan, path, *, cancel):
        path.write_bytes(STAGED_EXE)
        started.set()
        if not cancel.wait(6):
            raise TimeoutError('Test did not cancel the download')
        if not late_completion:
            raise OSError('Cancelled by test')
        return STAGED_DIGEST

    install = Mock()
    warning = Mock()
    cleanup = Mock(side_effect=rmtree)
    monkeypatch.setattr(qt_update, 'create_update_directory', lambda: stage)
    monkeypatch.setattr(qt_update, 'download_update', download)
    monkeypatch.setattr(qt_update, 'start_update_install', install)
    monkeypatch.setattr(qt_update, 'cleanup_update_files', cleanup)
    monkeypatch.setattr(QMessageBox, 'warning', warning)

    dialog = offer_from_tools(window)
    install_button = next(button for button in dialog.findChild(QDialogButtonBox).buttons()
                          if button.text() == 'Обновить и перезапустить')
    QTest.mouseClick(install_button, Qt.MouseButton.LeftButton)
    wait_for(started.is_set)
    progress = window.findChild(QProgressDialog)
    assert progress.isVisible()
    cancel = progress.findChild(QPushButton)
    assert cancel.text() == 'Отменить загрузку'
    QTest.mouseClick(cancel, Qt.MouseButton.LeftButton)
    wait_for(lambda: window.updater.button.isEnabled() and cleanup.called)

    cleanup.assert_called_once_with(stage)
    assert not executable.exists()
    warning.assert_not_called()
    assert window.isVisible()
    assert window.close()
    install.assert_not_called()


def test_manual_check_is_available_after_startup_network_error(window, release, monkeypatch):
    check = Mock(side_effect=[OSError('Offline'), release])
    warning = Mock()
    monkeypatch.setattr(qt_update, 'check_for_update', check)
    monkeypatch.setattr(QMessageBox, 'warning', warning)

    window.updater.check_on_startup()
    assert not window.updater.button.isEnabled()
    wait_for(window.updater.button.isEnabled)
    warning.assert_not_called()
    assert visible_offer(window) is None
    offer_from_tools(window)
    assert check.call_count == 2


def test_startup_offer_waits_for_an_open_modal(window, release):
    modal = QDialog(window)
    modal.open()
    try:
        window.updater.check_on_startup()
        wait_for(window.updater.button.isEnabled)
        assert visible_offer(window) is None
        assert QApplication.activeModalWidget() is modal
    finally:
        modal.reject()
    dialog = wait_for(lambda: visible_offer(window))
    dialog.reject()
    QTest.qWait(400)
    assert visible_offer(window) is None
    qt_update.check_for_update.assert_called_once_with(VERSION)


@pytest.mark.parametrize('operation', ['check', 'download'])
def test_worker_start_failure_leaves_updater_usable(window, release, monkeypatch, operation):
    warning = Mock()
    monkeypatch.setattr(QMessageBox, 'warning', warning)
    dialog = offer_from_tools(window) if operation == 'download' else None
    worker = Mock()
    worker.start.side_effect = RuntimeError('cannot start a worker')
    with monkeypatch.context() as patch:
        patch.setattr(qt_update, 'Thread', Mock(return_value=worker))
        if dialog is None:
            window.updater.check_manually()
        else:
            dialog.accept()
        wait_for(lambda: warning.called)
    assert window.updater.button.isEnabled()
    assert window.updater.check_close()
    assert not any(d.isVisible() for d in window.findChildren(QProgressDialog))
    offer_from_tools(window).reject()


def test_startup_check_and_tools_click_do_not_duplicate_requests(window, release, monkeypatch):
    started = Event()
    resume = Event()

    def fetch(version):
        started.set()
        if not resume.wait(6):
            raise TimeoutError('Test did not release the update check')
        return release

    check = Mock(side_effect=fetch)
    monkeypatch.setattr(qt_update, 'check_for_update', check)
    try:
        window.updater.check_on_startup()
        wait_for(started.is_set)
        assert not window.updater.button.isEnabled()
        QTest.mouseClick(window.updater.button, Qt.MouseButton.LeftButton)
        window.updater.check_on_startup()
        resume.set()
        dialog = wait_for(lambda: visible_offer(window))
        dialog.close()
        window.updater.check_on_startup()
        check.assert_called_once_with(VERSION)
    finally:
        resume.set()
