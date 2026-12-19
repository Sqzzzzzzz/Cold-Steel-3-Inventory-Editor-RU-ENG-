"""Conservative locale checks; Latin letters alone do not establish English."""
import re

CYRILLIC=re.compile(r'[А-Яа-яЁё]')
EN_ANCHORS={0:'Tear Balm',1:'Teara Balm',5:'EP Charge I',60:'U-Material',
            220:'Fishing Bait',2250:'Sports Compendium',3300:'Needle Shoot'}


def catalog_locale(catalog):
    texts=[' '.join((str(r.get('name','')),str(r.get('description',''))))
           for r in catalog.values()]
    text=' '.join(texts)
    if CYRILLIC.search(text):return 'ru'
    # Accented French grammar must not be accepted as an English cache.
    if re.search(r'\b(?:les|des|une|aux|avec|soins|restaure|dégâts|équipé)\b',text,re.I):return 'fr'
    if any(catalog.get(i,{}).get('name')==name for i,name in EN_ANCHORS.items()):return 'en'
    if re.search(r'\b(?:the|with|restores|increases|reduces|English|equipped|allows)\b',text,re.I):return 'en'
    return 'unknown'


def english_catalog(catalog):
    return bool(catalog) and catalog_locale(catalog)=='en'


def clean_english_cache(catalog):
    """Keep neutral DLC names but isolate old translations from English text."""
    return {
        iid: row for iid, row in catalog.items()
        if row.get('_locale') not in ('ru', 'fr')
        and catalog_locale({iid: row}) not in ('ru', 'fr')
    }


def merge_scanned_records(base, records):
    """Keep absent packs and separate original EN text from localized records."""
    base_locale = catalog_locale(base)
    detected_locale = catalog_locale(records)
    merged = dict(base)
    english_updates = {}
    for item_id, record in records.items():
        prior = base.get(item_id, {})
        current = dict(record)
        current.setdefault('_locale', detected_locale)
        if current['_locale'] == 'en':
            english_updates[item_id] = record
        if current['_locale'] != 'ru':
            # Short DLC titles often have too little text to identify the language.
            old_name = prior.get('name', '')
            # A neutral name (e.g. EP 1) can still have an explicit RU translation.
            if old_name and ((prior.get('_locale') or base_locale) == 'ru' or CYRILLIC.search(old_name)):
                current.update(name=old_name, description=prior.get('description', ''), _locale='ru')
        merged[item_id] = {**prior, **current}
    return merged, english_updates
