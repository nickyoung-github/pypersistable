"""Runs the viewer service over a small store made for the purpose, to try a viewer against. See
pypersistable.browse_service.

The store holds customers who refer to addresses, and an exchange calendar whose holidays are built from events.
It has two layers, a central store with our own in front of it, as in example-calendar-events.py.

Run it, then open http://127.0.0.1:8000 for the viewer, if it has been built (`npm run build` in viewer/). While
working on the viewer, run `npm run dev` in viewer/ instead and open the address that prints.
"""  # noqa: N999

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TypedDict

from pypersistable import (
    FSStore,
    Identifiable,
    IdField,
    Reference,
    TypeRegistry,
    UnionStore,
)
from pypersistable.browse_service import serve
from pypersistable.events import Timelined


@dataclass(frozen=True)
class Address(Identifiable):
    postcode: IdField[str]
    city: str
    country: str = "UK"


@dataclass(frozen=True)
class Contact:
    email: str
    phone: str | None = None


@dataclass(frozen=True)
class Customer(Identifiable):
    name: IdField[str]
    address: Reference[Address]
    balance: Decimal
    since: dt.date
    contact: Contact
    tags: tuple[str, ...] = ()
    limits: dict[str, int] | None = None


class CalendarState(TypedDict, total=False):
    holidays: dict[dt.date, str]
    """Holiday dates and their names"""


@dataclass(frozen=True)
class Calendar(Timelined[CalendarState]):
    name: IdField[str]


for _typ in (Address, Customer, Calendar):
    TypeRegistry().register(_typ.__name__, _typ)

CITIES = ("London", "Leeds", "Bristol", "York", "Bath", "Derby", "Ely", "Hull")


def fill(central: FSStore, union: UnionStore):
    addresses = [
        Address(postcode=f"{city[:2].upper()}{i} {i}AA", city=city)
        for i, city in enumerate(CITIES, 1)
    ]
    for i in range(240):
        name = f"Customer {i + 1:03}"
        Customer(
            name=name,
            address=addresses[i % len(addresses)],
            balance=Decimal(i * 37 % 1000) + Decimal("0.50"),
            since=dt.date(2015 + i % 10, 1 + i % 12, 1 + i % 28),
            contact=Contact(email=f"{name.replace(' ', '.').lower()}@example.com"),
            tags=("vip",) if i % 17 == 0 else (),
            limits={"daily": 1000 * (1 + i % 5)} if i % 3 == 0 else None,
        ).write(central)

    # A customer who has changed twice, the second time in our own store, to give them a history
    first = Customer.read(central, name="Customer 001")
    moved = Customer(
        name=first.name,
        address=addresses[1],
        balance=first.balance,
        since=first.since,
        contact=first.contact,
        tags=first.tags,
    )
    moved.write(central)
    Customer(
        name=first.name,
        address=addresses[1],
        balance=Decimal("1250.00"),
        since=first.since,
        contact=Contact(email="first@example.com", phone="020 7946 0000"),
        tags=("vip", "reviewed"),
    ).write(union)

    xlon = Calendar(name="XLON")
    theirs, ours = xlon.timeline(central), xlon.timeline(union)
    christmas, boxing, funeral = (
        dt.date(2022, 12, 25),
        dt.date(2022, 12, 26),
        dt.date(2022, 9, 19),
    )
    theirs.create(
        CalendarState(holidays={christmas: "Christmas Day", boxing: "Boxing Day"})
    )
    expected = ours.amend(CalendarState(holidays={funeral: "State funeral (expected)"}))
    theirs.amend(
        CalendarState(holidays={funeral: "Bank Holiday for the State Funeral"})
    )
    ours.delete(expected)
    ours.remove(("holidays", christmas))
    Calendar(name="XNYS").timeline(central).create(
        CalendarState(holidays={christmas: "Christmas Day"})
    )


def main():
    built = Path(__file__).parent.parent / "viewer" / "dist"
    with TemporaryDirectory() as central_dir, TemporaryDirectory() as local_dir:
        central = FSStore(f"file://{central_dir}")
        union = UnionStore(FSStore(f"file://{local_dir}"), central)
        fill(central, union)
        serve(union, viewer=built if built.exists() else None)


if __name__ == "__main__":
    main()
