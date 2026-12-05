import datetime as dt
import getpass
import math
import socket
import warnings
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, make_dataclass
from functools import cache
from graphlib import CycleError, TopologicalSorter
from typing import TYPE_CHECKING, Any, cast

from pydantic import ConfigDict
from pydantic.json_schema import GenerateJsonSchema, JsonSchemaValue
from pydantic_core import CoreSchema

from .arrow import UnsupportedTypeError
from .persistable import Persistable
from .persistable_id import PersistableId
from .persistable_store import (
    IncompatibleSchemaError,
    PersistableStore,
    WriteConflictError,
)
from .reference import (
    COLLECTOR,
    RESOLVER,
    ReferenceCollector,
    ReferenceResolver,
    shared,
)
from .typed_cache import type_adapter

if TYPE_CHECKING:
    from sqlalchemy import ColumnElement

    from .query import Select


@dataclass(kw_only=True)
class ObjectRecord:
    """
    A persisted version of an object. Stores derive the record type of each Persistable type, holding its data.
    Fields are prefixed with _, so that stores may hold them alongside the object's own fields
    """

    _object_id: str
    _effective_time: dt.datetime
    _entry_time: dt.datetime
    _host: str
    _user: str
    # False once deleted. Records persisted before it was added are active
    _active: bool = True
    # The ids of the objects which this one references: so that they are read before it is validated
    _references: tuple[str, ...] = ()


@dataclass(kw_only=True)
class _DataRecord(ObjectRecord):
    """A record holding its object whole: see PersistableStoreBase.record_type"""

    _data: Any


def _user() -> str:
    try:
        return getpass.getuser()
    except OSError:  # E.g. in a container, running as a uid with no name
        return "unknown"


class _LenientJsonSchema(GenerateJsonSchema):
    def handle_invalid_for_json_schema(  # pyright: ignore[reportIncompatibleMethodOverride]
        self, schema: CoreSchema, error_info: str
    ) -> JsonSchemaValue:
        # A type with no JSON schema, e.g. an arbitrary class: noted, so that changing it changes the schema
        return {"description": error_info}


class PersistableStoreBase(PersistableStore):
    """Implements PersistableStore over the records which subclasses store, by implementing _read and _write"""

    def __init__(self, require_load_of_existing: bool = False):
        """require_load_of_existing: whether writing over a persisted object requires having read (or written) it"""
        self.__require_load_of_existing = require_load_of_existing

    def _read(
        self,
        by_type: dict[type[Persistable], set[PersistableId]],
        effective_time: dt.datetime,
        entry_time: dt.datetime,
    ) -> dict[type[Persistable], list[Any]]:  # pyright: ignore[reportReturnType]
        """The latest records for the requested ids, as _validate accepts them"""

    def _write(
        self,
        batches: Sequence[tuple[type[Persistable], list[dict[str, Any]]]],
        entry_time: dt.datetime,
        expected: Mapping[PersistableId, dt.datetime | None],
    ):
        """Stores the records, as _serialise returns them, in batches of one type.

        Records reference only objects in their own or earlier batches, or stored already: a store which does not write
        atomically should write the batches in order, so that no reader finds a reference to an object not yet written.

        expected: the version (entry time) of each object which the write checked for conflicts, None if not persisted,
        or {} if forcing an overwrite. A store able to should raise WriteConflictError, writing nothing, if any has
        since changed, i.e. been written concurrently
        """

    def _ids(self, result: Any) -> tuple[str, Iterable[str]]:
        """The id of the object of a result of _read, and those of the objects it references: its _object_id and
        _references"""
        return result["_object_id"], result["_references"] or ()

    def _query(
        self,
        typ: type[Persistable],
        conditions: "tuple[ColumnElement[bool], ...]",
        effective_time: dt.datetime,
        entry_time: dt.datetime,
    ) -> list[str]:
        """The ids of the objects of typ meeting the conditions, as of the times, in no order: see query.build"""
        raise NotImplementedError(f"{self!r} does not support queries")

    def _check_types(self, types: set[type[Persistable]]):
        """Called by write before reading or writing any objects of types, e.g. to check that they can be"""

    def _unknown(
        self, typ: type[Persistable], result: Any, record: _DataRecord
    ) -> Iterable[str]:
        """The fields which a result of _read holds and typ lacks, e.g. as added since by a later version of typ, given
        the record it was validated as. Writing over it is refused, as it would lose them"""
        return ()

    @classmethod
    @cache
    def record_type(cls, typ: type[Persistable]) -> type[_DataRecord]:
        if (path := shared(typ)) is not None:
            raise UnsupportedTypeError(
                f"{typ.__qualname__}.{path} is Shared, which only a Reference is persisted as: use Reference[...], of "
                "a class which is Unique if its objects have no ids"
            )
        return make_dataclass(
            f"{typ.__qualname__}Record",
            [("_data", typ)],
            bases=(_DataRecord,),
            kw_only=True,
            # base64 in JSON, as bytes need not be valid UTF-8 (pydantic's default)
            namespace={
                "__pydantic_config__": ConfigDict(
                    ser_json_bytes="base64", val_json_bytes="base64"
                )
            },
        )

    @classmethod
    @cache
    def _json_schema(cls, typ: type[Persistable]) -> dict[str, Any]:
        """The JSON schema of typ's records"""
        return type_adapter(cls.record_type(typ)).json_schema(
            schema_generator=_LenientJsonSchema
        )

    def _serialise(
        self, record: _DataRecord, context: dict[str, Any]
    ) -> dict[str, Any]:
        """A record, as _write stores it and as _read returns it"""
        return type_adapter(type(record)).dump_python(record, context=context)

    def _validate(
        self, typ: type[Persistable], result: Any, resolver: ReferenceResolver
    ) -> _DataRecord:
        """A result of _read, validated as a record of typ"""
        # By name too: records are dumped by field name, also for fields with aliases, which pydantic validates by
        return type_adapter(self.record_type(typ)).validate_python(
            result, context={RESOLVER: resolver}, by_name=True
        )

    def _referenced(self, obj: Persistable) -> Mapping[str, Any] | None:
        """If the records of an object's class are made of its objects as they are, not serialised: the objects which
        this one references, by field and as the field holds them, alone or in tuples and mappings. Else None.

        Its record is then as _serialise would return it, but for its _data, which is the object, and _referenced:
        the ids of those objects, by field and as the fields hold them"""
        return None

    def _validate_all(
        self,
        typ: type[Persistable],
        results: Sequence[Any],
        resolver: ReferenceResolver,
    ) -> Sequence[_DataRecord]:
        """Results of _read, validated as records of typ: none of which references another of them"""
        return [self._validate(typ, result, resolver) for result in results]

    def read(
        self,
        object_ids: Iterable[PersistableId],
        effective_time: dt.datetime = dt.datetime.max,
        entry_time: dt.datetime = dt.datetime.max,
    ) -> dict[PersistableId, Persistable]:
        """The latest versions of the objects, as of the times, except those deleted"""
        records = self.__read(
            object_ids, effective_time, entry_time, ReferenceResolver()
        )
        return {i: r._data for i, r in records.items() if r._active}

    def exec[T: Persistable](
        self,
        statement: "Select[T]",
        effective_time: dt.datetime = dt.datetime.max,
        entry_time: dt.datetime = dt.datetime.max,
    ) -> list[T]:
        """The objects whose latest versions, as of the times, meet statement's conditions, as do those of the objects
        they reference: in no order. Not those deleted, though the objects referenced may be"""
        ids = [
            PersistableId.parse(i)
            for typ in statement.types
            for i in self._query(typ, statement.conditions, effective_time, entry_time)
        ]
        objects = self.read(ids, effective_time, entry_time)
        return [cast(T, objects[i]) for i in ids if i in objects]

    def __read(
        self,
        object_ids: Iterable[PersistableId],
        effective_time: dt.datetime,
        entry_time: dt.datetime,
        resolver: ReferenceResolver,
        results: dict[PersistableId, tuple[type[Persistable], Any]] | None = None,
    ) -> dict[PersistableId, _DataRecord]:
        # What was read of each object, and the objects it references: which its record holds the ids of. Added to
        # results, if given
        given = dict(resolver.resolved)
        results = {} if results is None else results
        graph: dict[PersistableId, set[PersistableId]] = {}
        to_fetch = requested = set(object_ids)
        # A level of references at a time, as of the same times. They resolve to their latest versions, even if deleted
        while to_fetch:
            by_type: dict[type[Persistable], set[PersistableId]] = {}
            for object_id in to_fetch:
                by_type.setdefault(object_id.typ, set()).add(object_id)

            to_fetch = set()
            for typ, found in self._read(by_type, effective_time, entry_time).items():
                for result in found:
                    object_id, references = self._ids(result)
                    object_id = PersistableId.parse(object_id)
                    results[object_id] = (typ, result)
                    # But for those the resolver was given: each looked up, as subtracting given's keys would hash
                    # them all, for every result
                    graph[object_id] = {
                        r
                        for r in map(PersistableId.parse, references)
                        if r not in given
                    }
                    to_fetch |= graph[object_id]

            # Not those found, but again any not: a concurrent write may have written them since
            to_fetch -= results.keys()

        references = {i for referenced in graph.values() for i in referenced}
        if missing := references - results.keys():
            raise RuntimeError(f"Failed to load references {missing!r}")

        # Each validated once, after those it references, which it then holds: those which may be together, by type
        ret: dict[PersistableId, _DataRecord] = {}
        sorter = TopologicalSorter(graph)
        sorter.prepare()
        while sorter.is_active():
            ready = sorter.get_ready()
            together: dict[type[Persistable], list[PersistableId]] = {}
            for object_id in ready:
                together.setdefault(results[object_id][0], []).append(object_id)
            for typ, of_type in together.items():
                found = [results[i][1] for i in of_type]
                records = self._validate_all(typ, found, resolver)
                for object_id, record in zip(of_type, records, strict=True):
                    ret[object_id] = record
                    record._data._set_object_entry_time(record._entry_time)
                    resolver.resolved.setdefault(object_id, record._data)
            sorter.done(*ready)

        return {i: r for i, r in ret.items() if i in requested}

    def __current(
        self,
        object_ids: Iterable[PersistableId],
        given: Mapping[PersistableId, Persistable],
    ) -> tuple[dict[PersistableId, _DataRecord], Callable[[PersistableId], str | None]]:
        # The latest records, including deleted ones. Each holds those of given which it references, whatever their
        # versions, as comparing records needs only their ids: so the rest of what it references is read, but in a
        # write that is only what an object referenced and no longer does. And why writing over one would lose what
        # it holds, if it would
        resolver = ReferenceResolver()
        resolver.resolved.update(given)
        results = {}
        current = self.__read(
            object_ids, dt.datetime.max, dt.datetime.max, resolver, results
        )

        def loses(object_id: PersistableId) -> str | None:
            typ, result = results[object_id]
            if unknown := list(self._unknown(typ, result, current[object_id])):
                return f"{object_id} holds {', '.join(unknown)}, which {typ.__qualname__} lacks"
            return None

        return current, loses

    @staticmethod
    def __metadata(effective_time: dt.datetime) -> dict[str, Any]:
        """The ObjectRecord fields, other than _object_id and _active, of the records of a write"""
        entry_time = dt.datetime.now(dt.UTC)
        return {
            "_effective_time": effective_time
            if effective_time != dt.datetime.max
            else entry_time,
            "_entry_time": entry_time,
            "_host": socket.gethostname(),
            "_user": _user(),
        }

    def __dump(
        self,
        object_id: PersistableId,
        obj: Persistable,
        metadata: dict[str, Any],
        context: dict[str, Any],
        active: bool = True,
    ) -> dict[str, Any]:
        if (referenced := self._referenced(obj)) is not None:
            # As it is: what it references is collected as serialising it would, or is of the ids it has
            collector: ReferenceCollector | None = context.get(COLLECTOR)
            add = collector.add if collector else (lambda held: held.object_id)
            return {
                "_object_id": str(object_id),
                "_active": active,
                "_references": (),
                **metadata,
                "_data": obj,
                "_referenced": {
                    name: _ids(held, add) for name, held in referenced.items()
                },
            }
        record = self.record_type(type(obj))(
            _object_id=str(object_id), _data=obj, _active=active, **metadata
        )
        return self._serialise(record, context)

    def __conflict(
        self,
        object_id: PersistableId,
        instances: Iterable[Persistable],
        stored: ObjectRecord,
    ) -> str | None:
        # Why writing the object over the persisted version, stored, would be a conflict, if it would. Its instances are
        # equal, so if any is of that version, none overwrites changes not seen
        latest = stored._entry_time
        versions = {v for obj in instances if (v := obj.object_entry_time) is not None}
        if not versions:
            # A deleted object may be restored without having been read
            if stored._active and self.__require_load_of_existing:
                return f"{object_id}, written at {latest}, was not read before being written"
        elif latest not in versions:
            return f"{object_id} was written at {latest}, since the version written at {max(versions)}"
        return None

    @staticmethod
    def __raise_conflicts(conflicts: list[str], force_overwrite: bool):
        if conflicts:
            if not force_overwrite:
                raise WriteConflictError("; ".join(conflicts))
            warnings.warn(f"Overwriting: {'; '.join(conflicts)}", stacklevel=3)

    def write(
        self,
        objects: Iterable[Persistable],
        effective_time: dt.datetime = dt.datetime.max,
        force_overwrite: bool = False,
    ):
        metadata = self.__metadata(effective_time)
        entry_time: dt.datetime = metadata["_entry_time"]

        # Serialise the objects and those they reference, collected as each is serialised
        collector = ReferenceCollector()
        for obj in objects:
            collector.add(obj)

        context: dict[str, Any] = {COLLECTOR: collector}

        records: dict[PersistableId, dict[str, Any]] = {}
        while new := collector.take():
            for object_id, obj in new.items():
                collector.referrer = object_id
                record = self.__dump(object_id, obj, metadata, context)
                # Those collected as it was serialised: with it, so that a read finds them without validating it
                record["_references"] = sorted(
                    map(str, collector.graph.get(object_id, ()))
                )
                records[object_id] = record

        if collector.conflicts:
            raise ValueError(
                f"Different objects with the same id: {', '.join(map(str, collector.conflicts))}"
            )

        try:
            TopologicalSorter(collector.graph).prepare()
        except CycleError as e:
            # Could not be read: each object must be constructed before those referencing it
            raise ValueError(
                f"Reference cycle: {' -> '.join(map(str, e.args[1]))}"
            ) from None

        # Before reading their current versions, which may fail if they cannot be
        instances = collector.instances
        self._check_types({type(objs[0]) for objs in instances.values()})

        # Versions of the objects written or found unchanged
        versions: dict[PersistableId, dt.datetime] = {}
        conflicts: list[str] = []
        # The ids already worked out, of the objects the current versions are given
        collector.referrer = None

        current, loses = self.__current(
            records, {i: objs[0] for i, objs in instances.items()}
        )
        lost: list[str] = []
        for i, stored in current.items():
            # Compare serialised data, in which references are ids: a change to a referenced object is not a change.
            # A deleted object is written even if unchanged, restoring it
            if (
                stored._active
                # Else, e.g. if referenced by an object of an earlier effective time, not found by reads as of it
                and stored._effective_time <= metadata["_effective_time"]
                and _same(self.__dump(i, stored._data, metadata, context), records[i])
            ):
                del records[i]
                versions[i] = stored._entry_time
            else:
                if conflict := self.__conflict(i, instances[i], stored):
                    conflicts.append(conflict)
                if loss := loses(i):
                    lost.append(loss)

        self.__raise_conflicts(conflicts, force_overwrite)
        if lost:
            raise IncompatibleSchemaError("; ".join(lost))

        if records:
            expected = {
                i: s._entry_time if (s := current.get(i)) else None for i in records
            }
            self._write(
                _batches(records, collector.graph),
                entry_time,
                {} if force_overwrite else expected,
            )

        versions.update(dict.fromkeys(records, entry_time))
        for object_id, version in versions.items():
            for obj in instances[object_id]:
                obj._set_object_entry_time(version)

    def delete(
        self,
        objects: Iterable[Persistable],
        effective_time: dt.datetime = dt.datetime.max,
        force_overwrite: bool = False,
    ):
        """Marks the objects deleted, as of effective_time, so that read no longer finds them until they are written again.

        Their persisted data is kept: reads as of earlier times find them. Objects not persisted, or already deleted, are
        ignored. Raises WriteConflictError, unless force_overwrite, as write does.
        """
        instances: dict[PersistableId, list[Persistable]] = {}
        for obj in objects:
            instances.setdefault(obj.object_id, []).append(obj)
        self._check_types({type(objs[0]) for objs in instances.values()})
        # With what they reference, read: as persisted, which the objects given may no longer be
        current, loses = self.__current(instances, {})
        current = {i: r for i, r in current.items() if r._active}
        self.__raise_conflicts(
            [
                c
                for i, r in current.items()
                if (c := self.__conflict(i, instances[i], r))
            ],
            force_overwrite,
        )
        if lost := [loss for i in current if (loss := loses(i))]:
            raise IncompatibleSchemaError("; ".join(lost))

        # The persisted data, not the objects', which may have been changed
        metadata = self.__metadata(effective_time)
        entry_time: dt.datetime = metadata["_entry_time"]
        by_type: dict[type[Persistable], list[dict[str, Any]]] = {}
        # So that what they reference is written as ids
        context = {COLLECTOR: ReferenceCollector()}
        for object_id, stored in current.items():
            record = self.__dump(
                object_id, stored._data, metadata, context, active=False
            )
            record["_references"] = list(stored._references)
            by_type.setdefault(object_id.typ, []).append(record)

        if by_type:
            expected = {i: r._entry_time for i, r in current.items()}
            self._write(
                list(by_type.items()),
                entry_time,
                {} if force_overwrite else expected,
            )
            for object_id in current:
                for obj in instances[object_id]:
                    obj._set_object_entry_time(entry_time)


def _batches(
    records: Mapping[PersistableId, dict[str, Any]],
    graph: Mapping[PersistableId, set[PersistableId]],
) -> list[tuple[type[Persistable], list[dict[str, Any]]]]:
    """The records, in few batches of one type, each after the batches of the objects it references"""
    batches: list[tuple[type[Persistable], list[dict[str, Any]]]] = []
    positions: dict[PersistableId, int] = {}
    # Referenced objects first
    for i in TopologicalSorter({i: graph.get(i, ()) for i in records}).static_order():
        if i not in records:
            continue  # Unchanged, so not written
        # In or after the batches of the objects it references: after, if of another type
        after = max(
            (
                positions[r] + (r.typ is not i.typ)
                for r in graph.get(i, ())
                if r in positions
            ),
            default=0,
        )
        positions[i] = next(
            (p for p in range(after, len(batches)) if batches[p][0] is i.typ),
            len(batches),
        )
        if positions[i] == len(batches):
            batches.append((i.typ, []))
        batches[positions[i]][1].append(records[i])
    return batches


def _lost(persisted: Any, read: Any, path: tuple[str, ...] = ()) -> Iterator[str]:
    """The fields of a record as persisted, in JSON, which are not of what was read of it, serialised again: so which
    its type lacks"""
    if isinstance(persisted, Mapping) and isinstance(read, Mapping):
        for name, value in persisted.items():
            if name not in read:
                yield ".".join((*path, name))
            else:
                yield from _lost(value, read[name], (*path, name))
    elif isinstance(persisted, list) and isinstance(read, list):
        for values in zip(persisted, read, strict=False):
            yield from _lost(*values, path)


def _ids(held: Any, of: Callable[[Persistable], PersistableId]) -> Any:
    """The ids of the objects which a field holds, alone or in tuples and mappings: as it holds them"""
    if held is None:
        return None
    if isinstance(held, tuple):
        return [_ids(h, of) for h in held]
    if isinstance(held, Mapping):
        return {k: _ids(h, of) for k, h in held.items()}
    return str(of(held))


def _same(stored: Mapping[str, Any], record: Mapping[str, Any]) -> bool:
    """Whether the records of two versions of an object hold the same: one which holds its object, also the ids of
    what that references, as the objects of those ids may be equal"""
    return stored["_data"] == record["_data"] and stored.get(
        "_referenced"
    ) == record.get("_referenced")


def _check_json(record: Mapping[str, Any]):
    """Raises ValueError if a record, as python mode serialisation returns it, holds what JSON cannot represent: NaN or
    an infinity, which pydantic would write as null, or a composite dict key, e.g. a tuple, which it would write as its
    items joined by commas"""

    def invalid(value: Any) -> str | None:
        if isinstance(value, dict):
            if any(isinstance(k, tuple | frozenset) for k in value):
                return "a composite dict key"
            value = [*value.values()]
        if isinstance(value, list | tuple | set | frozenset):
            return next(filter(None, map(invalid, value)), None)
        if isinstance(value, float) and not math.isfinite(value):
            return "NaN or an infinity"
        return None

    if reason := invalid(record["_data"]):
        raise ValueError(
            f"{record['_object_id']} holds {reason}, which JSON cannot represent"
        )
