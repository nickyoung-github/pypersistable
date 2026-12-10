"""Tests of SQLStore's own behaviour: see test_stores for those of every store"""

from dataclasses import dataclass
from ipaddress import IPv4Address

import pyarrow as pa
import pytest
from conftest import STORE_KINDS
from models import Evolving, EvolvingBefore, Node, registry
from sqlalchemy import create_engine, text
from sqlalchemy.dialects import sqlite

from pyrsistable import (
    ArrowConverter,
    Identifiable,
    IdField,
    IncompatibleSchemaError,
    UnknownObjectError,
    UnsupportedTypeError,
    WriteConflictError,
    sql_store,
)
from pyrsistable.query import select
from pyrsistable.sql_store import SQLStore, _sql_type


@pytest.fixture(params=[k for k in STORE_KINDS if k in ("SQLite", "PostgreSQL")])
def store_kind(request) -> str:
    return request.param


@dataclass(kw_only=True)
class NoneNotDefault(Identifiable):
    name: IdField[str]
    value: int | None = 5


@dataclass(kw_only=True)
class Clashing(Identifiable):
    name: IdField[str]
    _nulls: int = 0


@dataclass(kw_only=True)
class NoArrowTypes(Identifiable):
    name: IdField[str]
    address: IPv4Address
    values: list[int | str]
    count: int = 0


@dataclass(kw_only=True)
class LongNamedA(Identifiable):
    name: IdField[str]


@dataclass(kw_only=True)
class LongNamedB(Identifiable):
    name: IdField[str]


@dataclass(frozen=True, kw_only=True)
class SqlWords(Identifiable):
    """Its fields are named with words of SQL, some of which sqlalchemy does not know to quote"""

    name: IdField[str]
    nothing: int = 0
    window: int = 0
    filter: str = ""
    returning: int = 0


@dataclass(kw_only=True)
class Numbered(Identifiable):
    # Mutable, so that one read can be changed and is then checked against the version read
    number: IdField[int]
    size: int = 0


@dataclass(frozen=True, kw_only=True)
class LongestNamed(Identifiable):
    name: IdField[str]


@dataclass(frozen=True, kw_only=True)
class TooLongNamed(Identifiable):
    name: IdField[str]


registry.register("SqlWords", SqlWords)
registry.register("Numbered", Numbered)
registry.register("N" * 126, LongestNamed)
registry.register("N" * 127, TooLongNamed)
registry.register("NoneNotDefault", NoneNotDefault)
registry.register("Clashing", Clashing)
registry.register("NoArrowTypes", NoArrowTypes)
# Too long for PostgreSQL, which would truncate both to the same name
registry.register(f"{'Long' * 20}A", LongNamedA)
registry.register(f"{'Long' * 20}B", LongNamedB)


def concurrently(store: SQLStore, monkeypatch, write):
    """Calls write during store's next write, after it has checked for conflicts, before it writes"""
    _write = store._write

    def interleaved(*args):
        write()
        _write(*args)

    monkeypatch.setattr(store, "_write", interleaved)


def test_concurrent_write_conflicts(make_store, monkeypatch):
    store, other = make_store(), make_store()
    Node(name="a").write(store)
    mine, theirs = Node.read(store, name="a"), Node.read(other, name="a")

    theirs.next = Node(name="b")
    concurrently(store, monkeypatch, lambda: theirs.write(other))
    mine.next = Node(name="c")
    with pytest.raises(WriteConflictError, match="Node/.* was written at .* during"):
        mine.write(store)

    # Nothing written
    assert Node.read(store, name="a") == theirs
    with pytest.raises(UnknownObjectError):
        Node.read(store, name="c")


def test_concurrent_first_write_conflicts(make_store, monkeypatch):
    store, other = make_store(), make_store()
    Node(name="x").write(store)  # Creates the table
    concurrently(store, monkeypatch, lambda: Node(name="a").write(other))
    with pytest.raises(WriteConflictError, match="Written concurrently"):
        Node(name="a", next=Node(name="b")).write(store)


def test_concurrent_write_force_overwrite(make_store, monkeypatch):
    store, other = make_store(), make_store()
    Node(name="a").write(store)
    mine = Node.read(store, name="a")

    concurrently(
        store, monkeypatch, lambda: Node(name="a", next=Node(name="b")).write(other)
    )
    mine.next = Node(name="c")
    # Begun before the concurrent write, so of an earlier entry time: it cannot overwrite it
    with pytest.raises(WriteConflictError, match="Node/.* was written at .* during"):
        mine.write(store, force_overwrite=True)
    assert Node.read(store, name="a") != mine

    # Again: now found by its check
    with pytest.warns(UserWarning, match="Overwriting"):
        mine.write(store, force_overwrite=True)
    assert Node.read(store, name="a") == mine


def test_database_without_recorded_schemas(make_store, store, redefine):
    # As written before schemas were recorded: its types are checked as new, and recorded
    Evolving(name="old", added=1).write(store)
    with store._SQLStore__engine.begin() as conn:
        conn.execute(text(f"DROP TABLE {store._SQLStore__schemas.fullname}"))

    Evolving(name="new").write(make_store())
    redefine(Evolving, EvolvingBefore)
    with pytest.raises(IncompatibleSchemaError, match="added has been removed"):
        EvolvingBefore(name="newer").write(make_store())


def test_none_is_not_absent(store):
    # NULL, as for an absent field (which reads as its default), but recorded as None
    obj = NoneNotDefault(name="n", value=None)
    obj.write(store)
    assert NoneNotDefault.read(store, name="n").value is None


def test_fields_without_arrow_types_are_json(store):
    obj = NoArrowTypes(name="n", address=IPv4Address("10.0.0.1"), values=[1, "a"])
    obj.write(store)
    read = NoArrowTypes.read(store, name="n")
    assert read == obj
    assert type(read.address) is IPv4Address


def test_not_struct_like_raises(tmp_path):
    class NoStructs(ArrowConverter):
        # E.g. lacking the add_struct for attrs classes which a type is
        def struct_fields(self, typ):
            return None if issubclass(typ, Node) else super().struct_fields(typ)

    engine = create_engine(f"sqlite:///{tmp_path}/store.db")
    with pytest.raises(UnsupportedTypeError, match="Not a struct-like type"):
        Node(name="a").write(SQLStore(engine, arrow_converter=NoStructs()))
    engine.dispose()


def test_clashing_field_raises(store):
    with pytest.raises(ValueError, match="fields _nulls clash"):
        Clashing(name="c").write(store)


def test_long_table_names(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/store.db")
    engine.dialect.max_identifier_length = 63  # As for PostgreSQL
    store = SQLStore(engine)
    a, b = LongNamedA(name="x"), LongNamedB(name="x")
    store.write([a, b])
    assert store.read([a.object_id, b.object_id]) == {a.object_id: a, b.object_id: b}
    engine.dispose()


def test_a_name_too_long_for_ids_to_be_keys_raises(store):
    longest = LongestNamed(name="x")
    longest.write(store)
    assert len(str(longest.object_id)) == 255
    assert LongestNamed.read(store, name="x") == longest

    with pytest.raises(ValueError, match="a name of more than 126 characters"):
        TooLongNamed(name="x").write(store)


def test_fields_named_with_words_of_sql(store):
    words = SqlWords(name="n", nothing=3, window=4, filter="f", returning=5)
    words.write(store)
    assert SqlWords.read(store, name="n") == words
    found = store.exec(
        select(SqlWords).where(lambda w: (w.nothing == 3) & (w.window > 1))
    )
    assert found == [words]


def test_more_ids_than_a_statement_takes(make_store, monkeypatch):
    """A database takes only so many parameters, so ids are given to it a few at a time"""
    monkeypatch.setattr(sql_store, "_MOST_IDS", 2)
    store, other = make_store(), make_store()
    numbered = [Numbered(number=n) for n in range(5)]
    ids = [n.object_id for n in numbered]

    store.write(numbered)
    read = store.read(ids)
    assert read == dict(zip(ids, numbered, strict=True))
    # Each checked against the version read
    for n in read.values():
        n.size = 1
    store.write(read.values())
    # And unchecked, not having been read
    store.write([Numbered(number=n, size=2) for n in range(5)])
    mine = store.read(ids)
    assert {n.size for n in mine.values()} == {2}

    # One written by another, in the last of the statements, is still found
    for n in mine.values():
        n.size = 4
    theirs = Numbered(number=4, size=3)
    concurrently(store, monkeypatch, lambda: theirs.write(other))
    with pytest.raises(WriteConflictError, match="Numbered/.* was written at"):
        store.write(mine.values())
    assert sorted(n.size for n in store.read(ids).values()) == [2, 2, 2, 2, 3]


def test_repr():
    # Its password, if any, hidden
    engine = create_engine("postgresql+psycopg://user:secret@host/db")
    assert repr(SQLStore(engine)) == "SQLStore('postgresql+psycopg://user:***@host/db')"


@pytest.mark.parametrize(
    ("arrow_type", "sql_type"),
    [
        (pa.int8(), "SMALLINT"),
        (pa.int32(), "INTEGER"),
        (pa.int64(), "BIGINT"),
        (pa.float32(), "REAL"),
        (pa.float64(), "DOUBLE"),
        (pa.large_binary(), "BLOB"),
        (pa.struct([("a", pa.int64())]), "JSON"),
    ],
    ids=str,
)
def test_column_types(arrow_type, sql_type):
    assert _sql_type(arrow_type).compile(sqlite.dialect()) == sql_type
