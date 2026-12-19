"""Legacy editor file safety, startup races and failed background tasks."""
import csv
import os
from pathlib import Path
import queue
import tkinter as tk
from unittest.mock import Mock, patch

import pytest

from app import Editor
from catalog_core import MAX_NAME_LENGTH, load_catalog_json, save_catalog_json, user_catalog_path
from cs3_save import CS3Save, SAVE_SIZE
from game_scan import ScanResult, config_dir
from i18n import set_language, tr
from save_io import atomic_write
from test_v70_release_regressions import synthetic_save


@pytest.fixture
def editor(tmp_path, monkeypatch):
    """Run file callbacks without creating windows or scheduling startup tasks."""
    monkeypatch.setenv('APPDATA', str(tmp_path / 'profile'))
    e = Editor.__new__(Editor)
    e.source = tmp_path / 'save016.dat'
    e.source.write_bytes(synthetic_save())
    e.save = CS3Save.from_file(e.source)
    e.save.set_quantity(20, 7)
    e._history = [e.source.read_bytes()]
    e.language = 'ru'
    e.settings = {}
    e.builtin = {}
    e.scanned_catalog = {}
    e.catalog = {20: {'id': 20, 'name': 'English item', 'description': 'A test item.'}}
    e.user_overrides = {}
    e.english_catalog = {}
    e._ru_scanned_names = set()
    return e


def export(editor, kind, path):
    with patch('app.filedialog.asksaveasfilename', return_value=str(path)), \
            patch('app.messagebox.showinfo') as success, patch('app.messagebox.showerror') as error:
        if kind == 'translations':
            editor.export_missing_translations()
        else:
            editor.export_catalog_csv(kind)
        return success, error


@pytest.mark.parametrize('kind', ['inventory', 'catalog', 'translations'])
@pytest.mark.parametrize('target', ['source', 'other_dat', 'linked_csv'])
def test_export_protects_saves_and_aliases(editor, tmp_path, kind, target):
    path = editor.source
    if target == 'other_dat':
        path = tmp_path / 'save002.dat'
        path.write_bytes(synthetic_save(((20, 9),)))
    elif target == 'linked_csv':
        path = tmp_path / 'alias.csv'
        os.link(editor.source, path)
    before = path.read_bytes()
    success, error = export(editor, kind, path)
    error.assert_called_once()
    success.assert_not_called()
    assert path.read_bytes() == before
    assert editor.source.read_bytes() == synthetic_save()
    assert editor.save.changed


@pytest.mark.parametrize('kind', ['inventory', 'catalog', 'translations'])
def test_export_is_atomic_and_writes_utf8(editor, tmp_path, kind):
    target = tmp_path / 'отчёт.csv'
    target.write_bytes(b'old')
    with patch('save_io.os.replace', side_effect=PermissionError('locked')):
        success, error = export(editor, kind, target)
    success.assert_not_called()
    error.assert_called_once()
    assert target.read_bytes() == b'old'
    assert not list(tmp_path.glob('.cs3-save-*'))
    success, error = export(editor, kind, target)
    success.assert_called_once()
    error.assert_not_called()
    assert target.read_bytes().startswith(b'\xef\xbb\xbf')
    with target.open(encoding='utf-8-sig', newline='') as stream:
        assert next(csv.DictReader(stream))['ID'] == '20'


def test_inventory_export_without_save_does_not_replace_file(editor, tmp_path):
    editor.save = editor.source = None
    output = tmp_path / 'export.csv'
    output.write_bytes(b'old')
    export(editor, 'inventory', output)
    assert output.read_bytes() == b'old'


def test_backup_and_verified_replacement(editor, tmp_path):
    first = tmp_path / 'save016.dat.bak'
    first.write_bytes(b'earlier backup')
    assert editor._write_atomic(editor.source, True)
    assert first.read_bytes() == b'earlier backup'
    assert next(tmp_path.glob('save016.dat.bak-*')).read_bytes() == synthetic_save()
    assert CS3Save.from_file(editor.source).bytes() == editor.save.bytes()


@pytest.mark.parametrize('overwrite', [True, False])
def test_external_change_during_backup_stops_commit(editor, tmp_path, overwrite):
    target = editor.source if overwrite else tmp_path / 'save002.dat'
    original = synthetic_save()
    target.write_bytes(original)
    external = synthetic_save(((20, 75),))

    def race(path, payload, **options):
        atomic_write(path, payload, **options)
        if path != target:
            target.write_bytes(external)

    with patch('app.messagebox.askyesno', return_value=True), patch('app.atomic_write', side_effect=race), \
            pytest.raises(RuntimeError, match='modified'):
        editor._write_atomic(target, overwrite)
    assert target.read_bytes() == external
    assert next(tmp_path.glob(target.name + '.bak*')).read_bytes() == original
    assert editor.save.changed and editor._history
    assert not list(tmp_path.glob('.cs3-save-*'))


@pytest.mark.parametrize('backup', [True, False])
def test_new_destination_or_backup_publish_never_clobbers_racing_file(editor, tmp_path, backup):
    target = editor.source if backup else tmp_path / 'save002.dat'
    new_file = tmp_path / 'save016.dat.bak' if backup else target
    publish = os.rename if os.name == 'nt' else os.link

    def race(src, dst):
        new_file.write_bytes(b'written by another application')
        return publish(src, dst)

    with patch.object(os, publish.__name__, side_effect=race), pytest.raises(FileExistsError):
        editor._write_atomic(target, backup)
    assert new_file.read_bytes() == b'written by another application'
    assert editor.source.read_bytes() == synthetic_save()
    assert not list(tmp_path.glob('.cs3-save-*'))


def test_new_copy_and_confirmed_slot_replacement(editor, tmp_path):
    target = tmp_path / 'save002.dat'
    assert editor._write_atomic(target, False)
    assert target.read_bytes() == editor.save.bytes()
    editor.save.set_quantity(20, 9)
    before = target.read_bytes()
    with patch('app.messagebox.askyesno', return_value=False):
        assert not editor._write_atomic(target, False)
    assert not list(tmp_path.glob('*.bak*'))
    assert target.read_bytes() == before
    with patch('app.messagebox.askyesno', return_value=True):
        assert editor._write_atomic(target, False)
    assert next(tmp_path.glob('save002.dat.bak-*')).read_bytes() == before
    assert target.read_bytes() == editor.save.bytes()
    assert editor.source.read_bytes() == synthetic_save()


def test_copy_refuses_alias_incompatible_or_wrong_extension(editor, tmp_path):
    alias = tmp_path / 'save002.dat'
    os.link(editor.source, alias)
    invalid = tmp_path / 'save003.dat'
    invalid.write_bytes(b'invalid')
    for path in (editor.source, alias, invalid, tmp_path / 'other.txt'):
        with pytest.raises(ValueError):
            editor._write_atomic(path, False)
    assert editor.source.read_bytes() == synthetic_save()
    assert invalid.read_bytes() == b'invalid'
    assert not (tmp_path / 'other.txt').exists()


def test_temporary_file_is_checked_before_publication(editor, tmp_path):
    with patch('save_io.os.fsync', side_effect=lambda fd: os.ftruncate(fd, 0)), \
            pytest.raises(OSError, match='verify the temporary file'):
        editor._write_atomic(editor.source, True)
    assert editor.source.read_bytes() == synthetic_save()
    assert not list(tmp_path.glob('*.bak*'))
    assert not list(tmp_path.glob('.cs3-save-*'))


def test_compare_and_overwrite_reject_oversized_files_before_reading(editor):
    with editor.source.open('wb') as stream:
        stream.truncate(SAVE_SIZE * 10)
    with patch('app.filedialog.askopenfilenames', return_value=[editor.source] * 2), \
            patch.object(Path, 'open', side_effect=AssertionError('unexpected read')), \
            patch('app.messagebox.showerror') as error:
        editor.compare_saves()
        error.assert_called_once()
        with pytest.raises(ValueError):
            editor._write_atomic(editor.source, True)


def test_startup_timer_does_not_replace_manual_open_or_ignore_preference(editor):
    editor.auto_latest = Mock()
    editor.auto_latest.get.return_value = False
    editor.save.reset()
    with patch('app.save_directories') as paths:
        editor.load_latest_save(manual=False)
        editor.save = None
        editor.load_latest_save(manual=False)
        paths.assert_not_called()


def test_failed_open_keeps_edit_history_and_label(editor, tmp_path):
    editor.save_line = Mock()
    previous = editor.save
    with pytest.raises(OSError):
        editor._accept_save(tmp_path / 'removed.dat', CS3Save(synthetic_save()))
    assert editor.save is previous and editor.source.name == 'save016.dat'
    assert editor._history == [synthetic_save()]
    with patch('app.messagebox.askyesno', return_value=True), patch('app.save_directories', return_value=[]), \
            patch('app.messagebox.showwarning'):
        editor.load_latest_save()
    editor.save_line.set.assert_not_called()


@pytest.mark.parametrize('loaded', [True, False])
def test_open_directory_never_launches_a_file(editor, loaded):
    invalid = editor.source
    editor.source = invalid / 'save002.dat' if loaded else None
    editor._show_text = Mock()
    with patch('app.save_directories', return_value=[invalid]), \
            patch('app.os.startfile', create=True) as launch, patch('app.messagebox.showinfo') as info:
        editor.open_saves_folder()
    launch.assert_not_called()
    editor._show_text.assert_not_called()
    info.assert_called_once()


def test_open_directory_handles_unavailable_shell(editor):
    editor._show_text = Mock(side_effect=OSError('unavailable'))
    with patch('app.os.startfile', create=True, side_effect=OSError('unavailable')), \
            patch('app.messagebox.showerror') as error:
        editor.open_saves_folder()
    error.assert_called_once()


def test_opening_a_new_slot_clears_old_bulk_selection(tmp_path, monkeypatch):
    monkeypatch.setenv('APPDATA', str(tmp_path / 'profile'))
    try:
        window = Editor()
    except tk.TclError as exc:
        if 'display' in str(exc).lower():
            pytest.skip('Legacy Tk UI requires a display')
        raise
    try:
        for job in window._startup_jobs:
            window.after_cancel(job)
        window.catalog = {i: {'id': i, 'name': f'Item {i}'} for i in [20, 60]}
        for slot in (1, 2):
            path = tmp_path / f'save{slot:03d}.dat'
            path.write_bytes(synthetic_save())
            window._accept_save(path, CS3Save.from_file(path))
            window.update()
            if slot == 1:
                window.all_tree.selection_set('all20', 'all60')
                window.tree.selection_set('inv20', 'inv60')
                window.update()
                assert window.selected_item is not None
        assert not window.tree.selection() and not window.all_tree.selection()
        assert window.selected_item is None and not window.item_var.get()
    finally:
        window.destroy()


@pytest.mark.parametrize('method', ['open_catalog', 'import_english_catalog'])
def test_failed_import_does_not_leak_into_later_saves(editor, method):
    with patch('app.filedialog.askopenfilename', return_value='sample.tbl'), \
            patch('app.load_external_catalog', return_value=editor.catalog), \
            patch('app.save_catalog_json', side_effect=PermissionError('locked')), \
            patch('app.messagebox.showerror') as error:
        getattr(editor, method)()
    error.assert_called_once()
    assert editor.user_overrides == editor.english_catalog == {}


def test_malformed_translation_csv_has_controlled_error(editor, tmp_path):
    target = tmp_path / 'translations.csv'
    target.write_text('ID,Russian name,Russian description\n20,' + 'x' * (csv.field_size_limit()+1) + ',')
    with patch('app.filedialog.askopenfilename', return_value=str(target)), \
            patch('app.messagebox.showerror') as error:
        editor.import_ru_dlc_translations()
    error.assert_called_once()
    assert not editor.user_overrides


@pytest.mark.parametrize('extra', [0, 1])
def test_dlc_translation_name_limit_preserves_other_translations(editor, tmp_path, extra):
    previous = {60: {'id': 60, 'name': 'Мой перевод'}}
    editor.user_overrides = previous.copy()
    save_catalog_json(user_catalog_path(), previous)
    target = tmp_path / 'translations.csv'
    name = 'Я' * (MAX_NAME_LENGTH + extra)
    target.write_text(f'ID,Russian name,Russian description\n20,{name},\n', encoding='utf-8')
    editor._refresh = Mock()
    editor._item_images = editor._detail_images = editor._resolved_icon_paths = {}
    with patch('app.filedialog.askopenfilename', return_value=str(target)), \
            patch('app.messagebox.showerror') as error, patch('app.messagebox.showinfo') as success:
        editor.import_ru_dlc_translations()
    reloaded = load_catalog_json(user_catalog_path())
    assert reloaded == editor.user_overrides and reloaded[60] == previous[60]
    if extra:
        error.assert_called_once()
        assert reloaded == previous
    else:
        success.assert_called_once()
        assert reloaded[20]['name'] == name


@pytest.mark.parametrize('operation', ['scan', 'icons'])
@pytest.mark.parametrize('start_failure', [True, False])
def test_failed_workers_notify_tk_and_stop_polling(editor, operation, start_failure):
    editor._scanning = editor._icon_downloading = False
    editor.scan_button = Mock()
    editor.icons_button = Mock()
    editor._scan_events = queue.Queue()
    editor._icon_events = queue.Queue()
    editor.scan_info = Mock()
    editor.icon_status = Mock()
    editor.winfo_exists = Mock(return_value=True)
    editor.after = Mock()
    editor._item_images = {}
    editor._detail_images = {}
    editor._resolved_icon_paths = {}
    editor.refresh_catalog = editor.refresh_inventory = Mock()
    editor._icon_status_text = Mock(return_value='Icons')
    editor.icon_status.get.return_value = 'Icons'

    def run_thread(*, target, **kwargs):
        if start_failure:
            return Mock(start=Mock(side_effect=RuntimeError('cannot start')))
        return Mock(start=target)

    with patch('app.threading.Thread', side_effect=run_thread), \
            patch('app.find_game_install', side_effect=RuntimeError('scan failed')), \
            patch('app.download_original_icons', side_effect=RuntimeError('download failed')), \
            patch('app.messagebox.showwarning') as warning, patch('app.messagebox.showerror') as error:
        if operation == 'scan':
            editor.start_scan()
            editor._check_scan_events()
            assert not editor._scanning and editor._scan_poll_job is None
            editor.scan_button.configure.assert_called_with(state='normal')
            error.assert_called_once()
        else:
            editor.start_icon_download()
            editor._check_icon_events()
            assert not editor._icon_downloading and editor._icon_poll_job is None
            editor.icons_button.configure.assert_called_with(state='normal')
            warning.assert_called_once()
    assert editor.after.call_count == 1


def queue_scan(editor, tmp_path, items):
    editor._scan_events = queue.Queue()
    editor._scan_events.put(('result', True, ScanResult(tmp_path, items=items)))
    editor.winfo_exists = Mock(return_value=True)
    editor.scan_button = editor.scan_info = Mock()
    editor._populate_categories = editor._refresh = Mock()
    editor._show_text = Mock()
    editor._item_images = editor._detail_images = editor._resolved_icon_paths = {}


def test_catalog_cache_size_error_is_reported_by_scan_callback(editor, tmp_path):
    queue_scan(editor, tmp_path, editor.catalog)
    with patch('app.save_catalog_json', side_effect=ValueError('too large')):
        editor._check_scan_events()
    assert 'too large' in editor._show_text.call_args.args[1]


def test_legacy_scan_preserves_shared_ru_and_dlc_cache(editor, tmp_path):
    editor.scanned_catalog = {
        0: {'id': 0, 'name': 'Бальзам', 'description': 'Описание', '_locale': 'ru'},
        100: {'id': 100, 'name': 'EP 1', 'description': '◆', '_locale': 'ru'},
        3800: {'id': 3800, 'name': 'Мой DLC', '_source': 'dlc'},
    }
    queue_scan(editor, tmp_path, {
        0: {'id': 0, 'name': 'Tear Balm', 'description': 'Restores HP.', '_locale': 'en'},
        100: {'id': 100, 'name': 'EP 1', 'description': 'English text.', '_locale': 'en'},
        200: {'id': 200, 'name': 'Item', 'description': 'Русский текст', '_locale': 'ru'},
    })
    editor._check_scan_events()
    scanned = load_catalog_json(config_dir() / 'catalog_scanned.json')
    english = load_catalog_json(config_dir() / 'catalog_english.json')
    assert scanned[0]['name'] == 'Бальзам' and scanned[0]['description'] == 'Описание'
    assert scanned[3800]['name'] == 'Мой DLC'
    assert editor._get_name(100) == 'EP 1'
    assert english[0]['name'] == 'Tear Balm'
    assert english[100]['description'] == 'English text.'
    assert 200 not in english


@pytest.mark.parametrize('description', ['Русская строка', 'Un objet de soins.'])
def test_legacy_english_import_does_not_poison_shared_cache(editor, description):
    records = {i: {'id': i, 'name': 'English item', 'description': 'The item'} for i in range(30)}
    records[0]['description'] = description
    with patch('app.filedialog.askopenfilename', return_value='sample.tbl'), \
            patch('app.load_external_catalog', return_value=records), patch('app.save_catalog_json') as save, \
            patch('app.messagebox.showerror') as error:
        editor.import_english_catalog()
    save.assert_not_called()
    error.assert_called_once()
    assert not editor.english_catalog


def test_legacy_translation_for_write_errors_and_table_headers():
    set_language('en')
    try:
        assert tr('Повреждена таблица типов') == 'Corrupt TBL type table'
        assert tr('Для сохранения выберите файл с расширением .dat.') == 'Choose a .dat file for the save.'
    finally:
        set_language('ru')


def test_tk_import_does_not_transfer_bad_legacy_translations_to_qt(editor,tmp_path):
    from qt_backend import EditorCore
    valid_dlc = {'id':3800,'name':'Snow Rabbit','description':'DLC costume','_source':'dlc'}
    stale = {
        2345: {'id':2345,'name':'Hat','description':'Костюм персонажа'},
        2346: {'id':2346,'name':'Chapeau','description':'Un objet de soins.'},
        2347: {'id':2347,'name':'HP 1','_locale':'ru'},
        3800: valid_dlc,
        60: {'id':60,'name':'U-Material'},
    }
    save_catalog_json(config_dir()/'catalog_english.json',stale)
    assert set(EditorCore().english)=={60,3800}
    editor.english_catalog=stale
    source=tmp_path/'original.csv'
    source.write_text('0,Tear Balm,Restores HP.\n',encoding='utf-8')
    editor._refresh=Mock()
    with patch('app.filedialog.askopenfilename',return_value=str(source)), \
            patch('app.messagebox.showinfo') as success:
        editor.import_english_catalog()
        success.assert_called_once()
    restored=EditorCore()
    assert set(restored.english)=={0,60,3800}
    assert restored.english[3800]==valid_dlc
    assert restored.english[0]['name']=='Tear Balm'
