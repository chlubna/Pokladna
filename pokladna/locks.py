"""Meziprocesové souborové zámky (fcntl.flock na Linuxu) pro prevenci souběhu workeru a systemd timerů."""

from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

try:
    import fcntl
except ImportError:  # Windows (lokální testy)
    fcntl = None  # type: ignore[assignment]


@contextmanager
def try_file_lock(lock_path: Path) -> Iterator[bool]:
    """Pokusí se neblokujícím způsobem získat exkluzivní souborový zámek.

    Vrací True, pokud byl zámek získán, jinak False (jiný proces již běží).
    """
    if fcntl is None:
        yield True
        return

    lock_path = Path(lock_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    acquired = False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
        except BlockingIOError:
            acquired = False
        yield acquired
    finally:
        if acquired:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        os.close(fd)
