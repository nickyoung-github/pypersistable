import datetime as dt
import warnings
from collections.abc import Iterable, Iterator, Mapping, Sequence
from enum import Enum, auto
from itertools import pairwise
from pathlib import PurePosixPath
from types import NoneType, UnionType
from typing import TYPE_CHECKING, Any, Union, get_args, get_origin
from uuid import uuid4

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
from fsspec import url_to_fs
from fsspec.implementations.local import LocalFileSystem
from orjson import dumps, loads
from pydantic import ValidationError
from pydantic_addons import AS_STRUCT, DiscriminatedMarker, tag

from .arrow import (
    ArrowConverter,
    UnsupportedTypeError,
    holds_tuples,
    python_value,
    python_values,
)
from .persistable import Persistable
from .persistable_id import PersistableId
from .persistable_store import IncompatibleSchemaError
from .persistable_store_base import (
    PersistableStoreBase,
    _check_json,
    _DataRecord,
    _lost,
)
from .reference import (
    COLLECTOR,
    RESOLVER,
    ReferenceCollector,
    ReferenceResolver,
    _Reference,
)
from .type_registry import TypeRegistry
from .typed_cache import type_adapter

if TYPE_CHECKING:
    import sqlalchemy as sa


def persistable_arrow_converter() -> ArrowConverter:
    """An ArrowConverter for Persistables, handling Reference and DiscriminatedUnion. Add handlers for your own types"""

    def union(_: ArrowConverter, hint: Any, __: tuple[Any, ...]) -> None:
        # Only T | None is supported (by ArrowConverter): point to the alternatives
        if (
            get_origin(hint) in (Union, UnionType)
            and len(members := set(get_args(hint)) - {NoneType}) > 1
        ):
            persistable = all(
                isinstance(m, type) and issubclass(m, Persistable) for m in members
            )
            raise UnsupportedTypeError(
                f"Unsupported union {hint}: only T | None is supported. "
                f"Use {'Reference[...] or ' if persistable else ''}DiscriminatedUnion[...] instead"
            )

    def reference(
        _: ArrowConverter, __: Any, metadata: tuple[Any, ...]
    ) -> pa.DataType | None:
        # Persisted as its object id
        return pa.string() if any(isinstance(m, _Reference) for m in metadata) else None

    def discriminated_union(
        converter: ArrowConverter, hint: Any, metadata: tuple[Any, ...]
    ) -> pa.DataType | None:
        # A struct of a nullable field per member, named by its tag: as pydantic-addons writes one, AS_STRUCT
        if (members := _members(hint, metadata)) is None:
            return None
        return pa.struct([(t, converter.arrow_type(m)) for t, m in members.items()])

    converter = ArrowConverter()
    converter.add_handler(union)  # Added first, so checked after the others
    converter.add_handler(reference)
    converter.add_handler(discriminated_union)
    return converter


_ARROW_CONVERTER = persistable_arrow_converter()
_SCHEMA_SUFFIX = ".jsonschema"


def _filename(entry_time: dt.datetime) -> str:
    # Unique, as concurrent writers may share an entry time. Not ":", which some file systems disallow
    return f"{entry_time.isoformat().replace(':', '~')}-{uuid4().hex[:8]}"


def _entry_time(filename: str) -> dt.datetime:
    # Of a file named by _filename, with an extension
    return dt.datetime.fromisoformat(filename.rpartition("-")[0].replace("~", ":"))


def _drop_absent(value: Any, arrow_type: pa.DataType, file_type: pa.DataType) -> Any:
    # Drops the struct fields of arrow_type absent from file_type, i.e. those added since the file was written, which
    # union_by_name and casting fill with nulls: pydantic then applies their defaults
    if value is None or arrow_type == file_type:
        return value
    if pa.types.is_struct(arrow_type):
        file_fields = {f.name: f.type for f in file_type}
        return {
            name: _drop_absent(v, arrow_type.field(name).type, file_fields[name])
            for name, v in value.items()
            if name in file_fields
        }
    if pa.types.is_map(arrow_type):
        return {
            k: _drop_absent(v, arrow_type.item_type, file_type.item_type)
            for k, v in value.items()
        }
    # A list: other types differing are incompatible, raised reading
    return [_drop_absent(v, arrow_type.value_type, file_type.value_type) for v in value]


def _differences(
    arrow_type: pa.DataType, file_type: pa.DataType, path: tuple[str, ...] = ()
) -> Iterator[tuple[tuple[str, ...], str | None]]:
    # (path, type change) of the fields removed (None), or whose types have changed. Added fields are compatible: their
    # defaults apply on reading
    if arrow_type == file_type:
        return
    if pa.types.is_struct(arrow_type) and pa.types.is_struct(file_type):
        fields = {f.name: f.type for f in arrow_type}
        for f in file_type:
            if f.name in fields:
                yield from _differences(fields[f.name], f.type, (*path, f.name))
            else:
                yield (*path, f.name), None
    elif pa.types.is_map(arrow_type) and pa.types.is_map(file_type):
        yield from _differences(arrow_type.key_type, file_type.key_type, (*path, "key"))
        yield from _differences(
            arrow_type.item_type, file_type.item_type, (*path, "value")
        )
    elif pa.types.is_list(arrow_type) and pa.types.is_list(file_type):
        yield from _differences(
            arrow_type.value_type, file_type.value_type, (*path, "item")
        )
    else:
        yield path, f"{arrow_type}, but {file_type} when persisted"


def _members(hint: Any, metadata: tuple[Any, ...]) -> dict[str, Any] | None:
    # The members of a DiscriminatedUnion, by their tags: None of any other hint, with its Annotated metadata
    if not any(isinstance(m, DiscriminatedMarker) for m in metadata):
        return None
    return {tag(member): member for member in get_args(hint)}


class _Holding(dict):
    """A record read of a Parquet file which holds fields its type lacks: unknown"""

    def __init__(self, record: dict[str, Any], unknown: list[str]):
        super().__init__(record)
        self.unknown = unknown


class RecordFormat(Enum):
    Json = auto()
    Parquet = auto()


class FSStore(PersistableStoreBase):
    def __init__(
        self,
        url: str,
        record_format: RecordFormat = RecordFormat.Parquet,
        arrow_converter: ArrowConverter | None = None,
        require_load_of_existing: bool = False,
    ):
        """arrow_converter: for Parquet, defaults to persistable_arrow_converter()"""
        super().__init__(require_load_of_existing)
        self.__record_format = record_format
        self._arrow = arrow_converter or _ARROW_CONVERTER
        self._fs, root = url_to_fs(url)
        # fsspec's paths are /-separated for every file system, including local ones on Windows
        self._root = PurePosixPath(root)
        self._conn = duckdb.connect()
        self._conn.register_filesystem(self._fs)
        # Schemas of Parquet files by path, which are never rewritten
        self.__file_types: dict[str, pa.StructType] = {}
        # The fields which each Parquet file read, so compatible, holds and its type lacks
        self.__unknown: dict[str, list[str]] = {}
        # Types whose schemas have been checked, on their first write. A redefined type is checked again
        self.__checked_types: set[type[Persistable]] = set()
        # Those of them which are earlier versions of themselves: of a schema recorded, but not the latest
        self.__earlier: set[type[Persistable]] = set()

    @property
    def record_format(self) -> RecordFormat:
        return self.__record_format

    def __repr__(self) -> str:
        return f"FSStore({self._fs.unstrip_protocol(str(self._root))!r}, {self.record_format})"

    def _duckdb_path(self, path: str) -> str:
        # duckdb uses the registered filesystem for paths with its protocol, and its own for local paths (faster)
        return (
            path
            if isinstance(self._fs, LocalFileSystem)
            else self._fs.unstrip_protocol(path)
        )

    def __differences(
        self, typ: type[Persistable], file: str
    ) -> tuple[list[str], list[str]]:
        """Of a Parquet file of typ: the fields whose types have changed, and those which typ lacks"""
        arrow_type = pa.struct(self._arrow.arrow_schema(self.record_type(typ)))
        changed, unknown = [], []
        for path, change in _differences(arrow_type, self._file_type(file)):
            if change is None:
                unknown.append(".".join(path))
            else:
                changed.append(f"{'.'.join(path)} is {change}")
        return changed, unknown

    def _file_type(self, path: str) -> pa.StructType:
        if (file_type := self.__file_types.get(path)) is None:
            file_type = self.__file_types[path] = pa.struct(
                pq.read_schema(path, filesystem=self._fs)
            )
        return file_type

    def _directory(self, typ: type[Persistable]) -> PurePosixPath:
        # Store root / TypeRegistry root / registered name
        registry = TypeRegistry[Persistable]()
        return self._root / registry.root(typ) / registry.registered_name(typ)

    def _source(self, typ: type[Persistable]) -> str | list[str]:
        """What duckdb reads of typ: a glob of its files, or the files, of which there may be none"""
        extension = "parquet" if self.record_format is RecordFormat.Parquet else "json"
        return self._duckdb_path(f"{self._directory(typ)!s}/**/*.{extension}")

    def _files(self, typ: type[Persistable]) -> list[str]:
        """The Parquet files of typ"""
        return self._fs.glob(f"{self._directory(typ)}/**/*.parquet")

    def _queried(
        self, column: "sa.ColumnElement", path: tuple[str, ...], hint: Any
    ) -> "sa.ColumnElement":
        """column, of the field at path, whose type hint is hint, as a query compares it"""
        return column

    def _table(self, typ: type[Persistable], records: list[dict[str, Any]]) -> pa.Table:
        """The records of typ, as _serialise returns them, as Parquet holds them"""
        schema = self._arrow.arrow_schema(self.record_type(typ))
        return pa.Table.from_pylist(
            self._arrow.arrow_value(records, pa.list_(pa.struct(schema))), schema=schema
        )

    def __query(
        self,
        conn: duckdb.DuckDBPyConnection,
        typ: type[Persistable],
        where: str,
        params: list[Any],
    ) -> list[dict[str, Any]] | list[str]:
        """Records of typ, as _read returns them, meeting where, a condition on {object_id}, {effective_time} and
        {entry_time}"""
        parquet = self.record_format is RecordFormat.Parquet
        if not (files := self._source(typ)):
            return []
        if parquet:
            select, source = (
                "*",
                "read_parquet(?, union_by_name = true, filename = true)",
            )
            columns = {
                f: f"_{f}" for f in ("object_id", "effective_time", "entry_time")
            }
        else:
            # Raw JSON: pydantic validates it, rather than duckdb inferring (and merging) a schema across records
            select, source = "json", "read_json_objects(?, format = 'array')"
            columns = {"object_id": "json->>'$._object_id'"} | {
                f: f"(json->>'$._{f}')::TIMESTAMPTZ"
                for f in ("effective_time", "entry_time")
            }

        try:
            relation = conn.sql(
                f"SELECT {select} FROM {source} WHERE {where.format(**columns)}",
                params=[files, *params],
            )
        except duckdb.IOException:
            if not isinstance(files, str) or self._fs.glob(files):
                raise  # Not because nothing of this type has been persisted, e.g. a file could not be opened
            return []

        if not parquet:
            return [row for (row,) in relation.fetchall()]

        # Cast to the schema written: duckdb returns e.g. durations as integers and timestamps in its own time zone
        schema = self._arrow.arrow_schema(self.record_type(typ))
        table = relation.to_arrow_table()
        # Columns in no file, i.e. added to ObjectRecord since they were written, as nulls: dropped by _drop_absent
        columns = {
            f.name: table[f.name]
            if f.name in table.column_names
            else pa.nulls(len(table), f.type)
            for f in schema
        }
        filenames = table["filename"].to_pylist()
        # Before casting, which would convert values whose types have changed
        for f in set(filenames) - self.__unknown.keys():
            changed, unknown = self.__differences(typ, f)
            if changed:
                raise IncompatibleSchemaError(
                    f"{typ.__qualname__} cannot read {f}: {'; '.join(changed)}"
                )
            self.__unknown[f] = unknown
            if unknown:
                # E.g. added by a later version of the type
                warnings.warn(
                    f"Ignoring {', '.join(unknown)}, which {typ.__qualname__} lacks",
                    stacklevel=2,
                )

        records: list[Any] = python_values(pa.table(columns).cast(schema))

        record_type = pa.struct(schema)
        records = [
            _drop_absent(r, record_type, self._file_type(f))
            for r, f in zip(records, filenames, strict=True)
        ]
        if holds_tuples(record_type):
            records = [python_value(r, record_type) for r in records]
        if any(self.__unknown[f] for f in set(filenames)):
            records = [
                _Holding(r, unknown) if (unknown := self.__unknown[f]) else r
                for r, f in zip(records, filenames, strict=True)
            ]
        return records

    def _read(
        self,
        by_type: dict[type[Persistable], set[PersistableId]],
        effective_time: dt.datetime,
        entry_time: dt.datetime,
    ) -> dict[type[Persistable], list[dict[str, Any]] | list[str]]:
        """Raw JSON strings for RecordFormat.Json, else python objects"""
        latest = (
            "{object_id} IN (SELECT unnest(?)) AND {effective_time} <= ? AND {entry_time} <= ? "
            "QUALIFY row_number() OVER (PARTITION BY {object_id} ORDER BY {entry_time} DESC) = 1"
        )
        # A cursor per read, as reads may run concurrently (see ReadBatch), which a connection does not support
        with self._conn.cursor() as conn:
            return {
                typ: self.__query(
                    conn,
                    typ,
                    latest,
                    [[str(i) for i in ids], effective_time, entry_time],
                )
                for typ, ids in by_type.items()
            }

    def _query(
        self,
        typ: type[Persistable],
        conditions: "tuple[sa.ColumnElement[bool], ...]",
        effective_time: dt.datetime,
        entry_time: dt.datetime,
    ) -> list[str]:
        if self.record_format is not RecordFormat.Parquet:
            raise NotImplementedError(
                f"{self!r} does not support queries: only of Parquet"
            )

        # Lazily: queries need sqlalchemy, which FSStore otherwise does not
        import sqlalchemy as sa

        from .query import build, duckdb_sql

        # Of the _data of each type's records: the fields persisted, in any file
        data_types: dict[type, pa.StructType] = {}

        with self._conn.cursor() as conn:

            def run(query: "sa.Select") -> duckdb.DuckDBPyRelation:
                sql, params = duckdb_sql(query)
                return conn.sql(sql, params=params)

            def records(typ: type[Persistable]) -> "sa.FromClause | None":
                if not (source := self._source(typ)):
                    return None
                persisted = sa.func.read_parquet(
                    source, sa.text("union_by_name = true")
                ).table_valued("_object_id", "_effective_time", "_entry_time", "_data")
                try:
                    schema = run(sa.select(persisted.c._data).limit(0)).to_arrow_table()
                except duckdb.IOException:
                    if not isinstance(source, str) or self._fs.glob(source):
                        raise
                    return None
                data_types[typ] = schema.schema.field(0).type
                return persisted

            def field(
                latest: "sa.FromClause", typ: type, path: tuple[str, ...], hint: Any
            ) -> "sa.ColumnElement":
                column, data_type = latest.c._data, data_types[typ]
                for name in path:
                    if data_type.get_field_index(name) < 0:
                        return sa.null()  # Added since any was written
                    column = sa.func.struct_extract(column, name)
                    data_type = data_type.field(name).type
                return self._queried(column, path, hint)

            query = build(
                typ,
                conditions,
                records,
                field,
                self._arrow,
                effective_time,
                entry_time,
            )
            return [] if query is None else [i for (i,) in run(query).fetchall()]

    def _serialise(
        self, record: _DataRecord, context: dict[str, Any]
    ) -> dict[str, Any]:
        parquet = self.record_format is RecordFormat.Parquet
        adapter = type_adapter(type(record))
        if not parquet:
            # Checked in python mode, as JSON mode has already written them as null
            _check_json(adapter.dump_python(record, context=context))
        return adapter.dump_python(
            record,
            mode="python" if parquet else "json",
            context={**context, AS_STRUCT: parquet},
        )

    def _validate(
        self, typ: type[Persistable], result: Any, resolver: ReferenceResolver
    ) -> _DataRecord:
        if self.record_format is RecordFormat.Parquet:
            return super()._validate(typ, result, resolver)
        return type_adapter(self.record_type(typ)).validate_json(
            result, context={RESOLVER: resolver}, by_name=True
        )

    def _ids(self, result: Any) -> tuple[str, Iterable[str]]:
        if self.record_format is RecordFormat.Parquet:
            return super()._ids(result)
        return super()._ids(loads(result))

    def _check_types(self, types: set[type[Persistable]]):
        for typ in types - self.__checked_types:
            self.__check_schema(typ)
            self.__checked_types.add(typ)

    def __check_schema(self, typ: type[Persistable]):
        """On this store's first write of typ, unless of the latest schema recorded for it (in a file in its directory).
        Of a schema recorded earlier, it is an earlier version of itself, which may write, but not over what a later one
        has. Else it is a new one: which must hold every field persisted, as it is checked to, and its schema recorded
        """
        directory = self._directory(typ)
        schema = self._json_schema(typ)
        versions = sorted(self._fs.glob(f"{directory}/*{_SCHEMA_SUFFIX}"))
        recorded = (loads(self._fs.cat_file(v)) for v in reversed(versions))
        if next(recorded, None) == schema:
            return
        if schema in recorded:
            self.__earlier.add(typ)
            return

        parquet = self.record_format is RecordFormat.Parquet
        if parquet and (
            problems := {
                p
                for f in self._files(typ)
                for changed, unknown in [self.__differences(typ, f)]
                for p in (*changed, *(f"{u} has been removed" for u in unknown))
            }
        ):
            raise IncompatibleSchemaError(
                f"{typ.__qualname__}: {'; '.join(sorted(problems))}"
            )

        # The latest object written under each schema (or before the first recorded)
        starts = [_entry_time(PurePosixPath(v).name) for v in versions]
        latest = (
            "{entry_time} >= ? AND {entry_time} < ? ORDER BY {entry_time} DESC LIMIT 1"
        )
        with self._conn.cursor() as conn:
            for start, end in pairwise([dt.datetime.min, *starts, dt.datetime.max]):
                for result in self.__query(conn, typ, latest, [start, end]):
                    try:
                        record = self._validate(
                            typ, result, ReferenceResolver(resolve=False)
                        )
                    except ValidationError as e:
                        raise IncompatibleSchemaError(
                            f"{typ.__qualname__} cannot read its latest object written before {end}: {e}"
                        ) from None
                    # JSON has no schema to compare: only this object's fields
                    if not parquet and (removed := self.__lost(result, record)):
                        raise IncompatibleSchemaError(
                            f"{typ.__qualname__}: {'; '.join(f'{r} has been removed' for r in removed)}"
                        )

        self._fs.makedirs(directory, exist_ok=True)
        filename = _filename(dt.datetime.now(dt.UTC))
        self._fs.write_bytes(f"{directory / filename}{_SCHEMA_SUFFIX}", dumps(schema))

    def __lost(self, result: Any, record: _DataRecord) -> list[str]:
        """The fields of a JSON result which are not of the record it was validated as"""
        # What it references as ids, as persisted
        read = self._serialise(record, {COLLECTOR: ReferenceCollector()})
        return list(dict.fromkeys(_lost(loads(result), read)))

    def _unknown(
        self, typ: type[Persistable], result: Any, record: _DataRecord
    ) -> Iterable[str]:
        if self.record_format is RecordFormat.Parquet:
            # As of its file's schema
            return getattr(result, "unknown", ())
        # Only an earlier version of a type can lack what is persisted
        return self.__lost(result, record) if typ in self.__earlier else ()

    def _write(
        self,
        batches: Sequence[tuple[type[Persistable], list[dict[str, Any]]]],
        entry_time: dt.datetime,
        expected: Mapping[PersistableId, dt.datetime | None],
    ):
        # Files are only added, so writes cannot be checked for concurrent changes: expected is ignored. A file per
        # batch, in order, so that a reader, or a write failing part way, leaves no reference to an object not written
        for typ, records in batches:
            directory = self._directory(typ)
            self._fs.makedirs(directory, exist_ok=True)
            path = directory / _filename(entry_time)

            if self.record_format is RecordFormat.Parquet:
                table = self._table(typ, records)
                with pq.ParquetWriter(
                    f"{path}.parquet", table.schema, filesystem=self._fs
                ) as writer:
                    writer.write_table(table)
            else:
                self._fs.write_bytes(f"{path}.json", dumps(records))
