"""Classes which hold their own objects in Arrow tables, as dataclass-native's do: by which FSStore and DeltaStore
make their records of Parquet, and their objects of those. Each is stored, and read, as a plain class of the same
fields is"""

import datetime as dt
from collections.abc import Mapping
from dataclasses import dataclass, replace
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Annotated, Any
from uuid import UUID

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from dataclass_native import native
from models import registry
from pydantic import Field
from pydantic_addons import frozendict, tagged

import pypersistable.held_in_arrow as module
from pypersistable import (
    DiscriminatedUnion,
    FSStore,
    Identifiable,
    IdField,
    IncompatibleSchemaError,
    Reference,
    UnknownObjectError,
    WriteConflictError,
    persistable_arrow_converter,
)
from pypersistable.delta_store import DeltaStore
from pypersistable.query import select


@pytest.fixture(params=["Parquet", "Delta"])
def store_kind(request) -> str:
    return request.param


class Side(Enum):
    BUY = "buy"
    SELL = "sell"


class Level(Enum):
    LOW = 1
    HIGH = 2


# --- Plain classes


@dataclass(frozen=True, kw_only=True)
class Address:
    city: str
    level: Level = Level.LOW


@tagged("held.Cash")
@dataclass(frozen=True, kw_only=True)
class Cash:
    amount: Annotated[Decimal, Field(decimal_places=2)]


@tagged("held.Stock")
@dataclass(frozen=True, kw_only=True)
class Stock:
    ticker: str


@dataclass(frozen=True, kw_only=True)
class Party(Identifiable):
    name: IdField[str]
    address: Address
    parent: "Reference[Party] | None" = None


@dataclass(frozen=True, kw_only=True)
class Order(Identifiable):
    order_id: IdField[str]
    party: Reference[Party]
    side: Side
    price: Annotated[Decimal, Field(decimal_places=4)]
    key: UUID
    placed: dt.datetime
    valid: dt.timedelta
    at: dt.time
    on: dt.date
    asset: DiscriminatedUnion[Cash, Stock]
    others: tuple[Reference[Party], ...] = ()
    by_role: Mapping[str, Reference[Party]] | None = None
    tags: frozenset[str] = frozenset()
    pair: tuple[int, str] | None = None
    limits: Mapping[str, float] | None = None
    levels: tuple[Level, ...] = ()
    note: str | None = None


# --- Of the same fields, which hold their own objects in Arrow tables


@native
@dataclass(frozen=True, kw_only=True)
class HeldAddress:
    city: str
    level: Level = Level.LOW


@native(tag="held.Cash")
@dataclass(frozen=True, kw_only=True)
class HeldCash:
    amount: Annotated[Decimal, Field(decimal_places=2)]


@native(tag="held.Stock")
@dataclass(frozen=True, kw_only=True)
class HeldStock:
    ticker: str


@native
@dataclass(frozen=True, kw_only=True)
class HeldParty(Identifiable):
    name: IdField[str]
    address: HeldAddress
    parent: "Reference[HeldParty] | None" = None


@native
@dataclass(frozen=True, kw_only=True)
class HeldOrder(Identifiable):
    order_id: IdField[str]
    party: Reference[HeldParty]
    side: Side
    price: Annotated[Decimal, Field(decimal_places=4)]
    key: UUID
    placed: dt.datetime
    valid: dt.timedelta
    at: dt.time
    on: dt.date
    asset: DiscriminatedUnion[HeldCash, HeldStock]
    others: tuple[Reference[HeldParty], ...] = ()
    by_role: Mapping[str, Reference[HeldParty]] | None = None
    tags: frozenset[str] = frozenset()
    pair: tuple[int, str] | None = None
    limits: Mapping[str, float] | None = None
    levels: tuple[Level, ...] = ()
    note: str | None = None


@native
@dataclass(frozen=True, kw_only=True)
class HeldOrderBefore(Identifiable):
    """As HeldOrder was, before some of its fields were added"""

    order_id: IdField[str]
    party: Reference[HeldParty]
    side: Side
    price: Annotated[Decimal, Field(decimal_places=4)]
    key: UUID
    placed: dt.datetime
    valid: dt.timedelta
    at: dt.time
    on: dt.date
    asset: DiscriminatedUnion[HeldCash, HeldStock]


for _typ in (Party, Order):
    registry.register(_typ.__name__, _typ)

PLAIN: dict[str, Any] = {
    "address": Address, "cash": Cash, "stock": Stock, "party": Party, "order": Order
}  # fmt: skip
HELD: dict[str, Any] = {
    "address": HeldAddress, "cash": HeldCash, "stock": HeldStock, "party": HeldParty, "order": HeldOrder
}  # fmt: skip


def objects(of: Mapping[str, Any]) -> list[Any]:
    """Orders, and what they reference: of plain classes, or of those which hold their own"""
    top = of["party"](name="Top", address=of["address"](city="Ghent", level=Level.HIGH))
    acme = of["party"](name="Acme", address=of["address"](city="Gent"), parent=top)
    common = {
        "price": Decimal("1.2500"),
        "key": UUID(int=7),
        "placed": dt.datetime(2026, 1, 2, 3, tzinfo=dt.UTC),
        "valid": dt.timedelta(hours=1, microseconds=5),
        "at": dt.time(9, 30),
        "on": dt.date(2026, 1, 2),
    }
    return [
        of["order"](
            order_id="1",
            party=acme,
            side=Side.SELL,
            asset=of["cash"](amount=Decimal("5.00")),
            others=(top, acme),
            by_role={"b": top, "a": acme},
            tags=frozenset({"b", "a"}),
            pair=(1, "x"),
            limits={"b": 1.0, "a": 2.0},
            levels=(Level.HIGH, Level.LOW),
            note="n",
            **common,
        ),
        of["order"](
            order_id="2",
            party=top,
            side=Side.BUY,
            asset=of["stock"](ticker="T"),
            **common,
        ),
    ]


def new_store(store_kind: str, path: Path) -> FSStore:
    return (DeltaStore if store_kind == "Delta" else FSStore)(f"file://{path}")


def stored(path: Path, name: str) -> pa.Table:
    """What is stored of the type registered as name, but for when and by whom: in the order of its ids"""
    files = [f for f in (path / name).rglob("*.parquet") if "_delta_log" not in f.parts]
    table = pa.concat_tables(map(pq.read_table, files))
    return table.select(["_object_id", "_active", "_references", "_data"]).sort_by(
        "_object_id"
    )


@pytest.fixture
def calls(monkeypatch) -> dict[str, int]:
    """How many times the objects of a class were held, or made, by it"""
    made = {"data": 0, "objects": 0}

    def counting(name: str) -> Any:
        of = getattr(module.Held, name)

        def call(self, *args):
            made[name] += 1
            return of(self, *args)

        return call

    for name in made:
        monkeypatch.setattr(module.Held, name, counting(name))
    return made


@pytest.fixture
def use():
    """Has the classes of a kind be those of the names which the plain ones are registered by: so that either kind
    reads what the other wrote, of the same ids"""

    def use(of: Mapping[str, Any]):
        registry.register("Party", of["party"], replace=True)
        registry.register("Order", of["order"], replace=True)

    yield use
    use(PLAIN)


def test_stored_as_a_plain_class_is(store_kind, tmp_path, use, calls):
    plain, held = (
        new_store(store_kind, tmp_path / "plain"),
        new_store(store_kind, tmp_path / "held"),
    )
    plain.write(objects(PLAIN))
    assert calls == {"data": 0, "objects": 0}
    use(HELD)
    held.write(objects(HELD))
    # By the classes themselves: of the orders, and of the parties, which reference one another
    assert calls["data"] >= 2
    for name in ("Order", "Party"):
        ours, theirs = stored(tmp_path / "held", name), stored(tmp_path / "plain", name)
        assert ours.schema.equals(theirs.schema)
        assert ours.equals(theirs)


def test_read_as_written(store_kind, tmp_path, use, calls):
    use(HELD)
    written = objects(HELD)
    new_store(store_kind, tmp_path).write(written)
    store = new_store(store_kind, tmp_path)
    first, second = (HeldOrder.read(store, order_id=i) for i in "12")
    assert [first, second] == written
    assert calls["objects"] > 0 and first.object_entry_time is not None

    # What they reference is one object of each
    read = store.read([o.object_id for o in written])
    held: list[Any] = [read[o.object_id] for o in written]
    first, second = held
    assert first.party.parent is second.party is first.others[0] is first.by_role["b"]
    assert first.party is first.others[1] is first.by_role["a"]
    assert first.party.object_entry_time == first.object_entry_time


@pytest.mark.parametrize("writing", [PLAIN, HELD], ids=["plain", "held"])
def test_read_what_the_other_wrote(store_kind, tmp_path, use, writing):
    use(writing)
    new_store(store_kind, tmp_path).write(objects(writing))
    reading = HELD if writing is PLAIN else PLAIN
    use(reading)
    store = new_store(store_kind, tmp_path)
    assert [reading["order"].read(store, order_id=i) for i in "12"] == objects(reading)


def test_rewritten_only_if_changed(store_kind, tmp_path, use):
    use(HELD)
    store = new_store(store_kind, tmp_path)
    first, second = objects(HELD)
    store.write([first, second])
    wrote = store._write
    batches = []

    def write(found, *args):
        batches.append([(t.__name__, len(records)) for t, records in found])
        return wrote(found, *args)

    store._write = write  # pyright: ignore[reportAttributeAccessIssue]

    # Read, or as given: equal to what is stored
    store.write([HeldOrder.read(store, order_id="1")])
    store.write(objects(HELD))
    assert batches == []

    # A party alone has changed: what references it does so by the id it had
    top = replace(second.party, address=HeldAddress(city="Bruges"))
    acme = replace(first.party, parent=top)
    first = replace(
        first, party=acme, others=(top, acme), by_role={"b": top, "a": acme}
    )
    second = replace(second, party=top)
    store.write([first, second])
    assert batches == [[("HeldParty", 1)]]
    # And then what an order references
    second = replace(second, party=acme)
    store.write([first, second])
    assert batches[1:] == [[("HeldOrder", 1)]]
    read = new_store(store_kind, tmp_path).read([first.object_id, second.object_id])
    assert [read[first.object_id], read[second.object_id]] == [first, second]


def test_conflicts_and_deletes(store_kind, tmp_path, use):
    use(HELD)
    store, other = new_store(store_kind, tmp_path), new_store(store_kind, tmp_path)
    store.write(objects(HELD))
    mine, theirs = (HeldOrder.read(s, order_id="2") for s in (store, other))
    replace(theirs, note="theirs").write(other, force_overwrite=True)
    with pytest.raises(WriteConflictError, match="Order/.* was written at"):
        mine.write(store)

    before = dt.datetime.now(dt.UTC)
    HeldOrder.read(store, order_id="1").del_(store)
    with pytest.raises(UnknownObjectError):
        HeldOrder.read(store, order_id="1")
    assert HeldOrder.read(store, order_id="1", entry_time=before) == objects(HELD)[0]
    # What it referenced is kept
    assert HeldParty.read(store, name="Acme") == objects(HELD)[0].party


def test_field_added_since_defaults(store_kind, tmp_path, use):
    before: dict[str, Any] = {**HELD, "order": HeldOrderBefore}
    use(before)
    store = new_store(store_kind, tmp_path)
    order = objects(HELD)[0]
    fields = HeldOrderBefore.__dataclass_fields__
    HeldOrderBefore(**{name: getattr(order, name) for name in fields}).write(store)

    use(HELD)
    later = replace(objects(HELD)[1], order_id="3")
    later.write(store)
    for reading in (store, new_store(store_kind, tmp_path)):
        assert HeldOrder.read(reading, order_id="1") == replace(
            order, others=(), by_role=None, tags=frozenset(), pair=None, limits=None, levels=(), note=None
        )  # fmt: skip
        assert HeldOrder.read(reading, order_id="3") == later

    # An earlier version reads what the later wrote, without what it lacks: and does not write over it
    use(before)
    earlier = new_store(store_kind, tmp_path)
    with pytest.warns(UserWarning, match="which HeldOrderBefore lacks"):
        read = HeldOrderBefore.read(earlier, order_id="3")
    assert read.side is Side.BUY
    with pytest.raises(IncompatibleSchemaError, match="holds .*note"):
        replace(read, side=Side.SELL).write(earlier)


def test_queried(store_kind, tmp_path, use):
    use(HELD)
    store = new_store(store_kind, tmp_path)
    written = objects(HELD)
    store.write(written)
    assert store.exec(select(HeldOrder).where(HeldOrder.c.side == Side.BUY)) == [
        written[1]
    ]
    query = select(HeldOrder).where(HeldOrder.c.party.address.city == "Gent")
    assert store.exec(query) == [written[0]]


@native
@dataclass(frozen=True, kw_only=True)
class Link(Identifiable):
    name: IdField[str]
    next: "Reference[Link] | None" = None


@native
@dataclass(frozen=True, kw_only=True)
class Firm(Identifiable):
    name: IdField[str]
    address: HeldAddress


@native
@dataclass(frozen=True, kw_only=True)
class Leg:
    firm: Reference[Firm]


@native
@dataclass(frozen=True, kw_only=True)
class NotHeld(Identifiable):
    """Of which something is not understood: a reference to either of two classes, and one within what it holds"""

    name: IdField[str]
    either: Reference[Firm | Link] | None = None


@native
@dataclass(frozen=True, kw_only=True)
class NotHeldWithin(Identifiable):
    name: IdField[str]
    leg: Leg | None = None


for _typ in (Firm, Link, NotHeld, NotHeldWithin):
    registry.register(_typ.__name__, _typ)


@native
@dataclass(frozen=True, kw_only=True)
class LineBefore:
    level: Level
    price: Annotated[Decimal, Field(decimal_places=2)]


@native
@dataclass(frozen=True, kw_only=True)
class Line:
    level: Level
    price: Annotated[Decimal, Field(decimal_places=2)]
    key: UUID | None = None


@native
@dataclass(frozen=True, kw_only=True)
class BasketBefore(Identifiable):
    name: IdField[str]
    lines: tuple[LineBefore, ...] = ()
    by_level: Mapping[Level, LineBefore] | None = None


@native
@dataclass(frozen=True, kw_only=True)
class Basket(Identifiable):
    """Holds, in tuples and mappings, what is held and stored differently"""

    name: IdField[str]
    lines: tuple[Line, ...] = ()
    by_level: Mapping[Level, Line] | None = None
    best: Line | None = None
    pair: tuple[Level, int] | None = None


@native
@dataclass(frozen=True, kw_only=True)
class NotHeldPair(Identifiable):
    """A reference where none is understood"""

    name: IdField[str]
    pair: tuple[Reference[Firm], int] | None = None


registry.register("NotHeldPair", NotHeldPair)


def test_held_within_tuples_and_mappings(store_kind, tmp_path, calls):
    registry.register("Basket", BasketBefore, replace=True)
    store = new_store(store_kind, tmp_path)
    before = LineBefore(level=Level.HIGH, price=Decimal("1.50"))
    BasketBefore(name="old", lines=(before,), by_level={Level.LOW: before}).write(store)

    registry.register("Basket", Basket, replace=True)
    line = Line(level=Level.HIGH, price=Decimal("2.50"), key=UUID(int=3))
    basket = Basket(
        name="new",
        lines=(line, line),
        by_level={Level.HIGH: line},
        best=line,
        pair=(Level.LOW, 5),
    )
    basket.write(store)
    files = (tmp_path / "Basket").rglob("*.parquet")
    rows = [
        row
        for f in files
        if "_delta_log" not in f.parts
        for row in pq.read_table(f).to_pylist()
    ]
    (row,) = (r for r in rows if r["_object_id"] == str(basket.object_id))
    assert row["_data"]["lines"][0] == {
        "level": 2,
        "price": Decimal("2.50"),
        "key": str(UUID(int=3)),
    }
    assert row["_data"]["by_level"] == [(2, row["_data"]["lines"][0])]

    store = new_store(store_kind, tmp_path)
    assert Basket.read(store, name="new") == basket
    # What a field added since holds, within them, is its default
    old = Line(level=Level.HIGH, price=Decimal("1.50"))
    assert Basket.read(store, name="old") == Basket(
        name="old", lines=(old,), by_level={Level.LOW: old}
    )
    assert calls["data"] == 2 and calls["objects"] == 2


@dataclass(frozen=True, kw_only=True)
class Caps(Identifiable):
    name: IdField[str]
    by_desk: frozendict[str, float] = frozendict()
    by_role: frozendict[str, Reference[Party]] = frozendict()


@native
@dataclass(frozen=True, kw_only=True)
class HeldCaps(Identifiable):
    name: IdField[str]
    by_desk: frozendict[str, float] = frozendict()
    by_role: frozendict[str, Reference[HeldParty]] = frozendict()


def test_frozendict_is_held_as_a_mapping_is(store_kind, tmp_path, use, calls):
    tables = []
    for of, typ in ((PLAIN, Caps), (HELD, HeldCaps)):
        use(of)
        registry.register("HeldCaps", typ, replace=True)
        top = of["party"](name="Top", address=of["address"](city="Ghent"))
        caps = typ(
            name="c",
            by_desk=frozendict({"b": 1.0, "a": 2.0}),
            by_role=frozendict({"lead": top}),
        )
        path = tmp_path / typ.__name__
        new_store(store_kind, path).write([caps, typ(name="none")])
        store = new_store(store_kind, path)
        read = typ.read(store, name="c")
        assert read == caps and typ.read(store, name="none") == typ(name="none")
        assert type(read.by_desk) is type(read.by_role) is frozendict
        tables.append(stored(path, "HeldCaps"))
        # By the class itself, if it holds its own
        assert (calls["data"] > 0 and calls["objects"] > 0) is (of is HELD)
    assert tables[0].equals(tables[1])


def test_however_many_reference_one_another(store_kind, tmp_path, calls):
    link: Any = None
    for index in range(300):
        link = Link(name=str(index), next=link)
    store = new_store(store_kind, tmp_path)
    store.write([link])
    read = Link.read(new_store(store_kind, tmp_path), name="299")
    depth = 0
    while read is not None:
        depth, read = depth + 1, read.next
    assert depth == 300 and calls["objects"] == 300


def test_class_not_understood_is_as_any_other(store_kind, tmp_path, calls):
    firm = Firm(name="Top", address=HeldAddress(city="Ghent"))
    written: list[Any] = [
        NotHeld(name="a", either=firm),
        NotHeld(name="b", either=Link(name="l")),
        NotHeldWithin(name="c", leg=Leg(firm=firm)),
    ]
    store = new_store(store_kind, tmp_path)
    store.write(written)
    made = dict(calls)
    read = [NotHeld.read(store, name="a"), NotHeld.read(store, name="b")]
    assert [*read, NotHeldWithin.read(store, name="c")] == written
    # Of the firm and the link alone
    assert made["data"] == 2 and calls["objects"] == 3

    pair = NotHeldPair(name="p", pair=(firm, 1))
    pair.write(store)
    assert NotHeldPair.read(store, name="p") == pair


@pytest.mark.parametrize("without", [Firm, HeldAddress], ids=["own", "held"])
def test_class_stored_as_it_is_not_held_is_as_any_other(tmp_path, calls, without):
    # As what stores it has it: here without a field, of its own or of what it holds
    fields: Any = {"name": IdField[str]} if without is Firm else {"city": str}
    converter = persistable_arrow_converter()
    converter.add_struct(lambda t: fields if t is without else None)
    store = FSStore(f"file://{tmp_path}", arrow_converter=converter)
    firm = Firm(name="Top", address=HeldAddress(city="Ghent"))
    firm.write(store)
    assert calls == {"data": 0, "objects": 0}
