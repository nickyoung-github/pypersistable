"""SharepointFileSystem, and an FSStore at a sharepoint:// address. DuckDB's sharepoint extension is stood in for by
a local folder, which answers the statements the file system would send it: so nothing here reaches Microsoft."""

import datetime as dt
from dataclasses import dataclass, replace
from pathlib import Path

import duckdb
import pytest

from pyrsistable import (
    FSStore,
    Identifiable,
    IdField,
    RecordFormat,
    Reference,
    TypeRegistry,
    UnknownObjectError,
    sharepoint,
)
from pyrsistable.query import select
from pyrsistable.sharepoint import SharepointFileSystem


@dataclass(frozen=True, kw_only=True)
class Site(Identifiable):
    name: IdField[str]
    visits: int = 0


@dataclass(frozen=True, kw_only=True)
class Page(Identifiable):
    title: IdField[str]
    site: Reference[Site]
    words: int = 0


TypeRegistry().register("SharepointSite", Site)
TypeRegistry().register("SharepointPage", Page)


class StandIn(SharepointFileSystem):
    """Answers from a local folder what the extension would of SharePoint, and notes what it is asked"""

    folder: Path
    waits = (0, 0)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.asked: list[str] = []
        self.unchanging_folders = ""
        # The files there were when each token was given, to tell what has changed since
        self.tokens: dict[str, dict[str, tuple[str, int]]] = {}
        # Errors to raise in place of answering, one for each statement to come
        self.refusals: list[Exception] = []

    def modified(self, path):
        """Which DuckDB asks of a Parquet file it reads through this, as it does here in place of the extension"""
        changed = self._local(self.unstrip_protocol(path)).stat().st_mtime
        return dt.datetime.fromtimestamp(changed, tz=dt.UTC)

    def _local(self, address: str) -> Path:
        assert address.startswith("sharepoint://")
        return self.folder / address.removeprefix("sharepoint://").strip("/*")

    def _address(self, path: Path) -> str:
        return f"sharepoint://{path.relative_to(self.folder).as_posix()}"

    def _files(self, folder: Path) -> dict[str, tuple[str, int]]:
        """Each file beneath a folder, by an id which it keeps when it is renamed"""
        files = (
            [p for p in sorted(folder.rglob("*")) if p.is_file()]
            if folder.is_dir()
            else []
        )
        return {
            str(p.stat().st_ino): (self._address(p), p.stat().st_size) for p in files
        }

    def _token(self, folder: Path) -> str:
        token = str(len(self.tokens))
        self.tokens[token] = self._files(folder)
        return token

    def _execute(self, sql: str, params: list):
        if self.refusals:
            raise self.refusals.pop(0)
        if sql.startswith("SET GLOBAL sharepoint_immutable_prefixes"):
            self.asked.append("SET")
            (self.unchanging_folders,) = params
            return []
        path = self._local(params[0])

        if "token := 'latest'" in sql:
            self.asked.append("token")
            return [(self._token(path),)]
        if "read_sharepoint_files" in sql:
            self.asked.append("files")
            return [
                (file, address, size)
                for file, (address, size) in self._files(path).items()
            ]
        if "token := ?" in sql:
            self.asked.append("changes")
            if (before := self.tokens.get(params[1])) is None:
                raise duckdb.IOException("sharepoint: the token has expired")
            now = self._files(path)
            return [
                *(
                    ("upsert", f, a, False, s, None)
                    for f, (a, s) in now.items()
                    if before.get(f) != (a, s)
                ),
                *(
                    ("delete", f, None, False, None, None)
                    for f in before.keys() - now.keys()
                ),
                ("checkpoint", None, None, None, None, self._token(path)),
            ]

        self.asked.append(sql.split("(")[0].split()[-1])
        if "sharepoint_changes" in sql:
            if not path.is_dir():
                return []
            return [
                (self._address(p), p.is_dir(), 0 if p.is_dir() else p.stat().st_size)
                for p in (path, *sorted(path.rglob("*")))
            ]
        if "file_size" in sql:
            if path.is_dir():
                raise duckdb.IOException(
                    f"sharepoint: '{params[0]}' is a directory, not a file"
                )
            return [(path.stat().st_size if path.exists() else None,)]
        if "read_blob" in sql:
            return [(path.read_bytes(),)] if path.is_file() else []
        if "write_blob" in sql:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(params[1])
            return [(len(params[1]),)]
        if "remove_file" in sql:
            removed = path.exists()
            path.unlink(missing_ok=True)
            return [(removed,)]
        assert "move_file" in sql
        path.rename(self._local(params[1]))
        return [(True,)]


@pytest.fixture
def fs(tmp_path, monkeypatch) -> StandIn:
    """The stand-in, which an FSStore at a sharepoint:// address then uses: with DuckDB reading through it too"""
    # One for each test: fsspec otherwise gives back the one it made before
    StandIn.clear_instance_cache()
    StandIn.folder = tmp_path
    stand_in = StandIn()
    conn = duckdb.connect()
    conn.register_filesystem(stand_in)
    monkeypatch.setattr(sharepoint, "SharepointFileSystem", StandIn)
    monkeypatch.setattr(sharepoint, "connection", lambda: conn)
    return stand_in


@pytest.fixture(params=[RecordFormat.Json, RecordFormat.Parquet])
def record_format(request) -> RecordFormat:
    return request.param


THROTTLED = duckdb.IOException(
    "sharepoint: delete failed: HTTP 429 (throttled, activityLimitReached)"
)

# --- The file system


def test_a_file_is_written_and_read_back(fs):
    fs.pipe_file("sharepoint://store/Trade/a.json", b"abc")
    assert fs.cat_file("store/Trade/a.json") == b"abc"
    assert fs.cat_file("sharepoint://store/Trade/a.json", start=1, end=2) == b"b"
    with fs.open("store/Trade/a.json", "rb") as file:
        assert file.read() == b"abc"


def test_a_file_opened_to_write_is_sent_when_closed(fs):
    with fs.open("store/Trade/b.json", "wb") as file:
        file.write(b"ab")
        file.write(b"cd")
        assert not fs.exists("store/Trade/b.json")
    assert fs.cat_file("store/Trade/b.json") == b"abcd"
    # Once, however many times it is closed
    fs.asked.clear()
    file.close()
    assert fs.asked == []


def test_a_file_is_not_opened_to_append(fs):
    with pytest.raises(NotImplementedError, match="does not open a file as 'ab'"):
        fs.open("store/a.json", "ab")


def test_what_is_not_there(fs):
    with pytest.raises(FileNotFoundError):
        fs.cat_file("store/nothing.json")
    with pytest.raises(FileNotFoundError):
        fs.info("store/nothing.json")
    assert not fs.exists("store/nothing.json")
    assert fs.find("store/nothing") == []
    assert fs.ls("store/nothing") == []
    assert fs.glob("store/nothing/**/*.json") == []


def test_info_of_a_file_and_of_a_folder(fs):
    fs.pipe_file("store/Trade/a.json", b"abc")
    assert fs.info("sharepoint://store/Trade/a.json") == {
        "name": "store/Trade/a.json",
        "size": 3,
        "type": "file",
    }
    assert fs.info("store/Trade") == {
        "name": "store/Trade",
        "size": 0,
        "type": "directory",
    }
    assert fs.isdir("store/Trade") and fs.isfile("store/Trade/a.json")


def test_an_error_which_is_not_of_a_folder_is_raised(fs):
    fs.refusals = [duckdb.IOException("HTTP 401 (unauthenticated)")]
    with pytest.raises(duckdb.IOException, match="401"):
        fs.info("store/Trade/a.json")
    assert fs.refusals == []


def test_listing_a_folder_which_holds_no_store(fs):
    for name in (
        "Trade/a.parquet",
        "Trade/b.json",
        "Trade/old/c.parquet",
        "Party/d.parquet",
    ):
        fs.pipe_file(f"store/{name}", b"abc")
    fs.asked.clear()

    assert fs.find("store") == [
        "store/Party/d.parquet",
        "store/Trade/a.parquet",
        "store/Trade/b.json",
        "store/Trade/old/c.parquet",
    ]
    assert fs.find("store/Trade", maxdepth=1) == [
        "store/Trade/a.parquet",
        "store/Trade/b.json",
    ]
    assert fs.find("store", maxdepth=1, withdirs=True) == ["store/Party", "store/Trade"]
    assert fs.ls("store/Trade", detail=False) == [
        "store/Trade/a.parquet",
        "store/Trade/b.json",
        "store/Trade/old",
    ]
    assert [
        (f["name"], f["type"], f["size"]) for f in fs.ls("sharepoint://store/Trade/")
    ] == [
        ("store/Trade/a.parquet", "file", 3),
        ("store/Trade/b.json", "file", 3),
        ("store/Trade/old", "directory", 0),
    ]
    assert fs.glob("store/Trade/**/*.parquet") == [
        "store/Trade/a.parquet",
        "store/Trade/old/c.parquet",
    ]
    assert fs.glob("store/Trade/*.json", detail=True) == {
        "store/Trade/b.json": {"name": "store/Trade/b.json", "size": 3, "type": "file"}
    }
    # Each is asked for afresh
    assert fs.asked == ["sharepoint_changes"] * 7


def test_the_files_of_a_store_are_kept_and_only_what_changes_is_asked_for(fs):
    for name in ("Trade/a.parquet", "Trade/old/c.parquet", "Party/d.parquet"):
        fs.pipe_file(f"library/store/{name}", b"abc")
    fs.pipe_file("library/other/e.parquet", b"abc")
    fs.remember("sharepoint://library/store/")
    fs.remember("library/store")
    assert (
        fs.asked[-1:] == ["SET"]
        and fs.unchanging_folders == "sharepoint://library/store/"
    )
    fs.asked.clear()

    # Listed once: with where to ask for changes from asked for first
    assert fs.find("library/store/Trade") == [
        "library/store/Trade/a.parquet",
        "library/store/Trade/old/c.parquet",
    ]
    assert fs.asked == ["token", "files"]
    # After which each listing asks only what has changed
    assert fs.find("library/store", maxdepth=1, withdirs=True) == [
        "library/store/Party",
        "library/store/Trade",
    ]
    assert fs.ls("library/store/Trade", detail=False) == [
        "library/store/Trade/a.parquet",
        "library/store/Trade/old",
    ]
    assert fs.asked == ["token", "files", "changes", "changes"]

    # Whoever changed it
    fs.pipe_file("library/store/Trade/b.parquet", b"abcd")
    (fs.folder / "library/store/Party/d.parquet").unlink()
    fs.mv("library/store/Trade/a.parquet", "library/store/Trade/a2.parquet")
    assert fs.glob("library/store/**/*.parquet", detail=True) == {
        f"library/store/Trade/{name}": {
            "name": f"library/store/Trade/{name}",
            "size": size,
            "type": "file",
        }
        for name, size in (("a2.parquet", 3), ("b.parquet", 4), ("old/c.parquet", 3))
    }
    assert fs.asked.count("files") == 1
    # A folder which holds no store is still asked for afresh
    assert fs.find("library") == [
        "library/other/e.parquet",
        "library/store/Trade/a2.parquet",
        "library/store/Trade/b.parquet",
        "library/store/Trade/old/c.parquet",
    ]
    assert fs.asked[-1] == "sharepoint_changes"


def test_the_files_of_a_store_are_listed_afresh_when_what_changed_cannot_be_told(fs):
    fs.pipe_file("store/Trade/a.parquet", b"abc")
    fs.remember("store")
    assert fs.find("store") == ["store/Trade/a.parquet"]

    # Something was removed which was never listed: perhaps a folder, with files in it
    fs.pipe_file("store/Trade/b.parquet", b"abc")
    fs.tokens["0"]["unknown"] = ("sharepoint://store/Unknown", 0)
    fs.asked.clear()
    assert fs.find("store") == ["store/Trade/a.parquet", "store/Trade/b.parquet"]
    assert fs.asked == ["changes", "token", "files"]

    # The token is too old to ask from
    fs.tokens.clear()
    fs.pipe_file("store/Trade/c.parquet", b"abc")
    fs.asked.clear()
    assert len(fs.find("store")) == 3
    assert fs.asked == ["changes", "token", "files"]


def test_a_request_refused_for_being_one_too_many_is_made_again(fs):
    fs.pipe_file("store/Trade/a.parquet", b"abc")
    fs.refusals = [THROTTLED, THROTTLED]
    fs.rm("store/Trade/a.parquet")
    assert fs.find("store") == [] and fs.refusals == []

    # But not for ever
    fs.refusals = [THROTTLED] * 3
    with pytest.raises(duckdb.IOException, match="HTTP 429"):
        fs.pipe_file("store/Trade/a.parquet", b"abc")
    fs.refusals.clear()

    # Nor is a refusal taken for there being nothing to tell what changed from
    fs.remember("store")
    fs.find("store")
    fs.refusals = [THROTTLED] * 3
    with pytest.raises(duckdb.IOException, match="HTTP 429"):
        fs.find("store")


class Refusing:
    """A connection whose first cursors refuse, as duckdb does when SharePoint has refused it"""

    def __init__(self, conn, refusals: int):
        self.conn, self.refusals = conn, refusals

    def cursor(self):
        if self.refusals:
            self.refusals -= 1
            raise THROTTLED
        return self.conn.cursor()


def test_a_store_asks_again_when_it_is_refused(fs, monkeypatch):
    monkeypatch.setattr(sharepoint, "WAITS", (0, 0))
    store = FSStore("sharepoint://library/store")
    conn = store._FSStore__conn  # pyright: ignore[reportAttributeAccessIssue]

    # Writing a file, which duckdb does
    store._FSStore__conn = Refusing(conn, 2)  # pyright: ignore[reportAttributeAccessIssue]
    store._put("library/store/a.bin", b"abc")
    assert store._get("library/store/a.bin") == b"abc"
    store._FSStore__conn = conn  # pyright: ignore[reportAttributeAccessIssue]
    store.write(pages())

    # Reading
    source = store._source
    refusals = [THROTTLED, THROTTLED]

    def refusing(typ):
        if refusals:
            raise refusals.pop()
        return source(typ)

    monkeypatch.setattr(store, "_source", refusing)
    assert Page.read(store, title="Page 2") == pages()[2] and not refusals

    # But not for ever, and once is enough to find that out
    refusals.extend([THROTTLED] * 4)
    with pytest.raises(duckdb.IOException, match="HTTP 429"):
        Page.read(store, title="Page 2")
    assert len(refusals) == 1


def test_asking_patiently():
    answers = [THROTTLED, THROTTLED, "answer"]

    def ask():
        if isinstance(answer := answers.pop(0), Exception):
            raise answer
        return answer

    assert sharepoint.patiently(ask, (0, 0)) == "answer"
    # Another error is not waited for
    answers.extend([duckdb.IOException("HTTP 401"), "answer"])
    with pytest.raises(duckdb.IOException, match="401"):
        sharepoint.patiently(ask, (0, 0))
    assert answers == ["answer"]


def test_files_are_removed_and_folders_are_left(fs):
    for name in ("Trade/a.parquet", "Trade/old/c.parquet", "Party/d.parquet"):
        fs.pipe_file(f"store/{name}", b"abc")

    fs.rm("store/Party/d.parquet")
    assert fs.find("store") == ["store/Trade/a.parquet", "store/Trade/old/c.parquet"]
    fs.rm(["store/Trade"], recursive=True)
    assert fs.find("store") == []
    assert fs.find("store", withdirs=True) == [
        "store/Party",
        "store/Trade",
        "store/Trade/old",
    ]


def test_a_file_is_moved(fs):
    fs.pipe_file("store/Trade/a.partial", b"abc")
    fs.mv("store/Trade/a.partial", "sharepoint://store/Trade/a.parquet")
    assert fs.find("store") == ["store/Trade/a.parquet"]


def test_folders_need_not_be_made(fs):
    fs.makedirs("store/Trade", exist_ok=True)
    fs.mkdir("store/Party")
    assert fs.asked == [] and fs.find("store", withdirs=True) == []


def test_addresses(fs):
    assert fs.unstrip_protocol("store/Trade") == "sharepoint://store/Trade"
    assert fs._strip_protocol("sharepoint://store/Trade/") == "store/Trade"
    assert fs._strip_protocol("/store/Trade") == "store/Trade"


def test_the_extension_is_told_of_every_store(fs):
    fs.remember("sharepoint://b/store")
    fs.remember("a/store/")
    assert fs.unchanging_folders == "sharepoint://a/store/,sharepoint://b/store/"


# --- A store


def pages(words: int = 1) -> list[Page]:
    site = Site(name="Sales", visits=3)
    return [Page(title=f"Page {i}", site=site, words=words + i) for i in range(5)]


def test_store_writes_and_reads(fs, record_format):
    store = FSStore("sharepoint://library/store", record_format=record_format)
    assert repr(store) == f"FSStore('sharepoint://library/store', {record_format})"
    assert fs.unchanging_folders == "sharepoint://library/store/"

    store.write(pages())
    assert Page.read(store, title="Page 2") == pages()[2]
    assert set(store.read([p.object_id for p in pages()]).values()) == set(pages())
    # By another store, which reads what is there
    other = FSStore("sharepoint://library/store", record_format=record_format)
    assert Page.read(other, title="Page 4").site == Site(name="Sales", visits=3)
    with pytest.raises(UnknownObjectError):
        Page.read(store, title="Page 9")
    # Of a type which has not been written
    empty = FSStore("sharepoint://library/empty", record_format=record_format)
    assert empty.read([pages()[0].object_id]) == {}


def test_store_gives_duckdb_its_files_by_name(fs):
    store = FSStore("sharepoint://library/store")
    assert store._source(Page) == []
    store.write(pages())
    fs.asked.clear()

    (file,) = store._source(Page)
    assert file.startswith(
        "sharepoint://library/store/SharepointPage/"
    ) and file.endswith(".parquet")
    # Only what has changed is asked for, however many files the library holds
    assert fs.asked == ["changes"]


def test_store_rewrites_deletes_and_compacts(fs, record_format):
    store = FSStore("sharepoint://library/store", record_format=record_format)
    store.write(pages())
    changed = [replace(p, words=100) for p in pages()[:2]]
    store.write(changed, force_overwrite=True)
    extension = "parquet" if record_format is RecordFormat.Parquet else "json"
    assert len(fs.glob(f"library/store/SharepointPage/*.{extension}")) == 2

    store.compact()
    assert len(fs.glob(f"library/store/SharepointPage/*.{extension}")) == 1
    assert Page.read(store, title="Page 1") == changed[1]
    assert Page.read(store, title="Page 3") == pages()[3]

    changed[0].del_(store)
    with pytest.raises(UnknownObjectError):
        Page.read(store, title="Page 0")


def test_store_is_queried(fs):
    store = FSStore("sharepoint://library/store")
    assert store.exec(select(Page).where(Page.c.words > 3)) == []
    store.write(pages())
    found = store.exec(select(Page).where(Page.c.words > 3, Page.c.site.visits == 3))
    assert sorted(p.title for p in found) == ["Page 3", "Page 4"]
