import datetime as dt  # noqa: N999
from dataclasses import dataclass, replace
from tempfile import TemporaryDirectory

from sqlalchemy import create_engine, or_

from pyrsistable import (
    DiscriminatedUnion,
    FSStore,
    Identifiable,
    IdField,
    RecordFormat,
    Reference,
    TypeRegistry,
)
from pyrsistable.query import col, columns, select
from pyrsistable.sql_store import SQLStore

# Queries need SQLAlchemy, which writes their SQL: install pyrsistable[sql]

registry = TypeRegistry()


@dataclass(frozen=True, kw_only=True)
class Address:
    """Embedded in what holds it: not persisted of itself"""

    city: str
    country: str


@dataclass(frozen=True, kw_only=True)
class Counterparty(Identifiable):
    name: IdField[str]
    address: Address
    rating: int = 3


@dataclass(frozen=True, kw_only=True)
class Broker(Identifiable):
    name: IdField[str]


@dataclass(frozen=True, kw_only=True)
class Bond:
    currency: str
    coupon: float


@dataclass(frozen=True, kw_only=True)
class Swap:
    currency: str
    tenor: str


@dataclass(frozen=True, kw_only=True)
class Trade(Identifiable):
    trade_id: IdField[str]
    counterparty: Reference[Counterparty]
    instrument: DiscriminatedUnion[Bond, Swap]
    notional: float


for typ in (Counterparty, Broker, Trade):
    registry.register(typ.__name__, typ)


acme = Counterparty(
    name="Acme", address=Address(city="Ghent", country="Belgium"), rating=5
)
ajax = Counterparty(name="Ajax", address=Address(city="Leeds", country="UK"))
trades = [
    Trade(
        trade_id="T1",
        counterparty=acme,
        instrument=Bond(currency="EUR", coupon=0.05),
        notional=10e6,
    ),
    Trade(
        trade_id="T2",
        counterparty=ajax,
        instrument=Swap(currency="GBP", tenor="5Y"),
        notional=25e6,
    ),
    Trade(
        trade_id="T3",
        counterparty=ajax,
        instrument=Bond(currency="GBP", coupon=0.04),
        notional=1e6,
    ),
]

root = TemporaryDirectory()  # Replace with your stores' URLs
engine = create_engine(f"sqlite:///{root.name}/store.db")
# The same queries, of either store
stores = {
    "Parquet": FSStore(f"file://{root.name}/files", record_format=RecordFormat.Parquet),
    "SQLite": SQLStore(engine),
}

for name, store in stores.items():
    # The counterparties are written too, as the trades reference them
    store.write([*trades, Broker(name="Abacus")])

    def found(statement, **as_of) -> list[str]:
        # In no order, so sorted here
        objects = store.exec(statement, **as_of)  # noqa: B023
        return sorted(getattr(o, "trade_id", None) or o.name for o in objects)

    # A class's attribute c is a stand-in for it, whose attributes are the query columns of its fields: conditions
    # on them are SQLAlchemy's, so are combined with its operators
    large = select(Trade).where(Trade.c.notional > 5e6)
    print(f"({name}) Of more than 5m: {found(large)}")

    either = select(Trade).where(
        or_(col(Trade.c.notional < 5e6), col(Trade.c.trade_id == "T1"))
    )
    print(f"({name}) Small, or T1: {found(either)}")

    # col has type checkers take a field for the column it is, with a column's methods
    named = select(Counterparty).where(col(Counterparty.c.name).startswith("Aj"))
    print(f"({name}) Counterparties named Aj...: {found(named)}")

    # By the fields of what a field holds: embedded, by Reference, or both
    belgian = select(Trade).where(Trade.c.counterparty.address.country == "Belgium")
    print(f"({name}) With a Belgian counterparty: {found(belgian)}")

    # By a referenced object itself, and with every condition met
    of_ajax = select(Trade).where(Trade.c.counterparty == ajax, Trade.c.notional > 5e6)
    print(f"({name}) Large, with Ajax: {found(of_ajax)}")

    # A DiscriminatedUnion has the fields of each of its classes
    sterling = select(Trade).where(Trade.c.instrument.currency == "GBP")
    print(f"({name}) In sterling, whatever the instrument: {found(sterling)}")

    # Objects of several classes, by a function which is given a stand-in for them: or by columns(Counterparty, Broker)
    parties = select(Counterparty, Broker).where(lambda p: col(p.name).startswith("A"))
    print(f"({name}) Counterparties and brokers: {found(parties)}")
    both = columns(Counterparty, Broker)
    assert found(select(Counterparty, Broker).where(both.name == "Abacus")) == [
        "Abacus"
    ]

    # In order, and limited: the two largest trades, then the rest
    largest = select(Trade).order_by(col(Trade.c.notional).desc())
    first = [trade.trade_id for trade in store.exec(largest.limit(2))]
    print(f"({name}) The two largest trades, largest first: {first}")
    rest = [trade.trade_id for trade in store.exec(largest.offset(2))]
    print(f"({name}) And the rest: {rest}")

    # As of a time: as the objects were then, and those they reference
    before = dt.datetime.now(dt.UTC)
    replace(acme, address=Address(city="Paris", country="France")).write(store)
    print(f"({name}) With a Belgian counterparty, now: {found(belgian)}")
    print(f"({name}) And before it moved: {found(belgian, entry_time=before)}\n")

# Which its owner disposes of
engine.dispose()
