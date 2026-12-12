"""UnionStore: several stores read as if they were one"""

import pytest
from models import Counterparty

from pyrsistable import FSStore, UnionStore, UnknownObjectError
from pyrsistable.query import select


@pytest.fixture
def stores(tmp_path) -> tuple[FSStore, FSStore]:
    """The front store and the one behind it"""
    return FSStore(f"file://{tmp_path}/front"), FSStore(f"file://{tmp_path}/back")


def test_of_at_least_one_store(stores):
    with pytest.raises(ValueError, match="at least one store"):
        UnionStore()
    front, back = stores
    assert repr(UnionStore(front, back)) == f"UnionStore({front!r}, {back!r})"
    assert UnionStore(front, back).layers == (front, back)


def test_read_from_the_nearest_the_front_and_written_to_it(stores):
    front, back = stores
    union = UnionStore(front, back)
    theirs = Counterparty(name="Acme", location="NW3")
    theirs.write(back)
    Counterparty(name="Other").write(back)
    assert Counterparty.read(union, name="Acme") == theirs

    # Writes go to the front store, and reads then find that copy first
    ours = Counterparty(name="Acme", location="E1")
    ours.write(union)
    assert Counterparty.read(front, name="Acme") == ours
    assert Counterparty.read(back, name="Acme") == theirs
    assert Counterparty.read(union, name="Acme") == ours

    # Reading several ids finds each one in whichever store has it, and skips ids that no store has
    ids = [
        ours.object_id,
        Counterparty(name="Other").object_id,
        Counterparty(name="None").object_id,
    ]
    assert union.read(ids) == {ids[0]: ours, ids[1]: Counterparty(name="Other")}
    with pytest.raises(UnknownObjectError):
        Counterparty.read(union, name="None")


def test_versions_of_every_store(stores):
    front, back = stores
    union = UnionStore(front, back)
    acme = Counterparty(name="Acme")
    for store, location in ((back, "NW3"), (front, "E1"), (back, "SW9")):
        Counterparty(name="Acme", location=location).write(store)

    # In the order they were written in, whichever store each is of: and ids are gone through for each store
    versions = union.read_versions(iter([acme.object_id]))[acme.object_id]
    assert [v._data.location for v in versions] == ["SW9", "E1", "NW3"]
    records = union.read_records(iter([acme.object_id]))
    assert records[acme.object_id]._data.location == "E1"


def test_queried_of_each_store(stores):
    front, back = stores
    union = UnionStore(front, back)
    Counterparty(name="Acme", location="NW3").write(back)
    Counterparty(name="Other", location="NW3").write(back)
    ours = Counterparty(name="Acme", location="E1")
    ours.write(union)
    Counterparty(name="Ours", location="E1").write(union)

    # Each object is returned once, from the store nearest the front, even when it only matched in a store behind
    found = union.exec(select(Counterparty).where(Counterparty.c.location == "NW3"))
    assert sorted(found, key=lambda c: c.name) == [
        Counterparty(name="Acme", location="NW3"),
        Counterparty(name="Other", location="NW3"),
    ]
    found = union.exec(select(Counterparty))
    assert sorted(c.name for c in found) == ["Acme", "Other", "Ours"]
    assert ours in found

    # Not yet in an order or within a limit, which each store would apply to its own objects alone
    for statement in (
        select(Counterparty).order_by(Counterparty.c.name),
        select(Counterparty).limit(1),
        select(Counterparty).offset(1),
    ):
        with pytest.raises(NotImplementedError, match="an order, a limit or an offset"):
            union.exec(statement)


def test_deleted_from_the_front(stores):
    front, back = stores
    union = UnionStore(front, back)
    theirs = Counterparty(name="Acme", location="NW3")
    theirs.write(back)
    ours = Counterparty(name="Acme", location="E1")
    ours.write(union)
    Counterparty.read(union, name="Acme").del_(union)
    # Deleting only affects the front store, so the copy behind becomes visible again
    assert Counterparty.read(union, name="Acme") == theirs
