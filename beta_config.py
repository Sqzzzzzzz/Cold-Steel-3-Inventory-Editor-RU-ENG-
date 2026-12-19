"""Separate beta profile: read stable resources once, never write to stable profile.

The beta works from existing installed-game data but is safe to test alongside
v7.0.1. No save game files are copied or modified during migration.
"""
from __future__ import annotations

import os
from pathlib import Path
from save_io import atomic_write

BETA_FOLDER = 'CS3InventoryEditor_BETA'
STABLE_FOLDER = 'CS3InventoryEditor'
CATALOG_FILES = ('settings.json','catalog_scanned.json','catalog_english.json','catalog_overrides.json')
MAX_CATALOG = 12 * 1024 * 1024


def user_root() -> Path:
    return Path(os.environ['APPDATA']) if os.environ.get('APPDATA') else Path.home()/'.config'


def beta_dir() -> Path:
    return user_root()/BETA_FOLDER


def _seed_file(source: Path, destination: Path, limit: int) -> None:
    if destination.exists() or source.is_symlink() or not source.is_file():
        return
    with source.open('rb') as stream:
        payload = stream.read(limit + 1)
    if len(payload) <= limit:
        try:
            atomic_write(destination, payload, replace=False)
        except FileExistsError:
            # A second launch may have populated the new profile meanwhile.
            if not destination.is_file():
                raise


def seed_beta_profile() -> Path:
    """One-time selective copy of known settings/cache files from stable profile."""
    stable=user_root()/STABLE_FOLDER
    beta=beta_dir()
    beta.mkdir(parents=True,exist_ok=True)
    for name in CATALOG_FILES:
        _seed_file(stable/name, beta/name, MAX_CATALOG)
    old_icons=stable/'icons'/'original'
    new_icons=beta/'icons'/'original'
    if old_icons.is_dir():
        new_icons.mkdir(parents=True,exist_ok=True)
        for source in old_icons.glob('*.png'):
            _seed_file(source, new_icons/source.name, 2*1024*1024)
    return beta
