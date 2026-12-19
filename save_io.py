"""Verified local file publication shared by the Qt and Tk editors."""
from __future__ import annotations

import os
from pathlib import Path
import tempfile


def same_save(path: Path, source: Path | None) -> bool:
    """Include aliases such as an existing hard link to an opened save."""
    return source is not None and (
        path == source.resolve() or
        (path.exists() and source.exists() and path.samefile(source))
    )


def csv_destination(destination: str | os.PathLike[str], source: Path | None) -> Path:
    target = Path(destination).expanduser()
    if not target.suffix:
        target = target.with_suffix('.csv')
    target = target.resolve()
    if same_save(target, source):
        raise ValueError('CSV export cannot overwrite the opened save.')
    if target.suffix.lower() != '.csv':
        raise ValueError('Choose a .csv file for inventory export.')
    return target


def _matches(path: Path, expected: bytes) -> bool:
    with path.open('rb') as stream:
        return stream.read(len(expected) + 1) == expected


def atomic_write(path: Path, payload: bytes, *, replace: bool = True,
                 expected: bytes | None = None) -> None:
    """Publish verified bytes. A new copy or backup must never replace a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, filename = tempfile.mkstemp(prefix='.cs3-save-', suffix='.tmp', dir=path.parent)
    temp = Path(filename)
    try:
        with os.fdopen(fd, 'wb') as out:
            out.write(payload)
            out.flush()
            os.fsync(out.fileno())
        if not _matches(temp, payload):
            raise OSError('Could not verify the temporary file.')
        # Recheck the target after staging and backup, immediately before replacement.
        if expected is not None and not _matches(path, expected):
            raise RuntimeError('The original save was modified after loading; write cancelled')
        if replace:
            os.replace(temp, path)
        elif os.name == 'nt':
            os.rename(temp, path)  # Windows rename fails if the destination now exists.
        else:
            os.link(temp, path)
    finally:
        temp.unlink(missing_ok=True)
