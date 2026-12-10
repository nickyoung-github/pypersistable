"""SharePoint and OneDrive as a file system, by DuckDB's sharepoint extension.

An FSStore whose URL is sharepoint://... uses this, so that DuckDB reads the store's files itself, as it does those of
S3. The extension is installed from DuckDB's community repository when first used. It retries requests which
Microsoft Graph refuses for being too many, and keeps what it has read.

It finds its credentials in a DuckDB secret of type sharepoint, which says which site or drive the paths are of. Make
one once, which DuckDB keeps:

    from pyrsistable.sharepoint import connection

    connection().sql('''
        CREATE PERSISTENT SECRET (TYPE sharepoint, PROVIDER device_code,
            TENANT_ID 'contoso.onmicrosoft.com', CLIENT_ID '...',
            SITE_URL 'https://contoso.sharepoint.com/sites/Sales')
    ''')

The extension's documentation lists the other ways to sign in: https://github.com/DataZooDE/duckdb-sharepoint

The extension reports anonymously that it has been loaded, unless told not to. It is told not to here.
"""

import os
import time
from collections.abc import Callable
from functools import cache
from io import BytesIO
from threading import Lock
from typing import Any

import duckdb
from fsspec import AbstractFileSystem

PROTOCOL = "sharepoint"
_PREFIX = f"{PROTOCOL}://"
# In the message of a request refused for there having been too many
_THROTTLED = "HTTP 429"
# How many seconds to wait before asking again, each time a request is refused for there having been too many. The
# extension has by then waited and asked again several times itself
WAITS: tuple[float, ...] = (5, 15, 45)


def refused(error: BaseException) -> bool:
    """Whether an error is of a request refused for there having been too many"""
    return _THROTTLED in str(error)


def patiently[T](ask: Callable[[], T], waits: tuple[float, ...] | None = None) -> T:
    """What ask gives: asking again, after each of the waits, while it is refused for there having been too many
    requests. Whatever asks SharePoint of anything does so by this, so that being refused need not be a failure"""
    for wait in (*(WAITS if waits is None else waits), None):
        try:
            return ask()
        except duckdb.Error as e:
            if wait is None or not refused(e):
                raise
            time.sleep(wait)
    raise AssertionError  # pragma: no cover


@cache
def connection() -> duckdb.DuckDBPyConnection:
    """The DuckDB connection which reads and writes SharePoint, with the extension loaded. There is one, so that a
    secret made on it is found by every store."""
    # Stops the extension reporting that it has been loaded: it reads this as it loads
    os.environ["DATAZOO_DISABLE_TELEMETRY"] = "1"
    conn = duckdb.connect()
    conn.sql("INSTALL sharepoint FROM community")
    conn.sql("LOAD sharepoint")
    # GLOBAL, as each cursor has its own settings
    conn.sql("SET GLOBAL sharepoint_telemetry_enabled = false")
    return conn


class _Upload(BytesIO):
    """A file being written. It is sent whole when it is closed, as Microsoft Graph cannot write part of a file."""

    def __init__(self, fs: "SharepointFileSystem", path: str):
        super().__init__()
        self._fs, self._path = fs, path

    def close(self):
        if not self.closed:
            self._fs.pipe_file(self._path, self.getvalue())
        super().close()


class _Kept:
    """The files beneath a folder which holds a store, kept up to date by asking only for what has changed since
    they were last asked for. That is one request, however many files the folder or its library holds. Listing a
    folder afresh takes more requests the more files there are in its library, wherever they are."""

    def __init__(self, fs: "SharepointFileSystem", folder: str):
        self._fs, self._address = fs, f"{_PREFIX}{folder}/"
        # Where to ask for changes from. None until the files have first been listed
        self._token: str | None = None
        # Each file's path and size, by its id: which is how a removal is told
        self._files: dict[str, tuple[str, int]] = {}
        self._lock = Lock()

    def files(self) -> list[tuple[str, int]]:
        """The path and size of every file beneath the folder, as of now"""
        with self._lock:
            if self._token is None or not self._changed():
                self._list()
            return list(self._files.values())

    def _list(self):
        # The token first, then the files: so that a change between the two is seen twice, not missed
        ((self._token,),) = self._fs._run(
            "SELECT token FROM sharepoint_changes(?, token := 'latest') WHERE _change = 'checkpoint'",
            self._address,
        )
        listed = self._fs._run(
            "SELECT id, path, size FROM read_sharepoint_files(?)", f"{self._address}**"
        )
        self._files = {file: (path, size) for file, path, size in listed}

    def _changed(self) -> bool:
        """Brings the files up to date with what has changed. False if they must be listed afresh instead"""
        try:
            changes = self._fs._run(
                "SELECT _change, id, path, is_folder, size, token FROM sharepoint_changes(?, token := ?)",
                self._address,
                self._token,
            )
        except duckdb.Error as e:
            if refused(e):
                raise
            return False  # E.g. the token is too old to ask from
        for change, file, path, is_folder, size, token in changes:
            if change == "checkpoint":
                self._token = token
            elif change == "delete":
                if self._files.pop(file, None) is None:
                    # Of what is not known here: perhaps a folder, whose files are then gone too
                    return False
            elif not is_folder:
                self._files[file] = (path, size)
        return True


class SharepointFileSystem(AbstractFileSystem):
    """Files in a SharePoint document library or a OneDrive, read and written by DuckDB's sharepoint extension.

    Folders are made as files are written to them, and are left when their files are removed.
    """

    protocol = PROTOCOL
    # The waits before asking again of a request which is refused: WAITS, if None
    waits: tuple[float, ...] | None = None

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        # The folders which hold stores, and what is kept of the files of each
        self._kept: dict[str, _Kept] = {}

    # --- What is asked of the extension. Each is one statement

    def _execute(self, sql: str, params: list[Any]) -> list[tuple]:
        with connection().cursor() as cursor:
            return cursor.execute(sql, params).fetchall()

    def _run(self, sql: str, *params: Any) -> list[tuple]:
        return patiently(lambda: self._execute(sql, list(params)), self.waits)

    def _listed(self, folder: str) -> list[tuple[str, bool, int]]:
        """Every file and folder beneath a folder, however deep: each as its path, whether it is a folder, and its
        size. Nothing if there is no such folder."""
        for kept_folder, kept in self._kept.items():
            if folder == kept_folder or folder.startswith(f"{kept_folder}/"):
                break
        else:
            # One request for a folder of a OneDrive. More for one of a SharePoint library, the more files the
            # library holds: which is why the files of a store are kept
            return self._run(
                "SELECT path, is_folder, size FROM sharepoint_changes(?) WHERE _change = 'upsert'",
                f"{_PREFIX}{folder}/",
            )
        files = [
            (path, size)
            for path, size in kept.files()
            if self._strip_protocol(path).startswith(f"{folder}/")
        ]
        # The folders the files are in, as only files are kept
        folders = {
            "/".join(parts[:depth])
            for path, _ in files
            for parts in [self._strip_protocol(path).split("/")]
            for depth in range(folder.count("/") + 2, len(parts))
        }
        return [
            *((f, True, 0) for f in folders),
            *((path, False, size) for path, size in files),
        ]

    def _size(self, path: str) -> int | None:
        """The size of a file. None if there is none. Raises a duckdb.IOException for a folder"""
        return self._run("SELECT file_size(?)", f"{_PREFIX}{path}")[0][0]

    def _read(self, path: str) -> bytes | None:
        read = self._run("SELECT content FROM read_blob(?)", f"{_PREFIX}{path}")
        return read[0][0] if read else None

    def _write(self, path: str, value: bytes):
        self._run("SELECT write_blob(?, ?)", f"{_PREFIX}{path}", value)

    def _remove(self, path: str):
        self._run("SELECT remove_file(?)", f"{_PREFIX}{path}")

    def _move(self, path: str, to: str):
        self._run("SELECT move_file(?, ?)", f"{_PREFIX}{path}", f"{_PREFIX}{to}")

    def remember(self, folder: str):
        """Says that a folder holds a store. Its files are then kept, and brought up to date by asking only for what
        has changed. The extension is told that they are never changed once written, as a store's are not: it then
        asks about each file once, not each time it is read."""
        folder = self._strip_protocol(folder)
        if folder not in self._kept:
            self._kept[folder] = _Kept(self, folder)
            self._run(
                "SET GLOBAL sharepoint_immutable_prefixes = ?",
                ",".join(f"{_PREFIX}{kept}/" for kept in sorted(self._kept)),
            )

    # --- The file system, as fsspec asks of it

    @classmethod
    def _strip_protocol(cls, path: str) -> str:
        return str(path).removeprefix(_PREFIX).strip("/")

    def _found(
        self, path: str, maxdepth: int | None, withdirs: bool
    ) -> dict[str, dict[str, Any]]:
        """What is beneath a folder, to a depth, by name: as fsspec describes each"""
        folder = self._strip_protocol(path)
        found = {}
        for listed, is_folder, size in self._listed(folder):
            name = self._strip_protocol(listed)
            # How far beneath the folder, which is itself listed
            beneath = name[len(folder) :].strip("/")
            depth = beneath.count("/") + 1 if beneath else 0
            if (
                depth
                and (maxdepth is None or depth <= maxdepth)
                and (withdirs or not is_folder)
            ):
                found[name] = {
                    "name": name,
                    "size": 0 if is_folder else size,
                    "type": "directory" if is_folder else "file",
                }
        return found

    def find(self, path, maxdepth=None, withdirs=False, detail=False, **kwargs):
        found = self._found(path, maxdepth, withdirs)
        return found if detail else sorted(found)

    def ls(self, path, detail=True, **kwargs):
        found = self._found(path, 1, True)
        return list(found.values()) if detail else sorted(found)

    def info(self, path, **kwargs):
        name = self._strip_protocol(path)
        try:
            size = self._size(name)
        except duckdb.IOException as e:
            if "is a directory" not in str(e):
                raise
            return {"name": name, "size": 0, "type": "directory"}
        if size is None:
            raise FileNotFoundError(path)
        return {"name": name, "size": size, "type": "file"}

    def cat_file(self, path, start=None, end=None, **kwargs):
        if (read := self._read(self._strip_protocol(path))) is None:
            raise FileNotFoundError(path)
        return read[start:end]

    def pipe_file(self, path, value, mode="overwrite", **kwargs):
        self._write(self._strip_protocol(path), value)

    def _open(  # pyright: ignore[reportIncompatibleMethodOverride]
        self,
        path,
        mode="rb",
        block_size=None,
        autocommit=True,
        cache_options=None,
        **kwargs,
    ) -> BytesIO:
        """A file is read whole, and written whole when it is closed"""
        if mode == "rb":
            return BytesIO(self.cat_file(path))
        if mode == "wb":
            return _Upload(self, path)
        raise NotImplementedError(f"{self!r} does not open a file as {mode!r}")

    def rm_file(self, path):
        self._remove(self._strip_protocol(path))

    def rm(self, path, recursive=False, maxdepth=None):
        for name in [path] if isinstance(path, str) else path:
            # The files of a folder, as the extension does not remove folders
            for file in self._found(name, maxdepth, False) if recursive else [name]:
                self.rm_file(file)

    def mv(self, path1, path2, recursive=False, maxdepth=None, **kwargs):
        self._move(self._strip_protocol(path1), self._strip_protocol(path2))

    def mkdir(self, path, create_parents=True, **kwargs):
        """Nothing: a folder is made when a file is written to it"""

    def makedirs(self, path, exist_ok=False):
        """Nothing: a folder is made when a file is written to it"""
