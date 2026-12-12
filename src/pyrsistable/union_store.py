import datetime as dt
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from .persistable import Persistable
from .persistable_id import PersistableId
from .persistable_store import PersistableStore

if TYPE_CHECKING:
    from .query import Select


class UnionStore(PersistableStore):
    """Several stores read as if they were one, e.g. our own store in front of a shared one we cannot change.

    Writes and deletes go to the first store only (the front). When several stores hold the same object, reads return
    the copy nearest the front.
    """

    def __init__(self, *layers: PersistableStore):
        if not layers:
            raise ValueError("A UnionStore is of at least one store")
        self.layers = layers

    def __repr__(self) -> str:
        return f"UnionStore({', '.join(map(repr, self.layers))})"

    def read(
        self,
        object_ids: Iterable[PersistableId],
        effective_time: dt.datetime = dt.datetime.max,
        entry_time: dt.datetime = dt.datetime.max,
    ) -> dict[PersistableId, Persistable]:
        found: dict[PersistableId, Persistable] = {}
        wanted = set(object_ids)
        for layer in self.layers:
            if wanted:
                found |= layer.read(wanted, effective_time, entry_time)
                wanted -= found.keys()
        return found

    def read_records(
        self,
        object_ids: Iterable[PersistableId],
        effective_time: dt.datetime = dt.datetime.max,
        entry_time: dt.datetime = dt.datetime.max,
    ) -> dict[PersistableId, Any]:
        # As read: the copy nearest the front which is not deleted. If every copy is deleted, the one nearest the front
        found: dict[PersistableId, Any] = {}
        object_ids = list(object_ids)  # Gone through once for each store
        for layer in self.layers:
            for object_id, record in layer.read_records(
                object_ids, effective_time, entry_time
            ).items():
                if object_id not in found or (
                    record._active and not found[object_id]._active
                ):
                    found[object_id] = record
        return found

    def read_versions(
        self,
        object_ids: Iterable[PersistableId],
        effective_time: dt.datetime = dt.datetime.max,
        entry_time: dt.datetime = dt.datetime.max,
    ) -> dict[PersistableId, list[Any]]:
        # Those of every store, in the order they were written in
        found: dict[PersistableId, list[Any]] = {}
        object_ids = list(object_ids)
        for layer in self.layers:
            for object_id, versions in layer.read_versions(
                object_ids, effective_time, entry_time
            ).items():
                found.setdefault(object_id, []).extend(versions)
        for versions in found.values():
            versions.sort(key=lambda record: record._entry_time, reverse=True)
        return found

    def write(
        self,
        objects: Iterable[Persistable],
        effective_time: dt.datetime = dt.datetime.max,
        force_overwrite: bool = False,
    ):
        self.layers[0].write(objects, effective_time, force_overwrite)

    def delete(
        self,
        objects: Iterable[Persistable],
        effective_time: dt.datetime = dt.datetime.max,
        force_overwrite: bool = False,
    ):
        self.layers[0].delete(objects, effective_time, force_overwrite)

    def exec[T: Persistable](
        self,
        statement: "Select[T]",
        effective_time: dt.datetime = dt.datetime.max,
        entry_time: dt.datetime = dt.datetime.max,
    ) -> list[T]:
        if statement.ordering or statement.skipped or statement.at_most is not None:
            # Each store would order and limit its own objects, which is not the order or the limit of them all
            raise NotImplementedError(
                f"{self!r} does not support queries which have an order, a limit or an offset"
            )
        found: dict[PersistableId, T] = {}
        for layer in self.layers:
            for obj in layer.exec(statement, effective_time, entry_time):
                found.setdefault(obj.object_id, obj)
        return list(found.values())
