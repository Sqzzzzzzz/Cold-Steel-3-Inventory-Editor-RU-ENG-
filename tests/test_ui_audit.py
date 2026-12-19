"""Regression checks for the Qt HUD using temporary demo data."""
import os
from pathlib import Path
import gc
import weakref

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QRect, QSize, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QScrollArea

from preview_demo import create_demo_window
from qt_changes_dialog import ChangesDialog, ReportDialog


def test_hidden_widgets_are_owned_and_released_with_window():
    app=QApplication.instance() or QApplication([])
    window=create_demo_window()
    window.show()
    app.processEvents()
    tracked=[weakref.ref(widget) for widget in (
        window,window.present,window.source,window.rail_header,window.main_header,
        window.detail_header,window.owned_note,window.qty_preset_caption,window.safe_note,
        window.catalog_counter)]
    window.close()
    window.core.cleanup()
    window.deleteLater()
    del window
    QTest.qWait(420)
    QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete)
    gc.collect()
    assert all(ref() is None for ref in tracked)


@pytest.fixture
def editor():
    app = QApplication.instance() or QApplication([])
    window = create_demo_window()
    try:
        yield window
    finally:
        window.core.reset()
        window._quantity_user_edited = False
        window.close()
        window.deleteLater()
        app.processEvents()
        window.core.cleanup()


def test_long_reports_are_scrollable_and_complete(editor, monkeypatch):
    rows = [f'{i}: <b>Test</b> ' + 'X' * 100 for i in range(1240)]
    seen = []

    def inspect(dialog):
        dialog.show()
        QApplication.processEvents()
        seen.append(dialog.body.toPlainText())
        assert dialog.body.isReadOnly()
        assert dialog.height() <= dialog.screen().availableGeometry().height()
        assert (dialog.body.verticalScrollBar().maximum() > 0) == (dialog.windowTitle() == 'Icons')
        assert dialog.rect().contains(dialog.back.geometry())
        dialog.back.click()
        assert not dialog.isVisible()

    monkeypatch.setattr(ReportDialog, 'exec', inspect)
    editor.show_report('Icons', rows)
    editor.lang.setCurrentIndex(1)
    editor.show_report('Help', ['Ctrl+S'], count=False)
    assert seen == ['Найдено: 1240\n' + '\n'.join(rows), 'Ctrl+S']


@pytest.mark.parametrize('size', [QSize(1093, 566), QSize(1280, 672), QSize(800, 600)])
def test_scaled_down_desktop_can_reach_controls(editor, size):
    editor.fit_workspace(size)
    editor.show()
    QApplication.processEvents()
    scroll = editor.centralWidget()
    assert isinstance(scroll, QScrollArea)
    assert size.width() >= editor.width() and size.height() >= editor.height()
    assert scroll.verticalScrollBar().maximum() > 0
    assert not editor.canvas._scaled_wall.isNull()
    viewport = scroll.viewport()
    for control in (editor.window_buttons['close'], editor.navigation['inventory'],
                    editor.help_button, editor.qty, editor.apply_btn):
        scroll.ensureWidgetVisible(control)
        QApplication.processEvents()
        assert viewport.rect().contains(QRect(control.mapTo(viewport,QPoint()), control.size()))
    editor.qty.setValue(8)
    editor.apply_btn.click()
    assert editor.core.quantity(3207) == 8
    assert viewport.rect().contains(QRect(editor.notice.mapTo(viewport,QPoint()), editor.notice.size()))


def test_table_headers_and_control_names_follow_size_and_language(editor):
    editor.fit_workspace(QSize(1536, 864))
    editor.show()
    assert editor.centralWidget() is editor.canvas
    for language in (0, 1):
        editor.lang.setCurrentIndex(language)
        for width in (1280, 1460, 1536):
            editor.resize(width, 720)
            QApplication.processEvents()
            for table in (editor.cat_table, editor.inv_table):
                header = table.horizontalHeaderItem(3)
                metrics = table.horizontalHeader().fontMetrics()
                compact = width < 1460 or metrics.horizontalAdvance('В инвентаре') + 30 > table.columnWidth(3)
                expected = ('Кол-во' if compact else 'В инвентаре') if not language else 'Owned'
                assert header.text() == expected
                assert header.toolTip()
                assert table.fontMetrics().horizontalAdvance(header.text()) + 12 <= table.columnWidth(3)
        for control in (editor.lang, editor.qty, editor.cat_search, editor.inv_search,
                        editor.help_button, editor.favorite_btn, editor.cat_quick_favorite,
                        editor.inv_quick_favorite, *editor.window_buttons.values()):
            assert control.accessibleName()
        assert editor.help_button.accessibleName() == ('Help' if language else 'Справка')


def test_long_unbroken_name_and_review_filename_are_available(editor):
    editor.resize(1280, 720)
    editor.show()
    name = 'ОченьДлинныйПредмет' * 10
    editor.item_name.setText(name)
    editor.core.source = Path('save-' + 'A' * 190 + '-123.dat')
    review = ChangesDialog(editor, 'overwrite')
    review.resize(650, 400)
    review.show()
    QApplication.processEvents()
    try:
        assert editor.item_name.textFormat() == Qt.TextFormat.PlainText
        assert editor.item_name.accessibleName() == editor.item_name.toolTip() == name
        assert editor.item_name.fontMetrics().horizontalAdvance(editor.item_name.text()) <= editor.item_name.width()
        assert review.destination.toolTip().endswith(editor.core.source.name)
        assert review.destination.text().endswith('-123.dat')
        assert review.destination.fontMetrics().horizontalAdvance(review.destination.text()) <= review.destination.width()
    finally:
        review.reject()
        review.deleteLater()


def test_review_controls_fit_a_scaled_laptop_desktop(editor):
    editor.fit_workspace(QSize(911,464))
    editor.show()
    editor.qty.setValue(20)
    review=ChangesDialog(editor,'copy')
    review.show()
    QApplication.processEvents()
    try:
        assert review.width()<=editor.width()-40
        assert review.height()<=editor.height()-60
        assert review.rect().contains(review.proceed.geometry())
        assert review.rect().contains(review.back.geometry())
        assert review.note.heightForWidth(review.note.width())<=review.note.height()
    finally:
        review.reject()
        review.deleteLater()
