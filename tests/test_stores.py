"""Tests of every store: see conftest.STORE_KINDS"""

import contextlib
import dataclasses
import datetime as dt
import math
from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum, IntEnum, StrEnum
from itertools import pairwise
from typing import Annotated, Any, Literal
from uuid import UUID

import pytest
from conftest import PARQUET
from models import (
    Cat,
    Counterparty,
    CustomerBook,
    Deal,
    Dog,
    Evolving,
    EvolvingBefore,
    EvolvingNoDefault,
    EvolvingRetyped,
    HoldsIdNode,
    IdNode,
    Kennel,
    ModelCounterparty,
    ModelDeal,
    Node,
    Option,
    PlainUnion,
    TradingBook,
    loopback_ok,
    registry,
)
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    NaiveDatetime,
    PrivateAttr,
    TypeAdapter,
    ValidationError,
)
from pydantic_addons import Shared, frozendict, tag

from pyrsistable import (
    DiscriminatedUnion,
    Identifiable,
    IdField,
    IncompatibleSchemaError,
    PersistableId,
    Reference,
    Unique,
    UnknownObjectError,
    UnsupportedTypeError,
    WriteConflictError,
)
from pyrsistable.query import select

SQL = ("SQLite", "PostgreSQL")


def test_round_trip(store):
    counterparty = Counterparty(name="Acme", location="NW3")
    counterparty.write(store)
    assert Counterparty.read(store, name="Acme") == counterparty


def test_round_trip_with_nested_persistable(store):
    book = CustomerBook(
        counterparty=Counterparty(name="Acme"), desk="D", coverage=("a", "b")
    )
    book.write(store)
    assert CustomerBook.read(store, counterparty=book.counterparty, desk="D") == book


def test_read_unknown_object_raises(store):
    with pytest.raises(UnknownObjectError):
        Counterparty.read(store, name="Nobody")  # Nothing of this type persisted

    Counterparty(name="Acme").write(store)
    with pytest.raises(UnknownObjectError):
        Counterparty.read(store, name="Nobody")


def test_latest_version_is_read(store):
    Counterparty(name="Acme", location="NW3").write(store)
    Counterparty(name="Acme", location="SW1").write(store)
    assert Counterparty.read(store, name="Acme").location == "SW1"


def test_read_as_of_entry_time(store):
    Counterparty(name="Acme", location="NW3").write(store)
    between = dt.datetime.now(dt.UTC)
    Counterparty(name="Acme", location="SW1").write(store)
    assert Counterparty.read(store, name="Acme", entry_time=between).location == "NW3"


def test_read_many_returns_each_requested_id(store):
    acme, other = Counterparty(name="Acme"), Counterparty(name="Other")
    store.write([acme, other])
    assert store.read([acme.object_id, other.object_id]) == {
        acme.object_id: acme,
        other.object_id: other,
    }


@pytest.mark.parametrize("pet", [Dog(bark="woof"), Cat(lives=9), 3], ids=type)
def test_discriminated_union_round_trip(store, pet):
    # JSON: validated from the raw JSON, not duckdb's inferred schema, which merges the members into one struct
    # Parquet: persisted as a struct of the tag and a field per member
    kennel = Kennel(name="k", pet=pet)
    kennel.write(store)
    assert Kennel.read(store, name="k") == kennel


@dataclass(frozen=True)
class Hound(Unique):
    bark: str


@dataclass(frozen=True)
class MovedHound(Unique):
    """Hound, as if it had since been renamed or moved to another module"""

    bark: str


@dataclass(frozen=True)
class Tabby(Unique):
    lives: int


@dataclass(frozen=True)
class Stray(Unique):
    """Not registered"""

    name: str


@dataclass(frozen=True, kw_only=True)
class Shelter(Identifiable):
    name: IdField[str]
    pet: DiscriminatedUnion[Hound, Tabby, Stray]


@dataclass(frozen=True, kw_only=True)
class MovedShelter(Identifiable):
    name: IdField[str]
    pet: DiscriminatedUnion[MovedHound, Tabby, Stray]


# Registered once Shelter is defined, which holds the others: as classes are when all are registered together
for _typ in (Hound, Tabby, Shelter):
    registry.register(_typ.__name__, _typ)


def test_registered_class_in_union_is_named_by_its_registered_name():
    assert tag(Hound) == "Hound"
    assert tag(ModelCounterparty) == "ModelCounterparty"
    assert tag(Stray) == f"{__name__}.Stray"
    written = TypeAdapter(Shelter).dump_python(Shelter(name="s", pet=Hound("woof")))
    assert written["pet"] == {"t": "Hound", "v": {"bark": "woof"}}


@pytest.mark.parametrize("pet", [Hound("woof"), Tabby(9), Stray("x")], ids=type)
def test_union_of_persistables_round_trip(store, pet):
    shelter = Shelter(name="s", pet=pet)
    shelter.write(store)
    assert Shelter.read(store, name="s") == shelter
    held: Any = Shelter.c.pet
    barks = store.exec(select(Shelter).where(held.bark == "woof"))
    assert barks == ([shelter] if isinstance(pet, Hound) else [])


def test_class_in_union_is_read_once_moved(store, redefine):
    """A class held in a union is stored by its registered name, so is read though it is renamed or moved"""
    Shelter(name="s", pet=Hound("woof")).write(store)
    redefine(Hound, MovedHound)
    redefine(Shelter, MovedShelter)
    moved = MovedShelter(name="s", pet=MovedHound("woof"))
    assert MovedShelter.read(store, name="s") == moved
    moved.write(store)


@pytest.mark.parametrize(
    "book", [TradingBook(name="Book"), Counterparty(name="Book")], ids=type
)
def test_references_round_trip(store, book):
    acme, backup, other = (
        Counterparty(name=n, location=n) for n in ("Acme", "Backup", "Other")
    )
    deal = Deal(
        deal_id="D", counterparty=acme, book=book, backup=backup, others=(other, acme)
    )
    deal.write(store)

    assert Deal.read(store, deal_id="D") == deal
    # References are persisted separately, so may be read in their own right
    assert Counterparty.read(store, name="Other") == other
    assert type(book).read(store, name="Book") == book


def test_optional_reference_none_round_trip(store):
    deal = Deal(
        deal_id="D", counterparty=Counterparty(name="Acme"), book=TradingBook(name="B")
    )
    deal.write(store)
    assert Deal.read(store, deal_id="D") == deal


def test_base_model_with_reference_and_discriminated_union(store):
    deal = ModelDeal(
        deal_id="D", counterparty=Counterparty(name="Acme"), pet=Dog(bark="woof")
    )
    deal.write(store)
    assert ModelDeal.read(store, deal_id="D") == deal


# Batching: references are de-duplicated and checked on write, and resolved a level at a time on read


@pytest.fixture
def spy(store, monkeypatch):
    """Records, per call, the number of ids queried by type (reads) and of records written per batch (writes)"""
    calls = {"reads": [], "writes": []}
    read, write = store._read, store._write

    def spy_read(by_type, *args):
        calls["reads"].append({t.__name__: len(ids) for t, ids in by_type.items()})
        return read(by_type, *args)

    def spy_write(batches, *args):
        calls["writes"].append([(t.__name__, len(records)) for t, records in batches])
        return write(batches, *args)

    monkeypatch.setattr(store, "_read", spy_read)
    monkeypatch.setattr(store, "_write", spy_write)
    return calls


def test_reference_not_found_is_read_again(store, monkeypatch):
    # Missed by one query of a read, but referenced by an object found by a later one, e.g. as a concurrent write of
    # both became visible in between
    (deal,) = shared_deals(1)
    store.write([deal])
    read = store._read
    reads = []

    def missing_counterparty(by_type, *args):
        results = read(by_type, *args)
        reads.append(by_type)
        return (
            results
            if len(reads) > 1
            else {t: r for t, r in results.items() if t is not Counterparty}
        )

    monkeypatch.setattr(store, "_read", missing_counterparty)
    acme = deal.counterparty
    assert store.read([acme.object_id, deal.object_id]) == {
        acme.object_id: acme,
        deal.object_id: deal,
    }
    assert Counterparty in reads[1]  # With the book, the deal's other reference


def shared_deals(count: int = 3) -> list[Deal]:
    acme, book = Counterparty(name="Acme"), TradingBook(name="Book")
    return [
        Deal(deal_id=f"D{i}", counterparty=acme, book=book, others=(acme,))
        for i in range(count)
    ]


def test_write_accepts_a_generator(store):
    deals = shared_deals()
    store.write(d for d in deals)
    assert store.read([d.object_id for d in deals]) == {d.object_id: d for d in deals}


def test_shared_references_are_written_once(store, spy):
    store.write(shared_deals())
    (batches,) = spy["writes"]
    # Referenced objects first
    assert sorted(batches[:2]) == [("Counterparty", 1), ("TradingBook", 1)]
    assert batches[2] == ("Deal", 3)


def test_unchanged_objects_and_references_are_not_rewritten(store, spy):
    store.write(shared_deals())
    spy["reads"].clear()
    store.write(shared_deals())
    assert len(spy["writes"]) == 1
    # One read to check: references are compared by id, so are not resolved
    assert spy["reads"] == [{"Deal": 3, "Counterparty": 1, "TradingBook": 1}]


def moved_acme_deal() -> Deal:
    moved = Counterparty(name="Acme", location="SW1")
    return Deal(
        deal_id="D0", counterparty=moved, book=TradingBook(name="Book"), others=(moved,)
    )


def test_changed_reference_is_written(store, spy):
    store.write(shared_deals(1))
    deal = moved_acme_deal()
    store.write([deal])

    # Only the counterparty: the deal's record, referencing it by id, is unchanged
    assert spy["writes"][-1] == [("Counterparty", 1)]
    assert Deal.read(store, deal_id="D0") == deal


@pytest.fixture
def strict_store(make_store):
    return make_store(require_load_of_existing=True)


def test_require_load_of_existing(strict_store):
    strict_store.write(shared_deals(1))
    with pytest.raises(WriteConflictError, match="Counterparty/.* was not read"):
        strict_store.write([moved_acme_deal()])

    # New, unchanged or read objects may be written
    Node(name="a").write(strict_store)
    Node(name="a").write(strict_store)
    read = Node.read(strict_store, name="a")
    read.next = Node(name="b")
    read.write(strict_store)
    assert Node.read(strict_store, name="a") == read


def test_equal_instances(strict_store):
    Node(name="a").write(strict_store)
    read = Node.read(strict_store, name="a")
    read.next = Node(name="b")
    anew = Node(name="a", next=Node(name="b"))

    # anew was not read, but read, which is equal, is of the latest version
    strict_store.write([anew, read])
    assert anew.object_entry_time == read.object_entry_time is not None

    strict_store.delete([anew, read])
    assert anew.object_entry_time == read.object_entry_time is not None
    with pytest.raises(UnknownObjectError):
        Node.read(strict_store, name="a")


def test_force_overwrite_unread(strict_store):
    strict_store.write(shared_deals(1))
    deal = moved_acme_deal()
    with pytest.warns(UserWarning, match="Overwriting: Counterparty/.* was not read"):
        strict_store.write([deal], force_overwrite=True)
    assert Deal.read(strict_store, deal_id="D0") == deal


def test_force_overwrite_out_of_date(store):
    Node(name="a").write(store)
    mine, theirs = Node.read(store, name="a"), Node.read(store, name="a")
    theirs.next = Node(name="b")
    theirs.write(store)

    mine.next = Node(name="c")
    with pytest.warns(UserWarning, match="Overwriting: Node/.* was written at"):
        mine.write(store, force_overwrite=True)
    assert Node.read(store, name="a") == mine


def test_delete(store):
    node = Node(name="a")
    node.write(store)
    before = dt.datetime.now(dt.UTC)
    node.del_(store, effective_time=before + dt.timedelta(days=1))

    with pytest.raises(UnknownObjectError):
        Node.read(store, name="a")
    assert store.read([node.object_id]) == {}

    # Its data is kept: found as of before it was deleted, by either time
    assert Node.read(store, name="a", entry_time=before) == node
    assert Node.read(store, name="a", effective_time=before) == node


def test_delete_by_id_fields(strict_store):
    node = Node(name="a")
    node.write(strict_store)
    # Reads it first, so it may be deleted from a store requiring a load of existing objects
    Node.delete(strict_store, name="a")
    with pytest.raises(UnknownObjectError):
        Node.read(strict_store, name="a")
    with pytest.raises(UnknownObjectError):
        Node.delete(strict_store, name="a")


def test_delete_ignores_unpersisted_and_deleted(store, spy):
    Node(name="a").del_(store)
    node = Node(name="b")
    node.write(store)
    node.del_(store)
    node.del_(store)
    assert spy["writes"] == [[("Node", 1)], [("Node", 1)]]


def test_write_restores_deleted(store):
    node = Node(name="a")
    node.write(store)
    node.del_(store)
    node.write(store)  # Unchanged, but restored
    assert Node.read(store, name="a") == node

    # Also by an object constructed anew
    Node.read(store, name="a").del_(store)
    restored = Node(name="a", next=Node(name="b"))
    restored.write(store)
    assert Node.read(store, name="a") == restored


def test_delete_out_of_date_raises(store):
    Node(name="a").write(store)
    mine, theirs = Node.read(store, name="a"), Node.read(store, name="a")
    theirs.next = Node(name="b")
    theirs.write(store)

    with pytest.raises(WriteConflictError, match="Node/.* was written at"):
        mine.del_(store)
    with pytest.warns(UserWarning, match="Overwriting"):
        mine.del_(store, force_overwrite=True)
    with pytest.raises(UnknownObjectError):
        Node.read(store, name="a")


def test_reference_to_deleted_resolves(store):
    tail = Node(name="b")
    head = Node(name="a", next=tail)
    head.write(store)
    tail.del_(store)

    with pytest.raises(UnknownObjectError):
        Node.read(store, name="b")
    assert Node.read(store, name="a") == head


def test_write_restores_deleted_reference(store, spy):
    tail = Node(name="b")
    head = Node(name="a", next=tail)
    head.write(store)
    tail.del_(store)

    # Unchanged itself, but writes the deleted object it references, restoring it
    head.write(store)
    assert spy["writes"][-1] == [("Node", 1)]
    assert Node.read(store, name="b") == tail


def test_require_load_of_existing_delete(strict_store):
    Node(name="a").write(strict_store)
    with pytest.raises(WriteConflictError, match="was not read"):
        Node(name="a").del_(strict_store)

    Node.read(strict_store, name="a").del_(strict_store)
    restored = Node(name="a", next=Node(name="b"))
    restored.write(strict_store)  # A deleted object may be restored without reading it
    assert Node.read(strict_store, name="a") == restored


def test_a_time_with_no_time_zone_is_refused(store):
    acme = Counterparty(name="Acme")
    acme.write(store)
    naive = dt.datetime(2026, 1, 1)
    for use in (
        lambda: acme.write(store, effective_time=naive),
        lambda: acme.del_(store, effective_time=naive),
        lambda: store.read([acme.object_id], effective_time=naive),
        lambda: store.read([acme.object_id], entry_time=naive),
        lambda: store.read_records([acme.object_id], entry_time=naive),
        lambda: store.read_versions([acme.object_id], entry_time=naive),
        lambda: store.exec(select(Counterparty), entry_time=naive),
    ):
        with pytest.raises(TypeError, match="has no time zone"):
            use()
    # And nothing was changed by trying
    assert Counterparty.read(store, name="Acme") == acme


@dataclass(frozen=True)
class NoFields:
    pass


@dataclass(frozen=True, kw_only=True)
class HoldsNoFields(Identifiable):
    name: IdField[str]
    held: NoFields = NoFields()


registry.register("HoldsNoFields", HoldsNoFields)


def test_a_class_with_no_fields(store, store_kind):
    holds = HoldsNoFields(name="a")
    if store_kind in PARQUET:
        # Which cannot hold one, and would say so less clearly
        with pytest.raises(UnsupportedTypeError, match="NoFields'>: it has no fields"):
            holds.write(store)
    else:
        holds.write(store)
        assert HoldsNoFields.read(store, name="a") == holds


def test_every_version_of_an_object(store):
    acme = Counterparty(name="Acme", location="NW3")
    other = Counterparty(name="Other")
    store.write([acme, other])
    for location in ("E1", "SW9"):
        Counterparty(name="Acme", location=location).write(store)
    Counterparty.read(store, name="Acme").del_(store)

    # The latest first, the one which deleted it among them
    ids = [acme.object_id, other.object_id, Counterparty(name="None").object_id]
    versions = store.read_versions(iter(ids))
    assert versions.keys() == {acme.object_id, other.object_id}
    assert [v._data for v in versions[other.object_id]] == [other]
    mine = versions[acme.object_id]
    assert [(v._data.location, v._active) for v in mine] == [
        ("SW9", False),
        ("SW9", True),
        ("E1", True),
        ("NW3", True),
    ]
    assert [v._entry_time for v in mine] == sorted((v._entry_time for v in mine), reverse=True)  # fmt: skip
    assert all(v._data.object_entry_time == v._entry_time for v in mine)
    assert mine[0] == store.read_records([acme.object_id])[acme.object_id]

    # As of a time, those written by then: none before any was
    as_of = store.read_versions([acme.object_id], entry_time=mine[2]._entry_time)
    assert [v._data.location for v in as_of[acme.object_id]] == ["E1", "NW3"]
    before = mine[-1]._entry_time - dt.timedelta(seconds=1)
    assert store.read_versions([acme.object_id], entry_time=before) == {}


def test_versions_reference_the_latest_of_what_they_refer_to(store):
    """As read gives them: what a version refers to is not kept as it then was"""
    acme, book = Counterparty(name="Acme", location="NW3"), TradingBook(name="B")
    Deal(deal_id="D", counterparty=acme, book=book).write(store)
    moved = Counterparty(name="Acme", location="E1")
    Deal(deal_id="D", counterparty=moved, book=book, backup=moved).write(store)

    deal_id = Deal(deal_id="D", counterparty=acme, book=book).object_id
    latest, first = store.read_versions([deal_id])[deal_id]
    assert latest._data.backup == moved and first._data.backup is None
    assert latest._data.counterparty == first._data.counterparty == moved
    # But as it was at the time asked for
    (first,) = store.read_versions([deal_id], entry_time=first._entry_time)[deal_id]
    assert first._data.counterparty == acme


def test_object_entry_time(store):
    node = Node(name="a")
    assert node.object_entry_time is None

    node.write(store)
    written = node.object_entry_time
    assert written is not None
    assert Node.read(store, name="a").object_entry_time == written

    node.write(store)  # Unchanged: not written again
    assert node.object_entry_time == written


def test_object_effective_time(store):
    node = Node(name="a")
    assert node.object_effective_time is None

    node.write(store)  # With no effective time given, it is the entry time
    assert node.object_effective_time == node.object_entry_time is not None

    effective = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
    early = Node(name="b")
    early.write(store, effective_time=effective)
    assert early.object_effective_time == effective != early.object_entry_time
    assert Node.read(store, name="b").object_effective_time == effective

    early.del_(store, effective_time=effective + dt.timedelta(days=1))
    assert early.object_effective_time == effective + dt.timedelta(days=1)


def test_stale_write_raises(store):
    Node(name="a").write(store)
    mine, theirs = Node.read(store, name="a"), Node.read(store, name="a")

    theirs.next = Node(name="b")
    theirs.write(store)
    theirs.next = Node(name="c")
    theirs.write(store)  # Its own version is the latest

    mine.next = Node(name="d")
    with pytest.raises(WriteConflictError, match="was written at"):
        mine.write(store)


def test_stale_reference_raises(store):
    head = Node(name="a", next=Node(name="b"))
    head.write(store)
    mine = Node.read(store, name="a")

    theirs = Node.read(store, name="b")
    theirs.next = Node(name="c")
    theirs.write(store)

    assert mine.next is not None
    mine.next.next = Node(name="d")
    with pytest.raises(WriteConflictError, match="Node/.* was written at"):
        mine.write(store)


def test_changed_object_is_rewritten(store, spy):
    deal = shared_deals(1)[0]
    store.write([deal])
    store.write([dataclasses.replace(deal, backup=Counterparty(name="Backup"))])
    assert spy["writes"][-1] == [("Counterparty", 1), ("Deal", 1)]


@dataclass(kw_only=True)
class Left(Identifiable):
    name: IdField[str]
    right: "Reference[Right] | None" = None


@dataclass(kw_only=True)
class Right(Identifiable):
    name: IdField[str]
    left: Reference[Left] | None = None


@dataclass(kw_only=True)
class Located(Identifiable):
    name: IdField[str]
    counterparties: tuple[Reference[Counterparty], ...]
    by_role: dict[str, Reference[Counterparty]]
    locations: tuple[str, ...] = field(init=False, default=())

    def __post_init__(self):
        # Of the objects referenced: when reading, run once they are loaded
        counterparties = (*self.counterparties, *self.by_role.values())
        self.locations = tuple(c.location for c in counterparties)


@dataclass(kw_only=True)
class LocatedBase:
    """Not Persistable"""

    counterparty: Reference[Counterparty]
    location: str = field(init=False, default="")

    def __post_init__(self):
        self.location = self.counterparty.location


@dataclass(kw_only=True)
class InheritsLocated(LocatedBase, Identifiable):
    name: IdField[str]


class ModelLocated(Identifiable, BaseModel):
    name: IdField[str]
    counterparty: Reference[Counterparty]
    location: str = ""

    def model_post_init(self, context: Any):
        self.location = self.counterparty.location


class ModelLocatedPrivate(ModelLocated):
    # pydantic wraps model_post_init, to initialise them
    _cache: dict = PrivateAttr(default_factory=dict)


registry.register("Left", Left)
registry.register("Right", Right)
for _typ in (Located, InheritsLocated, ModelLocated, ModelLocatedPrivate):
    registry.register(_typ.__name__, _typ)


def test_written_in_batches_referenced_first(store, spy):
    # Of one type, so one batch
    Node(name="a", next=Node(name="b", next=Node(name="c"))).write(store)
    # Of types referencing each other: a Left after the Right after the Left
    left = Left(name="a", right=Right(name="b", left=Left(name="c")))
    left.write(store)

    assert spy["writes"] == [[("Node", 3)], [("Left", 1), ("Right", 1), ("Left", 1)]]
    assert Left.read(store, name="a") == left


def test_post_init_after_references_resolved(store):
    acme = Counterparty(name="Acme", location="NW3")
    other = Counterparty(name="Other", location="SW1")
    Located(name="a", counterparties=(acme,), by_role={"agent": other}).write(store)
    assert Located.read(store, name="a").locations == ("NW3", "SW1")


@pytest.mark.parametrize(
    "typ",
    [InheritsLocated, ModelLocated, ModelLocatedPrivate],
    ids=lambda t: t.__name__,
)
def test_post_init_after_references_resolved_of(store, typ):
    # __post_init__ inherited from a base not Persistable, and BaseModel's model_post_init
    typ(name="a", counterparty=Counterparty(name="Acme", location="NW3")).write(store)
    read = typ.read(store, name="a")
    assert read.location == "NW3"
    if typ is ModelLocatedPrivate:
        assert read._cache == {}


def test_object_needing_what_it_references_is_rewritten(store, spy):
    """
    The version persisted is made with the objects it references, not their ids: as is needed by a class whose
    __post_init__ reads them, or which holds its fields natively
    """
    acme = Counterparty(name="Acme", location="NW3")
    other = Counterparty(name="Other", location="SW1")
    located = Located(name="a", counterparties=(acme,), by_role={})
    located.write(store)

    # Unchanged: found so in one read, as what it referenced is what it was given
    spy["reads"].clear()
    located.write(store)
    assert spy["reads"] == [{"Located": 1, "Counterparty": 1}]
    assert len(spy["writes"]) == 1

    # Changed, referencing another too
    located.by_role = {"agent": other}
    spy["reads"].clear()
    located.write(store)
    assert spy["reads"] == [{"Located": 1, "Counterparty": 2}]
    assert spy["writes"][-1] == [("Counterparty", 1), ("Located", 1)]

    # No longer referencing the first, which is read to make the version persisted
    moved = Located(name="a", counterparties=(other,), by_role={})
    spy["reads"].clear()
    moved.write(store)
    assert spy["reads"] == [{"Located": 1, "Counterparty": 1}, {"Counterparty": 1}]
    assert spy["writes"][-1] == [("Located", 1)]
    read = Located.read(store, name="a")
    assert read == moved and read.locations == ("SW1",)


def test_rewriting_is_in_proportion_to_the_objects_written(store, monkeypatch):
    """Not to their square: told by how many times their ids are hashed"""
    hashed = 0
    hash_ = PersistableId.__hash__

    def counted(self: PersistableId) -> int:
        nonlocal hashed
        hashed += 1
        return hash_(self)

    monkeypatch.setattr(PersistableId, "__hash__", counted)

    def rewritten(count: int) -> int:
        nonlocal hashed
        objects = [Counterparty(name=f"{count}.{i}", location="") for i in range(count)]
        store.write(objects)
        hashed = 0
        store.write(objects)
        return hashed

    assert rewritten(200) < 3 * rewritten(100)


@pytest.mark.parametrize(
    "typ",
    [InheritsLocated, ModelLocated, ModelLocatedPrivate],
    ids=lambda t: t.__name__,
)
def test_object_needing_what_it_references_is_rewritten_of(store, typ):
    acme = Counterparty(name="Acme", location="NW3")
    typ(name="a", counterparty=acme).write(store)
    typ(name="a", counterparty=Counterparty(name="Other", location="SW1")).write(store)
    assert typ.read(store, name="a").location == "SW1"


def test_object_needing_what_it_references_is_deleted(store, spy):
    acme = Counterparty(name="Acme", location="NW3")
    located = Located(name="a", counterparties=(acme,), by_role={})
    located.write(store)
    before = dt.datetime.now(dt.UTC)

    # What it references is read, as persisted: which the object given may no longer be
    located.counterparties = ()
    spy["reads"].clear()
    located.del_(store, force_overwrite=True)
    assert spy["reads"] == [{"Located": 1}, {"Counterparty": 1}]
    assert spy["writes"][-1] == [("Located", 1)]

    with pytest.raises(UnknownObjectError):
        Located.read(store, name="a")
    # Its data is kept, with what it referenced
    assert Located.read(store, name="a", entry_time=before).locations == ("NW3",)
    assert acme.read(store, name="Acme") == acme


def test_object_effective_later_is_rewritten(store):
    now, year = dt.datetime.now(dt.UTC), dt.timedelta(days=365)
    Node(name="b").write(store, effective_time=now + year)
    # Unchanged, but rewritten: else not found as of a's effective time
    node = Node(name="a", next=Node(name="b"))
    node.write(store, effective_time=now - year)
    assert Node.read(store, name="a", effective_time=now) == node


@loopback_ok
def test_concurrent_async_reads(store):
    counterparties = [Counterparty(name=f"C{i}") for i in range(10)]
    store.write(counterparties)
    now = dt.datetime.now(dt.UTC)
    # Different times: not batched, so one store read each, run concurrently
    reads = [
        Counterparty.read(
            store,
            name=c.name,
            entry_time=now + dt.timedelta(microseconds=i),
            is_async=True,
        )
        for i, c in enumerate(counterparties)
    ]
    assert store.read_all(*reads) == counterparties


def test_user_unknown(store, monkeypatch):
    def no_user():
        raise OSError("No username set in the environment")

    monkeypatch.setattr("getpass.getuser", no_user)
    Node(name="a").write(store)
    assert Node.read(store, name="a") == Node(name="a")


def test_references_resolved_in_one_read_per_level(store, spy):
    deals = shared_deals(10)
    store.write(deals)
    spy["reads"].clear()

    assert store.read([d.object_id for d in deals]) == {d.object_id: d for d in deals}
    assert spy["reads"] == [{"Deal": 10}, {"Counterparty": 1, "TradingBook": 1}]


def test_references_loaded_in_the_same_read_are_not_read_again(store, spy):
    deal = shared_deals(1)[0]
    store.write([deal])
    spy["reads"].clear()

    store.read([deal.object_id, deal.counterparty.object_id, deal.book.object_id])
    assert spy["reads"] == [{"Deal": 1, "Counterparty": 1, "TradingBook": 1}]


def test_references_read_once(store, spy):
    nodes = [Node(name=n) for n in "abcd"]
    for node, next_node in pairwise(nodes):
        node.next = next_node
    nodes[0].write(store)
    spy["reads"].clear()

    # All read together, including those they reference, so read once
    assert store.read([n.object_id for n in nodes]) == {n.object_id: n for n in nodes}
    assert spy["reads"] == [{"Node": 4}]
    # Otherwise a level at a time
    spy["reads"].clear()
    assert Node.read(store, name="a") == nodes[0]
    assert spy["reads"] == [{"Node": 1}] * 4


def test_references_resolved_as_of_the_same_time(store):
    deal = Deal(
        deal_id="D",
        counterparty=Counterparty(name="Acme", location="NW3"),
        book=TradingBook(name="B"),
    )
    deal.write(store)
    before_move = dt.datetime.now(dt.UTC)
    Counterparty(name="Acme", location="SW1").write(store)

    assert (
        Deal.read(store, deal_id="D", entry_time=before_move).counterparty.location
        == "NW3"
    )
    assert Deal.read(store, deal_id="D").counterparty.location == "SW1"


def test_self_reference(store):
    head = Node(name="a", next=Node(name="b", next=Node(name="c")))
    head.write(store)
    assert Node.read(store, name="a") == head


def test_referenced_id_field_reference_cycle_raises(store):
    a, b = IdNode("a"), IdNode("b")
    a.parent, b.parent = b, a
    # a's id is computed serialising the object referencing it: raised as is, not wrapped by pydantic
    with pytest.raises(
        ValueError, match="^Reference cycle in id fields: IdNode -> IdNode -> IdNode$"
    ):
        HoldsIdNode(name="h", node=a).write(store)


@pytest.mark.parametrize("length", [1, 2, 3])
def test_reference_cycle_raises(store, spy, length):
    nodes = [Node(name=str(i)) for i in range(length)]
    for node, next_node in zip(nodes, nodes[1:] + nodes[:1], strict=True):
        node.next = next_node

    with pytest.raises(ValueError, match="Reference cycle: Node/"):
        store.write(nodes[:1])
    assert spy["writes"] == []


def test_different_objects_with_the_same_id_raise(store, spy):
    deal = Deal(
        deal_id="D",
        counterparty=Counterparty(name="Acme", location="NW3"),
        book=TradingBook(name="B"),
        backup=Counterparty(name="Acme", location="SW1"),
    )
    with pytest.raises(
        ValueError, match="Different objects with the same id: Counterparty/"
    ):
        store.write([deal])
    assert spy["writes"] == []

    # Equal objects are fine
    Deal(**{**vars(deal), "backup": Counterparty(name="Acme", location="NW3")}).write(
        store
    )


def test_plain_union(store, store_kind):
    plain = PlainUnion(name="p", value="text")
    if store_kind in PARQUET:
        # Persisted with its arrow type
        with pytest.raises(UnsupportedTypeError, match=r"\. Use DiscriminatedUnion"):
            plain.write(store)
    else:
        # For SQL, as JSON
        plain.write(store)
        assert PlainUnion.read(store, name="p") == plain


# Field type support, by store kind


class Colour(StrEnum):
    Red = "red"


class Shape(Enum):
    Square = "square"


class Size(IntEnum):
    Large = 3


naive = dt.datetime(2026, 1, 2, 3, 4, 5, 6)

# label: (field type, value, {store kind: exception raised on write})
FIELD_TYPES = {
    "decimal": (Decimal, Decimal("12.50"), {}),
    "decimal_constrained": (
        Annotated[Decimal, Field(max_digits=10, decimal_places=2)],
        Decimal("12.50"),
        {},
    ),
    "decimal_wide": (
        Annotated[Decimal, Field(max_digits=30, decimal_places=10)],
        Decimal("12345678901234567890.0123456789"),
        {},
    ),
    "decimal_unscaled": (
        Annotated[Decimal, Field(max_digits=5)],
        Decimal(12345),
        # Of no fixed scale. For SQL, as JSON
        dict.fromkeys(PARQUET, UnsupportedTypeError),
    ),
    "date": (dt.date, dt.date(2026, 1, 2), {}),
    "time": (dt.time, dt.time(3, 4, 5), {}),
    "aware_time": (
        dt.time,
        dt.time(3, 4, 5, tzinfo=dt.timezone(dt.timedelta(hours=2))),
        # Its time zone would be lost: Arrow's times have none
        dict.fromkeys((*PARQUET, *SQL), ValueError),
    ),
    "naive_datetime": (
        dt.datetime,
        naive,
        # A plain datetime is stored as UTC: use NaiveDatetime
        dict.fromkeys((*PARQUET, *SQL), ValueError),
    ),
    "naive_datetime_annotated": (NaiveDatetime, naive, {}),
    "aware_datetime": (dt.datetime, naive.replace(tzinfo=dt.UTC), {}),
    "aware_datetime_not_utc": (
        dt.datetime,
        naive.replace(tzinfo=dt.timezone(dt.timedelta(hours=2))),
        {},
    ),
    "timedelta": (dt.timedelta, dt.timedelta(hours=1, microseconds=5), {}),
    "bytes": (bytes, b"\xff\x00", {}),
    "str_enum": (Colour, Colour.Red, {}),
    "enum": (Shape, Shape.Square, {}),
    "int_enum": (Size, Size.Large, {}),
    "literal": (Literal["a", "b"], "b", {}),
    "tuple": (tuple[str, ...], ("a", "b"), {}),
    # Of given items, which may differ in type: in Parquet, a struct of them
    "tuple_of_items": (tuple[int, str], (1, "a"), {}),
    "tuples_of_items": (
        dict[str, list[tuple[float, tuple[str, int] | None]]],
        {"a": [(1.5, ("b", 2)), (2.5, None)]},
        {},
    ),
    "set": (set[int], {1, 2}, {}),
    "frozenset": (frozenset[str], frozenset({"a"}), {}),
    "uuid": (UUID, UUID(int=1), {}),
    "optional_none": (int | None, None, {}),
    "dict": (dict[str, int], {"a": 1}, {}),
    "dict_of_lists": (dict[Colour, list[float]], {Colour.Red: [1.5]}, {}),
    # JSON has no infinities (nor NaN: see test_nan)
    "infinity": (float, float("inf"), dict.fromkeys(("Json", *SQL), ValueError)),
    "nested_infinity": (
        dict[Colour, list[float]],
        {Colour.Red: [float("-inf")]},
        dict.fromkeys(("Json", *SQL), ValueError),
    ),
    # JSON would join a tuple key's items with commas, so not read
    "tuple_keys": (
        dict[tuple[str, ...], int],
        {("a", "b"): 1},
        {
            **dict.fromkeys(PARQUET, UnsupportedTypeError),
            **dict.fromkeys(("Json", *SQL), ValueError),
        },
    ),
    # Persisted by name, but validated by alias, unless by name too
    "aliased": (Annotated[int, Field(alias="v")], 1, {}),
    # Members not persisted as objects: tagged, so a date is not read as a str
    "union_of_date_str": (DiscriminatedUnion[dt.date, str], dt.date(2026, 1, 2), {}),
    "union_of_enum_int": (DiscriminatedUnion[Shape, int], Shape.Square, {}),
}


def _field_type_params():
    for label, (typ, value, failures) in FIELD_TYPES.items():
        # Not make_dataclass: it sets annotations after class creation, too late for Identifiable.__init_subclass__
        holder = dataclass(frozen=True, kw_only=True)(
            type(
                f"Holds_{label}",
                (Identifiable,),
                {
                    "__annotations__": {"name": IdField[str], "value": typ},
                    "__module__": __name__,
                },
            )
        )
        registry.register(holder.__name__, holder)
        yield pytest.param(holder, value, failures, id=label)


@loopback_ok
@pytest.mark.parametrize(("holder", "value", "failures"), list(_field_type_params()))
def test_field_type_round_trip(make_store, store_kind, holder, value, failures):
    store = make_store()
    obj = holder(name="x", value=value)
    if (raises := failures.get(store_kind)) is not None:
        with pytest.raises(raises):
            obj.write(store)
        return

    obj.write(store)

    read = holder.read(store, name="x")
    assert read == obj
    # e.g. a str would compare equal to a StrEnum
    assert type(read.value) is type(value)
    # Unchanged: compared with its persisted schema by a new store, then not rewritten
    read.write(make_store())
    assert read.object_entry_time == obj.object_entry_time


def test_nan(store, store_kind):
    option = Option(ticker="X", strike=float("nan"))
    if store_kind not in PARQUET:
        # JSON has no NaN: pydantic would write null
        with pytest.raises(ValueError, match="holds NaN or an infinity"):
            option.write(store)
        assert store.read([option.object_id]) == {}
        return

    option.write(store)
    # Not equal to itself, so not compared
    assert math.isnan(store.read([option.object_id])[option.object_id].strike)


# Schema evolution: each type is another version of the one before, as if its code had been changed


@dataclass
class StrictInner:
    __pydantic_config__ = ConfigDict(extra="forbid")
    x: int
    y: int = 0


@dataclass
class StrictInnerRemoved:
    __pydantic_config__ = ConfigDict(extra="forbid")
    x: int


@dataclass
class HoldsStrict(Identifiable):
    name: IdField[str]
    inner: StrictInner
    inners: list[StrictInner]


@dataclass
class HoldsStrictRemoved(Identifiable):
    name: IdField[str]
    inner: StrictInnerRemoved
    inners: list[StrictInnerRemoved]


@dataclass
class Part:
    x: int


@dataclass
class PartAdded:
    x: int
    y: int = 0


@dataclass
class HoldsParts(Identifiable):
    name: IdField[str]
    by_key: dict[str, Part]
    parts: list[Part]
    maybe: Part | None = None
    pair: tuple[Part, int] | None = None


@dataclass
class HoldsPartsAdded(Identifiable):
    name: IdField[str]
    by_key: dict[str, PartAdded]
    parts: list[PartAdded]
    maybe: PartAdded | None = None
    pair: tuple[PartAdded, int] | None = None


@dataclass
class Pet:
    x: int
    y: int = 0


@dataclass
class PetRemoved:
    x: int


# A redefinition of Pet, without y: its tag in a DiscriminatedUnion is the same
PetRemoved.__qualname__ = "Pet"


@dataclass
class HoldsPet(Identifiable):
    name: IdField[str]
    pet: DiscriminatedUnion[Pet, int]


@dataclass
class HoldsPetRemoved(Identifiable):
    name: IdField[str]
    pet: DiscriminatedUnion[PetRemoved, int]


@dataclass
class HoldsPetFewer(Identifiable):
    name: IdField[str]
    pet: DiscriminatedUnion[Pet, str]


@dataclass
class Versioned(Identifiable):
    name: IdField[str]
    value: int = 0
    part: Part | None = None


@dataclass
class VersionedLater(Identifiable):
    name: IdField[str]
    value: int = 0
    part: PartAdded | None = None
    rating: str = "none"


for _typ in (
    HoldsStrict,
    HoldsStrictRemoved,
    HoldsParts,
    HoldsPartsAdded,
    HoldsPet,
    HoldsPetRemoved,
    HoldsPetFewer,
    Versioned,
    VersionedLater,
):
    registry.register(_typ.__name__, _typ)


def test_added_field_defaults(store, redefine):
    EvolvingBefore(name="old").write(store)
    redefine(EvolvingBefore, Evolving)
    new = Evolving(name="new", added=2)
    new.write(store)

    old_id = Evolving(name="old").object_id
    read = store.read([old_id, new.object_id])  # One read of both versions' files
    assert read == {old_id: Evolving(name="old"), new.object_id: new}


def test_added_field_without_default_raises(store, redefine):
    EvolvingBefore(name="old").write(store)
    redefine(EvolvingBefore, EvolvingNoDefault)
    with pytest.raises(IncompatibleSchemaError, match="EvolvingNoDefault cannot read"):
        EvolvingNoDefault(name="new", added=1).write(store)


# Including rewriting the object written: checked before the write reads its current version
@pytest.mark.parametrize("name", ["new", "old"])
def test_changed_field_type_raises(store, store_kind, redefine, name):
    Evolving(name="old", added=1).write(store)
    redefine(Evolving, EvolvingRetyped)
    match = {
        **dict.fromkeys(PARQUET, "_data.added is string, but int64"),
        **dict.fromkeys(SQL, "added is TEXT, but BIGINT when persisted"),
    }.get(store_kind, "cannot read")
    with pytest.raises(IncompatibleSchemaError, match=match):
        EvolvingRetyped(name=name).write(store)


def test_changed_field_type_raises_reading(store, store_kind, redefine):
    # Read before any write, which would check the schema
    Evolving(name="old", added=1).write(store)
    redefine(Evolving, EvolvingRetyped)
    parquet = store_kind in PARQUET
    with pytest.raises(
        IncompatibleSchemaError if parquet else ValidationError,
        match="_data.added is string, but int64" if parquet else "added",
    ):
        EvolvingRetyped.read(store, name="old")
    # Again, not having been marked checked
    with pytest.raises(IncompatibleSchemaError if parquet else ValidationError):
        EvolvingRetyped.read(store, name="old")


def define_redefined(value_type: type) -> type:
    # As a notebook might, redefining a class of the same name
    return dataclass(
        type(
            "Redefined",
            (Identifiable,),
            {
                "__annotations__": {"name": IdField[str], "value": value_type},
                "__module__": __name__,
            },
        )
    )


def test_redefined_type_is_checked(store):
    before = define_redefined(int)
    registry.register("Redefined", before, replace=True)
    before(name="a", value=1).write(store)

    after = define_redefined(str)
    registry.register("Redefined", after, replace=True)
    with pytest.raises(IncompatibleSchemaError):
        after(name="a", value="1").write(store)


def test_removed_field_raises(store, store_kind, redefine):
    Evolving(name="old", added=1).write(store)
    redefine(Evolving, EvolvingBefore)
    # Whether or not its type forbids extra fields: EvolvingBefore, a plain dataclass, does not
    with pytest.raises(IncompatibleSchemaError, match="added has been removed"):
        EvolvingBefore(name="new").write(store)

    # Read, though, as by an earlier version of the type: without it
    with parquet_warns(store_kind, "Ignoring _data.added, which EvolvingBefore lacks"):
        assert EvolvingBefore.read(store, name="old") == EvolvingBefore(name="old")


def test_removed_field_is_written_if_none_persisted(store, redefine):
    redefine(Evolving, EvolvingBefore)
    EvolvingBefore(name="new").write(store)
    assert EvolvingBefore.read(store, name="new") == EvolvingBefore(name="new")


def test_removed_field_raises_if_extra_forbidden(store, store_kind, redefine):
    HoldsStrict(name="old", inner=StrictInner(1), inners=[StrictInner(2)]).write(store)
    redefine(HoldsStrict, HoldsStrictRemoved)
    match = (
        "_data.inner.y has been removed; _data.inners.item.y has been removed"
        if store_kind in PARQUET
        else "cannot read"
    )
    with pytest.raises(IncompatibleSchemaError, match=match):
        HoldsStrictRemoved(name="new", inner=StrictInnerRemoved(1), inners=[]).write(
            store
        )


def parquet_warns(store_kind: str, match: str):
    # Ignored fields are warned of reading Parquet only
    return (
        pytest.warns(UserWarning, match=match)
        if store_kind in PARQUET
        else contextlib.nullcontext()
    )


def test_field_added_in_collections_defaults(store, redefine):
    HoldsParts(
        name="old",
        by_key={"a": Part(1)},
        parts=[Part(2)],
        maybe=Part(3),
        pair=(Part(4), 5),
    ).write(store)
    redefine(HoldsParts, HoldsPartsAdded)
    HoldsPartsAdded(name="new", by_key={}, parts=[]).write(store)

    assert HoldsPartsAdded.read(store, name="old") == HoldsPartsAdded(
        name="old",
        by_key={"a": PartAdded(1)},
        parts=[PartAdded(2)],
        maybe=PartAdded(3),
        pair=(PartAdded(4), 5),
    )


def test_field_removed_in_collections_raises(store, redefine):
    HoldsPartsAdded(
        name="old",
        by_key={"a": PartAdded(1, 1)},
        parts=[PartAdded(2, 2)],
        maybe=PartAdded(3, 3),
        pair=(PartAdded(4, 4), 5),
    ).write(store)
    redefine(HoldsPartsAdded, HoldsParts)
    with pytest.raises(IncompatibleSchemaError, match=r"y has been removed.*" * 4):
        HoldsParts(name="new", by_key={}, parts=[]).write(store)


def test_field_removed_in_union_member_raises(store, redefine):
    HoldsPet(name="old", pet=Pet(1, 2)).write(store)
    redefine(HoldsPet, HoldsPetRemoved)
    with pytest.raises(IncompatibleSchemaError, match="y has been removed"):
        HoldsPetRemoved(name="new", pet=1).write(store)


def later_version(make_store, redefine):
    """A store in which a and embedded have been written by a later version of Versioned, and b only by itself"""
    earlier = make_store()
    for name in "ab":
        Versioned(name=name).write(earlier)

    redefine(Versioned, VersionedLater)
    later = make_store()
    VersionedLater(name="a", value=1, rating="AA").write(later)
    VersionedLater(name="embedded", part=PartAdded(1, 2)).write(later)
    return later


def test_earlier_version_writes_what_no_later_one_has(make_store, redefine):
    later = later_version(make_store, redefine)
    earlier = make_store()  # Started since

    b = Versioned.read(earlier, name="b")
    b.value = 5
    b.write(earlier)
    Versioned(name="c", value=6).write(earlier)
    # Read by the later version as written before its fields were added
    assert VersionedLater.read(later, name="b") == VersionedLater(name="b", value=5)
    assert VersionedLater.read(later, name="c") == VersionedLater(name="c", value=6)

    b.del_(earlier)
    with pytest.raises(UnknownObjectError):
        VersionedLater.read(later, name="b")


@pytest.mark.filterwarnings("ignore:Ignoring .* which Versioned lacks")
def test_earlier_version_does_not_write_over_a_later(make_store, redefine):
    later = later_version(make_store, redefine)
    earlier = make_store()

    a = Versioned.read(earlier, name="a")
    assert a == Versioned(name="a", value=1)
    a.write(earlier)  # Unchanged, so not written

    # It would lose what it lacks: a field of its own, or of an object it holds
    a.value = 9
    with pytest.raises(
        IncompatibleSchemaError, match="Versioned/.* holds .*rating, which Versioned"
    ):
        a.write(earlier)
    with pytest.raises(IncompatibleSchemaError, match="holds .*rating"):
        a.del_(earlier)
    embedded = Versioned.read(earlier, name="embedded")
    embedded.value = 9
    with pytest.raises(IncompatibleSchemaError, match=r"holds .*part\.y"):
        embedded.write(earlier, force_overwrite=True)

    assert VersionedLater.read(later, name="a") == VersionedLater(
        name="a", value=1, rating="AA"
    )
    assert VersionedLater.read(later, name="embedded").part == PartAdded(1, 2)


@pytest.mark.filterwarnings("ignore:Ignoring .* which Versioned lacks")
def test_earlier_version_is_checked_on_each_write(make_store, store_kind, redefine):
    earlier = make_store()
    Versioned(name="a").write(earlier)
    redefine(Versioned, VersionedLater)
    VersionedLater(name="a", rating="AA").write(make_store())

    # By a store which first wrote the type before its later version did
    a = Versioned.read(earlier, name="a")
    a.value = 9
    if store_kind in PARQUET:
        # Known by the file, or table, each object is of
        with pytest.raises(IncompatibleSchemaError, match="holds .*rating"):
            a.write(earlier)
    else:
        # Only on a store's first write of the type is it found to be an earlier version
        a.write(earlier)
        assert VersionedLater.read(make_store(), name="a").rating == "none"


@dataclass(frozen=True)
class Curve:
    points: tuple[float, ...]


@dataclass(frozen=True)
class Leg:
    curve: Shared[Curve] | None = None


@dataclass(frozen=True, kw_only=True)
class SharesCurve(Identifiable):
    name: IdField[str]
    legs: tuple[Leg, ...] = ()


registry.register("SharesCurve", SharesCurve)


def test_shared_which_is_not_a_reference_raises(store):
    # Each holder would persist a copy of it: so what was one object would be read back as several
    curve = Curve((1.0, 2.0))
    match = "SharesCurve.legs.curve is Shared, which only a Reference is persisted as"
    with pytest.raises(UnsupportedTypeError, match=match):
        SharesCurve(name="a", legs=(Leg(curve), Leg(curve))).write(store)


def test_removed_union_member_raises(store, store_kind, redefine):
    HoldsPet(name="old", pet=1).write(store)
    redefine(HoldsPet, HoldsPetFewer)
    match = "_data.pet.int has been removed" if store_kind in PARQUET else "cannot read"
    with pytest.raises(IncompatibleSchemaError, match=match):
        HoldsPetFewer(name="new", pet="a").write(store)


@dataclass(frozen=True, kw_only=True)
class Caps(Identifiable):
    name: IdField[str]
    by_desk: frozendict[str, float] = frozendict()
    by_role: frozendict[str, Reference[Counterparty]] = frozendict()


registry.register("Caps", Caps)


def test_frozendict(store, make_store):
    acme = Counterparty(name="Acme")
    caps = Caps(
        name="c",
        by_desk=frozendict({"rates": 1.5, "credit": 2.0}),
        by_role=frozendict({"lead": acme}),
    )
    caps.write(store)
    for reader in (store, make_store()):
        read = Caps.read(reader, name="c")
        assert read == caps
        assert type(read.by_desk) is type(read.by_role) is frozendict
        assert read.by_role["lead"] == acme
    assert Caps.read(store, name="c").by_role["lead"].object_entry_time is not None
    Caps(name="none").write(store)
    assert Caps.read(make_store(), name="none").by_desk == frozendict()
