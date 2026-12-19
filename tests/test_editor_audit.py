"""Regression tests for slot changes, live Qt filtering and profile recovery."""
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QDesktopServices
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QMenu, QMessageBox

from beta_config import STABLE_FOLDER, beta_dir, seed_beta_profile
from catalog_core import save_catalog_json
from game_scan import ScanResult
from preview_demo import demo_catalog, synthetic_demo_save
from qt_changes_dialog import ChangesDialog
from qt_backend import EditorCore
from qt_window import MainWindow
from save_scan import save_directories


@pytest.fixture
def editor(tmp_path, monkeypatch):
    monkeypatch.setenv('APPDATA', str(tmp_path/'profile'))
    app = QApplication.instance() or QApplication([])
    core = EditorCore()
    core.base, core.english = demo_catalog()
    core.rebuild_catalog()
    source = tmp_path/'save001.dat'
    source.write_bytes(synthetic_demo_save())
    core.open_file(source)
    window = MainWindow(core)
    window.show()
    app.processEvents()
    try:
        yield window
    finally:
        core.reset()
        window._tab_drafts.clear()
        window._quantity_user_edited = False
        window.close()
        window.deleteLater()
        app.processEvents()


@pytest.mark.parametrize('method', ['open', 'latest', 'silent'])
def test_new_slot_does_not_inherit_single_or_bulk_selection(editor, tmp_path, method):
    target = tmp_path/'save002.dat'
    target.write_bytes(synthetic_demo_save())
    editor.cat_table.selectAll()
    editor.show_section('inventory')
    editor.inv_table.selectAll()
    assert editor.inv_bulk_bar.isVisible()
    if method == 'open':
        with patch.object(QFileDialog,'getOpenFileName',return_value=(str(target),'')):
            editor.open_save_dialog()
    else:
        with patch('qt_backend.save_directories',return_value=[tmp_path]):
            editor.load_latest(silent=method=='silent')
    assert editor.core.source == target
    assert editor.active_item_id is None
    assert not editor.selected_ids(editor.cat_table)
    assert not editor.selected_ids(editor.inv_table)
    assert editor.bulk_bar.isHidden() and editor.inv_bulk_bar.isHidden()
    table = editor.inv_table
    QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton,
                     pos=table.visualItemRect(table.item(0,0)).center())
    assert editor.active_item_id == int(table.item(0,1).text())
    assert editor.apply_btn.isEnabled()


@pytest.mark.parametrize('kind', ['catalog','inventory'])
def test_filtered_out_or_deselected_item_cannot_be_deleted(editor, kind):
    editor.show_section(kind)
    table, search = ((editor.cat_table,editor.cat_search) if kind=='catalog'
                     else (editor.inv_table,editor.inv_search))
    before = editor.core.save.bytes()
    table.selectRow(0)
    table.clearSelection()
    assert editor.active_item_id is None
    table.selectRow(0)
    assert editor.active_item_id is not None
    search.setText('no_such_item')
    QTest.qWait(240)
    assert table.rowCount() == 0
    assert editor.active_item_id is None
    assert not editor.apply_btn.isEnabled() and not editor.delete_btn.isEnabled()
    editor.delete_single()
    editor.apply_single()
    assert editor.core.save.bytes() == before


def test_delayed_startup_does_not_replace_manual_open(editor):
    with patch.object(editor.core,'latest') as load:
        editor.initial_load()
    load.assert_not_called()


@pytest.mark.parametrize('filter_before_switch', [False, True])
@pytest.mark.parametrize('pending', [False, True])
def test_switch_while_filtering_cannot_delete_a_hidden_item(editor, filter_before_switch, pending):
    row=next(i for i in range(editor.cat_table.rowCount()) if editor.cat_table.item(i,1).text()=='3207')
    editor.cat_table.selectRow(row)
    if pending:
        editor.qty.setValue(17)
    original=editor.core.save.bytes()
    if filter_before_switch:
        editor.cat_search.setText('no_such_item')
    editor.show_section('inventory')
    if not filter_before_switch:
        editor.inv_search.setText('no_such_item')
    QTest.qWait(240)
    if filter_before_switch:
        editor.show_section('catalog')
    assert editor.active_item_id is None
    assert not editor.delete_btn.isEnabled() and not editor.apply_btn.isEnabled()
    editor.delete_btn.click()
    assert editor.core.save.bytes()==original


def test_bad_filesystem_timestamp_keeps_slot_usable(editor):
    with patch('qt_window.datetime') as clock:
        clock.fromtimestamp.side_effect=OverflowError()
        editor.refresh_save_labels()
    assert editor.rail_date.text()=='?'
    assert editor.btn_savecopy.isEnabled()


def test_review_warning_survives_maximum_item_name(editor):
    editor.core.catalog[3207]['name']='item '*819
    editor.show_item(3207)
    editor.qty.setValue(20)
    review=ChangesDialog(editor,'copy')
    review.resize(650,380)
    review.show()
    QApplication.processEvents()
    try:
        assert 'ID 3207' in review.note.text()
        assert 'не будет записан' in review.note.text()
        assert review.note.heightForWidth(review.note.width())<=review.note.height()
        assert review.table.height()>90
        assert review.rect().contains(review.proceed.geometry())
    finally:
        review.reject()
        review.deleteLater()


@pytest.mark.parametrize('bad_path',['x\0y','x'+chr(0xd800)])
def test_unusable_profile_path_does_not_break_open_or_other_preferences(tmp_path,monkeypatch,bad_path):
    monkeypatch.setenv('APPDATA',str(tmp_path))
    beta_dir().mkdir()
    settings=beta_dir()/'settings.json'
    settings.write_text(json.dumps({'game_root':bad_path,'save_directory':bad_path,'language':'en'}))
    core=EditorCore()
    assert core.settings['game_root']==core.settings['save_directory']==''
    slot=tmp_path/'save003.dat'
    slot.write_bytes(synthetic_demo_save())
    assert core.open_file(slot)==slot
    assert json.loads(settings.read_text('utf-8'))['language']=='en'
    with patch('qt_backend.save_settings',side_effect=UnicodeError('Invalid setting')):
        assert core.open_file(slot)==slot
    assert core.persistence_warning and core.source==slot


def test_unchanged_rows_survive_edit_and_refresh_uses_new_metadata(editor):
    table = editor.cat_table
    table.selectRow(0)
    untouched = table.item(2,0)
    iid = editor.active_item_id
    editor.qty.setValue(8)
    editor.apply_single()
    assert table.item(0,3).text() == '8'
    assert table.item(2,0) is untouched
    assert editor.selected_ids(table) == [iid]
    editor.core.catalog[iid]['name']='Новое имя'
    editor.refresh_catalog()
    assert table.item(0,0).text() == 'Новое имя'
    assert editor.selected_ids(table) == [iid]
    editor.undo()
    assert not editor.core.save.changed
    assert table.item(0,0).data(Qt.ItemDataRole.UserRole+1) is None


def test_context_menu_reused_and_preset_only_previews(editor):
    editor.cat_table.selectRow(0)
    for _ in range(5):
        editor.qty.customContextMenuRequested.emit(QPoint(2,2))
        menu, = editor.qty.findChildren(QMenu)
        menu.hide()
    menu.actions()[-1].trigger()
    assert editor.qty.value() == 99 and not editor.core.save.changed


def test_stale_quantity_menu_cannot_change_an_empty_card(editor):
    editor.cat_table.selectRow(0)
    editor.qty.customContextMenuRequested.emit(QPoint(2,2))
    editor.cat_table.clearSelection()
    assert not editor.quantity_menu.isVisible() and not editor.qty.isEnabled()
    editor.quantity_menu.actions()[-1].trigger()
    assert editor.qty.value()==1
    assert not editor.core.save.changed


@pytest.mark.parametrize('other_selection',[False,True])
def test_navigation_keeps_draft_with_its_item_only(editor,other_selection):
    editor.show_section('inventory')
    if other_selection:editor.inv_table.selectRow(0)
    editor.show_section('catalog')
    table=editor.cat_table
    row=next(i for i in range(table.rowCount()) if table.item(i,1).text()=='3204')
    table.selectRow(row)
    editor.qty.setValue(52)
    editor.show_section('tools')
    editor.show_section('inventory')
    assert editor.active_item_id!=3204 and editor.qty.value()!=52
    assert editor.pending_quantity_ids()==[3204]
    with patch.object(QMessageBox,'question',return_value=QMessageBox.StandardButton.No):
        assert not editor.confirm_dirty()
    dialog=ChangesDialog(editor,'copy')
    assert '3204' in dialog.note.text()
    dialog.deleteLater()
    editor.show_section('catalog')
    assert editor.active_item_id==3204 and editor.qty.value()==52
    assert not editor.core.save.changed
    editor.apply_single()
    assert editor.core.quantity(3204)==52 and not editor.pending_quantity_ids()


@pytest.mark.parametrize('action',['click','search'])
def test_selecting_another_inventory_item_retains_catalog_draft(editor,action):
    def select_id(table,iid):
        row=next(i for i in range(table.rowCount()) if table.item(i,1).text()==str(iid))
        table.scrollToItem(table.item(row,0))
        QApplication.processEvents()
        QTest.mouseClick(table.viewport(),Qt.MouseButton.LeftButton,
                         pos=table.visualItemRect(table.item(row,0)).center())

    select_id(editor.cat_table,3207)
    editor.qty.setValue(52)
    editor.tabinv.click()
    assert editor.active_item_id==3207 and editor.qty.value()==52
    if action=='click':
        select_id(editor.inv_table,3201)
        assert editor.active_item_id==3201 and editor.qty.value()==1
    else:
        editor.inv_search.setText('3201')
        QTest.qWait(240)
        assert editor.active_item_id is None and not editor.delete_btn.isEnabled()
    assert editor.pending_quantity_ids()==[3207]
    editor.tabcat.click()
    assert editor.active_item_id==3207 and editor.qty.value()==52
    assert editor.has_pending_quantity() and not editor.core.save.changed


@pytest.mark.parametrize('previous', [None,'Restores HP.'])
def test_name_only_english_import_survives_restart(tmp_path,monkeypatch,previous):
    monkeypatch.setenv('APPDATA',str(tmp_path))
    core=EditorCore()
    core.base={0:{'id':0,'name':'Бальзам','description':'Описание','category':'consumable'}}
    if previous:
        core.english={0:{'id':0,'name':'Tear Balm','description':previous}}
    core.rebuild_catalog()
    pack=tmp_path/'english.json'
    save_catalog_json(pack,{0:{'id':0,'name':'Tear Balm'}})
    core.import_english_catalog(pack)
    restarted=EditorCore()
    assert restarted.english[0]['name']=='Tear Balm'
    assert restarted.english[0].get('description')==previous
    assert restarted.english[0]['category']=='consumable'
    assert core.description(0)=='Описание'


def test_unknown_dlc_language_cannot_overwrite_existing_translation(tmp_path,monkeypatch):
    monkeypatch.setenv('APPDATA', str(tmp_path))
    core=EditorCore()
    core.base={3975:dict(id=3975,name='Белый кролик',description='Шляпа кролика.',_locale='ru')}
    scan=ScanResult(tmp_path,files=[tmp_path/'t_item.tbl'],items={
        3975:dict(id=3975,name='Snow Rabbit',description='DLC costume',_source='dlc')})
    core.apply_scan_result(scan)
    restored=EditorCore()
    assert restored.item_name(3975)=='Белый кролик'
    assert restored.description(3975)=='Шляпа кролика.'
    assert restored.base[3975]['_source']=='dlc'
    assert 3975 not in restored.english


def test_short_explicit_english_dlc_survives_mixed_cache_cleanup_and_import(tmp_path,monkeypatch):
    monkeypatch.setenv('APPDATA',str(tmp_path))
    dlc=dict(id=3800,name='Snow Rabbit',description='DLC costume',_source='dlc',_locale='en')
    stale=dict(id=2345,name='Hat',description='Костюм персонажа')
    save_catalog_json(beta_dir()/'catalog_english.json',{3800:dlc,2345:stale})
    core=EditorCore()
    assert core.english=={3800:dlc}
    pack=tmp_path/'base.json'
    save_catalog_json(pack,{0:dict(id=0,name='Tear Balm')})
    core.import_english_catalog(pack)
    restored=EditorCore()
    assert set(restored.english)=={0,3800}
    assert restored.english[3800]==dlc


def test_partial_cache_failure_keeps_scan_visible_and_warns(editor,tmp_path):
    blocked=beta_dir()/'catalog_english.json'
    blocked.mkdir()
    scan=ScanResult(tmp_path,files=[tmp_path/'t_item.tbl'],items={
        1:dict(id=1,name='Teara Balm',description='Restores HP.')})
    editor.on_scan_result(scan)
    editor.on_scan_finished()
    assert editor._scan_succeeded and not editor._scan_error
    assert editor.core.english[1]['name']=='Teara Balm'
    assert 'сохранить' in editor.notice.text() and blocked.name in editor.notice.toolTip()
    assert 'не полностью' in editor.scan_state.text()
    assert EditorCore().base[1]['name']=='Teara Balm'
    blocked.rmdir()
    editor.on_scan_result(scan)
    editor.on_scan_finished()
    assert not editor.core.scan_cache_warning and not editor.notice.toolTip()
    assert EditorCore().english[1]['name']=='Teara Balm'


def test_large_batch_keeps_recent_ids_in_order(editor):
    editor.core.change({20:6,21:7})
    editor.core.change({20:9,60:1})
    assert editor.core.recent==[60,20,21]
    editor.core.change(dict.fromkeys(range(100,200),2))
    assert editor.core.recent==list(range(199,175,-1))
    assert EditorCore().recent==editor.core.recent


def test_cli_rejects_missing_report_name_and_save_path(tmp_path):
    slot=tmp_path/'save001.dat'
    original=synthetic_demo_save()
    slot.write_bytes(original)
    script=Path(__file__).resolve().parents[1]/'qt_window.py'
    for args in ([],[str(slot)]):
        run=subprocess.run([sys.executable,str(script),'--self-test','--self-test-report',*args],
                           capture_output=True,timeout=30,cwd=tmp_path,
                           env={**os.environ,'APPDATA':str(tmp_path),'QT_QPA_PLATFORM':'offscreen'})
        assert run.returncode==2 and b'Traceback' not in run.stderr
        assert slot.read_bytes()==original


def test_migration_cannot_replace_a_concurrently_created_profile(tmp_path,monkeypatch):
    monkeypatch.setenv('APPDATA',str(tmp_path))
    stable=tmp_path/STABLE_FOLDER
    stable.mkdir()
    (stable/'settings.json').write_bytes(b'old')
    operation = 'rename' if os.name=='nt' else 'link'
    publish = getattr(os,operation)
    def competing_copy(source,destination):
        Path(destination).write_bytes(b'fresh settings')
        return publish(source,destination)
    with patch('save_io.os.'+operation,side_effect=competing_copy):
        seed_beta_profile()
    assert (beta_dir()/'settings.json').read_bytes()==b'fresh settings'
    assert not list(beta_dir().glob('*.tmp'))


def test_invalid_saved_path_does_not_block_discovery_or_open_a_file(editor,tmp_path):
    default=tmp_path/'Saved Games/FALCOM/ed8_psv3'
    default.mkdir(parents=True)
    assert default in save_directories('bad\0path',home=tmp_path)
    editor.core.settings['save_directory']=str(editor.core.source)
    editor.core.source=None
    with patch('save_scan.save_directories',return_value=[]),patch.object(QDesktopServices,'openUrl') as launch:
        editor.open_save_dir()
        launch.assert_not_called()
    with patch('save_scan.save_directories',return_value=[default]),patch.object(QDesktopServices,'openUrl') as launch:
        editor.open_save_dir()
        assert Path(launch.call_args.args[0].toLocalFile())==default
