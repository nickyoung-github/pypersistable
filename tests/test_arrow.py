import datetime as dt
import typing
from dataclasses import dataclass
from decimal import Decimal
from ipaddress import IPv4Address
from typing import (
    Annotated,
    Any,
    Literal,
    NamedTuple,
    NotRequired,
    Required,
    TypedDict,
    TypeVar,
)

import pyarrow as pa
import pytest
from pydantic import BaseModel, NaiveDatetime

from pyrsistable import ArrowConverter, UnsupportedTypeError
from pyrsistable.arrow import holds_tuples, python_value, python_values


@dataclass
class Inner:
    value: Decimal
    tags: list[str]


class Model(BaseModel):
    inner: Inner
    counts: dict[str, int] | None = None


class Point(NamedTuple):  # Stands in for e.g. an attrs class or msgspec Struct
    x: float
    y: float


@dataclass
class Shape:
    centre: Point


def namedtuple_fields(typ: type):
    return (
        typ.__annotations__
        if issubclass(typ, tuple) and hasattr(typ, "_fields")
        else None
    )


def test_schema():
    assert ArrowConverter().arrow_schema(Model) == pa.schema(
        [
            (
                "inner",
                pa.struct(
                    [("value", pa.decimal128(38, 18)), ("tags", pa.list_(pa.string()))]
                ),
            ),
            ("counts", pa.map_(pa.string(), pa.int64(), keys_sorted=True)),
        ]
    )


def test_add_type():
    converter = ArrowConverter()
    converter.add_type(IPv4Address, pa.string(), str)
    assert converter.arrow_type(list[IPv4Address]) == pa.list_(pa.string())

    row_type = pa.struct([("a", converter.arrow_type(list[IPv4Address]))])
    rows = converter.arrow_value([{"a": [IPv4Address("10.0.0.1")]}], pa.list_(row_type))
    assert pa.Table.from_pylist(rows).to_pylist() == [{"a": ["10.0.0.1"]}]


def test_naive_datetime_for_aware_timestamp_raises():
    converter = ArrowConverter()
    aware = dt.datetime(2026, 1, 2, tzinfo=dt.UTC)
    assert converter.arrow_value(aware, converter.arrow_type(dt.datetime)) == aware
    assert converter.arrow_value(
        aware.replace(tzinfo=None), converter.arrow_type(NaiveDatetime)
    )

    with pytest.raises(ValueError, match="use NaiveDatetime"):
        converter.arrow_value(
            aware.replace(tzinfo=None), converter.arrow_type(dt.datetime)
        )


def test_time_zones_checked_once_converted():
    # A registered type converting to a datetime, and a value pyarrow accepts which is not one
    converter = ArrowConverter()
    converter.add_type(
        Point,
        pa.timestamp("us", tz="UTC"),
        lambda p: dt.datetime.fromtimestamp(p.x, dt.UTC),
    )
    timestamp = converter.arrow_type(Point)
    assert converter.arrow_value(Point(0, 0), timestamp) == dt.datetime(
        1970, 1, 1, tzinfo=dt.UTC
    )
    assert converter.arrow_value(0, timestamp) == 0

    converter.add_type(Point, timestamp, lambda p: dt.datetime.fromtimestamp(p.x))
    with pytest.raises(ValueError, match="use NaiveDatetime"):
        converter.arrow_value(Point(0, 0), timestamp)


def test_composite_dict_key_raises():
    # Converted to lists, which are unhashable
    with pytest.raises(UnsupportedTypeError, match="keys must be scalar"):
        ArrowConverter().arrow_type(dict[tuple[str, ...], int])


def test_add_type_overrides_builtin():
    converter = ArrowConverter()
    converter.add_type(int, pa.int32())
    assert converter.arrow_type(int) == pa.int32()
    assert (
        converter.arrow_type(bool) == pa.int32()
    )  # A subclass of int, added more recently


def test_add_struct():
    converter = ArrowConverter()
    with pytest.raises(UnsupportedTypeError):
        converter.arrow_schema(Shape)

    converter.add_struct(namedtuple_fields)
    assert converter.arrow_schema(Shape) == pa.schema(
        [("centre", pa.struct([("x", pa.float64()), ("y", pa.float64())]))]
    )


def test_add_handler():
    class AsText:
        pass

    def as_text(_: ArrowConverter, __: Any, metadata: tuple[Any, ...]):
        return pa.string() if any(isinstance(m, AsText) for m in metadata) else None

    @dataclass
    class Holder:
        value: Annotated[int, AsText()]

    converter = ArrowConverter()
    assert converter.arrow_schema(Holder).field("value").type == pa.int64()

    converter.add_handler(as_text)  # Also invalidates the cached schema
    assert converter.arrow_schema(Holder).field("value").type == pa.string()


@pytest.mark.parametrize(
    "hint",
    # Any is a class: TypeVar is not
    [int | str, Literal["a", 1], tuple[()], dict, Any, Point, TypeVar("T")],
    ids=str,
)
def test_unsupported_types_raise(hint):
    with pytest.raises(UnsupportedTypeError):
        ArrowConverter().arrow_type(hint)


def test_tuple_of_given_items_is_a_struct():
    """A field for each item, named by its position: as dataclass-native has one"""
    converter = ArrowConverter()
    pair = pa.struct([("0", pa.int64()), ("1", pa.string())])
    assert converter.arrow_type(tuple[int, str]) == pair
    assert converter.arrow_type(tuple[int]) == pa.struct([("0", pa.int64())])
    # Not one of any number of items, which is a list
    assert converter.arrow_type(tuple[int, ...]) == pa.list_(pa.int64())

    hint = dict[str, list[tuple[int, str] | None]]
    arrow_type = converter.arrow_type(hint)
    assert holds_tuples(arrow_type) and holds_tuples(pa.struct([("a", pair)]))
    assert not holds_tuples(converter.arrow_type(dict[str, list[int]]))
    value = {"a": [(1, "x"), None]}
    stored = converter.arrow_value(value, arrow_type)
    assert stored == {"a": [{"0": 1, "1": "x"}, None]}
    (read,) = pa.array([stored], arrow_type).to_pylist(maps_as_pydicts="strict")
    assert python_value(read, arrow_type) == value
    # A struct of a class is not a tuple's: nor are its fields which are absent made null
    of_class = pa.struct([("x", pa.int64()), ("pair", pair)])
    assert python_value({"pair": {"0": 1, "1": "x"}}, of_class) == {"pair": (1, "x")}


def test_typed_dict_is_a_struct():
    class Terms(TypedDict, total=False):
        price: Required[float]
        settles: dt.date

    class Deal(TypedDict):
        terms: Terms
        references: NotRequired[dict[str, str]]

    converter = ArrowConverter()
    terms = pa.struct([("price", pa.float64()), ("settles", pa.date32())])
    assert converter.arrow_schema(Deal) == pa.schema(
        [("terms", terms), ("references", pa.map_(pa.string(), pa.string(), True))]
    )
    # A key not given is null
    arrow_type = converter.arrow_type(Deal)
    value = converter.arrow_value({"terms": {"price": 98.5}}, arrow_type)
    assert value == {"terms": {"price": 98.5, "settles": None}, "references": None}
    assert pa.array([value], arrow_type).to_pylist() == [value]


def test_sets_and_dict_keys_are_in_ascending_order():
    converter = ArrowConverter()
    assert converter.arrow_type(dict[str, int]).keys_sorted
    assert converter.arrow_value(
        {"b": 1, "a": 2}, converter.arrow_type(dict[str, int])
    ) == {"a": 2, "b": 1}
    items = converter.arrow_value({3, 1, 2}, converter.arrow_type(set[int]))
    assert items == [1, 2, 3]
    frozen = converter.arrow_value(
        frozenset({"b", "a"}), converter.arrow_type(frozenset[str])
    )
    assert frozen == ["a", "b"]
    # A list is in its own order
    assert converter.arrow_value([3, 1], converter.arrow_type(list[int])) == [3, 1]


def test_values_are_converted_as_the_types_since_added():
    converter = ArrowConverter()
    row = pa.struct(
        [
            ("a", pa.string()),
            ("b", pa.list_(pa.string())),
            ("c", pa.map_(pa.string(), pa.string())),
        ]
    )
    value = {"a": "x", "b": ["y"], "c": {"k": "z"}}
    assert converter.arrow_value(value, row) == value
    assert converter.arrow_value({"a": None}, row) == dict.fromkeys("abc")
    assert converter.arrow_value(None, pa.string()) is None
    # What converts a struct's values was made for it: and is made again, as str is now converted
    converter.add_type(str, pa.string(), str.upper)
    converted = {"a": "X", "b": ["Y"], "c": {"K": "Z"}}
    assert converter.arrow_value(value, row) == converted


def test_python_values_are_as_to_pylist():
    """Of each kind of type, with nulls at each level: whole, sliced, in chunks and empty"""
    utc = dt.UTC
    struct = pa.struct(
        [
            ("a", pa.int64()),
            ("when", pa.timestamp("us", tz="UTC")),
            ("tags", pa.list_(pa.string())),
            ("m", pa.map_(pa.string(), pa.float64())),
        ]
    )
    when = dt.datetime(2026, 1, 2, 3, 4, 5, 678901, tzinfo=utc)
    early = dt.datetime(1960, 12, 31, 23, 59, 59, 999999, tzinfo=utc)
    rows = [
        {"a": 1, "when": when, "tags": ["x", None], "m": {"k": 1.0, "j": None}},
        None,
        {"a": None, "when": None, "tags": None, "m": None},
        {"a": -5, "when": early, "tags": [], "m": {}},
    ]
    naive = [
        dt.datetime(2026, 1, 1, 0, 0, 0, 1),
        None,
        dt.datetime.min,
        dt.datetime.max,
    ]
    columns = {
        "struct": pa.array(rows, struct),
        "naive": pa.array(naive, pa.timestamp("us")),
        "structs": pa.array([[rows[0], None], None, [], [rows[3]]], pa.list_(struct)),
        "lists": pa.array(
            [{"a": [1, 2]}, None, {}, {"b": None, "c": []}],
            pa.map_(pa.string(), pa.list_(pa.int64())),
        ),
        "large": pa.array(
            [[{"a": 1.0}], None, [], [{}]], pa.large_list(struct[3].type)
        ),
        "decimal": pa.array(
            [Decimal("1.50"), None, Decimal(0), Decimal(-2)], pa.decimal128(9, 2)
        ),
        "ms": pa.array([when, None, early, None], pa.timestamp("ms", tz="UTC")),
        "paris": pa.array(
            [when, None, early, None], pa.timestamp("us", tz="Europe/Paris")
        ),
        "date": pa.array([dt.date(2026, 1, 1), None, dt.date.min, dt.date.max]),
        "time": pa.array([dt.time(1, 2, 3, 4), None, dt.time.min, dt.time.max]),
        "bytes": pa.array([b"\x00", None, b"", b"x"]),
        "duration": pa.array([dt.timedelta(microseconds=5), None, None, None]),
        "empty": pa.array([{}, None, {}, {}], pa.struct([])),
    }
    table = pa.table(columns)
    chunks = pa.concat_tables([table.slice(2, 2), table.slice(0, 3)])
    for value in (table, table.slice(1, 2), table.slice(0, 0), chunks):
        assert python_values(value) == value.to_pylist(maps_as_pydicts="strict")
        for name in columns:
            made = python_values(value[name])
            expected = value[name].to_pylist(maps_as_pydicts="strict")
            assert made == expected, name
            assert [type(v) for v in made] == [type(v) for v in expected], name

    # Of the time zone pyarrow gives
    assert (
        python_values(table)[0]["struct"]["when"].tzinfo
        is table.to_pylist()[0]["struct"]["when"].tzinfo
    )
    # And refused as it does, of a map with a key twice
    twice = pa.MapArray.from_arrays([0, 2], ["a", "a"], [1, 2])
    with pytest.raises(KeyError, match="duplicate keys"):
        python_values(twice)


def test_types_which_say_too_little_raise():
    converter = ArrowConverter()
    with pytest.raises(UnsupportedTypeError, match="say what its keys and values are"):
        converter.arrow_type(typing.Dict)  # noqa: UP006

    @dataclass
    class Empty:
        pass

    # Which Parquet cannot hold
    with pytest.raises(UnsupportedTypeError, match="Empty'>: it has no fields"):
        converter.arrow_type(Empty)


def test_arrow_schema_of_non_struct_raises():
    with pytest.raises(UnsupportedTypeError, match="Not a struct-like type"):
        ArrowConverter().arrow_schema(int)
