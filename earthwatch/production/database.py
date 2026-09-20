import sqlite3
from contextlib import contextmanager

from ..common import relative_path


@contextmanager
def sqlite_connection(path):
    path = relative_path(path)
    connection = sqlite3.connect(path, timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    try:
        with connection:
            yield connection
    finally:
        connection.close()