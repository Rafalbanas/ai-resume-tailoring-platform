"""Serialized, recoverable writes for the existing profile and skills files."""

import fcntl
import json
import os
import tempfile
from contextlib import contextmanager
from hashlib import sha256

NAMES = ('master_profile.json', 'skills.json')
JOURNAL = '.profile-pair.pending'


def atomic_write(path, data):
    fd, name = tempfile.mkstemp(prefix='.profile-stage-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            if os.geteuid() == 0:
                # Offline admin tooling must not make account data root-only.
                owner = path.stat() if path.exists() else path.parent.stat()
                os.fchown(stream.fileno(), owner.st_uid, owner.st_gid)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
        sync_directory(path.parent)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def read_pair(directory):
    return [(directory / name).read_bytes() if (directory / name).exists() else None for name in NAMES]


def revision(values):
    return tuple(sha256(value).hexdigest() if value is not None else '' for value in values)


def _apply(directory, values):
    for name, value in zip(NAMES, values, strict=True):
        path = directory / name
        if value is None:
            path.unlink(missing_ok=True)
            sync_directory(directory)
        elif not path.exists() or path.read_bytes() != value:
            atomic_write(path, value)


def _recover(directory):
    journal = directory / JOURNAL
    if journal.exists():
        original = json.loads(journal.read_bytes())['before']
        _apply(directory, [bytes.fromhex(v) if v is not None else None for v in original])
        journal.unlink()
        sync_directory(directory)


@contextmanager
def locked_pair(directory):
    fd = os.open(directory / '.profile-pair.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        if os.geteuid() == 0:
            owner = directory.stat()
            os.fchown(fd, owner.st_uid, owner.st_gid)
        _recover(directory)
        yield
    finally:
        os.close(fd)


def commit_pair(directory, before, after):
    """Caller owns locked_pair; intermediate failure restores the prior pair."""
    journal = directory / JOURNAL
    atomic_write(journal, json.dumps({'before': [v.hex() if v is not None else None for v in before]}).encode())
    try:
        _apply(directory, after)
    except Exception:
        _recover(directory)
        raise
    journal.unlink()
    sync_directory(directory)
