import fcntl
import json
import os
import tempfile
from contextlib import contextmanager


class JobSearchStorage:
    """Same account directory and atomic JSON pattern as application storage."""

    def __init__(self, storage):
        self.directory = storage.data_dir
        self.path = self.directory / 'job-search.json'

    def read(self):
        try:
            data = json.loads(self.path.read_text())
        except FileNotFoundError:
            return {'jobs': {}, 'searches': {}, 'seen': {}}
        return data

    @contextmanager
    def edit(self):
        lock = os.open(self.directory / '.job-search.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            data = self.read()
            yield data
            fd, name = tempfile.mkstemp(prefix='.job-search-', dir=self.directory)
            try:
                with os.fdopen(fd, 'w') as stream:
                    json.dump(data, stream, ensure_ascii=False)
                os.replace(name, self.path)
            finally:
                if os.path.exists(name):
                    os.unlink(name)
        finally:
            os.close(lock)
