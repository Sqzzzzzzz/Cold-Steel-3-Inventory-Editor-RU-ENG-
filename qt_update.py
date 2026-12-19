"""Qt prompts and background work for the Windows updater."""

import logging
from pathlib import Path
from queue import Empty, Queue
from threading import Event, Thread

from PySide6.QtCore import QObject, QTimer, QUrl, Qt
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication, QDialog, QDialogButtonBox, QLabel, QMessageBox, QPlainTextEdit,
    QProgressDialog, QVBoxLayout,
)

from app_info import VERSION
from update_install import (
    STAGED_EXECUTABLE_NAME, cleanup_update_files, create_update_directory, start_update_install,
)
from update_release import RELEASES_URL, Release, check_for_update, download_update


logger = logging.getLogger(__name__)


class ReleaseDialog(QDialog):
    def __init__(self, window, release: Release):
        super().__init__(window)
        self.setObjectName('editorUpdate')
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        t = window.msg
        self.setWindowTitle(t('Обновление редактора', 'Editor update'))
        self.resize(600, 410)
        layout = QVBoxLayout(self)
        versions = QLabel(t(f'Установлена версия {VERSION}. Доступна версия {release.version}.',
                            f'Installed version {VERSION}. Version {release.version} is available.'))
        versions.setTextFormat(Qt.TextFormat.PlainText)
        versions.setWordWrap(True)
        layout.addWidget(versions)
        layout.addWidget(QLabel(t('Что изменилось', 'What changed')))
        notes = QPlainTextEdit()
        notes.setReadOnly(True)
        notes.setPlainText(release.notes or t('Автор выпуска не добавил описание.',
                                             'The publisher did not include release notes.'))
        layout.addWidget(notes)

        buttons = QDialogButtonBox()
        install = buttons.addButton(t('Обновить и перезапустить', 'Update and restart'),
                                    QDialogButtonBox.ButtonRole.AcceptRole)
        later = buttons.addButton(t('Позже', 'Later'), QDialogButtonBox.ButtonRole.RejectRole)
        browser = buttons.addButton(t('Выпуски на GitHub', 'GitHub releases'),
                                    QDialogButtonBox.ButtonRole.ActionRole)
        install.clicked.connect(self.accept)
        later.clicked.connect(self.reject)
        browser.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(RELEASES_URL)))
        layout.addWidget(buttons)
        later.setDefault(True)
        later.setFocus(Qt.FocusReason.OtherFocusReason)


class UpdateController(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.button = None
        self._release = None
        self._dialog = None
        self._checked = False
        self._busy = ''
        self._staged = None
        self._progress = None
        self._cancel_download = None
        self._results = Queue()
        self._poll = QTimer(self)
        self._poll.setInterval(100)
        self._poll.timeout.connect(self._receive)
        self._offer_timer = QTimer(self)
        self._offer_timer.setInterval(300)
        self._offer_timer.setSingleShot(True)
        self._offer_timer.timeout.connect(self._offer_when_ready)

    def schedule_check(self):
        QTimer.singleShot(1800, self.check_on_startup)

    def retranslate(self):
        t = self.window.msg
        if self._busy == 'check':
            label = t('Проверяем обновления…', 'Checking for updates…')
        elif self._busy == 'download':
            label = t('Скачиваем обновление…', 'Downloading update…')
        elif self._release is not None:
            label = t(f'Обновление до {self._release.version}…', f'Update to {self._release.version}…')
        else:
            label = t('Проверить обновления', 'Check for updates')
        self.button.setText(label)
        self.button.setEnabled(not self._busy)

    def check_on_startup(self):
        if not self._checked and self.window.isVisible():
            self._check(manual=False)

    def check_manually(self):
        if self._busy:
            return
        if self._release is not None:
            self._offer()
        else:
            self._check(manual=True)

    def _check(self, manual):
        self._checked = True
        self._start('check', lambda: check_for_update(VERSION), manual)

    def _start(self, operation, work, show_errors=True):
        results = self._results

        def run():
            try:
                result = work()
            except Exception as error:
                results.put((operation, None, error, show_errors))
            else:
                results.put((operation, result, None, show_errors))

        self._busy = operation
        self.retranslate()
        try:
            Thread(target=run, daemon=True).start()
        except (RuntimeError, OSError) as error:
            # Use the same recovery path as a failed network operation.
            results.put((operation, None, error, show_errors))
        self._poll.start()

    def _receive(self):
        try:
            operation, result, error, show_errors = self._results.get_nowait()
        except Empty:
            return
        self._poll.stop()
        self._busy = ''
        if operation == 'check' and error is None:
            self._release = result
        if operation == 'download' and error is not None and not self._cancel_download.is_set():
            self._release = None
        self.retranslate()
        if operation == 'download':
            cancelled = self._cancel_download.is_set()
            self._progress.blockSignals(True)
            self._progress.close()
            self._progress.deleteLater()
            self._progress = self._cancel_download = None
            if cancelled:
                if result is not None:
                    cleanup_update_files(result[0].parent)
                return
        if error is not None:
            logger.warning('Editor update %s failed: %s', operation, error)
            if show_errors:
                if operation == 'check':
                    self._warn('Не удалось проверить обновления. Попробуйте позже.',
                               'Could not check for updates. Try again later.')
                else:
                    self._warn('Не удалось скачать или проверить обновление. Попробуйте позже.',
                               'Could not download or verify the update. Try again later.')
        elif operation == 'download':
            self._staged = result
            if not self.window.close():
                self._staged = None
                cleanup_update_files(result[0].parent)
        elif self._release is not None:
            self._offer_when_ready()
        elif show_errors:
            self.window.show_toast('Установлена последняя версия.', 'You are up to date.')

    def _offer_when_ready(self):
        if not self.window.isVisible() or self._release is None or self._busy:
            return
        if QApplication.activeModalWidget() is not None:
            self._offer_timer.start()
        else:
            self._offer()

    def _offer(self):
        self._offer_timer.stop()
        if self._dialog is not None:
            self._dialog.raise_()
            return
        dialog = ReleaseDialog(self.window, self._release)
        self._dialog = dialog
        dialog.finished.connect(self._decision)
        dialog.open()

    def _decision(self, result):
        self._dialog.deleteLater()
        self._dialog = None
        if result == QDialog.DialogCode.Accepted:
            release = self._release
            cancel = Event()
            self._cancel_download = cancel
            t = self.window.msg
            self._progress = QProgressDialog(t('Скачиваем и проверяем обновление…',
                                               'Downloading and verifying the update…'),
                                             t('Отменить загрузку', 'Cancel download'),
                                             0, 0, self.window)
            self._progress.setObjectName('editorUpdate')
            self._progress.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            # QProgressDialog creates its children before the object name is available.
            self._progress.setStyleSheet(self.window.styleSheet())
            self._progress.setWindowTitle(t('Обновление редактора', 'Editor update'))
            self._progress.setWindowModality(Qt.WindowModality.WindowModal)
            self._progress.canceled.connect(cancel.set)
            self._progress.show()
            self._start('download', lambda: self._download(release, cancel))

    @staticmethod
    def _download(release, cancel: Event) -> tuple[Path, str]:
        directory = create_update_directory()
        staged = directory / STAGED_EXECUTABLE_NAME
        try:
            digest = download_update(release, staged, cancel=cancel)
        except Exception:
            cleanup_update_files(directory)
            raise
        return staged, digest

    def check_close(self):
        if self._busy == 'download':
            self._cancel_download.set()
            self.window.show_toast('Отменяем загрузку обновления…', 'Cancelling the update download…')
            return False
        return True

    def install_on_close(self):
        if self._staged is not None:
            staged, digest = self._staged
            try:
                start_update_install(staged, digest, self.window.language)
            except (OSError, ValueError, RuntimeError) as error:
                logger.warning('Editor update could not be started: %s', error)
                self._warn('Не удалось подготовить обновление. Проверьте права на запись в папку редактора и повторите попытку.',
                           'Could not prepare the update. Check that the editor folder is writable and try again.')
                return False
            self._staged = None
        return True

    def _warn(self, ru, en):
        title = self.window.msg('Обновление редактора', 'Editor update')
        QMessageBox.warning(self.window, title, self.window.msg(ru, en))
