"""Regression coverage for catalog imports, settings and optional icon sources."""
import csv
from http.client import IncompleteRead
import io
import json
import struct
from urllib.request import Request
import zlib

import pytest

import catalog_core
from catalog_core import load_catalog_json, parse_csv, save_catalog_json
from categories import CATEGORY_NAMES
import game_icons
from game_icons import download_original_icons, import_original_icons
from game_scan import find_game_install, is_game_root, load_settings, scan_game_tables
from i18n import EN
from qt_backend import EditorCore
from test_game_scan import make_tbl
from test_quartz_details import help_row, native_files, table


@pytest.mark.parametrize('english', (True, False))
@pytest.mark.parametrize('delimiter', (',', ';'))
def test_catalog_export_import_keeps_description_and_category(tmp_path, english, delimiter):
    source = tmp_path / 'export.csv'
    description = 'Line one, two, three, four, five\nSecond line; details.'
    with source.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream, delimiter=delimiter)
        writer.writerow(['ID', 'Name', 'Category', 'Quantity', 'Description'])
        for iid, label in enumerate(CATEGORY_NAMES.values()):
            writer.writerow([iid, 'Item', EN[label] if english else label, 33, description])
    parsed = parse_csv(source)
    assert [row['category'] for row in parsed.values()] == list(CATEGORY_NAMES)
    assert all(row['description'] == description for row in parsed.values())


def test_csv_legacy_and_quantity_only_formats(tmp_path):
    source = tmp_path / 'items.csv'
    source.write_text('ID,Name,Qty\n1,Potion,45', encoding='utf-8')
    assert parse_csv(source)[1]['description'] == ''
    source.write_text('1;Potion;one, two, three\n2;Spell;quartz;four', encoding='utf-8')
    assert parse_csv(source) == {
        1: {'id': 1, 'name': 'Potion', 'description': 'one, two, three'},
        2: {'id': 2, 'name': 'Spell', 'kind': 'quartz', 'description': 'four'},
    }


@pytest.mark.parametrize('content', ('1,b\n1,c', '1,"unclosed', '1,' + 'a' * 4097))
def test_invalid_or_ambiguous_csv_is_not_silently_saved(tmp_path, content):
    source = tmp_path / 'items.csv'
    source.write_text(content, encoding='utf-8')
    with pytest.raises(ValueError):
        parse_csv(source)


def test_import_and_cache_use_same_byte_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(catalog_core, '_MAX_CATALOG_BYTES', 120)
    target = tmp_path / 'cache.json'
    initial = {0: {'id': 0, 'name': 'Tear Balm'}}
    save_catalog_json(target, initial)
    with pytest.raises(OSError):
        save_catalog_json(target, {**initial, 1: {'id': 1, 'name': 'ё' * 40}})
    assert load_catalog_json(target) == initial
    source = tmp_path / 'items.csv'
    source.write_text('1,' + 'ё' * 60, encoding='utf-8')
    with pytest.raises(ValueError):
        parse_csv(source)


def test_tbl_name_that_cannot_round_trip_is_rejected():
    with pytest.raises(ValueError):
        catalog_core.parse_item_tbl(make_tbl(1, 'a' * 4097))


@pytest.mark.parametrize('invalid', ({'_locale': []}, {'_source': {}}, {'kind': False},
                                      {'element': {}}, {'rarity': 3}, {'character': -1},
                                      {'type_code': True}, {'type_code': 65536}))
def test_invalid_catalog_metadata_rejected(tmp_path, invalid):
    target = tmp_path / 'cache.json'
    save_catalog_json(target, {0: {'id': 0, 'name': 'Tear Balm', **invalid}})
    with pytest.raises(ValueError):
        load_catalog_json(target)


def test_corrupt_nested_preferences_and_cache_do_not_block_startup(tmp_path, monkeypatch):
    monkeypatch.setenv('APPDATA', str(tmp_path))
    folder = tmp_path / 'CS3InventoryEditor_BETA'
    folder.mkdir()
    for name in ('settings.json', 'catalog_scanned.json', 'catalog_english.json'):
        (folder / name).write_text('[' * 2000 + ']' * 2000)
    core = EditorCore()
    assert not core.catalog and core.settings['language'] == 'ru'


def test_large_favorites_and_recents_keep_first_occurrence_order(tmp_path):
    path = tmp_path / 'settings.json'
    values = ['5', 9, 5, *range(12000), 9]
    path.write_text(json.dumps({'favorites': values, 'recents': values}))
    settings = load_settings(path)
    expected = [5, 9] + [n for n in range(12000) if n not in (5, 9, 9999)]
    assert settings['favorites'] == expected
    assert settings['recents'] == expected[:24]


def test_stale_cs4_selection_cannot_block_cs3_discovery(tmp_path):
    common = tmp_path / 'steamapps' / 'common'
    wrong = common / 'Another game'
    game = common / 'Trails of Cold Steel III'
    for root in (wrong, game):
        folder = root / 'data/text/dat_en'
        folder.mkdir(parents=True)
        (folder / 't_item_en.tbl').write_bytes(make_tbl(1, 'Item'))
    (wrong / 'Sen4Launcher.exe').touch()
    (wrong / 'bin/Win64').mkdir(parents=True)
    (wrong / 'bin/Win64/ed8_4_PC.exe').touch()
    assert not is_game_root(wrong)
    with pytest.raises(ValueError):
        scan_game_tables(wrong)
    for stale in (wrong, '~no-such-cs3-user', 'invalid\0path'):
        assert find_game_install(stale, [tmp_path]) == game.resolve()


@pytest.mark.parametrize('template', ('Test %100d %d', 'Test ' + 'x' * 16384 + '%d'))
def test_bad_optional_quartz_help_does_not_invalidate_cache(tmp_path, template):
    path = native_files(tmp_path)
    (tmp_path / 't_itemhelp.tbl').write_bytes(table([
        help_row(0, 'English help', 0), help_row(206, template)]))
    records = catalog_core.parse_item_tbl(path)
    assert 'generated_description' not in records[3438]
    target = tmp_path / 'catalog.json'
    save_catalog_json(target, records)
    assert load_catalog_json(target) == records


def test_icon_redirects_recheck_host_scheme_and_credentials():
    redirect = game_icons._IconRedirect()
    request = Request(game_icons.API_URL)
    good = 'https://static.wikia.nocookie.net/kiseki/a.png'
    assert redirect.redirect_request(request, None, 302, '', {}, good).full_url == good
    for address in ('http://kiseki.fandom.com/img', 'https://example.org/a.png',
                    'https://user@kiseki.fandom.com/img', 'https://kiseki.fandom.com:8443/img'):
        with pytest.raises(ValueError):
            redirect.redirect_request(request, None, 302, '', {}, address)


@pytest.mark.parametrize('response', ([], {'query': None}, {'query': {'pages': [None]}},
                                       {'query': {'pages': [{'title': 'File:a.png', 'imageinfo': [1]}]}}))
def test_malformed_icon_api_response_reports_error(tmp_path, response):
    count, errors = download_original_icons(tmp_path, mapping={'item': 'a.png'},
        opener=lambda req, timeout: io.BytesIO(json.dumps(response).encode()))
    assert count == 0 and errors
    assert not list(tmp_path.iterdir())


def test_interrupted_thumbnail_falls_back_to_original_and_caches(tmp_path):
    url = 'https://static.wikia.nocookie.net/kiseki/'
    page = {'title': 'File:a.png', 'imageinfo': [{'url': url + 'a.png', 'thumburl': url + 'small.png'}]}
    calls = []

    def opener(request, timeout):
        calls.append(request.full_url)
        if request.full_url.startswith(game_icons.API_URL):
            return io.BytesIO(json.dumps({'query': {'pages': [page]}}).encode())
        if 'small.png' in request.full_url:
            raise IncompleteRead(b'partial')
        return catalog_core.resource_path('icons/original/U-Material (Sen III Item).png').open('rb')

    assert download_original_icons(tmp_path, opener=opener, mapping={'item': 'a.png'}) == (1, [])
    assert download_original_icons(tmp_path, opener=opener, mapping={'item': 'a.png'}) == (0, [])
    assert len(calls) == 3


def test_local_png_import_skips_corrupt_pixels_and_oversized_sources(tmp_path):
    def chunk(tag, data):
        return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data))
    header = struct.pack('>IIBBBBB', 1, 1, 8, 6, 0, 0, 0)
    invalid = game_icons.PNG_MAGIC + chunk(b'IHDR', header) + chunk(b'IDAT', b'invalid') + chunk(b'IEND', b'')
    (tmp_path / '1.png').write_bytes(invalid)
    good = catalog_core.resource_path('icons/original/U-Material (Sen III Item).png').read_bytes()
    (tmp_path / '2.png').write_bytes(good + bytes(game_icons.MAX_DOWNLOAD_BYTES))
    (tmp_path / '3.png').write_bytes(good)
    target = tmp_path / 'dest'
    count, skipped = import_original_icons(tmp_path, target)
    assert count == 1 and sorted(skipped) == ['1.png', '2.png']
    assert game_icons.validate_file(target / 'by_id/3.png')
