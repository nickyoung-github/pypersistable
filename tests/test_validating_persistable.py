"""Persistable classes whose fields are validated when they are made and set: pydantic's dataclasses, of a config
which validates defaults and assignments"""

import dataclasses

import pytest
from models import registry
from pydantic import ConfigDict, ValidationError
from pydantic.dataclasses import dataclass as pydantic_dataclass

from pypersistable import (
    Identifiable,
    IdField,
    Reference,
    Unique,
    UnknownObjectError,
)

VALIDATED = ConfigDict(validate_assignment=True, validate_default=True)


@pydantic_dataclass(config=VALIDATED, kw_only=True)
class VLeaf(Identifiable):
    name: IdField[str]
    value: int = 0


@pydantic_dataclass(config=VALIDATED, kw_only=True)
class VBranch(Identifiable):
    name: IdField[str]
    leaf: Reference[VLeaf]
    leaves: tuple[Reference[VLeaf], ...] = ()
    parent: "Reference[VBranch] | None" = None


@pydantic_dataclass(config=VALIDATED, slots=True, kw_only=True)
class VSlotsLeaf(Identifiable):
    name: IdField[str]
    value: int = 0


@pydantic_dataclass(config=VALIDATED, slots=True, kw_only=True)
class VSlotsBranch(Identifiable):
    name: IdField[str]
    leaf: Reference[VSlotsLeaf]
    leaves: tuple[Reference[VSlotsLeaf], ...] = ()
    parent: "Reference[VSlotsBranch] | None" = None


@pydantic_dataclass(config=VALIDATED, frozen=True, slots=True, kw_only=True)
class VById(Identifiable):
    leaf: IdField[Reference[VSlotsLeaf]]


@pydantic_dataclass(config=VALIDATED, frozen=True, kw_only=True)
class VUnique(Unique):
    x: int


@pydantic_dataclass(config=VALIDATED, slots=True, kw_only=True)
class VLocated(Identifiable):
    name: IdField[str]
    leaf: Reference[VSlotsLeaf]
    value: int = dataclasses.field(init=False, default=0)

    def __post_init__(self):
        self.value = self.leaf.value


for _typ in (VLeaf, VBranch, VSlotsLeaf, VSlotsBranch, VById, VUnique, VLocated):
    registry.register(_typ.__name__, _typ)


@pytest.fixture(
    params=((VLeaf, VBranch), (VSlotsLeaf, VSlotsBranch)), ids=("dict", "slots")
)
def models(request) -> tuple[type, type]:
    return request.param


def test_round_trip(store, models):
    leaf_type, branch_type = models
    leaf = leaf_type(name="l", value=1)
    root = branch_type(name="root", leaf=leaf)
    branch = branch_type(name="b", leaf=leaf, leaves=(leaf,), parent=root)
    branch.write(store)

    read = branch_type.read(store, name="b")
    assert read == branch
    assert read.object_entry_time is not None
    assert dataclasses.replace(read, name="b") == branch


def test_assign_and_rewrite(store, models):
    leaf_type, branch_type = models
    branch_type(name="b", leaf=leaf_type(name="l")).write(store)

    read = branch_type.read(store, name="b")
    read.leaf = leaf_type(name="l", value=2)
    read.write(store)
    assert branch_type.read(store, name="b").leaf.value == 2


def test_assignment_validated(models):
    leaf_type, branch_type = models
    branch = branch_type(name="b", leaf=leaf_type(name="l"))
    with pytest.raises(ValidationError):
        branch.leaf = 1
    # A string is a persisted reference's id, which only reading resolves
    with pytest.raises(ValidationError, match="is a persisted reference"):
        branch.leaf = "VLeaf/abc"
    with pytest.raises(ValidationError):
        leaf_type(name="l", value="a")


def test_reference_id_field(store):
    by_id = VById(leaf=VSlotsLeaf(name="l"))
    by_id.write(store)
    assert VById.read(store, leaf=VSlotsLeaf(name="l")) == by_id


def test_post_init_after_references_resolved(store):
    # Its __post_init__ deferred by Persistable, its assignments validated by pydantic
    VLocated(name="a", leaf=VSlotsLeaf(name="l", value=2)).write(store)
    assert VLocated.read(store, name="a").value == 2


def test_unique(store):
    unique = VUnique(x=1)
    unique.write(store)
    assert store.read([unique.object_id]) == {unique.object_id: unique}


def test_delete_by_id_fields(store, models):
    leaf_type, _ = models
    leaf_type(name="l").write(store)
    leaf_type.delete(store, name="l")
    with pytest.raises(UnknownObjectError):
        leaf_type.read(store, name="l")
