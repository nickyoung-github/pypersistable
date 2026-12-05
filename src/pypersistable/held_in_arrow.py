"""
The objects of a class which holds its own in Arrow tables, as pydantic-addons' HeldInArrow has it, as the data of the
records which a store of Parquet holds: and of that, the objects.

Such a class says what its columns are of. They are converted to and from what ArrowConverter gives of the class,
which is what is stored, by what the two types and the type hint say of each: so nothing is known here of what makes
the class able to, as dataclass-native does. A class of which something is not understood is not held so: its objects
are then written and read by pydantic, as those of any other, and are stored the same.
"""

from collections.abc import Callable, Mapping, Sequence
from enum import Enum
from types import NoneType, UnionType
from typing import Annotated, Any, Union, get_args, get_origin
from uuid import UUID

import pyarrow as pa
import pyarrow.compute as _pc
from pydantic_addons import DiscriminatedMarker, frozendict, tag

from .arrow import ArrowConverter
from .persistable import Persistable
from .persistable_id import PersistableId
from .reference import _Reference

type _Convert = Callable[[pa.Array], pa.Array]

# Its functions are made when it is imported, so a type checker does not know of them
pc: Any = _pc


class _NotHeld(Exception):
    """Something of a class is not understood: so its objects are not held by it"""


def _unwrap(hint: Any) -> tuple[Any, tuple[Any, ...]]:
    """A type hint and its Annotated metadata, without either: nor that it may be None"""
    metadata = ()
    while True:
        if get_origin(hint) is Annotated:
            hint, *extra = get_args(hint)
            metadata += tuple(extra)
        elif (
            get_origin(hint) in (Union, UnionType)
            and not any(isinstance(m, DiscriminatedMarker) for m in metadata)
            and len(members := [a for a in get_args(hint) if a is not NoneType]) == 1
        ):
            hint = members[0]
        else:
            return hint, metadata


def _rebuilt(array: pa.Array, values: Sequence[pa.Array], typ: pa.DataType) -> pa.Array:
    """A list or a map of what another is of, converted: its values, or its keys and values. Of the type given, if
    they are of it: as they are not, if of a file written before a field was added to what they hold"""
    mask = array.is_null() if array.null_count else None
    if pa.types.is_map(typ):
        to = (
            typ
            if (values[0].type, values[1].type) == (typ.key_type, typ.item_type)
            else None
        )
        return pa.MapArray.from_arrays(array.offsets, *values, type=to, mask=mask)
    to = typ if values[0].type == typ.value_type else None
    return pa.ListArray.from_arrays(array.offsets, *values, type=to, mask=mask)


class _Plain:
    """Converts the column of a field which holds no reference, between how its class holds it and how it is stored:
    stored and held are None where they are the same"""

    def __init__(
        self, arrow: ArrowConverter, held: pa.DataType, stored: pa.DataType, hint: Any
    ):
        self.stored, self.held = self.__convert(arrow, held, stored, hint)

    def __convert(
        self, arrow: ArrowConverter, held: pa.DataType, stored: pa.DataType, hint: Any
    ) -> tuple[_Convert | None, _Convert | None]:
        if held == stored:
            return None, None
        hint, metadata = _unwrap(hint)

        if pa.types.is_struct(held) and pa.types.is_struct(stored):
            names = [f.name for f in stored]
            if any(isinstance(m, DiscriminatedMarker) for m in metadata):
                hints = {tag(member): member for member in get_args(hint)}
            elif get_origin(hint) is tuple:
                hints = {str(i): member for i, member in enumerate(get_args(hint))}
            else:
                hints = arrow.struct_fields(hint) or {}
            if [f.name for f in held] != names or hints.keys() != set(names):
                raise _NotHeld
            fields = {
                name: _Plain(
                    arrow, held.field(name).type, stored.field(name).type, hints[name]
                )
                for name in names
            }

            def struct(
                to: pa.DataType, convert: Callable[[_Plain], _Convert | None]
            ) -> _Convert:
                def converted(array: pa.Array) -> pa.Array:
                    # Of the fields it has: one read of a file written before a field was added has not that
                    present = [f.name for f in array.type]
                    arrays = [
                        c(array.field(name))
                        if (c := convert(fields[name]))
                        else array.field(name)
                        for name in present
                    ]
                    return pa.StructArray.from_arrays(
                        arrays,
                        fields=[to.field(name) for name in present],
                        mask=array.is_null() if array.null_count else None,
                    )

                return converted

            return struct(stored, lambda f: f.stored), struct(held, lambda f: f.held)

        if (pa.types.is_list(held) and pa.types.is_list(stored)) or (
            pa.types.is_map(held) and pa.types.is_map(stored)
        ):
            args = get_args(hint)
            if pa.types.is_map(held):
                parts = [
                    _Plain(arrow, held.key_type, stored.key_type, args[0]),
                    _Plain(arrow, held.item_type, stored.item_type, args[1]),
                ]
                of: Callable[[pa.Array], list[pa.Array]] = lambda a: [a.keys, a.items]
            else:
                parts = [_Plain(arrow, held.value_type, stored.value_type, args[0])]
                of = lambda a: [a.values]

            def container(
                to: pa.DataType, convert: Callable[[_Plain], _Convert | None]
            ) -> _Convert:
                def converted(array: pa.Array) -> pa.Array:
                    values = [
                        c(v) if (c := convert(p)) else v
                        for p, v in zip(parts, of(array), strict=True)
                    ]
                    return _rebuilt(array, values, to)

                return converted

            return container(stored, lambda p: p.stored), container(
                held, lambda p: p.held
            )

        if (
            pa.types.is_dictionary(held)
            and isinstance(hint, type)
            and issubclass(hint, Enum)
        ):
            # Held by the name of each member, and stored by its value
            def by_value(array: pa.Array) -> pa.Array:
                members = array.dictionary.to_pylist()
                of = pa.array([hint[name].value for name in members], stored)
                return pa.DictionaryArray.from_arrays(
                    array.indices, of
                ).dictionary_decode()

            def by_name(array: pa.Array) -> pa.Array:
                encoded = pc.dictionary_encode(array)
                of = pa.array(
                    [hint(value).name for value in encoded.dictionary.to_pylist()],
                    pa.string(),
                )
                return pa.DictionaryArray.from_arrays(
                    encoded.indices.cast(held.index_type), of
                )

            return by_value, by_name

        if (
            pa.types.is_decimal(held)
            and pa.types.is_decimal(stored)
            and held.scale == stored.scale
        ):
            # Of as many places, and the digits each may have
            return (lambda array: array.cast(stored)), (lambda array: array.cast(held))

        if (
            isinstance(held, pa.UuidType)
            and pa.types.is_string(stored)
            and hint is UUID
        ):
            # Held as its 16 bytes, and stored as text
            def text(array: pa.Array) -> pa.Array:
                return pa.array(
                    [
                        None if b is None else str(UUID(bytes=b))
                        for b in array.storage.to_pylist()
                    ],
                    stored,
                )

            def binary(array: pa.Array) -> pa.Array:
                storage = pa.array(
                    [None if t is None else UUID(t).bytes for t in array.to_pylist()],
                    held.storage_type,
                )
                return pa.ExtensionArray.from_storage(held, storage)

            return text, binary

        raise _NotHeld


def _referenced(hint: Any) -> type[Persistable] | None:
    """The class which a type hint is a Reference to, alone or in a tuple or a Mapping: None if it holds none. Raises
    _NotHeld if it holds one otherwise, or one to any of several classes"""
    inner, metadata = _unwrap(hint)
    if any(isinstance(m, _Reference) for m in metadata):
        if not (isinstance(inner, type) and issubclass(inner, Persistable)):
            raise _NotHeld
        return inner
    args = get_args(inner)
    if get_origin(inner) is tuple and len(args) == 2 and args[1] is ...:
        return _referenced(args[0])
    if get_origin(inner) in (Mapping, frozendict) and _holds(args[0]) is False:
        return _referenced(args[1])
    if _holds(inner):
        raise _NotHeld
    return None


def _holds(hint: Any) -> bool:
    """Whether a type hint holds a Reference, however deeply: but for through the fields of a class"""
    inner, metadata = _unwrap(hint)
    return any(isinstance(m, _Reference) for m in metadata) or any(
        _holds(a) for a in get_args(inner) if a is not ...
    )


class Held:
    """How a class which holds its own objects in Arrow tables holds them, as against how they are stored"""

    def __init__(self, typ: type[Persistable], arrow: ArrowConverter):
        """Raises _NotHeld if something of the class is not understood"""
        self.__typ: Any = typ
        hints = arrow.struct_fields(typ)
        root, _ = self.__typ.__arrow_tables__(())
        self.__held = {f.name: f for f in root.schema}
        self.__stored = pa.struct(arrow.arrow_schema(typ))
        if hints is None or list(self.__held) != [f.name for f in self.__stored]:
            raise _NotHeld
        # The fields which hold references, by the class each is to: and how each of the others is converted
        self.__references: dict[str, type[Persistable]] = {}
        self.__plain: dict[str, _Plain] = {}
        for name, hint in hints.items():
            held, stored = self.__held[name].type, self.__stored.field(name).type
            if (referenced := _referenced(hint)) is not None:
                self.__references[name] = referenced
            else:
                self.__plain[name] = _Plain(arrow, held, stored, hint)

    def referenced(self, obj: Any) -> dict[str, Any]:
        """The objects which one references, by field: as the field holds them"""
        return {name: getattr(obj, name) for name in self.__references}

    def data(
        self, objects: Sequence[Any], references: Sequence[Mapping[str, Any]]
    ) -> pa.Array:
        """The data of the records of objects, as stored: given, of each, the ids of what it references, by field and
        as the field holds them"""
        root, _ = self.__typ.__arrow_tables__(objects)
        arrays = []
        for f in self.__stored:
            if f.name in self.__references:
                # In ascending order of key, as a map is stored
                ids = [
                    sorted(v.items()) if isinstance(v := of[f.name], dict) else v
                    for of in references
                ]
                arrays.append(pa.array(ids, f.type))
            else:
                column = root.column(f.name).combine_chunks()
                convert = self.__plain[f.name].stored
                arrays.append(convert(column) if convert else column)
        return pa.StructArray.from_arrays(arrays, fields=list(self.__stored))

    def objects(
        self,
        data: pa.Array,
        resolve: Callable[[PersistableId], Persistable | PersistableId],
    ) -> Sequence[Any]:
        """The objects which the data of records is of: as stored, but without the fields which its file has not, so
        that they take their defaults. resolve gives the object of an id which they reference"""
        arrays: dict[str, pa.Array] = {}
        # The ids referenced, by the tag of their class: of which the objects are then given
        ids: dict[str, list[pa.Array]] = {}
        referring: list[tuple[str, str, pa.Array]] = []
        for f in data.type:
            array = data.field(f.name)
            if f.name in self.__references:
                of = tag(self.__references[f.name])
                leaves = array
                while not pa.types.is_string(leaves.type):
                    leaves = (
                        leaves.items if pa.types.is_map(leaves.type) else leaves.values
                    )
                ids.setdefault(of, []).append(leaves)
                referring.append((f.name, of, array))
            else:
                convert = self.__plain[f.name].held
                arrays[f.name] = convert(array) if convert else array

        referenced = {
            of: pc.unique(pa.concat_arrays(found).drop_null())
            for of, found in ids.items()
        }
        given = {
            of: [resolve(PersistableId.parse(i)) for i in unique.to_pylist()]
            for of, unique in referenced.items()
        }
        for name, of, array in referring:
            arrays[name] = self.__rows(array, referenced[of], self.__held[name].type)

        root = pa.table(
            [arrays[f.name] for f in data.type],
            schema=pa.schema([self.__held[f.name] for f in data.type]),
        )
        return self.__typ.__from_arrow_tables__(root, {}, given)

    def __rows(self, ids: pa.Array, of: pa.Array, held: pa.DataType) -> pa.Array:
        """The rows, among the ids of the objects given, of the ids which a field references: as the field holds them"""
        if pa.types.is_string(ids.type):
            return pc.index_in(ids, value_set=of).cast(held)
        if pa.types.is_map(ids.type):
            values = [ids.keys, self.__rows(ids.items, of, held.item_type)]
        else:
            values = [self.__rows(ids.values, of, held.value_type)]
        return _rebuilt(ids, values, held)


def held(typ: type[Persistable], arrow: ArrowConverter) -> Held | None:
    """How a class holds its objects in Arrow tables: None if it does not, or something of it is not understood"""
    if not (hasattr(typ, "__arrow_tables__") and hasattr(typ, "__from_arrow_tables__")):
        return None
    try:
        return Held(typ, arrow)
    except _NotHeld:
        return None
